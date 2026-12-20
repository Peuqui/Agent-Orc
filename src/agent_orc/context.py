"""Live status of agent sessions (model, used context window, busy or idle), reported by the
agent itself.

Claude Code passes a JSON document to its status line command on every update. Sessions
started by Agent-Orc use `agent-orc statusline` as that command (see the claude profile in
default_config.yaml), which stores the document here, one file per session. The command
learns its session from the environment variable Agent-Orc sets for every agent.
The window size thus always matches the model actually running, also after /model.

The same document carries the account's usage limits (five hours, week); they hold for every
session alike, so the most recently reported ones are the current ones.

Whether the agent is working comes from Claude's hooks: UserPromptSubmit runs
`agent-orc agent-busy`, Stop runs `agent-orc agent-idle`. Text typed while the agent works runs
UserPromptSubmit when it is queued; if it is taken as a request of its own after the answer, no
hook marks that start, so agent-idle leaves such an agent working. An answer the user stops (Esc)
gets no Stop: the server finds the stop in the transcript (end_interrupted_answer). One stopped
before it began is not even there (Claude takes the request back): the screen tells
(shows_no_work, shows_work_again).

Subagents and workflows run on after the agent's answer has ended (Stop). Their own hooks and
files do not tell reliably when one ends (stopped from the keyboard or by the agent, or after a
/clear), so the screen's list of them does (shows_subagents); it is kept apart from the agent's
own activity, which handover, model changes and the like rest on.
"""

import json
import re
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from agent_orc.answers import interrupted_at
from agent_orc.sessions import AgentSession, lines_above_input, lines_below_input
from agent_orc.state import state_dir, write_atomically

STATUS_SUFFIX = ".json"
ACTIVITY_SUFFIX = ".activity"
BUSY = "busy"
IDLE = "idle"
# The agent draws its work a moment after the hook marked it busy: its screen counts from then on.
WORKING_LINE_DELAY_SECONDS = 5
# An agent that rested shrinks its context: it works, but no Stop follows (see begin_compaction).
COMPACTING = "compacting"
# The input side of the last request: what the model had to read, i.e. the occupied context.
CONTEXT_FIELDS = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")


def status_dir() -> Path:
    return state_dir() / "status"


def status_file(session_id: str) -> Path:
    return status_dir() / f"{session_id}{STATUS_SUFFIX}"


def activity_file(session_id: str) -> Path:
    return status_dir() / f"{session_id}{ACTIVITY_SUFFIX}"


def store_activity_state(session_id: str, state: str) -> Path:
    return write_atomically(activity_file(session_id), state)


def store_activity(session_id: str, busy: bool) -> Path:
    return store_activity_state(session_id, BUSY if busy else IDLE)


def _session_activity(session: AgentSession) -> str | None:
    """What the agent reported since it started; None before its first report."""
    path = activity_file(session.id)
    if not path.is_file() or path.stat().st_mtime < session.created:
        return None
    return path.read_text(encoding="utf-8")


def session_activity(session: AgentSession) -> str | None:
    """Busy, idle or compacting, as last reported; None before the agent's first report."""
    return _session_activity(session)


def session_busy(session: AgentSession) -> bool:
    """True while the agent works on a request (also while it waits for a permission, or
    shrinks its context)."""
    return _session_activity(session) in (BUSY, COMPACTING)


def session_compacting(session: AgentSession) -> bool:
    """True while a resting agent shrinks its context (see begin_compaction)."""
    return _session_activity(session) == COMPACTING


def _recorded_activity(session_id: str) -> str | None:
    path = activity_file(session_id)
    return path.read_text(encoding="utf-8") if path.is_file() else None


def begin_compaction(session_id: str) -> None:
    """The agent starts shrinking its context (Claude: PreCompact). One that rests is working
    from now on; compacting is no request, so no hook marks it busy or ends it. One that works
    already stays as it is: its answer goes on after an automatic compaction."""
    if _recorded_activity(session_id) not in (BUSY, COMPACTING):
        store_activity_state(session_id, COMPACTING)


def end_compaction(session_id: str) -> None:
    """The agent has shrunk its context (Claude: PostCompact): it rests again, if it was resting
    before."""
    if _recorded_activity(session_id) == COMPACTING:
        store_activity(session_id, busy=False)


