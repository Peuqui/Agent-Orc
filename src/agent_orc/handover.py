"""Handover advice: an agent whose context is nearly full should hand over to a fresh session.

Shortly before the window is full, Claude Code compacts the context by itself, and the agent
goes on with a summary of what it knew. The agent cannot see how full its context is, so
Agent-Orc tells it. From the advice share on, the card advises a handover, and while automatic
handovers are off a push message says so once, early enough for the user to ask for it. From
the threshold on (set just below the compaction) the handover is due: with automatic handovers
on, the request is typed into the agent at once, also while it works, as Claude Code takes in
what is typed during a turn at its next step. Not while it waits for a permission (the text
would answer the prompt) or compacts.

A handover runs its course (asked, working, done) and stays done while the context is beyond the
advice share, so the agent is asked once per filling; a compaction or a new session starts anew.

Handed over to a fresh session (a switch next to the automatic one): the request asks the agent to
write its handover to a known file and end its turn, instead of going on. An agent asked in the
middle of its work tends to go back to it after writing; so once the file is written and settled,
Agent-Orc interrupts it (Esc, as the user would) rather than wait for its turn to end. Then it
types /clear (Claude Code starts a new conversation in the same folder, with CLAUDE.md and memory):
no compaction, and the new conversation starts small. The request to read the file and go on
must come first in it, before what any other hook wakes the agent with (AI-Connect reports a
message that came during the handover at once). So it is left for the new conversation's
SessionStart hook, which Claude Code runs to its end before the conversation takes anything in.
An interrupt is only asked for, never taken for done: the agent counts as resting once Claude
says so (the Stop hook of a turn that ran out, or the stop mark in the transcript), and only then
comes /clear. Should the new conversation not start within the configured time all the same, the
handover is given up: the request is dropped, the user is told, and the agent goes on in the
conversation it has.
Then Agent-Orc types the request as well: it starts the agent when nothing else woke it, and a
model may not follow an instruction that only came from a hook. Claude Code reads hooks only when
the agent starts: one started without the hook gets the request typed right after /clear. The
conversations before stay listed for the answers view.
"""

import json
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from agent_orc.attachments import AGENT_ORC_DIR
from agent_orc.config import HANDOVER_FILE_PLACEHOLDER, HandoverConfig
from agent_orc.context import session_status
from agent_orc.effort import agent_settings_file
from agent_orc.sessions import AgentSession
from agent_orc.state import state_dir, write_atomically

SETTINGS_FILE = "handover.json"
# What Claude Code takes as "start a new conversation in this folder".
CLEAR_COMMAND = "/clear"
# Where each agent's handover stands, kept across restarts of the service: otherwise a restart
# would take a handover already written for "not asked yet" and ask the same filling again.
PROGRESS_FILE = "handover-progress.json"
# When Agent-Orc interrupted each agent after its handover (seconds since the epoch), so the
# answers view can tell these stops from the user's own: Claude writes the same mark for both.
INTERRUPTS_FILE = "handover-interrupts.json"
# Claude writes its stop mark at once; a stop later than this after the Esc was the user's.
STOP_MARK_SECONDS = 10
# Where a handover to a fresh session is written, in the agent's folder (kept out of git there).
HANDOVER_FILE = Path(AGENT_ORC_DIR) / "handover.md"
# Unchanged this long, the handover file counts as written: the agent's Write is done.
SETTLED_SECONDS = 3
# Where a handover stands: typed into the agent, being written, written; or only advised to
# the user (automatic handovers switched off).
ASKED = "asked"
WORKING = "working"
DONE = "done"
# The handover is written and Esc pressed; until the agent rests.
INTERRUPTING = "interrupting"
ADVISED = "advised"
# Handed over to a fresh session: /clear typed, then the request to read the handover.
CLEARED = "cleared"
RESUMED = "resumed"
# The request to read the handover, left for the new conversation (a file per agent): its
# SessionStart hook (`agent-orc agent-session-start`) puts it into the context before any turn
# runs, so it comes first, before anything another hook wakes the agent with.
RESUME_DIR = "handover-resume"
TAKEN_SUFFIX = ".taken"
# The hook's subcommand of agent-orc. An agent started without it in its settings (before it was
# added to the profile, or a profile without it) gets the request typed right after /clear,
# without its place before what other hooks wake the agent with.
SESSION_START_SUBCOMMAND = "agent-session-start"
SESSION_START_EVENT = "SessionStart"


@dataclass(frozen=True)
class HandoverAdvice:
    # Beyond the advice share, or due.
    recommended: bool
    # Less than the reserve left before Claude Code compacts.
    due: bool


def context_percent(session: AgentSession) -> int | None:
    """How full the agent's context is, as Claude reports it; None while not reported."""
    return session_status(session).get("context_percent")


def assess(percent: float, config: HandoverConfig) -> HandoverAdvice:
    """Due once less than the reserve is left before Claude Code compacts; advised from the
    advice share on, and whenever it is due."""
    due = percent >= config.compact_percent - config.reserve_percent
    advised = percent >= config.advice_percent
    return HandoverAdvice(recommended=due or advised, due=due)


def advise(session: AgentSession, config: HandoverConfig) -> HandoverAdvice:
    percent = context_percent(session) if session.running else None
    if percent is None:
        return HandoverAdvice(recommended=False, due=False)
    return assess(percent, config)


def handover_prompt(prompt: str) -> str:
    """A handover prompt with the file it names."""
    return prompt.replace(HANDOVER_FILE_PLACEHOLDER, str(HANDOVER_FILE))


