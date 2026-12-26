import base64
import json
from pathlib import Path
from typing import Any

import pytest

from agent_orc.answers import (
    add_auto_yes,
    interrupted_at,
    read_image,
    read_turns,
    request_queued,
    typed_line_arrived,
    unanswered_request,
    waiting_messages,
)
from agent_orc.approvals import AutoYes


def entry(kind: str, uuid: str, content: Any, **extra: Any) -> dict[str, Any]:
    return {
        "type": kind,
        "uuid": uuid,
        "timestamp": f"2026-10-06T10:00:{uuid[1:].zfill(2)}.000Z",
        "message": {"content": content},
        **extra,
    }


def write(path: Path, entries: list[dict[str, Any]]) -> Path:
    path.write_text("\n".join(json.dumps(e) for e in entries) + "\n", encoding="utf-8")
    return path


TRANSCRIPT = [
    entry("user", "u1", "Erste Frage"),
    entry("assistant", "a2", [{"type": "thinking", "thinking": "überlege"}]),
    entry("assistant", "a3", [{"type": "text", "text": "Ich schaue nach."}]),
    entry("assistant", "a4", [{"type": "tool_use", "name": "Bash", "input": {}}]),
    entry("user", "u5", [{"type": "tool_result", "content": "ls-Ausgabe"}]),
    entry("assistant", "a6", [{"type": "text", "text": "Fertig, es sind drei Dateien."}]),
    {"type": "attachment", "uuid": "x7", "attachment": {"type": "hook_success"}},
    entry("user", "u8", "<command-name>/clear</command-name>"),
    entry("user", "u9", "Zweite Frage"),
    entry("assistant", "a10", [{"type": "text", "text": "Unteragent"}], isSidechain=True),
    entry("assistant", "a11", [{"type": "text", "text": "Antwort zur zweiten Frage."}]),
]


def test_turns_hold_the_texts_of_the_agent_without_thoughts_and_tools(tmp_path: Path) -> None:
    turns = read_turns(write(tmp_path / "t.jsonl", TRANSCRIPT), limit=10)
    assert [turn.prompt for turn in turns] == ["Erste Frage", "Zweite Frage"]
    assert [t.text for t in turns[0].texts] == ["Ich schaue nach.", "Fertig, es sind drei Dateien."]
    # What a subagent wrote and notices ("<...>") are not the agent's answer.
    assert [t.text for t in turns[1].texts] == ["Antwort zur zweiten Frage."]
    assert turns[0].id == "u1" and turns[0].texts[0].id == "a3"


def test_an_automatic_yes_goes_to_the_turn_it_was_given_in(tmp_path: Path) -> None:
    turns = read_turns(write(tmp_path / "t.jsonl", TRANSCRIPT), limit=10)
    before, first, second = (
        AutoYes(name, time, "Bash", "git push")
        for name, time in [
            ("before", "2026-10-06T09:59:59.000Z"),
            ("first", "2026-10-06T10:00:04.500Z"),
            ("second", "2026-10-06T10:00:30.000Z"),
        ]
    )
    add_auto_yes(turns, [before, first, second])
    assert [turn.auto_yes for turn in turns] == [[first], [second]]


def test_only_the_last_requests_are_read(tmp_path: Path) -> None:
    turns = read_turns(write(tmp_path / "t.jsonl", TRANSCRIPT), limit=1)
    assert [turn.prompt for turn in turns] == ["Zweite Frage"]


def test_a_request_still_being_answered_shows_what_is_written_so_far(tmp_path: Path) -> None:
    started = TRANSCRIPT[:3]
    turns = read_turns(write(tmp_path / "t.jsonl", started), limit=5)
    assert [t.text for t in turns[0].texts] == ["Ich schaue nach."]
    assert read_turns(write(tmp_path / "e.jsonl", TRANSCRIPT[:1]), limit=5)[0].texts == []


def test_the_summary_of_a_compaction_is_no_request(tmp_path: Path) -> None:
    summary = "This session is being continued from a previous conversation ..."
    compacted = [*TRANSCRIPT, entry("user", "u12", summary, isCompactSummary=True)]
    turns = read_turns(write(tmp_path / "t.jsonl", compacted), limit=10)
    assert [turn.prompt for turn in turns] == ["Erste Frage", "Zweite Frage"]
    assert [t.text for t in turns[1].texts] == ["Antwort zur zweiten Frage."]