def end_interrupted_answer(session: AgentSession) -> bool:
    """An agent marked busy whose conversation ends with the user stopping the answer rests again
    (Claude runs no Stop hook then); True if so. Only a stop after the mark counts: an earlier one
    belongs to the answer before, and the next request was sent but not yet written to the
    transcript."""
    if _session_activity(session) != BUSY:
        return False
    transcript = session_transcript(session)
    stopped = None if transcript is None else interrupted_at(transcript)
    if (
        stopped is not None
        and datetime.fromisoformat(stopped).timestamp() > activity_file(session.id).stat().st_mtime
    ):
        store_activity(session.id, busy=False)
        return True
    return False


def _lines_to_judge(screen: str, scrolled: re.Pattern[str] | None) -> list[str] | None:
    """The lines above the input field, or None where they say nothing about the agent's work:
    a screen without an input field, or one scrolled back, which shows the conversation instead
    of the spinner."""
    lines = lines_above_input(screen)
    if lines is None or (scrolled is not None and any(scrolled.search(line) for line in lines)):
        return None
    return lines


def _footer_shows_work(screen: str, footer: re.Pattern[str] | None) -> bool:
    lines = lines_below_input(screen)
    return footer is not None and lines is not None and any(footer.search(line) for line in lines)


def shows_no_work(
    session: AgentSession,
    screen: Callable[[], str],
    working: re.Pattern[str],
    footer: re.Pattern[str] | None,
    scrolled: re.Pattern[str] | None,
    now: float,
) -> list[str] | None:
    """The lines above the input field of an agent marked busy that shows no work, neither in one
    of them nor below the field (None while it does, or cannot tell): the user may have stopped
    the answer before it began, and Claude took the request back without a trace in the
    transcript. A finished answer's spinner turns into its summary ("✻ Baked for 9s"), so none
    stays behind. The screen is looked at only past a short while after the mark (the agent first
    has to draw its work) and not while it waits for a permission (the caller leaves those
    out)."""
    if _session_activity(session) != BUSY:
        return None
    if now - activity_file(session.id).stat().st_mtime < WORKING_LINE_DELAY_SECONDS:
        return None
    shown = screen()
    lines = _lines_to_judge(shown, scrolled)
    if _footer_shows_work(shown, footer) or lines is None:
        return None
    return None if any(working.search(line) for line in lines) else lines


def shows_work(
    screen: Callable[[], str],
    working: re.Pattern[str],
    footer: re.Pattern[str] | None,
    scrolled: re.Pattern[str] | None,
) -> bool:
    """Whether the agent shows that it works, by its spinner above the input field or by the line
    below it: never while a dialog waits for an answer, which takes the place of the field."""
    shown = screen()
    if _footer_shows_work(shown, footer):
        return True
    lines = _lines_to_judge(shown, scrolled)
    return lines is not None and any(working.search(line) for line in lines)


def shows_work_again(
    session: AgentSession,
    screen: Callable[[], str],
    working: re.Pattern[str],
    footer: re.Pattern[str] | None,
    scrolled: re.Pattern[str] | None,
    now: float,
) -> bool:
    """Whether an agent marked resting shows work: a turn that no prompt
    started (a message that woke it, a background task) runs no UserPromptSubmit hook, and one
    that was taken for stopped (see shows_no_work) goes on. The spinner of an answer that just
    ended may still be on the screen for a moment, hence the same short while after the mark."""
    if _session_activity(session) != IDLE:
        return False
    if now - activity_file(session.id).stat().st_mtime < WORKING_LINE_DELAY_SECONDS:
        return False
    return shows_work(screen, working, footer, scrolled)


def shows_subagents(screen: Callable[[], str], listed: re.Pattern[str]) -> bool | None:
    """Whether the agent lists a running subagent or workflow below its input field; None for a
    screen without an input field (a dialog, say), which says nothing about them. They work on
    after the agent's answer ended, and Claude runs no hook of ours when one is stopped (not the
    SubagentStop one, nor a mark in the agent's files), so the screen is all there is to go by."""
    lines = lines_below_input(screen())
    if lines is None:
        return None
    return any(listed.search(line) for line in lines)


def subagents_after_look(
    listed: bool | None, working: bool, missed_looks: int, looks_needed: int
) -> tuple[bool, int]:
    """Whether subagents count as running after a look at the screen, and how many looks in a row
    found none listed while they counted as running. They are taken for gone only after
    `looks_needed` such looks: a screen drawn anew (after /clear, or when the window is resized)
    lists none for a moment. One that says nothing (None) changes nothing."""
    if listed is None:
        return working, missed_looks
    if listed:
        return True, 0
    if not working:
        return False, 0
    missed_looks += 1
    if missed_looks < looks_needed:
        return True, missed_looks
    return False, 0


