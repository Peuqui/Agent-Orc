import json
import os
from pathlib import Path
from typing import Any

import pytest

from agent_orc.config import default_config_text, parse_config
from agent_orc.context import (
    activity_file,
    begin_compaction,
    claude_rate_limits,
    end_compaction,
    end_interrupted_answer,
    session_busy,
    session_status,
    shows_no_work,
    shows_subagents,
    shows_work_again,
    status_file,
    status_line,
    store_activity,
    store_status,
    subagents_after_look,
)
from agent_orc.sessions import AgentSession
from tests.screens import (
    AGENT_SELECTED_SCREEN,
    BACKGROUND_SHELL_SCREEN,
    INPUT_FIELD,
    MAIN_SELECTED_SCREEN,
    MANY_SUBAGENTS_SCREEN,
    NO_SUBAGENTS_SCREEN,
    ROW_IN_CONVERSATION_SCREEN,
    SUBAGENTS_SCREEN,
    TRUST_QUESTION_SCREEN,
    WORKFLOW_SCREEN,
)

SESSION_START = 1_000_000.0


def claude_status(used_percentage: int | None, usage: dict[str, int] | None) -> dict[str, Any]:
    """Shape of Claude Code's status line input (recorded from version 2.1.288)."""
    return {
        "model": {"id": "claude-opus-5-5[1m]", "display_name": "Opus 5.5 (1M context)"},
        "effort": {"level": "medium"},
        "workspace": {"current_dir": "/w", "project_dir": "/w"},
        "context_window": {
            "context_window_size": 1_000_000,
            "current_usage": usage,
            "used_percentage": used_percentage,
        },
    }


@pytest.fixture(autouse=True)
def state_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    return tmp_path


def session(session_id: str = "demo-abc123") -> AgentSession:
    return AgentSession(
        session_id, "claude", Path("/w"), True, None, SESSION_START, False, None, None
    )


def touch(path: Path, mtime: float) -> None:
    os.utime(path, (mtime, mtime))


def test_stored_status_is_reported() -> None:
    usage = {
        "input_tokens": 2,
        "cache_creation_input_tokens": 577,
        "cache_read_input_tokens": 48042,
    }
    touch(store_status("demo-abc123", claude_status(5, usage)), SESSION_START + 10)
    assert session_status(session()) == {
        "model": "Opus 5.5 (1M context)",
        "effort": "medium",
        "context_tokens": 48621,
        "context_percent": 5,
    }


def test_no_usage_before_first_answer_is_unknown_not_zero() -> None:
    touch(store_status("demo-abc123", claude_status(None, None)), SESSION_START + 10)
    assert session_status(session())["context_tokens"] is None


def test_status_from_before_the_session_is_ignored() -> None:
    touch(store_status("demo-abc123", claude_status(5, {"input_tokens": 1})), SESSION_START - 60)
    assert session_status(session()) == {}


def test_no_status_yet() -> None:
    assert session_status(session()) == {}


def test_each_session_has_its_own_file() -> None:
    assert status_file("a-1") != status_file("b-2")
    store_status("other-999", claude_status(5, {"input_tokens": 1}))
    assert session_status(session()) == {}


def test_status_line_text() -> None:
    assert status_line(claude_status(5, {"input_tokens": 1})) == "Opus 5.5 (1M context) · ctx 5%"
    assert status_line(claude_status(None, None)) == "Opus 5.5 (1M context)"


NOW = 1_800_000_000.0


def test_rate_limits_take_each_window_from_every_report() -> None:
    assert claude_rate_limits(NOW) is None
    later = NOW + 3600
    week = NOW + 86400
    resting = {"seven_day": {"used_percentage": 86, "resets_at": week}}
    store_status("b-2", {**claude_status(1, None), "rate_limits": resting})
    # A working session: both windows, the current figures.
    touch(
        store_status(
            "a-1",
            {
                **claude_status(1, None),
                "rate_limits": {
                    "five_hour": {"used_percentage": 13, "resets_at": later},
                    "seven_day": {"used_percentage": 89, "resets_at": week},
                },
            },
        ),
        SESSION_START,
    )
    # A resting session refreshed its status line last: no five-hour window, an older week figure.
    touch(
        store_status(
            "b-2",
            {
                **claude_status(1, None),
                "rate_limits": {
                    "seven_day": {"used_percentage": 86, "resets_at": week},
                },
            },
        ),
        SESSION_START + 1,
    )
    # Reported later, but without limits (older Claude versions omit them): ignored.
    touch(store_status("c-3", claude_status(1, None)), SESSION_START + 2)
    limits = claude_rate_limits(NOW)
    assert limits == {
        "five_hour": {"used_percentage": 13, "resets_at": later},
        "seven_day": {"used_percentage": 89, "resets_at": week},
    }
    # In Claude's order, though the resting session's report (week only) is the newest.
    assert list(limits or {}) == ["five_hour", "seven_day"]


