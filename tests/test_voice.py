"""Speaking to an agent on the Echo Dot: who is addressed, the question back, the spoken yes."""

import io
import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient
from pydantic import ValidationError

from agent_orc import cli
from agent_orc.api import create_app
from agent_orc.auth import new_credentials
from agent_orc.config import Config, VoiceConfig, default_config_text, parse_config
from agent_orc.context import store_activity, store_status
from agent_orc.sessions import SESSION_ENV
from agent_orc.voice import (
    Action,
    ExpectedReply,
    VoiceAgent,
    VoiceRouter,
    expect_reply,
    expected_replies,
    listening_paragraph,
)
from agent_orc.voicelog import (
    append_entry,
    drop_old_recordings,
    forget_agent,
    new_entry,
    read_entries,
    store_recording,
)
from tests.conftest import MAX_CHARS, TOKEN, FakeAifred, FakeClock, start_agent

NOW = 1_000_000.0
MINUTE = 60.0
VOICE_TOKEN = "voice-secret"
# 2026-10-07T10:00:05Z, when the agent in the tests answered.
ANSWERED = 1791367205


def voice_config(send_without_asking_from: float | None = None) -> VoiceConfig:
    return VoiceConfig(
        token_file="voice-token",
        window_minutes=10,
        confirm_minutes=2,
        keep_entries=3,
        recording_days=7,
        name_similarity=0.75,
        send_without_asking_from=send_without_asking_from,
        yes_words=["ja", "richtig"],
        no_words=["nein"],
        cancel_words=["abbrechen"],
        ask_line="An {agent}, richtig? Sag {wake}, ja.",
        sent_line="Gesendet an {agent}.",
        sent_busy_line="{agent} arbeitet noch.",
        discarded_line="Verworfen.",
        which_agent_line="Welcher Agent dann?",
        no_agent_line="Welcher Agent?",
        no_summary_line="{agent} ist fertig.",
        typed_prefix="[Sprache · {room}] ",
    )


AGENTS = [
    VoiceAgent("a", "Whisper", NOW - 5 * MINUTE),
    VoiceAgent("b", "Agent-Orc", NOW - 30 * MINUTE),
    VoiceAgent("c", "FreeEchoDot2", None),
]


def test_a_name_at_the_start_picks_the_agent_and_is_not_part_of_the_text() -> None:
    router = VoiceRouter(voice_config())
    decision = router.handle("buero", "Agent Orc, baue den Eingang", AGENTS, NOW)
    assert (decision.action, decision.agent, decision.text) == (
        Action.ASK,
        AGENTS[1],
        "baue den Eingang",
    )
    # A mishearing close enough still finds it.
    assert router.handle("buero", "Visper starte neu", AGENTS, NOW).agent == AGENTS[0]


def test_a_name_heard_with_another_spelling_is_found_by_its_sound_and_ordinary_words_are_not() -> (
    None
):
    router = VoiceRouter(voice_config())
    for spoken in ("Agent Org", "Agentork", "Visper", "Wisper"):
        found = router.handle("buero", f"{spoken} mach das", AGENTS, NOW).agent
        assert found in (AGENTS[0], AGENTS[1]), spoken
    assert router.handle("buero", "Visper mach das", AGENTS, NOW).agent == AGENTS[0]
    # Only its sound is left of the name, as a speech recognition writes it.
    assert router.handle("buero", "Vispa mach das", AGENTS, NOW).agent == AGENTS[0]
    assert router.handle("buero", "Agent Org mach das", AGENTS, NOW).agent == AGENTS[1]
    # Words of an order that only look a little like a name stay part of the text.
    for order in ("Starte die Tests", "Teste das", "Fertig machen bitte", "Frei Echo"):
        assert router.handle("buero", order, [AGENTS[2]], NOW).agent is None or order == "Frei Echo"


def test_without_a_name_the_agent_that_answered_last_gets_it_if_that_was_recent() -> None:
    router = VoiceRouter(voice_config())
    decision = router.handle("buero", "wie ist der Stand", AGENTS, NOW)
    assert (decision.agent, decision.text) == (AGENTS[0], "wie ist der Stand")
    # 30 minutes ago is out of the window; the one that never answered is no candidate.
    later = router.handle("buero", "wie ist der Stand", AGENTS, NOW + 10 * MINUTE)
    assert later.action is Action.NO_AGENT


def test_nothing_is_sent_before_a_yes() -> None:
    router = VoiceRouter(voice_config())
    router.handle("buero", "Whisper starte neu", AGENTS, NOW)
    sent = router.handle("buero", "Ja.", AGENTS, NOW + 10)
    assert (sent.action, sent.agent, sent.text) == (Action.SEND, AGENTS[0], "starte neu")
    # The yes counts once; said again it is only a request, which asks back first.
    assert router.handle("buero", "Ja", AGENTS, NOW + 20).action is Action.ASK