def queue(operation: str, uuid: str, content: str | None = None) -> dict[str, Any]:
    record: dict[str, Any] = {
        "type": "queue-operation",
        "operation": operation,
        "timestamp": f"2026-10-06T10:00:{uuid[1:].zfill(2)}.000Z",
    }
    if content is not None:
        record["content"] = content
    return record


def delivered(uuid: str, prompt: str | list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "type": "attachment",
        "uuid": uuid,
        "timestamp": f"2026-10-06T10:00:{uuid[1:].zfill(2)}.000Z",
        "attachment": {"type": "queued_command", "prompt": prompt, "origin": {"kind": "human"}},
    }


def test_what_the_user_types_during_an_answer_is_shown_with_it(tmp_path: Path) -> None:
    entries = [
        entry("user", "u1", "Frage"),
        entry("assistant", "a2", [{"type": "text", "text": "Ich arbeite."}]),
        queue("enqueue", "q3", "Noch ein Einwand"),
        queue("remove", "q4", "Noch ein Einwand"),
        delivered("d5", "Noch ein Einwand"),
        entry("assistant", "a6", [{"type": "text", "text": "Verstanden."}]),
        # Typed while the agent works, taken as a request of its own afterwards.
        queue("enqueue", "q7", "Nächste Frage"),
        queue("dequeue", "q8"),
        entry("user", "u9", "Nächste Frage"),
        entry("assistant", "a10", [{"type": "text", "text": "Antwort."}]),
    ]
    turns = read_turns(write(tmp_path / "t.jsonl", entries), limit=10)
    assert [turn.prompt for turn in turns] == ["Frage", "Nächste Frage"]
    first = turns[0].interjections
    assert [(i.text, i.pending) for i in first] == [("Noch ein Einwand", False)]
    # The attachment carries the time the message was typed.
    assert first[0].time == "2026-10-06T10:00:05.000Z"
    # The request taken as its own turn is not also an interjection.
    assert turns[1].interjections == []


def test_a_queued_message_taken_as_a_request_without_dequeue_is_not_waiting(tmp_path: Path) -> None:
    # Claude wrote "enqueue" and then the request itself, without "dequeue" (30.11.2026): the
    # message was answered, the page showed it as waiting to be delivered.
    entries = [
        entry("user", "u1", "Frage"),
        entry("assistant", "a2", [{"type": "text", "text": "Antwort."}]),
        queue("enqueue", "q3", "Nächste Frage"),
        entry("user", "u4", "Nächste Frage"),
        entry("assistant", "a5", [{"type": "text", "text": "Antwort zwei."}]),
    ]
    turns = read_turns(write(tmp_path / "t.jsonl", entries), limit=10)
    assert [turn.prompt for turn in turns] == ["Frage", "Nächste Frage"]
    assert [i for turn in turns for i in turn.interjections] == []


def test_what_is_typed_but_not_yet_taken_shows_as_waiting(tmp_path: Path) -> None:
    entries = [
        entry("user", "u1", "Frage"),
        entry("assistant", "a2", [{"type": "text", "text": "Ich arbeite."}]),
        queue("enqueue", "q3", "Noch nicht angekommen"),
    ]
    turns = read_turns(write(tmp_path / "t.jsonl", entries), limit=10)
    waiting = [(i.text, i.pending) for i in turns[0].interjections]
    assert waiting == [("Noch nicht angekommen", True)]


def test_a_request_queued_during_the_answer_is_found(tmp_path: Path) -> None:
    answer = [
        queue("enqueue", "q1", "Frage"),
        queue("dequeue", "q2"),
        entry("user", "u3", "Frage", origin={"kind": "human"}),
        entry("assistant", "a4", [{"type": "text", "text": "Ich arbeite."}]),
    ]
    assert not request_queued(write(tmp_path / "a.jsonl", answer))
    # Handed to the running answer: nothing waits.
    handed = [*answer, queue("enqueue", "q5", "Einwand"), queue("remove", "q6", "Einwand")]
    assert not request_queued(write(tmp_path / "h.jsonl", handed))
    # Typed and not yet taken: the next request waits.
    typed = [*answer, queue("enqueue", "q5", "Nächste Frage")]
    assert request_queued(write(tmp_path / "t.jsonl", typed))