def test_rate_limits_follow_a_figure_that_fell() -> None:
    week = NOW + 86400

    def report(session_id: str, used: int) -> None:
        window = {"used_percentage": used, "resets_at": week}
        store_status(session_id, {**claude_status(1, None), "rate_limits": {"seven_day": window}})

    report("resting", 99)
    # A new plan: the working session is told a lower figure for the same window.
    report("working", 99)
    report("working", 0)
    report("resting", 99)
    assert claude_rate_limits(NOW) == {"seven_day": {"used_percentage": 0, "resets_at": week}}


def test_rate_limits_drop_windows_that_have_ended() -> None:
    later = NOW + 3600
    touch(
        store_status(
            "a-1",
            {
                **claude_status(1, None),
                "rate_limits": {
                    "five_hour": {"used_percentage": 80, "resets_at": NOW - 60},
                },
            },
        ),
        SESSION_START + 1,
    )
    touch(
        store_status(
            "b-2",
            {
                **claude_status(1, None),
                "rate_limits": {
                    "five_hour": {"used_percentage": 3, "resets_at": later},
                },
            },
        ),
        SESSION_START,
    )
    assert claude_rate_limits(NOW) == {"five_hour": {"used_percentage": 3, "resets_at": later}}
    store_status("b-2", claude_status(1, None))
    assert claude_rate_limits(NOW) is None