def test_after_a_no_the_text_is_kept_and_another_agent_can_be_named() -> None:
    router = VoiceRouter(voice_config())
    router.handle("buero", "Whisper starte neu", AGENTS, NOW)
    asked_again = router.handle("buero", "Nein, doch nicht", AGENTS, NOW + 10)
    assert (asked_again.action, asked_again.text) == (Action.WHICH_AGENT, "starte neu")
    # The name alone is enough; it goes to the one named, after asking back again.
    other = router.handle("buero", "Agent Orc", AGENTS, NOW + 20)
    assert (other.action, other.agent, other.text) == (Action.ASK, AGENTS[1], "starte neu")
    sent = router.handle("buero", "ja", AGENTS, NOW + 30)
    assert (sent.action, sent.agent, sent.text) == (Action.SEND, AGENTS[1], "starte neu")


def test_while_asking_for_the_agent_a_refusal_drops_the_text_and_a_request_replaces_it() -> None:
    router = VoiceRouter(voice_config())
    for refusal in ("nein", "abbrechen"):
        router.handle("buero", "Whisper starte neu", AGENTS, NOW)
        router.handle("buero", "nein", AGENTS, NOW + 10)
        assert router.handle("buero", refusal, AGENTS, NOW + 20).action is Action.DISCARD
        assert router.handle("buero", "ja", AGENTS, NOW + 30).action is Action.ASK
    router.handle("buero", "Whisper starte neu", AGENTS, NOW)
    router.handle("buero", "nein", AGENTS, NOW + 10)
    replaced = router.handle("buero", "Agent Orc baue das", AGENTS, NOW + 20)
    assert (replaced.agent, replaced.text) == (AGENTS[1], "baue das")


def test_a_name_heard_well_sends_at_once_and_one_heard_badly_or_not_at_all_asks() -> None:
    # Asking back only checks whom it is for: a name heard this well needs no check.
    router = VoiceRouter(voice_config(send_without_asking_from=0.9))
    sent = router.handle("buero", "Whisper starte neu", AGENTS, NOW)
    assert (sent.action, sent.agent, sent.text, sent.answered) == (
        Action.SEND,
        AGENTS[0],
        "starte neu",
        False,
    )
    # Nothing waits for a yes afterwards: a yes is a request of its own again.
    assert router.handle("buero", "ja", AGENTS, NOW + 10).action is Action.ASK
    # A name heard only roughly (between name_similarity and the bound) is asked about.
    rough = router.handle("buero", "Vispa mach das", AGENTS, NOW + 20)
    assert rough.score is not None and 0.75 <= rough.score < 0.9
    assert (rough.action, rough.agent) == (Action.ASK, AGENTS[0])
    # No name: the last one that answered is a guess, so it is asked about.
    guessed = VoiceRouter(voice_config(send_without_asking_from=0.9)).handle(
        "buero", "wie ist der Stand", AGENTS, NOW
    )
    assert (guessed.action, guessed.agent, guessed.score) == (Action.ASK, AGENTS[0], None)


def test_after_a_no_a_name_heard_well_sends_the_first_sentence_at_once() -> None:
    router = VoiceRouter(voice_config(send_without_asking_from=0.9))
    router.handle("buero", "wie ist der Stand", AGENTS, NOW)
    router.handle("buero", "nein", AGENTS, NOW + 10)
    sent = router.handle("buero", "Agent Orc", AGENTS, NOW + 20)
    assert (sent.action, sent.agent, sent.text, sent.answered) == (
        Action.SEND,
        AGENTS[1],
        "wie ist der Stand",
        True,
    )


def test_cancel_drops_an_open_question_for_good() -> None:
    router = VoiceRouter(voice_config())
    router.handle("buero", "Whisper starte neu", AGENTS, NOW)
    assert router.handle("buero", "Abbrechen", AGENTS, NOW + 10).action is Action.DISCARD
    assert router.handle("buero", "ja", AGENTS, NOW + 20).action is Action.ASK


def test_a_yes_to_a_forgotten_question_or_in_another_room_sends_nothing() -> None:
    router = VoiceRouter(voice_config())
    router.handle("buero", "Whisper starte neu", AGENTS, NOW)
    assert router.handle("kueche", "ja", AGENTS, NOW + 10).action is not Action.SEND
    assert router.handle("buero", "ja", AGENTS, NOW + 3 * MINUTE).action is not Action.SEND


def test_another_request_replaces_the_open_question() -> None:
    router = VoiceRouter(voice_config())
    router.handle("buero", "Whisper starte neu", AGENTS, NOW)
    router.handle("buero", "Agent-Orc baue das", AGENTS, NOW + 5)
    sent = router.handle("buero", "ja", AGENTS, NOW + 10)
    assert (sent.agent, sent.text) == (AGENTS[1], "baue das")


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    (home / "projects").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_STATE_HOME", str(home / "state"))
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    directory = tmp_path / "config" / "agent-orc"
    directory.mkdir(parents=True)
    (directory / "announce-token").write_text(TOKEN, encoding="utf-8")
    (directory / "voice-token").write_text(VOICE_TOKEN + "\n", encoding="utf-8")
    return home


