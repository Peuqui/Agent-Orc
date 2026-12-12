"""Whether a typed line reached the agent, told by its conversation (delivery.py); tmux is real."""

import json
import logging
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_orc.config import AgentProfile, ConversationsConfig, TerminalConfig
from agent_orc.delivery import DeliveryWatch, Undelivered, claude_time
from agent_orc.sessions import SessionManager

AGENTS = {
    # Keeps its conversations as Claude Code does; shows READY before it takes any input.
    "keeper": AgentProfile(
        label="Keeper",
        start=["sh", "-c", "echo READY; exec cat"],
        resume=["true"],
        conversations=ConversationsConfig(source="claude", resume=["true"]),
    ),
    "plain": AgentProfile(
        label="Plain", start=["sh", "-c", "echo READY; exec cat"], resume=["true"]
    ),
}


class Threads:
    """Stands in for threading.Thread: records what would be watched, runs nothing."""

    started: list[tuple[Any, ...]] = []

    def __init__(self, target: Any, args: tuple[Any, ...], daemon: bool) -> None:
        self.args = args

    def start(self) -> None:
        Threads.started.append(self.args)


@pytest.fixture
def threads(monkeypatch: pytest.MonkeyPatch) -> type[Threads]:
    Threads.started = []
    monkeypatch.setattr("agent_orc.delivery.threading", SimpleNamespace(Thread=Threads))
    return Threads


class Rig:
    def __init__(self, socket_name: str, tmp_path: Path) -> None:
        terminal = TerminalConfig(
            keys=[],
            submit_delay_ms=20,
            text_history_lines=200,
            type_chunk_delay_ms=1,
            delivery_check_seconds=1,
            delivery_poll_ms=50,
        )
        self.transcript: Path | None = None
        self.sessions = SessionManager(socket_name, AGENTS, terminal, tmp_path / "home", time.time)
        self.watch = DeliveryWatch(
            terminal, AGENTS, self.sessions, lambda _: self.transcript, time.time
        )
        self.folder = tmp_path / "project"
        self.folder.mkdir()

    def start(self, profile: str) -> str:
        session = self.sessions.start(profile, self.folder, resume=False)
        for _ in range(50):
            if "READY" in self.sessions.text(session.id, 0):
                break
            time.sleep(0.1)
        return session.id

    def write_transcript(self, entries: list[dict[str, Any]]) -> None:
        self.transcript = self.folder / "conversation.jsonl"
        self.transcript.write_text("".join(json.dumps(e) + "\n" for e in entries), encoding="utf-8")


@pytest.fixture
def rig(socket_name: str, tmp_path: Path) -> Rig:
    return Rig(socket_name, tmp_path)


def user_entry(text: str) -> dict[str, Any]:
    # Written "in the future" so it is certainly not older than the typing.
    return {
        "type": "user",
        "timestamp": claude_time(time.time() + 60),
        "message": {"role": "user", "content": text},
    }


def wait_for(condition: Any) -> None:
    for _ in range(100):
        if condition():
            return
        time.sleep(0.05)
    raise AssertionError("condition not met")


def test_a_line_found_in_the_conversation_leaves_no_notice(rig: Rig) -> None:
    session_id = rig.start("keeper")
    rig.write_transcript([user_entry("Vorher")])
    rig.watch.type_line(session_id, "Hallo Agent")
    # The agent writes what it took after the typing.
    rig.write_transcript([user_entry("Vorher"), user_entry("Hallo Agent")])
    # Past the check time (1 s): a text not found would be listed by then.
    time.sleep(1.5)
    assert rig.watch.undelivered(session_id) == []


def test_a_line_that_stood_there_before_the_typing_does_not_count(rig: Rig) -> None:
    session_id = rig.start("keeper")
    rig.write_transcript([user_entry("Hallo Agent")])
    rig.watch.type_line(session_id, "Hallo Agent")
    wait_for(lambda: rig.watch.undelivered(session_id))


def test_a_line_not_in_the_conversation_is_kept_and_logged_with_both_screens(
    rig: Rig, caplog: pytest.LogCaptureFixture
) -> None:
    session_id = rig.start("keeper")
    with caplog.at_level(logging.WARNING, logger="agent_orc.delivery"):
        rig.watch.type_line(session_id, " Hallo Agent")
        wait_for(lambda: rig.watch.undelivered(session_id))
    (lost,) = rig.watch.undelivered(session_id)
    assert (lost.session_id, lost.text) == (session_id, " Hallo Agent")
    assert lost.time.endswith("Z")
    before, now = caplog.text.split("Screen now:")
    assert "READY" in before and "Hallo Agent" not in before.split("Screen before typing:")[1]
    assert "Hallo Agent" in now
    assert "Typed (exactly): ' Hallo Agent'" in caplog.text and "Pane: alternate=" in now
    assert "within 1 s" in caplog.text


def test_a_notice_is_listed_oldest_first_and_only_for_its_session(rig: Rig) -> None:
    session_id = rig.start("keeper")
    rig.watch._undelivered["b"] = _lost("b", session_id, "2026-12-01T10:00:02.000Z")
    rig.watch._undelivered["a"] = _lost("a", session_id, "2026-12-01T10:00:01.000Z")
    rig.watch._undelivered["c"] = _lost("c", "other", "2026-12-01T10:00:00.000Z")
    assert [u.id for u in rig.watch.undelivered(session_id)] == ["a", "b"]


def _lost(entry_id: str, session_id: str, moment: str) -> Undelivered:
    return Undelivered(entry_id, session_id, moment, "text")


def test_dropping_a_notice_twice_is_fine(rig: Rig) -> None:
    session_id = rig.start("keeper")
    rig.watch._undelivered["a"] = _lost("a", session_id, "2026-12-01T10:00:01.000Z")
    rig.watch.drop("a")
    rig.watch.drop("a")
    assert rig.watch.undelivered(session_id) == []


@pytest.mark.parametrize("line", ["/mcp", "!ls"])
def test_commands_and_shell_lines_are_not_watched(
    rig: Rig, threads: type[Threads], line: str
) -> None:
    rig.watch.type_line(rig.start("keeper"), line)
    assert threads.started == []


def test_an_agent_that_keeps_no_conversation_is_not_watched(
    rig: Rig, threads: type[Threads]
) -> None:
    rig.watch.type_line(rig.start("plain"), "Hallo")
    assert threads.started == []


def test_a_line_to_an_agent_with_conversations_is_watched(rig: Rig, threads: type[Threads]) -> None:
    session_id = rig.start("keeper")
    rig.watch.type_line(session_id, "Hallo")
    assert [(args[0], args[1].text) for args in threads.started] == [(session_id, "Hallo")]


def test_a_session_gone_before_the_report_leaves_no_notice(rig: Rig) -> None:
    rig.watch._report_lost("no-such-session", "Hallo", time.time(), "")
    assert rig.watch.undelivered("no-such-session") == []


def test_a_text_given_back_is_not_reported_as_lost(
    socket_name: str, tmp_path: Path, threads: type[Threads]
) -> None:
    rig = Rig(socket_name, tmp_path)
    session_id = rig.start("keeper")
    rig.watch.type_line(session_id, "eine Frage")
    assert rig.watch.last_typed(session_id) == "eine Frage"
    rig.watch.withdraw(session_id, "eine Frage")
    assert rig.watch.last_typed(session_id) is None
    rig.watch._watch(*threads.started[0])
    assert rig.watch.undelivered(session_id) == []
