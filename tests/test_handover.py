import json
import os
import time
from pathlib import Path

import pytest

from agent_orc import cli
from agent_orc.config import HandoverConfig
from agent_orc.effort import write_agent_settings
from agent_orc.handover import (
    ADVISED,
    ASKED,
    DONE,
    HANDOVER_FILE,
    SETTLED_SECONDS,
    STOP_MARK_SECONDS,
    WORKING,
    HandoverAdvice,
    assess,
    drop_resume_request,
    follow_course,
    handover_prompt,
    handover_written,
    has_session_start_hook,
    leave_resume_request,
    read_handover_switches,
    resume_request_overdue,
    resume_request_taken,
    stopped_by_handover,
)
from agent_orc.sessions import SESSION_ENV

CONFIG = HandoverConfig(
    advice_percent=75,
    compact_percent=92,
    reserve_percent=12,
    resume_wait_seconds=60,
    prompt="p",
    early_prompt="e",
    fresh_prompt="write {file}",
    resume_prompt="read {file}",
)


def test_an_asked_request_runs_its_course() -> None:
    # Typed in, but the agent has not started yet.
    assert follow_course(ASKED, busy=False) == ASKED
    assert follow_course(ASKED, busy=True) == WORKING
    assert follow_course(WORKING, busy=True) == WORKING
    assert follow_course(WORKING, busy=False) == DONE


def test_done_or_advised_stays_whatever_the_agent_does() -> None:
    for progress in (DONE, ADVISED):
        assert follow_course(progress, busy=False) == progress
        assert follow_course(progress, busy=True) == progress


def test_the_handover_is_due_a_reserve_before_the_compaction() -> None:
    # Compaction at 92 %, due from 80 % on (a reserve of 12), advised from 75 % on.
    assert assess(74, CONFIG) == HandoverAdvice(recommended=False, due=False)
    assert assess(75, CONFIG) == HandoverAdvice(recommended=True, due=False)
    assert assess(79, CONFIG) == HandoverAdvice(recommended=True, due=False)
    assert assess(80, CONFIG) == HandoverAdvice(recommended=True, due=True)


def test_the_prompts_name_the_handover_file() -> None:
    assert handover_prompt(CONFIG.fresh_prompt) == f"write {HANDOVER_FILE}"


def test_the_handover_counts_as_written_once_new_and_settled(tmp_path: Path) -> None:
    assert not handover_written(tmp_path, asked_at=100.0, now=200.0)
    path = tmp_path / HANDOVER_FILE
    path.parent.mkdir()
    path.write_text("handover")
    os.utime(path, (150.0, 150.0))
    # Written before the request: an old one.
    assert not handover_written(tmp_path, asked_at=160.0, now=200.0)
    # Written since, but just now: the agent may still be writing.
    assert not handover_written(tmp_path, asked_at=100.0, now=150.0 + SETTLED_SECONDS - 1)
    assert handover_written(tmp_path, asked_at=100.0, now=150.0 + SETTLED_SECONDS)


def test_the_new_conversation_takes_the_request_left_for_it(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv(SESSION_ENV, "agent-1")
    # A conversation that starts without a handover: the hook adds nothing.
    cli.agent_session_start()
    assert capsys.readouterr().out == ""
    leave_resume_request("agent-1", "read it")
    assert not resume_request_taken("agent-1")
    cli.agent_session_start()
    shown = json.loads(capsys.readouterr().out)
    context = {"hookEventName": "SessionStart", "additionalContext": "read it"}
    assert shown == {"hookSpecificOutput": context}
    # Taken once.
    assert resume_request_taken("agent-1")
    cli.agent_session_start()
    assert capsys.readouterr().out == ""
    drop_resume_request("agent-1")
    assert not resume_request_taken("agent-1")


def test_a_request_no_conversation_takes_is_overdue() -> None:
    # Gone: nothing to wait for.
    assert resume_request_overdue("agent-1", 60, now=0.0)
    leave_resume_request("agent-1", "read it")
    left = time.time()
    assert not resume_request_overdue("agent-1", 60, now=left + 50)
    assert resume_request_overdue("agent-1", 60, now=left + 61)


def test_the_hook_is_known_from_the_settings_the_agent_started_with() -> None:
    # Started without settings, or with a profile that lacks the hook.
    assert not has_session_start_hook("agent-1")
    idle = {"type": "command", "command": "agent-orc agent-idle"}
    write_agent_settings("agent-1", {"hooks": {"Stop": [{"hooks": [idle]}]}})
    assert not has_session_start_hook("agent-1")
    # A path to the command counts as well, and a hook of another kind beside it is no problem.
    hooks = [
        {"type": "mcp_tool", "server": "x", "tool": "y"},
        {"type": "command", "command": "/home/u/.local/bin/agent-orc agent-session-start"},
    ]
    write_agent_settings(
        "agent-1", {"hooks": {"SessionStart": [{"matcher": "clear", "hooks": hooks}]}}
    )
    assert has_session_start_hook("agent-1")


def test_handovers_are_automatic_and_fresh_until_switched_off() -> None:
    switches = read_handover_switches()
    assert switches.auto and switches.fresh


def test_only_a_stop_right_after_agent_orcs_esc_counts_as_its_own() -> None:
    stopped_at = "2026-12-22T22:28:14.821Z"
    stopped = 1797978494.821
    assert stopped_by_handover(stopped_at, [stopped - 3600, stopped - 0.3])
    assert not stopped_by_handover(stopped_at, [stopped + 1])
    assert not stopped_by_handover(stopped_at, [stopped - STOP_MARK_SECONDS - 1])
    assert not stopped_by_handover(stopped_at, [])