def store_status(session_id: str, status: dict[str, Any]) -> Path:
    """Store the latest status document of a session. Each usage window in it is marked with the
    time this session's figures for it last changed: that is how old they are, however often a
    resting session redraws its status line (see claude_rate_limits)."""
    path = status_file(session_id)
    previous = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    known = previous.get("rate_limits") or {}
    windows = {}
    for name, window in (status.get("rate_limits") or {}).items():
        before = known.get(name, {})
        same = all(before.get(key) == window[key] for key in ("used_percentage", "resets_at"))
        windows[name] = {**window, "changed_at": before["changed_at"] if same else time.time()}
    if windows:
        status = {**status, "rate_limits": windows}
    return write_atomically(path, json.dumps(status))


def status_line(status: dict[str, Any]) -> str:
    """The text Claude Code shows in its own status line."""
    model = status["model"]["display_name"]
    window = status.get("context_window") or {}
    used = window.get("used_percentage")
    return model if used is None else f"{model} · ctx {used}%"


def session_status(session: AgentSession) -> dict[str, Any]:
    """Model and context fill of a session; empty if it has not reported since it started.

    The fill is the share Claude reports itself (`used_percentage`): it counts against the window
    Claude actually works with (about 400,000 tokens on a "1M" model, where it compacts at 92 %),
    not against the nominal `context_window_size`."""
    path = status_file(session.id)
    if not path.is_file() or path.stat().st_mtime < session.created:
        return {}
    status = json.loads(path.read_text(encoding="utf-8"))
    window = status.get("context_window") or {}
    # Before the first answer there is no usage yet: unknown, not zero.
    usage = window.get("current_usage")
    return {
        "model": status["model"]["display_name"],
        "effort": (status.get("effort") or {}).get("level"),
        "context_tokens": sum(usage.get(field, 0) for field in CONTEXT_FIELDS) if usage else None,
        "context_percent": window.get("used_percentage"),
    }


def session_transcript(session: AgentSession) -> Path | None:
    """Where the agent writes its conversation (Claude's status line reports it); None until it
    has reported since it started, and until the file exists (Claude creates it with the first
    message, not when it reports the path)."""
    path = status_file(session.id)
    if not path.is_file() or path.stat().st_mtime < session.created:
        return None
    transcript = json.loads(path.read_text(encoding="utf-8")).get("transcript_path")
    if not transcript or not Path(transcript).is_file():
        return None
    return Path(transcript)


def transcript_version(session: AgentSession) -> str | None:
    """Changes with every entry the agent writes to its conversation, so a view of its answers
    loads them again only then; None while there is no conversation (see session_transcript)."""
    transcript = session_transcript(session)
    if transcript is None:
        return None
    stat = transcript.stat()
    return f"{stat.st_mtime_ns}-{stat.st_size}"


def claude_rate_limits(now: float) -> dict[str, Any] | None:
    """The account's current usage windows, e.g. {"five_hour": {"used_percentage": 5,
    "resets_at": 1791111000}, "seven_day": ...}, gathered from the status of every Claude session;
    None while none reports a window that is still running.

    Each session reports what Claude last told it, so a resting one keeps an old state: a window
    that has ended since, or an old figure for the current one. Taking only the newest report file
    let the chips jump when a resting session refreshed its status line (07.12.2026: the five-hour
    window vanished and the week fell from 89 to 86 %). So per window: of the reports whose window
    has not ended, the figure that changed last (store_status). Not the highest one: usage also
    falls within a window, when the plan changes (20.12.2026: a new plan reset the week to 0 %
    while resting sessions still said 99 %). ``now`` is the caller's clock (the app's, faked in
    tests).

    The windows keep Claude's own order (five hours before the week), taken from the newest report
    that names the most of them: the order of the files said nothing and let the chips swap places
    (07.12.2026)."""
    current: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    reports = sorted(status_dir().glob(f"*{STATUS_SUFFIX}"), key=lambda path: path.stat().st_mtime)
    for path in reports:
        limits = json.loads(path.read_text(encoding="utf-8")).get("rate_limits") or {}
        if len(limits) >= len(order):
            order = list(limits)
        for name, window in limits.items():
            if window["resets_at"] <= now:
                continue
            if name not in current or window["changed_at"] > current[name]["changed_at"]:
                current[name] = window
    ranked = [name for name in order if name in current]
    ranked += [name for name in current if name not in order]
    return {
        name: {key: value for key, value in current[name].items() if key != "changed_at"}
        for name in ranked
    } or None


# Per agent profile setting "quota": where the usage limits of that agent come from.
QUOTA_SOURCES: dict[str, Callable[[float], dict[str, Any] | None]] = {
    "claude": claude_rate_limits,
}
