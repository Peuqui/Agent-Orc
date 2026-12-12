"""Whether a line typed into an agent reached it: its conversation is the proof.

The typing itself can succeed (tmux took the text and the Enter) and the text still never gets to
the agent (seen 1.12.2026). The agent writes every text it takes to its transcript, so after
typing the transcript is looked at; a text not found there in time is kept for the page to show,
and what the screen showed is logged. It is never typed again by itself: a message delivered twice
is worse than one that must be sent again by hand."""

import logging
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from agent_orc.answers import UNRECORDED_PREFIXES, typed_line_arrived
from agent_orc.auth import Clock
from agent_orc.config import AgentProfile, TerminalConfig
from agent_orc.sessions import (
    MILLISECONDS_PER_SECOND,
    TYPED_LOG_CHARS,
    SessionManager,
    SessionNotFoundError,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class TranscriptMark:
    """Where the agent's conversation stood right before the typing: what it writes in answer to
    the text comes after this."""

    path: Path | None
    size: int


@dataclass
class TypedLine:
    """The newest text typed into an agent that keeps its conversation."""

    text: str
    # The agent gave it back before taking it (see withdraw): its absence says nothing then.
    withdrawn: bool = False


@dataclass
class Undelivered:
    """A typed text that did not show up in the agent's conversation."""

    id: str
    session_id: str
    # When it was typed, as Claude writes times (ISO, UTC).
    time: str
    text: str


def claude_time(unix_seconds: float) -> str:
    """A time the way Claude writes it to its transcript (ISO, UTC), as the page reads all times
    of a conversation."""
    moment = datetime.fromtimestamp(unix_seconds, UTC)
    return moment.isoformat(timespec="milliseconds").replace("+00:00", "Z")


class DeliveryWatch:
    """Types lines into agents (the only way the server does) and looks whether they arrive."""

    def __init__(
        self,
        terminal: TerminalConfig,
        agents: dict[str, AgentProfile],
        sessions: SessionManager,
        transcript_of: Callable[[str], Path | None],
        clock: Clock,
    ) -> None:
        self._terminal = terminal
        self._agents = agents
        self._sessions = sessions
        # Asked at every look: the file changes with /clear and only exists after the first message.
        self._transcript_of = transcript_of
        self._clock = clock
        # No lock: the watching threads only assign and pop single entries, and readers take a
        # copy, which is atomic for a dict under the interpreter's lock.
        self._undelivered: dict[str, Undelivered] = {}
        self._typed: dict[str, TypedLine] = {}

    def type_line(self, session_id: str, line: str) -> None:
        """Type the line into the agent, and watch for it in the agent's conversation."""
        if not self._watched(session_id, line):
            self._sessions.type_line(session_id, line)
            return
        screen_before = self._sessions.text(session_id, 0)
        mark = self._mark(session_id)
        typed_at = self._clock()
        self._sessions.type_line(session_id, line)
        typed = self._typed[session_id] = TypedLine(line)
        threading.Thread(
            target=self._watch, args=(session_id, typed, typed_at, mark, screen_before), daemon=True
        ).start()

    def last_typed(self, session_id: str) -> str | None:
        typed = self._typed.get(session_id)
        return None if typed is None or typed.withdrawn else typed.text

    def withdraw(self, session_id: str, text: str) -> None:
        """The text went back to the user before the agent took it: not to be reported as lost."""
        typed = self._typed.get(session_id)
        if typed is not None and typed.text.split() == text.split():
            typed.withdrawn = True
        for lost in self.undelivered(session_id):
            if lost.text.split() == text.split():
                self.drop(lost.id)

    def undelivered(self, session_id: str) -> list[Undelivered]:
        """The session's texts that did not arrive, oldest first."""
        return sorted(
            (u for u in self._undelivered.copy().values() if u.session_id == session_id),
            key=lambda u: u.time,
        )

    def drop(self, entry_id: str) -> None:
        # Idempotent: two devices may dismiss the same notice at the same moment.
        self._undelivered.pop(entry_id, None)

    def _watched(self, session_id: str, line: str) -> bool:
        """Agents that keep their conversation write what they took to it; the others (a plain
        terminal) do not, and neither do the lines Claude Code handles itself."""
        session = self._sessions.by_id(session_id)
        profile = None if session is None else self._agents.get(session.profile)
        return (
            profile is not None
            and profile.conversations is not None
            and not line.startswith(UNRECORDED_PREFIXES)
        )

    def _mark(self, session_id: str) -> TranscriptMark:
        transcript = self._transcript_of(session_id)
        return TranscriptMark(transcript, 0 if transcript is None else transcript.stat().st_size)

    def _arrived(self, session_id: str, line: str, mark: TranscriptMark) -> bool:
        transcript = self._transcript_of(session_id)
        if transcript is None:
            return False
        # Another file than before the typing (a /clear, or the conversation's first message):
        # all of it was written since.
        offset = mark.size if transcript == mark.path else 0
        return typed_line_arrived(transcript, line, offset)

    def _watch(
        self,
        session_id: str,
        typed: TypedLine,
        typed_at: float,
        mark: TranscriptMark,
        screen_before: str,
    ) -> None:
        line = typed.text
        deadline = time.monotonic() + self._terminal.delivery_check_seconds
        while time.monotonic() < deadline:
            if self._arrived(session_id, line, mark):
                return
            time.sleep(self._terminal.delivery_poll_ms / MILLISECONDS_PER_SECOND)
        if typed.withdrawn or self._arrived(session_id, line, mark):
            return
        self._report_lost(session_id, line, typed_at, screen_before)

    def _report_lost(self, session_id: str, line: str, typed_at: float, screen_before: str) -> None:
        try:
            screen_now = self._sessions.text(session_id, 0)
        except SessionNotFoundError:
            # The agent ended meanwhile (a line may end it): nothing to tell about.
            return
        lost = Undelivered(uuid.uuid4().hex, session_id, claude_time(typed_at), line)
        self._undelivered[lost.id] = lost
        logger.warning(
            "%s: The text did not reach the agent's conversation within %s s.\n"
            "Typed (exactly): %r\nScreen before typing:\n%s\nScreen now:\n%s\nPane: %s",
            session_id,
            self._terminal.delivery_check_seconds,
            line[:TYPED_LOG_CHARS],
            screen_before,
            screen_now,
            self._sessions.pane_state(session_id),
        )