def test_only_the_queue_since_the_answer_began_counts(tmp_path: Path) -> None:
    # Left over from an earlier conversation that ended before taking it.
    left_over = queue("enqueue", "q1", "Vergessen")
    sent_while_resting = [left_over, entry("user", "u2", "Frage", origin={"kind": "human"})]
    assert not request_queued(write(tmp_path / "r.jsonl", sent_while_resting))
    taken_from_queue = [left_over, queue("enqueue", "q2", "Frage"), queue("dequeue", "q3")]
    assert not request_queued(write(tmp_path / "q.jsonl", taken_from_queue))
    # Tool results and subagents start no request.
    working = [
        *sent_while_resting,
        entry("user", "u3", [{"type": "tool_result", "content": "ok"}]),
        entry("user", "u4", "Auftrag", isSidechain=True, origin={"kind": "human"}),
        queue("enqueue", "q5", "Nächste Frage"),
    ]
    assert request_queued(write(tmp_path / "w.jsonl", working))


def test_what_was_queued_as_the_answer_began_counts_though_written_before(tmp_path: Path) -> None:
    # Claude writes a notification queued while it takes a request before that request.
    entries = [
        queue("enqueue", "q1", "Nachricht eines Peers"),
        queue("dequeue", "q2"),
        queue("enqueue", "q4", "<task-notification>"),
        entry("user", "u3", "Nachricht eines Peers", origin={"kind": "peer"}),
        entry("assistant", "a5", [{"type": "text", "text": "Gelesen."}]),
    ]
    assert request_queued(write(tmp_path / "t.jsonl", entries))


def test_a_withdrawn_message_is_not_shown(tmp_path: Path) -> None:
    entries = [
        entry("user", "u1", "Frage"),
        queue("enqueue", "q2", "Zurückgenommen"),
        queue("remove", "q3", "Zurückgenommen"),
    ]
    turns = read_turns(write(tmp_path / "t.jsonl", entries), limit=10)
    assert turns[0].interjections == []


def test_a_message_with_a_picture_and_notices_of_the_system(tmp_path: Path) -> None:
    picture = {"type": "image", "source": {"type": "base64", "data": "AAAA"}}
    entries = [
        entry("user", "u1", [{"type": "text", "text": "Schau mal"}, picture]),
        # Typed with only a picture: no text in the queue operations, a list in the attachment.
        queue("enqueue", "q2"),
        queue("remove", "q3"),
        delivered("d4", [picture]),
        # What the system hands to the agent is not what the user typed.
        {
            "type": "attachment",
            "uuid": "d5",
            "timestamp": "2026-10-06T10:00:05.000Z",
            "attachment": {
                "type": "queued_command",
                "prompt": "<task-notification>",
                "origin": {"kind": "task-notification"},
            },
        },
    ]
    turns = read_turns(write(tmp_path / "t.jsonl", entries), limit=10)
    assert (turns[0].prompt, turns[0].images) == ("Schau mal", 1)
    assert [(i.text, i.images) for i in turns[0].interjections] == [("", 1)]


def test_a_picture_of_a_request_or_of_a_message_typed_during_an_answer_is_read(
    tmp_path: Path,
) -> None:
    def block(data: bytes, media_type: str = "image/png") -> dict[str, Any]:
        encoded = base64.b64encode(data).decode()
        source = {"type": "base64", "media_type": media_type, "data": encoded}
        return {"type": "image", "source": source}

    entries = [
        entry("user", "u1", [{"type": "text", "text": "Schau"}, block(b"one"), block(b"two")]),
        delivered("d2", [block(b"typed")]),
        entry("user", "u3", [{"type": "text", "text": "Skript"}, block(b"<s/>", "image/svg+xml")]),
    ]
    transcript = write(tmp_path / "t.jsonl", entries)
    assert read_image(transcript, "u1", 0) == (b"one", "image/png")
    assert read_image(transcript, "u1", 1) == (b"two", "image/png")
    assert read_image(transcript, "d2", 0) == (b"typed", "image/png")
    # Only pictures a browser shows safely are served, and only ones that exist.
    for missing in (("u1", 2), ("u3", 0), ("nope", 0)):
        with pytest.raises(FileNotFoundError):
            read_image(transcript, *missing)