def voice_client(
    home: Path,
    socket_name: str,
    clock: FakeClock,
    aifred_url: str,
    send_without_asking_from: float | None = None,
) -> TestClient:
    raw: dict[str, Any] = yaml.safe_load(default_config_text())
    raw["server"]["cookie_secure"] = False
    raw["files"]["base_dir"] = str(home / "projects")
    raw["tmux"]["socket_name"] = socket_name
    raw["announce"] = {
        "url": aifred_url,
        "token_file": "announce-token",
        "max_chars": MAX_CHARS,
        "timeout_seconds": 5,
        "label": "Echo",
    }
    raw["voice"] = voice_config(send_without_asking_from).model_dump()
    raw["agents"] = {
        "listener": {
            "label": "Listener",
            "start": ["sh", "-c", "exec cat"],
            "resume": ["true"],
        },
    }
    app = create_app(
        Config.model_validate(raw), new_credentials("x" * 16), static_dir=None, clock=clock
    )
    return TestClient(app)


RECORDING = b"RIFF....WAVEfmt "
WAKE = "Hallo Agent Ork"


def say(
    client: TestClient,
    text: str,
    token: str = VOICE_TOKEN,
    route: str | None = None,
    wake: str = WAKE,
) -> Any:
    """As AIfred sends it: a form with the words, the wake phrase the user spoke and the recording
    (and the name of the voice route they came through)."""
    return client.post(
        "/api/voice",
        data={
            "room": "testraum",
            "text": text,
            "wake": wake,
            **({} if route is None else {"route": route}),
        },
        files={"audio": ("said.wav", RECORDING, "audio/wav")},
        headers={"Authorization": f"Bearer {token}"},
    )


def start_listener(client: TestClient, home: Path) -> str:
    """An agent called "whisper" that answered a minute ago, in a transcript Agent-Orc can read."""
    folder = home / "projects" / "whisper"
    folder.mkdir()
    started = {
        "profile": "listener",
        "path": str(folder),
        "resume": False,
        "effort": None,
        "ultracode": False,
        "conversation": None,
        "workspace": None,
    }
    session_id: str = client.post("/api/sessions", json=started).json()["id"]
    transcript = home / ".claude" / "projects" / "-whisper" / "conversation.jsonl"
    transcript.parent.mkdir(parents=True)
    entries = [
        {
            "type": "user",
            "uuid": "u1",
            "timestamp": "2026-10-07T10:00:00Z",
            "message": {"content": "?"},
        },
        {
            "type": "assistant",
            "uuid": "a2",
            "timestamp": "2026-10-07T10:00:05Z",
            "message": {"content": [{"type": "text", "text": "Fertig."}]},
        },
    ]
    transcript.write_text("\n".join(json.dumps(e) for e in entries), encoding="utf-8")
    store_status(session_id, {"model": {"display_name": "M"}, "transcript_path": str(transcript)})
    return session_id


def test_what_is_said_reaches_the_agent_only_after_the_spoken_yes(
    home: Path, socket_name: str, clock: FakeClock, aifred: str
) -> None:
    # Shortly after the answer in the transcript (the login is valid from now on).
    clock.now = ANSWERED + 60.0
    client = voice_client(home, socket_name, clock, aifred)
    assert client.post("/api/login", json={"password": "x" * 16}).status_code == 204
    session_id = start_listener(client, home)

    asked = say(client, "starte die Tests")
    assert asked.json() == {"action": "asked", "agent": "whisper"}
    assert spoken_line(1) == {
        "room": "testraum",
        "texts": ["An whisper, richtig? Sag Hallo Agent Ork, ja."],
        "speaker": "whisper",
    }
    assert "starte die Tests" not in client.get(f"/api/sessions/{session_id}/text").json()["text"]

    assert say(client, "ja").json() == {"action": "sent", "agent": "whisper"}
    assert spoken_line(2)["texts"] == ["Gesendet an whisper."]
    # Its next answer is announced in that room.
    assert expected_replies(voice_config(), session_id, clock.now) == [
        ExpectedReply("testraum", "[Sprache · testraum] starte die Tests", None, clock.now)
    ]
    # The request is kept with the sentence as it was recognised, to compare with what was meant,
    # and as it was typed in: the answers find the turn it started by that text (spokenAs).
    [spoken] = client.get(f"/api/sessions/{session_id}/voice").json()
    assert (spoken["heard"], spoken["request"]) == (
        "starte die Tests",
        "[Sprache · testraum] starte die Tests",
    )
    assert spoken["score"] is None
    # What was said is kept as it was recorded, for the answers to play.
    assert spoken["recording"] is True
    audio = client.get(f"/api/voice/{spoken['id']}/audio")
    assert (audio.status_code, audio.content) == (200, RECORDING)
    assert client.get("/api/voice/not-an-id/audio").status_code == 404
    assert client.get(f"/api/voice/{'0' * 32}/audio").status_code == 404
    # Typed with the mark that it was spoken on an Echo, so the agent reads it as speech.
    for _ in range(50):
        if (
            "[Sprache · testraum] starte die Tests"
            in client.get(f"/api/sessions/{session_id}/text").json()["text"]
        ):
            break
        time.sleep(0.1)
    else:
        pytest.fail("the text did not reach the agent")