def handover_written(folder: Path, asked_at: float, now: float) -> bool:
    """The agent has written its handover since it was asked, and the file has settled."""
    path = folder / HANDOVER_FILE
    if not path.is_file():
        return False
    modified = path.stat().st_mtime
    return modified >= asked_at and now - modified >= SETTLED_SECONDS


def _resume_file(session_id: str) -> Path:
    return state_dir() / RESUME_DIR / session_id


def _taken_file(session_id: str) -> Path:
    return state_dir() / RESUME_DIR / f"{session_id}{TAKEN_SUFFIX}"


def has_session_start_hook(session_id: str) -> bool:
    """The agent runs with the hook that takes the request: its settings file, written before
    every start of its process, names it."""
    path = agent_settings_file(session_id)
    if not path.is_file():
        return False
    settings: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    groups = settings.get("hooks", {}).get(SESSION_START_EVENT, [])
    return any(
        hook["command"].split()[-1] == SESSION_START_SUBCOMMAND
        for group in groups
        for hook in group["hooks"]
        if hook["type"] == "command"
    )


def leave_resume_request(session_id: str, prompt: str) -> None:
    """Just before /clear: the request to read the handover, for the new conversation's start."""
    drop_resume_request(session_id)
    write_atomically(_resume_file(session_id), prompt)


def take_resume_request(session_id: str) -> str | None:
    """At the start of a new conversation (its SessionStart hook): the request left for it, now
    taken; None when none waits."""
    path = _resume_file(session_id)
    if not path.is_file():
        return None
    prompt = path.read_text(encoding="utf-8")
    path.rename(_taken_file(session_id))
    return prompt


def resume_request_taken(session_id: str) -> bool:
    """The new conversation has started and taken the request into its context."""
    return _taken_file(session_id).is_file()


def resume_request_overdue(session_id: str, wait_seconds: int, now: float) -> bool:
    """No conversation has taken the request for this long after /clear (it was written just
    before it), or it is gone: the /clear did not get through."""
    path = _resume_file(session_id)
    return not path.is_file() or now - path.stat().st_mtime >= wait_seconds


def drop_resume_request(session_id: str) -> None:
    _resume_file(session_id).unlink(missing_ok=True)
    _taken_file(session_id).unlink(missing_ok=True)


def follow_course(progress: str, busy: bool) -> str:
    """Where a request typed into the agent stands as it works or rests: asked, working, done.
    Done (or only advised) it stays; when that ends is the caller's to say."""
    if progress == ASKED:
        return WORKING if busy else ASKED
    if progress == WORKING:
        return WORKING if busy else DONE
    return progress


@dataclass(frozen=True)
class HandoverSwitches:
    # Agent-Orc asks agents for their handover by itself.
    auto: bool
    # ... and hands over to a fresh session instead of letting the agent go on.
    fresh: bool


def read_handover_switches() -> HandoverSwitches:
    """Both on until switched off."""
    path = state_dir() / SETTINGS_FILE
    if not path.is_file():
        return HandoverSwitches(auto=True, fresh=True)
    settings: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return HandoverSwitches(auto=settings["auto"] is True, fresh=settings["fresh"] is True)


def write_handover_switches(switches: HandoverSwitches) -> None:
    write_atomically(state_dir() / SETTINGS_FILE, json.dumps(asdict(switches)))


@dataclass
class HandoverState:
    """Where each agent's handover stands; the agents whose handover was asked for by hand early;
    those handed over to a fresh session; and per agent the transcripts of its conversations
    before such a handover, oldest first (for the answers view)."""

    progress: dict[str, str] = field(default_factory=dict)
    early: set[str] = field(default_factory=set)
    fresh: set[str] = field(default_factory=set)
    previous: dict[str, list[str]] = field(default_factory=dict)
    # When each agent handing over to a fresh session was asked (seconds since the epoch): its
    # handover file is new when written since.
    asked_at: dict[str, float] = field(default_factory=dict)

    def as_json(self) -> str:
        return json.dumps(
            {
                "progress": self.progress,
                "early": sorted(self.early),
                "fresh": sorted(self.fresh),
                "previous": self.previous,
                "asked_at": self.asked_at,
            }
        )


def read_state() -> HandoverState:
    """Empty before the first handover."""
    path = state_dir() / PROGRESS_FILE
    if not path.is_file():
        return HandoverState()
    stored: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return HandoverState(
        progress=dict(stored["progress"]),
        early=set(stored["early"]),
        fresh=set(stored["fresh"]),
        previous=dict(stored["previous"]),
        asked_at=dict(stored["asked_at"]),
    )


def write_state(state: HandoverState) -> None:
    write_atomically(state_dir() / PROGRESS_FILE, state.as_json())


def read_interrupts() -> dict[str, list[float]]:
    """Per agent; empty before the first."""
    path = state_dir() / INTERRUPTS_FILE
    if not path.is_file():
        return {}
    stored: dict[str, list[float]] = json.loads(path.read_text(encoding="utf-8"))
    return stored


def write_interrupts(interrupts: dict[str, list[float]]) -> None:
    write_atomically(state_dir() / INTERRUPTS_FILE, json.dumps(interrupts))


def stopped_by_handover(stopped_at: str, interrupts: list[float]) -> bool:
    """Whether a stop (Claude's ISO time) came from one of Agent-Orc's interrupts."""
    stopped = datetime.fromisoformat(stopped_at).timestamp()
    return any(pressed <= stopped <= pressed + STOP_MARK_SECONDS for pressed in interrupts)