def test_the_marks_around_pasted_text_are_not_shown(tmp_path: Path) -> None:
    pasted = '\n\n<pasted_content id="4b3d">\nEingefügt\n</pasted_content id="4b3d">\n'
    entries = [
        entry("user", "u1", pasted),
        entry("assistant", "a2", [{"type": "text", "text": "Ich erkläre <pasted_content> hier."}]),
        queue("enqueue", "q3", pasted),
        delivered("d4", pasted),
    ]
    turn = read_turns(write(tmp_path / "t.jsonl", entries), limit=10)[0]
    assert turn.prompt == "Eingefügt"
    # An answer that speaks about the marks keeps its words.
    assert turn.texts[0].text == "Ich erkläre <pasted_content> hier."
    assert [i.text for i in turn.interjections] == ["Eingefügt", "Eingefügt"]


def test_a_stop_by_the_user_is_found_at_the_end_of_the_conversation(tmp_path: Path) -> None:
    stopped = [
        entry("user", "u1", "Frage"),
        entry("assistant", "a2", [{"type": "tool_use", "name": "Bash", "input": {}}]),
        entry(
            "user", "u3", [{"type": "text", "text": "[Request interrupted by user for tool use]"}]
        ),
        # A subagent's entry and Claude's own bookkeeping come after it and do not count.
        entry("assistant", "a4", [{"type": "text", "text": "Unteragent"}], isSidechain=True),
        {"type": "file-history-snapshot", "uuid": "x5"},
    ]
    assert interrupted_at(write(tmp_path / "s.jsonl", stopped)) == "2026-10-06T10:00:03.000Z"
    # Asked again after the stop: the newest entry is the new request.
    asked_again = [*stopped, entry("user", "u6", "Neue Frage")]
    assert interrupted_at(write(tmp_path / "a.jsonl", asked_again)) is None
    assert interrupted_at(write(tmp_path / "t.jsonl", TRANSCRIPT)) is None


def test_a_stop_by_the_user_is_shown_in_its_request_not_as_a_new_one(tmp_path: Path) -> None:
    # 12.12.: the stop mark showed as a message of the user, waiting for an answer.
    entries = [
        entry("user", "u1", "Frage"),
        entry("assistant", "a1", [{"type": "text", "text": "Angefangen"}]),
        entry("user", "u2", [{"type": "text", "text": "[Request interrupted by user]"}]),
    ]
    turns = read_turns(write(tmp_path / "t.jsonl", entries), limit=1)
    assert [turn.prompt for turn in turns] == ["Frage"]
    assert [stop.id for stop in turns[0].stops] == ["u2"]


def test_what_claude_queues_by_itself_is_not_shown_as_typed(tmp_path: Path) -> None:
    # 26.11.: a task or subagent that ended showed as a waiting message of the user.
    entries = [
        entry("user", "u1", "Frage"),
        queue("enqueue", "q2", "<task-notification>\n<task-id>b1</task-id>"),
        queue("enqueue", "q3", '<agent-message from="a1">fertig</agent-message>'),
        queue("enqueue", "q4", "Noch nicht angekommen"),
    ]
    turns = read_turns(write(tmp_path / "t.jsonl", entries), limit=10)
    shown = [(i.text, i.pending) for i in turns[0].interjections]
    assert shown == [("Noch nicht angekommen", True)]


def test_waiting_messages_are_the_typed_ones_not_yet_taken(tmp_path: Path) -> None:
    entries = [
        entry("user", "u1", "Frage"),
        queue("enqueue", "q2", "Schon übergeben"),
        queue("remove", "q3", "Schon übergeben"),
        delivered("d4", "Schon übergeben"),
        queue("enqueue", "q5", "Wartet noch"),
    ]
    waiting = waiting_messages(write(tmp_path / "w.jsonl", entries))
    assert [(m.text, m.pending) for m in waiting] == [("Wartet noch", True)]