def test_compaction_marks_a_resting_agent_as_working_until_it_is_done(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    session = AgentSession("c-1", "claude", tmp_path, True, None, 0.0, False, None, None)
    store_activity("c-1", busy=False)
    assert not session_busy(session)
    begin_compaction("c-1")
    assert session_busy(session)
    end_compaction("c-1")
    assert not session_busy(session)


def test_compaction_in_the_middle_of_an_answer_leaves_the_agent_working(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    session = AgentSession("c-2", "claude", tmp_path, True, None, 0.0, False, None, None)
    store_activity("c-2", busy=True)
    begin_compaction("c-2")
    end_compaction("c-2")
    # An automatic compaction does not end the answer; only Stop does.
    assert session_busy(session)


def test_compaction_of_an_agent_that_never_reported_counts_as_resting_before(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    session = AgentSession("c-3", "claude", tmp_path, True, None, 0.0, False, None, None)
    begin_compaction("c-3")
    assert session_busy(session)
    end_compaction("c-3")
    assert not session_busy(session)


# Claude's times in the transcript (UTC) and the same moments as file times.
ASKED = "2026-10-29T10:00:00.000Z"
STOPPED = "2026-10-29T10:00:05.000Z"
ASKED_SECONDS = 1_793_268_000.0


def stopped_conversation(
    tmp_path: Path, session_id: str, *, newest: dict[str, Any] | None = None
) -> AgentSession:
    """An agent marked busy at ASKED whose answer the user stopped at STOPPED (Esc)."""
    entries = [
        {"type": "user", "timestamp": ASKED, "message": {"content": "Frage"}},
        {
            "type": "assistant",
            "timestamp": ASKED,
            "message": {"content": [{"type": "text", "text": "Ich schaue."}]},
        },
        {
            "type": "user",
            "timestamp": STOPPED,
            "message": {"content": [{"type": "text", "text": "[Request interrupted by user]"}]},
        },
        {"type": "file-history-snapshot", "timestamp": STOPPED},
    ]
    if newest is not None:
        entries.append(newest)
    transcript = tmp_path / f"{session_id}.jsonl"
    transcript.write_text(
        "\n".join(json.dumps(entry) for entry in entries) + "\n", encoding="utf-8"
    )
    store_status(session_id, {"transcript_path": str(transcript)})
    store_activity(session_id, busy=True)
    os.utime(activity_file(session_id), (ASKED_SECONDS, ASKED_SECONDS))
    return AgentSession(session_id, "claude", tmp_path, True, None, 0.0, False, None, None)


def test_an_answer_the_user_stopped_ends_the_work(tmp_path: Path) -> None:
    session = stopped_conversation(tmp_path, "s-1")
    assert end_interrupted_answer(session)
    assert not session_busy(session)
    assert not end_interrupted_answer(session)


def test_a_stop_before_the_next_request_was_marked_leaves_the_agent_working(tmp_path: Path) -> None:
    session = stopped_conversation(tmp_path, "s-2")
    # The next request ran its hook after the stop; it is not in the transcript yet.
    later = ASKED_SECONDS + 10
    os.utime(activity_file("s-2"), (later, later))
    end_interrupted_answer(session)
    assert session_busy(session)


def test_an_answer_going_on_after_the_stop_leaves_the_agent_working(tmp_path: Path) -> None:
    going_on = {
        "type": "assistant",
        "timestamp": "2026-10-29T10:00:09.000Z",
        "message": {"content": [{"type": "text", "text": "Weiter."}]},
    }
    session = stopped_conversation(tmp_path, "s-3", newest=going_on)
    end_interrupted_answer(session)
    assert session_busy(session)


# Claude Code 2.1.318 while it works, and once it is done.
WORKING_SCREEN = "● Antwort\n\n* Marinating… (27s · thought for 7s)\n\n" + INPUT_FIELD
# At the very start the spinner shows no time yet.
STARTING_SCREEN = "● Antwort\n\n❯ Eine Frage…\n\n✻ Reticulating…\n\n" + INPUT_FIELD
# Below its spinner Claude shows its task list.
TASKS_SCREEN = "● Antwort\n\n* Marinating… (27s)\n  ⎿  ☐ Prüfen\n     ☐ Bauen\n\n" + INPUT_FIELD
RESTING_SCREEN = "● Antwort\n\n✻ Baked for 9s · done 19:26\n\n" + INPUT_FIELD


def marked_busy(tmp_path: Path, session_id: str) -> AgentSession:
    store_activity(session_id, busy=True)
    os.utime(activity_file(session_id), (ASKED_SECONDS, ASKED_SECONDS))
    return AgentSession(session_id, "claude", tmp_path, True, None, 0.0, False, None, None)


def test_an_answer_stopped_before_it_began_shows_on_the_screen(tmp_path: Path) -> None:
    working = parse_config(default_config_text()).agents["claude"].working_line
    assert working is not None
    later = ASKED_SECONDS + 60
    session = marked_busy(tmp_path, "s-1")
    assert shows_no_work(session, lambda: WORKING_SCREEN, working, None, None, later) is None
    assert shows_no_work(session, lambda: TASKS_SCREEN, working, None, None, later) is None
    assert shows_no_work(session, lambda: STARTING_SCREEN, working, None, None, later) is None
    assert shows_no_work(session, lambda: RESTING_SCREEN, working, None, None, later) is not None


def test_the_screen_counts_only_a_while_after_the_mark(tmp_path: Path) -> None:
    working = parse_config(default_config_text()).agents["claude"].working_line
    assert working is not None
    # Just marked: the agent has not drawn its work yet, the screen is not even asked.
    session = marked_busy(tmp_path, "s-1")
    assert (
        shows_no_work(session, lambda: pytest.fail("asked"), working, None, None, ASKED_SECONDS + 1)
        is None
    )


# Claude Code scrolled back: the conversation instead of the spinner, with a hint at the bottom.
SCROLLED_SCREEN = "● Antwort\n\n  1 new message (ctrl+End) ↓\n\n" + INPUT_FIELD


def test_a_scrolled_back_screen_says_nothing_about_the_work(tmp_path: Path) -> None:
    config = parse_config(default_config_text()).agents["claude"]
    assert config.working_line is not None and config.scrolled_line is not None
    later = ASKED_SECONDS + 60
    session = marked_busy(tmp_path, "s-1")
    assert shows_no_work(session, lambda: SCROLLED_SCREEN, config.working_line, None, None, later)
    assert (
        shows_no_work(
            session, lambda: SCROLLED_SCREEN, config.working_line, None, config.scrolled_line, later
        )
        is None
    )


def test_a_resting_agent_showing_its_spinner_works_again(tmp_path: Path) -> None:
    config = parse_config(default_config_text()).agents["claude"]
    working, scrolled = config.working_line, config.scrolled_line
    assert working is not None and scrolled is not None
    resting = marked_busy(tmp_path, "s-1")
    store_activity("s-1", busy=False)
    os.utime(activity_file("s-1"), (ASKED_SECONDS, ASKED_SECONDS))
    later = ASKED_SECONDS + 60

    def again(screen: str, now: float) -> bool:
        return shows_work_again(resting, lambda: screen, working, None, scrolled, now)

    assert again(WORKING_SCREEN, later)
    assert not again(RESTING_SCREEN, later)
    assert not again(SCROLLED_SCREEN, later)
    # The spinner of an answer that just ended may still be drawn.
    assert not again(WORKING_SCREEN, ASKED_SECONDS + 1)
    # An agent marked busy is not judged here.
    store_activity("s-1", busy=True)
    os.utime(activity_file("s-1"), (ASKED_SECONDS, ASKED_SECONDS))
    assert not again(WORKING_SCREEN, later)


def test_the_mode_line_shows_work_while_a_long_text_is_written(tmp_path: Path) -> None:
    # 12.12.: no spinner while Claude wrote a long text, and the agent was taken for resting.
    config = parse_config(default_config_text()).agents["claude"]
    working, footer, scrolled = config.working_line, config.working_footer, config.scrolled_line
    assert working is not None and footer is not None
    writing = "  Die Schienen glänzten im Licht.\n\n" + INPUT_FIELD
    writing += "\n  ⏵⏵ auto mode on · esc to interrupt"
    later = ASKED_SECONDS + 60
    session = marked_busy(tmp_path, "s-1")
    assert shows_no_work(session, lambda: writing, working, footer, scrolled, later) is None
    assert shows_no_work(session, lambda: writing, working, None, scrolled, later) is not None
    store_activity("s-1", busy=False)
    os.utime(activity_file("s-1"), (ASKED_SECONDS, ASKED_SECONDS))
    assert shows_work_again(session, lambda: writing, working, footer, scrolled, later)
    # Only subagents in the background: the mode line says nothing of the agent's own work.
    assert not shows_work_again(session, lambda: SUBAGENTS_SCREEN, working, footer, scrolled, later)


def listed_subagents(screen: str) -> bool | None:
    listed = parse_config(default_config_text()).agents["claude"].subagents_line
    assert listed is not None
    return shows_subagents(lambda: screen, listed)


def test_the_list_below_the_input_field_shows_running_subagents() -> None:
    for screen in (
        SUBAGENTS_SCREEN,
        # Moved into the list with the arrow key: the selected row is led by "❯ ".
        AGENT_SELECTED_SCREEN,
        # Five rows and the count of the rest.
        MANY_SUBAGENTS_SCREEN,
        # A workflow is one row, without a row of the main agent.
        WORKFLOW_SCREEN,
    ):
        assert listed_subagents(screen) is True, screen


def test_no_running_subagent_is_listed_when_only_the_main_agent_is() -> None:
    for screen in (
        # Only the main agent's own row is selected (the agents are the other rows, here too).
        NO_SUBAGENTS_SCREEN,
        # A shell in the background is no subagent: the mode line only counts it.
        BACKGROUND_SHELL_SCREEN,
        # The conversation above the field may show such a row: only the list below counts.
        ROW_IN_CONVERSATION_SCREEN,
    ):
        assert listed_subagents(screen) is False, screen


def test_the_selected_main_row_alone_is_no_subagent() -> None:
    only_main = MAIN_SELECTED_SCREEN.split("\n  ◯")[0]
    assert listed_subagents(only_main) is False
    assert listed_subagents(MAIN_SELECTED_SCREEN) is True


def test_a_screen_without_an_input_field_says_nothing_about_subagents() -> None:
    assert listed_subagents(TRUST_QUESTION_SCREEN) is None
    assert listed_subagents("") is None


def test_subagents_count_at_once_but_are_gone_only_after_several_looks_in_a_row() -> None:
    needed = 3
    # Nothing known, nothing listed: nothing counts, and there is nothing to miss.
    assert subagents_after_look(False, False, 0, needed) == (False, 0)
    # Listed: they count from the first look on.
    assert subagents_after_look(True, False, 0, needed) == (True, 0)
    # Missing for a look or two (a screen drawn anew after /clear): they still count.
    assert subagents_after_look(False, True, 0, needed) == (True, 1)
    assert subagents_after_look(False, True, 1, needed) == (True, 2)
    # Missing for the third look in a row: gone.
    assert subagents_after_look(False, True, 2, needed) == (False, 0)
    # Listed again in between: the count of misses starts over.
    assert subagents_after_look(True, True, 2, needed) == (True, 0)
    # A screen that says nothing changes nothing, neither the state nor the count.
    assert subagents_after_look(None, True, 2, needed) == (True, 2)
    assert subagents_after_look(None, False, 0, needed) == (False, 0)


def test_a_flicker_of_the_list_does_not_end_the_work() -> None:
    looks = [True, False, False, True, False, False, False, False]
    working, missed = False, 0
    seen = []
    for listed in looks:
        working, missed = subagents_after_look(listed, working, missed, 3)
        seen.append(working)
    assert seen == [True, True, True, True, True, True, False, False]