def spoken_line(count: int) -> dict[str, Any]:
    """The newest announcement once there are `count`: the line is spoken after the answer."""
    for _ in range(50):
        if len(FakeAifred.spoken) >= count:
            return FakeAifred.spoken[-1]
        time.sleep(0.1)
    pytest.fail(f"no announcement number {count}")


def test_the_answer_does_not_wait_for_the_spoken_line(
    home: Path, socket_name: str, clock: FakeClock, aifred: str
) -> None:
    # AIfred plays the line only after the round on the Echo has ended, and that round waits for
    # this answer: waiting for the line, both waited for each other (30.11.2026).
    clock.now = ANSWERED + 60.0
    client = voice_client(home, socket_name, clock, aifred)
    assert client.post("/api/login", json={"password": "x" * 16}).status_code == 204
    start_listener(client, home)
    FakeAifred.hold = threading.Event()
    started = time.monotonic()
    asked = say(client, "starte die Tests")
    assert asked.json() == {"action": "asked", "agent": "whisper"}
    assert time.monotonic() - started < 2
    assert FakeAifred.spoken == []
    FakeAifred.hold.set()
    assert spoken_line(1)["texts"] == ["An whisper, richtig? Sag Hallo Agent Ork, ja."]


def test_every_line_for_a_routed_request_and_the_agents_answer_carry_its_route(
    home: Path,
    socket_name: str,
    clock: FakeClock,
    aifred: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The hook that announces the answer goes by the time of the machine.
    clock.now = time.time()
    client = voice_client(home, socket_name, clock, aifred)
    assert client.post("/api/login", json={"password": "x" * 16}).status_code == 204
    session_id = start_listener(client, home)

    assert say(client, "Whisper starte die Tests", route="orc").json()["action"] == "asked"
    assert spoken_line(1)["route"] == "orc"
    assert say(client, "ja", route="orc").json()["action"] == "sent"
    assert spoken_line(2)["route"] == "orc"
    # The answer the hook announces later is a process of its own: the route travels with the room.
    assert open_requests(session_id) == [
        ("testraum", "[Sprache · testraum] starte die Tests", "orc")
    ]

    write_hook_config(tmp_path, aifred, socket_name)
    monkeypatch.setenv(SESSION_ENV, session_id)
    # What Agent-Orc typed: the request with the mark that it was spoken on an Echo.
    transcript = transcript_of(
        tmp_path / "t.jsonl", prompt_record("[Sprache · testraum] starte die Tests", 1)
    )
    stop_hook(monkeypatch, transcript, "Details.\n\n🔊 Die Tests laufen.")
    assert FakeAifred.spoken[-1] == {
        "room": "testraum",
        "texts": ["Die Tests laufen."],
        "speaker": "whisper",
        "route": "orc",
    }


def test_a_request_without_a_route_is_announced_without_one(
    home: Path, socket_name: str, clock: FakeClock, aifred: str
) -> None:
    clock.now = ANSWERED + 60.0
    client = voice_client(home, socket_name, clock, aifred)
    assert client.post("/api/login", json={"password": "x" * 16}).status_code == 204
    start_listener(client, home)
    say(client, "starte die Tests")
    assert "route" not in spoken_line(1)
    say(client, "ja")
    assert "route" not in spoken_line(2)


def test_only_aifred_with_the_token_may_speak_to_the_agents(
    home: Path, socket_name: str, clock: FakeClock, aifred: str
) -> None:
    client = voice_client(home, socket_name, clock, aifred)
    assert say(client, "hallo", token="wrong").status_code == 401
    unsigned = client.post(
        "/api/voice",
        data={"room": "r", "text": "x", "wake": WAKE},
        files={"audio": ("a.wav", b"x", "audio/wav")},
    )
    assert unsigned.status_code == 401


def test_the_paragraph_for_listening_is_the_last_marked_one() -> None:
    answer = (
        "Langer Text.\n\n🔊 Erster Hörabsatz.\n\nMehr Text.\n\n🔊 Letzter Hörabsatz. Zweiter Satz."
    )
    assert listening_paragraph(answer) == "Letzter Hörabsatz. Zweiter Satz."
    assert listening_paragraph("Nur Text, ohne Absatz zum Hören.") is None


def test_replies_are_expected_in_the_order_the_requests_were_spoken(home: Path) -> None:
    config = voice_config()
    assert expected_replies(config, "a-1", NOW) == []
    expect_reply(config, "a-1", "testraum", "starte neu", None, NOW)
    expect_reply(config, "a-1", "küche", "wie ist der Stand", "orc", NOW + MINUTE)
    assert expected_replies(config, "a-1", NOW + MINUTE) == [
        ExpectedReply("testraum", "starte neu", None, NOW),
        ExpectedReply("küche", "wie ist der Stand", "orc", NOW + MINUTE),
    ]


def reply_file_path(session_id: str) -> Path:
    return Path(os.environ["XDG_STATE_HOME"]) / "agent-orc" / "voice-replies" / session_id


def test_a_request_not_taken_in_within_the_wait_is_forgotten(home: Path) -> None:
    # Typed into a dialog or cleared away, it was never taken in: kept for good, it would be
    # answered when the same words came again much later.
    config = voice_config()
    wait = config.reply_wait_minutes * MINUTE
    expect_reply(config, "a-1", "testraum", "alt", None, NOW)
    expect_reply(config, "a-1", "testraum", "neu", None, NOW + wait - MINUTE)
    later = NOW + wait + 1
    assert [reply.text for reply in expected_replies(config, "a-1", later)] == ["neu"]
    # The next request written leaves it out of the file too.
    expect_reply(config, "a-1", "küche", "neuer", None, later)
    stored = json.loads(reply_file_path("a-1").read_text(encoding="utf-8"))
    assert [entry["text"] for entry in stored] == ["neu", "neuer"]


def transcript_of(path: Path, *records: dict[str, Any]) -> Path:
    path.write_text("\n".join(json.dumps(r) for r in records), encoding="utf-8")
    return path


def typed(request: str, second: int) -> list[dict[str, Any]]:
    """What Claude writes when a request is typed ahead and then taken in during the turn."""
    time = f"2026-10-07T10:00:{second:02d}Z"
    return [
        {"type": "queue-operation", "operation": "enqueue", "timestamp": time, "content": request},
        {"type": "queue-operation", "operation": "remove", "timestamp": time, "content": request},
        {
            "type": "attachment",
            "uuid": f"d{second}",
            "timestamp": time,
            "attachment": {
                "type": "queued_command",
                "prompt": request,
                "origin": {"kind": "human"},
            },
        },
    ]


def write_hook_config(tmp_path: Path, aifred: str, socket_name: str) -> None:
    """The config the hooks read: AIfred to announce on, the voice settings and the tmux of the
    agents' sessions."""
    raw: dict[str, Any] = yaml.safe_load(default_config_text())
    raw["tmux"]["socket_name"] = socket_name
    raw["announce"] = {
        "url": aifred,
        "token_file": "announce-token",
        "max_chars": MAX_CHARS,
        "timeout_seconds": 5,
        "label": "Echo",
    }
    raw["voice"] = voice_config().model_dump()
    (tmp_path / "config" / "agent-orc" / "config.yaml").write_text(
        yaml.safe_dump(raw), encoding="utf-8"
    )


@pytest.fixture
def whisper(
    home: Path, tmp_path: Path, socket_name: str, aifred: str, monkeypatch: pytest.MonkeyPatch
) -> str:
    """The agent "whisper" in a session of its own, whose hooks run here: its session id."""
    write_hook_config(tmp_path, aifred, socket_name)
    session_id = start_agent(socket_name, home / "projects" / "whisper")
    monkeypatch.setenv(SESSION_ENV, session_id)
    return session_id


def stop_hook(
    monkeypatch: pytest.MonkeyPatch,
    transcript: Path,
    answer: str,
    cwd: str = "/w/whisper",
) -> None:
    """Claude's Stop hook at the end of a turn, with its answer; `cwd` is where the agent stands."""
    stop = {"cwd": cwd, "transcript_path": str(transcript), "last_assistant_message": answer}
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(stop)))
    cli.agent_idle()