def typed_into(
    path: Path, before: list[dict[str, Any]], after: list[dict[str, Any]]
) -> tuple[Path, int]:
    """A transcript with `before` written ahead of the typing and `after` since, and its length at
    the typing."""
    write(path, before)
    offset = path.stat().st_size if before else 0
    with path.open("a", encoding="utf-8") as handle:
        handle.writelines(json.dumps(e) + "\n" for e in after)
    return path, offset


def typed_entry(content: Any, second: int, **extra: Any) -> dict[str, Any]:
    return entry("user", f"u{second}", content, **extra)


def enqueued(content: str, second: int) -> dict[str, Any]:
    return {
        "type": "queue-operation",
        "operation": "enqueue",
        "timestamp": f"2026-10-06T10:00:{second}.000Z",
        "content": content,
    }


EARLIER = [typed_entry("Vorher", 5)]


def test_a_typed_line_is_found_as_the_request_the_agent_took(tmp_path: Path) -> None:
    transcript, offset = typed_into(
        tmp_path / "t.jsonl", EARLIER, [typed_entry("Welcher Puck ist es?", 12)]
    )
    assert typed_line_arrived(transcript, "Welcher Puck ist es?", offset)


def test_whitespace_and_paste_marks_do_not_matter(tmp_path: Path) -> None:
    pasted = typed_entry("erste <pasted_content id=1>Zeile\nzweite</pasted_content> Zeile", 12)
    transcript, offset = typed_into(tmp_path / "t.jsonl", EARLIER, [pasted])
    assert typed_line_arrived(transcript, "  erste  Zeile\n zweite Zeile ", offset)


def test_a_line_typed_while_the_agent_works_is_found_as_queued(tmp_path: Path) -> None:
    transcript, offset = typed_into(
        tmp_path / "t.jsonl", EARLIER, [enqueued("Ich würde das so machen", 12)]
    )
    assert typed_line_arrived(transcript, " Ich würde das so machen", offset)


def test_an_entry_written_later_with_an_earlier_time_does_not_hide_it(tmp_path: Path) -> None:
    # Seen 1.12.2026: a hook's result came after the queued text, with its tool call's time.
    hook = {"type": "attachment", "timestamp": "2026-10-06T10:00:01.000Z", "attachment": {}}
    transcript, offset = typed_into(
        tmp_path / "t.jsonl", EARLIER, [enqueued("Ich würde das so machen", 12), hook]
    )
    assert typed_line_arrived(transcript, "Ich würde das so machen", offset)


def test_a_request_with_content_blocks_is_found(tmp_path: Path) -> None:
    blocks = [{"type": "text", "text": "Mit Bild"}, {"type": "image", "source": {}}]
    transcript, offset = typed_into(tmp_path / "t.jsonl", EARLIER, [typed_entry(blocks, 12)])
    assert typed_line_arrived(transcript, "Mit Bild", offset)


def test_the_first_message_of_a_new_conversation_is_found(tmp_path: Path) -> None:
    transcript, offset = typed_into(tmp_path / "t.jsonl", [], [typed_entry("Hallo", 12)])
    assert typed_line_arrived(transcript, "Hallo", offset)


def test_an_entry_from_before_the_typing_does_not_count(tmp_path: Path) -> None:
    transcript, offset = typed_into(
        tmp_path / "t.jsonl", [typed_entry("Dasselbe nochmal", 5)], [typed_entry("Anderes", 12)]
    )
    assert not typed_line_arrived(transcript, "Dasselbe nochmal", offset)


def test_a_line_being_written_at_the_typing_does_not_count(tmp_path: Path) -> None:
    # The typing fell into the middle of an entry Claude was writing: that entry is older.
    transcript = write(tmp_path / "t.jsonl", [typed_entry("Dasselbe nochmal", 5)])
    middle = transcript.stat().st_size // 2
    assert not typed_line_arrived(transcript, "Dasselbe nochmal", middle)


def test_another_text_does_not_count(tmp_path: Path) -> None:
    transcript, offset = typed_into(
        tmp_path / "t.jsonl", EARLIER, [typed_entry("Etwas anderes", 12)]
    )
    assert not typed_line_arrived(transcript, "Welcher Puck ist es?", offset)


def test_a_subagent_entry_does_not_count(tmp_path: Path) -> None:
    transcript, offset = typed_into(
        tmp_path / "t.jsonl", EARLIER, [typed_entry("Welcher Puck ist es?", 12, isSidechain=True)]
    )
    assert not typed_line_arrived(transcript, "Welcher Puck ist es?", offset)


def test_an_assistant_entry_with_the_text_does_not_count(tmp_path: Path) -> None:
    said = entry("assistant", "a12", [{"type": "text", "text": "Welcher Puck ist es?"}])
    transcript, offset = typed_into(tmp_path / "t.jsonl", EARLIER, [said])
    assert not typed_line_arrived(transcript, "Welcher Puck ist es?", offset)


def test_the_answer_to_a_permission_request_is_shown_in_its_request(tmp_path: Path) -> None:
    template = "Rejected. The user said:\n{message}"
    denied = {"type": "tool_result", "content": "Rejected. The user said:\nnimm die Birne"}
    failed = {"type": "tool_result", "content": "Exit code 1"}
    entries = [
        entry("user", "u1", "Frage"),
        entry("user", "u2", [failed]),
        entry("user", "u3", [denied]),
        entry("assistant", "a4", [{"type": "text", "text": "Birne"}]),
    ]
    path = write(tmp_path / "t.jsonl", entries)
    turn = read_turns(path, limit=10, instead_prompt=template)[0]
    shown = [(i.id, i.text, i.answer) for i in turn.interjections]
    assert shown == [("u3", "nimm die Birne", True)]
    assert read_turns(path, limit=10)[0].interjections == []


def test_a_request_is_unanswered_until_something_answers_or_stops_it(tmp_path: Path) -> None:
    asked = [entry("user", "u1", "Frage"), entry("assistant", "a2", [{"type": "thinking"}])]
    assert unanswered_request(write(tmp_path / "a.jsonl", asked)) == "Frage"
    answered = [*asked, entry("assistant", "a3", [{"type": "text", "text": "Antwort"}])]
    assert unanswered_request(write(tmp_path / "b.jsonl", answered)) is None
    stopped = [*asked, entry("user", "u3", "[Request interrupted by user]")]
    assert unanswered_request(write(tmp_path / "c.jsonl", stopped)) is None


def test_claudes_note_about_a_usage_limit_is_no_request(tmp_path: Path) -> None:
    note = "[Earlier usage-limit notes no longer apply. Continue working normally.]"
    transcript = write(
        tmp_path / "session.jsonl",
        [
            entry("user", "u1", "first request"),
            entry("user", "u2", note, isMeta=True, usageLimitNote="release"),
            entry("assistant", "a1", [{"type": "text", "text": "done"}]),
        ],
    )

    turns = read_turns(transcript, 10)

    assert [turn.prompt for turn in turns] == ["first request"]
    assert [text.text for text in turns[0].texts] == ["done"]


def test_a_conversation_that_begins_with_a_notification_shows_its_answers(tmp_path: Path) -> None:
    # Seen 26.12.2026: after a handover's /clear a message of another agent woke the fresh session
    # first; the request to read the handover was then handed to the running answer.
    notice = "<task-notification>\n<summary>Stop hook feedback</summary>\n</task-notification>"
    begun = [
        entry("user", "u1", "<command-name>/clear</command-name>"),
        entry("user", "u2", notice),
        delivered("x3", "Lies die Übergabe."),
        entry("assistant", "a4", [{"type": "text", "text": "Ich lese sie."}]),
    ]
    [turn] = read_turns(write(tmp_path / "t.jsonl", begun), limit=5)
    assert (turn.id, turn.prompt, turn.images) == ("x3", "", 0)
    assert [i.text for i in turn.interjections] == ["Lies die Übergabe."]
    assert [t.text for t in turn.texts] == ["Ich lese sie."]
    # The first request begins a turn of its own, and alone it is all that was asked for.
    asked = [*begun, entry("user", "u5", "Und jetzt?")]
    path = write(tmp_path / "a.jsonl", asked)
    assert [t.prompt for t in read_turns(path, limit=5)] == ["", "Und jetzt?"]
    assert [t.prompt for t in read_turns(path, limit=1)] == ["Und jetzt?"]