def expect(session_id: str, room: str, text: str, route: str | None = None) -> None:
    """A request spoken to the agent just now (the hook goes by the time of the machine)."""
    expect_reply(voice_config(), session_id, room, text, route, time.time())


def open_requests(session_id: str) -> list[tuple[str, str, str | None]]:
    """The requests still waiting for their answer: room, text, route."""
    replies = expected_replies(voice_config(), session_id, time.time())
    return [(reply.room, reply.text, reply.route) for reply in replies]


def prompt_record(text: str, second: int) -> dict[str, Any]:
    return {
        "type": "user",
        "uuid": f"u{second}",
        "timestamp": f"2026-10-07T10:00:{second:02d}Z",
        "message": {"content": text},
    }


def test_the_agent_spoken_to_answers_in_the_room_with_its_paragraph_for_listening(
    whisper: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    transcript = tmp_path / "t.jsonl"

    # An answer to something typed in the terminal is not announced.
    transcript_of(transcript, prompt_record("etwas im Terminal", 1))
    stop_hook(monkeypatch, transcript, "🔊 Nicht für den Echo.")
    assert FakeAifred.spoken == []

    # The spoken request started the turn: its answer is announced.
    expect(whisper, "testraum", "zähle die Dateien")
    transcript_of(transcript, prompt_record("zähle die Dateien", 2))
    stop_hook(monkeypatch, transcript, "Details.\n\n🔊 Es sind drei Dateien.")
    assert FakeAifred.spoken == [
        {"room": "testraum", "texts": ["Es sind drei Dateien."], "speaker": "whisper"}
    ]
    assert open_requests(whisper) == []

    # Typed ahead into a busy agent: the turn that ends first has not taken it in yet.
    expect(whisper, "testraum", "wie ist der Stand")
    waiting = typed("wie ist der Stand", 4)[:2]
    transcript_of(transcript, prompt_record("lange Aufgabe", 3), *waiting[:1])
    stop_hook(monkeypatch, transcript, "🔊 Die lange Aufgabe ist fertig.")
    assert len(FakeAifred.spoken) == 1 and open_requests(whisper) != []
    # The next turn takes it in; its answer is announced, here one without paragraph for listening.
    transcript_of(transcript, prompt_record("lange Aufgabe", 3), *typed("wie ist der Stand", 4))
    stop_hook(monkeypatch, transcript, "Nur Text.")
    assert FakeAifred.spoken[-1]["texts"] == ["whisper ist fertig."]
    assert open_requests(whisper) == []


def test_the_answer_to_a_routed_request_is_announced_under_its_route(
    whisper: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    transcript = transcript_of(tmp_path / "t.jsonl", prompt_record("zähle die Dateien", 1))
    expect(whisper, "testraum", "zähle die Dateien", "orc")
    stop_hook(monkeypatch, transcript, "🔊 Drei.")
    assert FakeAifred.spoken == [
        {"room": "testraum", "texts": ["Drei."], "speaker": "whisper", "route": "orc"}
    ]


def test_the_answer_to_a_request_spoken_too_long_ago_is_not_announced(
    whisper: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    transcript = transcript_of(tmp_path / "t.jsonl", prompt_record("zähle die Dateien", 1))
    waited = voice_config().reply_wait_minutes * MINUTE
    expect_reply(
        voice_config(), whisper, "testraum", "zähle die Dateien", None, time.time() - waited - 1
    )
    stop_hook(monkeypatch, transcript, "🔊 Drei.")
    assert FakeAifred.spoken == []


def test_a_second_request_to_the_agent_does_not_replace_the_first(
    whisper: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    transcript = tmp_path / "t.jsonl"
    expect(whisper, "testraum", "erste Aufgabe")
    expect(whisper, "testraum", "zweite Aufgabe")

    # The turn that took in only the first answers only that one; the second stays open.
    transcript_of(transcript, prompt_record("erste Aufgabe", 1))
    stop_hook(monkeypatch, transcript, "🔊 Erste ist fertig.")
    assert FakeAifred.spoken == [
        {"room": "testraum", "texts": ["Erste ist fertig."], "speaker": "whisper"}
    ]
    assert open_requests(whisper) == [("testraum", "zweite Aufgabe", None)]

    # A later turn takes in the second one.
    transcript_of(transcript, prompt_record("zweite Aufgabe", 2))
    stop_hook(monkeypatch, transcript, "🔊 Zweite ist fertig.")
    assert [line["texts"] for line in FakeAifred.spoken] == [
        ["Erste ist fertig."],
        ["Zweite ist fertig."],
    ]
    assert open_requests(whisper) == []


def test_one_turn_that_took_in_two_requests_for_a_room_announces_once(
    whisper: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    expect(whisper, "testraum", "erste Aufgabe", "orc")
    expect(whisper, "testraum", "zweite Aufgabe", "orc")
    transcript = transcript_of(
        tmp_path / "t.jsonl", prompt_record("erste Aufgabe", 1), *typed("zweite Aufgabe", 2)
    )
    stop_hook(monkeypatch, transcript, "🔊 Beide sind fertig.")
    assert FakeAifred.spoken == [
        {"room": "testraum", "texts": ["Beide sind fertig."], "speaker": "whisper", "route": "orc"}
    ]
    assert open_requests(whisper) == []


def test_one_turn_that_took_in_requests_from_two_rooms_announces_in_each_under_its_route(
    whisper: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    expect(whisper, "testraum", "erste Aufgabe", "orc")
    expect(whisper, "küche", "zweite Aufgabe")
    transcript = transcript_of(
        tmp_path / "t.jsonl", prompt_record("erste Aufgabe", 1), *typed("zweite Aufgabe", 2)
    )
    stop_hook(monkeypatch, transcript, "🔊 Beide sind fertig.")
    assert FakeAifred.spoken == [
        {"room": "testraum", "texts": ["Beide sind fertig."], "speaker": "whisper", "route": "orc"},
        {"room": "küche", "texts": ["Beide sind fertig."], "speaker": "whisper"},
    ]
    assert open_requests(whisper) == []


@pytest.mark.parametrize(
    ("answer", "spoken"),
    [("🔊 Drei.", "Drei."), ("Nur Text.", "whisper ist fertig.")],
)
def test_the_answer_is_announced_in_the_name_of_the_agent_spoken_to_not_of_the_folder_it_stands_in(
    whisper: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, answer: str, spoken: str
) -> None:
    transcript = transcript_of(tmp_path / "t.jsonl", prompt_record("zähle die Dateien", 1))
    expect(whisper, "testraum", "zähle die Dateien")
    # The session stands in another folder than its project's (e.g. a memory folder).
    stop_hook(monkeypatch, transcript, answer, cwd="/home/mp/.claude/projects/-w-whisper/memory")
    assert FakeAifred.spoken == [{"room": "testraum", "texts": [spoken], "speaker": "whisper"}]


def test_a_stopped_agent_is_waited_for_no_more(
    home: Path, socket_name: str, clock: FakeClock, aifred: str
) -> None:
    clock.now = ANSWERED + 60.0
    client = voice_client(home, socket_name, clock, aifred)
    assert client.post("/api/login", json={"password": "x" * 16}).status_code == 204
    session_id = start_listener(client, home)
    say(client, "Whisper starte die Tests")
    say(client, "ja")
    assert reply_file_path(session_id).is_file()
    assert client.delete(f"/api/sessions/{session_id}").status_code == 204
    assert not reply_file_path(session_id).exists()


def test_a_request_sent_after_a_no_keeps_the_sentence_it_was_first_said_in(
    home: Path, socket_name: str, clock: FakeClock, aifred: str
) -> None:
    clock.now = ANSWERED + 60.0
    client = voice_client(home, socket_name, clock, aifred)
    assert client.post("/api/login", json={"password": "x" * 16}).status_code == 204
    session_id = start_listener(client, home)
    actions = [
        say(client, text).json()["action"] for text in ("starte die Tests", "nein", "Whisper", "ja")
    ]
    assert actions == ["asked", "which_agent", "asked", "sent"]
    [spoken] = client.get(f"/api/sessions/{session_id}/voice").json()
    assert (spoken["heard"], spoken["request"]) == (
        "starte die Tests",
        "[Sprache · testraum] starte die Tests",
    )
    # The name was spoken alone, in the second sentence: the first one carries no name score.
    assert spoken["score"] is None


def test_a_new_request_after_a_no_is_kept_with_its_own_sentence(
    home: Path, socket_name: str, clock: FakeClock, aifred: str
) -> None:
    # After the no, the user does not name an agent for the first sentence but says a new request
    # with a name: the question that follows and its yes are about the new sentence.
    clock.now = ANSWERED + 60.0
    client = voice_client(home, socket_name, clock, aifred)
    assert client.post("/api/login", json={"password": "x" * 16}).status_code == 204
    session_id = start_listener(client, home)
    actions = [
        say(client, text).json()["action"]
        for text in ("starte die Tests", "nein", "Whisper baue das", "ja")
    ]
    assert actions == ["asked", "which_agent", "asked", "sent"]
    [spoken] = client.get(f"/api/sessions/{session_id}/voice").json()
    assert (spoken["heard"], spoken["request"]) == (
        "Whisper baue das",
        "[Sprache · testraum] baue das",
    )
    assert spoken["score"] == 1.0


def test_a_request_sent_at_once_is_its_own_sentence_even_with_a_question_open(
    home: Path, socket_name: str, clock: FakeClock, aifred: str
) -> None:
    clock.now = ANSWERED + 60.0
    client = voice_client(home, socket_name, clock, aifred, send_without_asking_from=0.9)
    assert client.post("/api/login", json={"password": "x" * 16}).status_code == 204
    session_id = start_listener(client, home)
    # A question is open (no name: asked back), then a new request names the agent well.
    assert say(client, "starte die Tests").json()["action"] == "asked"
    assert say(client, "Whisper baue das").json() == {"action": "sent", "agent": "whisper"}
    assert spoken_line(2)["texts"] == ["Gesendet an whisper."]
    # It is kept with the sentence it was said in, not with the one the open question was about.
    [spoken] = client.get(f"/api/sessions/{session_id}/voice").json()
    assert (spoken["heard"], spoken["request"]) == (
        "Whisper baue das",
        "[Sprache · testraum] baue das",
    )
    assert spoken["score"] == 1.0


def test_an_agent_at_work_says_so_and_what_was_said_waits_for_it(
    home: Path, socket_name: str, clock: FakeClock, aifred: str
) -> None:
    clock.now = ANSWERED + 60.0
    client = voice_client(home, socket_name, clock, aifred)
    assert client.post("/api/login", json={"password": "x" * 16}).status_code == 204
    session_id = start_listener(client, home)
    store_activity(session_id, busy=True)
    say(client, "starte die Tests")
    spoken_line(1)
    say(client, "ja")
    assert spoken_line(2)["texts"] == ["whisper arbeitet noch."]
    assert expected_replies(voice_config(), session_id, clock.now) == [
        ExpectedReply("testraum", "[Sprache · testraum] starte die Tests", None, clock.now)
    ]


def entry_of(agent_id: str | None, action: str, source: str | None = None) -> Any:
    return new_entry(
        ANSWERED,
        room="testraum",
        heard="x",
        action=action,
        agent_id=agent_id,
        agent=agent_id,
        request="x",
        score=None,
        source=source,
    )


def test_only_the_newest_entries_stay_with_their_recordings(home: Path) -> None:
    entries = [entry_of("a", "asked") for _ in range(5)]
    for entry in entries:
        store_recording(entry.id, b"wav")
        append_entry(entry, keep=3)
    assert [e["id"] for e in read_entries()] == [e.id for e in entries[2:]]
    assert not recording_file_path(entries[0].id).exists()
    assert recording_file_path(entries[4].id).exists()


def test_a_stopped_agents_recordings_go_but_the_lines_stay(home: Path) -> None:
    first = entry_of("a", "asked")
    # The sentence was said for "a", then confirmed for "b": "b" still shows it, with its recording.
    sent_on = entry_of("b", "sent", source=first.id)
    own = entry_of("a", "sent", source=first.id)
    other = entry_of("b", "asked")
    for entry in (first, sent_on, own, other):
        store_recording(entry.id, b"wav")
        append_entry(entry, keep=10)
    forget_agent("a")
    # The lines stay, to measure the recognition by.
    assert [e["id"] for e in read_entries()] == [first.id, sent_on.id, own.id, other.id]
    assert not recording_file_path(own.id).exists()
    assert recording_file_path(first.id).exists()
    assert recording_file_path(other.id).exists()


def test_recordings_older_than_the_days_go(home: Path) -> None:
    old, new = entry_of("a", "asked"), entry_of("a", "asked")
    for entry in (old, new):
        store_recording(entry.id, b"wav")
        append_entry(entry, keep=10)
    now = time.time()
    eight_days_ago = now - 8 * 24 * 60 * 60
    os.utime(recording_file_path(old.id), (eight_days_ago, eight_days_ago))
    drop_old_recordings(now, days=7)
    assert not recording_file_path(old.id).exists()
    assert recording_file_path(new.id).exists()
    assert [e["id"] for e in read_entries()] == [old.id, new.id]


def recording_file_path(entry_id: str) -> Path:
    return Path(os.environ["XDG_STATE_HOME"]) / "agent-orc" / "voice-recordings" / f"{entry_id}.wav"


def test_the_lines_name_the_wake_phrase_that_came_with_the_request(
    home: Path, socket_name: str, clock: FakeClock, aifred: str
) -> None:
    clock.now = ANSWERED + 60.0
    client = voice_client(home, socket_name, clock, aifred)
    assert client.post("/api/login", json={"password": "x" * 16}).status_code == 204
    start_listener(client, home)
    assert say(client, "starte die Tests", wake="hallo agent ork").json()["action"] == "asked"
    assert spoken_line(1)["texts"] == ["An whisper, richtig? Sag hallo agent ork, ja."]


@pytest.mark.parametrize("wake", [None, ""])
def test_a_request_without_a_wake_phrase_is_refused(
    home: Path, socket_name: str, clock: FakeClock, aifred: str, wake: str | None
) -> None:
    client = voice_client(home, socket_name, clock, aifred)
    fields = {"room": "testraum", "text": "starte die Tests"}
    if wake is not None:
        fields["wake"] = wake
    refused = client.post(
        "/api/voice",
        data=fields,
        files={"audio": ("said.wav", RECORDING, "audio/wav")},
        headers={"Authorization": f"Bearer {VOICE_TOKEN}"},
    )
    assert refused.status_code == 422
    assert FakeAifred.spoken == []


def test_the_voice_config_has_no_wake_phrase_of_its_own() -> None:
    values = voice_config().model_dump()
    assert VoiceConfig.model_validate(values).ask_line == values["ask_line"]
    # The phrase comes with each request; a config that still sets it must lose that line.
    with pytest.raises(ValidationError, match="wake_phrase"):
        VoiceConfig.model_validate({**values, "wake_phrase": "Hallo Agent Ork"})


@pytest.mark.parametrize(
    ("line", "text", "placeholder"),
    [
        ("ask_line", "An {agnet}, richtig?", "agnet"),
        # Spoken after the request, outside it: no wake phrase came with it.
        ("no_summary_line", "{agent} ist fertig. Sag {wake}.", "wake"),
        ("typed_prefix", "[{agent}] ", "agent"),
        ("sent_line", "Gesendet an {}.", ""),
        ("sent_busy_line", "{agent.name} arbeitet noch.", "agent.name"),
    ],
)
def test_a_line_with_a_placeholder_nobody_fills_is_refused_when_loaded(
    line: str, text: str, placeholder: str
) -> None:
    with pytest.raises(
        ValidationError, match=re.escape(f"voice.{line}: unknown placeholder {{{placeholder}}}")
    ):
        VoiceConfig.model_validate({**voice_config().model_dump(), line: text})


def test_a_line_with_a_broken_brace_is_refused_with_its_name() -> None:
    with pytest.raises(ValidationError, match="voice.which_agent_line: expected '}'"):
        VoiceConfig.model_validate(
            {**voice_config().model_dump(), "which_agent_line": "Welcher Agent {wake"}
        )


def test_voice_is_parsed_from_the_commented_default_section() -> None:
    text = default_config_text()
    assert parse_config(text).voice is None
    # Voice needs announce, which is commented out as well.
    sections = []
    for key in ("# announce:", "# voice:"):
        start = text.index(key)
        end = text.index("\n\n", start)
        sections.append(
            "\n".join(
                line.removeprefix("# ").removeprefix("#") for line in text[start:end].splitlines()
            )
        )
    voice = parse_config(text + "\n" + "\n".join(sections) + "\n").voice
    assert voice is not None
    assert voice.reply_wait_minutes == 24 * 60
    assert voice.ask_line.format(agent="whisper", wake="Hallo Agent Ork").startswith("An whisper")
