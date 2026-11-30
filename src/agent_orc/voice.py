"""Speaking to an agent through an Echo Dot: AIfred hands over what was said after the wake word
(set on the Echo, e.g. "Hallo Agent Ork, ..."); Agent-Orc finds the agent and types the text into
it at once when the name was heard well enough (VoiceConfig.send_without_asking_from), else only
after the Echo has asked back whom it understood and the user said yes.

The decision is made here without a model: words in, a decision out. Speaking and typing are
done by the caller.
"""

import difflib
import json
import re
from dataclasses import asdict, dataclass
from enum import Enum
from pathlib import Path

from agent_orc.answers import Turn
from agent_orc.config import VoiceConfig
from agent_orc.phonetics import cologne
from agent_orc.state import state_dir, write_atomically

MAX_NAME_WORDS = 4
_NOT_LETTERS = re.compile(r"[\W_]+")
# Agents end an answer with a paragraph for listening that starts with this (the same marker the
# web app reads aloud: LISTEN_MARKER in speechText.ts).
LISTEN_MARKER = "🔊"
# The parts of a folder name: words, camel case humps, numbers ("FreeEchoDot2": Free Echo Dot 2).
_NAME_PART = re.compile(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])|\d+")


@dataclass(frozen=True)
class VoiceAgent:
    id: str
    # What the user calls it: the folder's name.
    name: str
    # Unix time of its last answer; None when it has not answered yet.
    last_spoke: float | None


class Action(Enum):
    ASK = "asked"
    SEND = "sent"
    DISCARD = "discarded"
    # After a no: the text is kept, the agent is asked for again.
    WHICH_AGENT = "which_agent"
    # No agent named, and none answered lately.
    NO_AGENT = "no_agent"


@dataclass(frozen=True)
class Decision:
    action: Action
    agent: VoiceAgent | None = None
    text: str = ""
    # How well the spoken name matched the agent's; None when no name was spoken.
    score: float | None = None
    # It answers the room's open question (yes, no, a name, cancel): its text is the sentence that
    # question was about.
    answered: bool = False


@dataclass(frozen=True)
class _Pending:
    # None: the user said no and has not named another agent yet.
    agent: VoiceAgent | None
    text: str
    expires: float


def _squash(text: str) -> str:
    return _NOT_LETTERS.sub("", text.casefold())


def _similarity(spoken: str, spoken_words: int, name: str) -> float:
    """How alike a spoken name and an agent's name are: by letters (a typo) or by sound (another
    spelling), whichever fits better. The sound only counts for as many words as the name has,
    since it drops vowels and would otherwise take a few small words of an order for a name."""
    by_letters = difflib.SequenceMatcher(None, _squash(spoken), _squash(name)).ratio()
    if spoken_words > len(_NAME_PART.findall(name)):
        return by_letters
    by_sound = difflib.SequenceMatcher(None, cologne(spoken), cologne(name)).ratio()
    return max(by_letters, by_sound)


def _first_word(text: str) -> str:
    words = _NOT_LETTERS.sub(" ", text.casefold()).split()
    return words[0] if words else ""


class VoiceRouter:
    """Remembers per room what waits for a yes."""

    def __init__(self, config: VoiceConfig) -> None:
        self._config = config
        self._pending: dict[str, _Pending] = {}

    def handle(self, room: str, text: str, agents: list[VoiceAgent], now: float) -> Decision:
        pending = self._pending.pop(room, None)
        if pending is not None and pending.expires > now:
            answered = self._answer(room, pending, text, agents, now)
            if answered is not None:
                return answered
        # Anything else is a new request; nothing was sent for the old one.
        return self._ask(room, text, agents, now)

    def _answer(
        self, room: str, pending: _Pending, text: str, agents: list[VoiceAgent], now: float
    ) -> Decision | None:
        """What the user said to an open question; None if it was no answer to it."""
        word = _first_word(text)
        if word in self._config.cancel_words:
            return Decision(Action.DISCARD, pending.agent, pending.text, answered=True)
        if pending.agent is not None:
            if word in self._config.yes_words:
                return Decision(Action.SEND, pending.agent, pending.text, answered=True)
            if word in self._config.no_words:
                self._pending[room] = _Pending(None, pending.text, self._expiry(now))
                return Decision(Action.WHICH_AGENT, text=pending.text, answered=True)
            return None
        if word in self._config.no_words:
            return Decision(Action.DISCARD, text=pending.text, answered=True)
        score, named = self._best_match(text, len(text.split()), agents)
        if named is None or score < self._config.name_similarity:
            return None
        return self._confirm(room, named, pending.text, now, score, answered=True)

    def _ask(self, room: str, text: str, agents: list[VoiceAgent], now: float) -> Decision:
        score, named, request = self._address(text, agents)
        agent = named or self._last_spoken(agents, now)
        if agent is None:
            return Decision(Action.NO_AGENT, text=text)
        return self._confirm(room, agent, request, now, score)

    def _confirm(
        self,
        room: str,
        agent: VoiceAgent,
        text: str,
        now: float,
        score: float | None,
        answered: bool = False,
    ) -> Decision:
        """Send at once when the name was heard well enough, else ask back whether it is this
        agent."""
        sure_from = self._config.send_without_asking_from
        if score is not None and sure_from is not None and score >= sure_from:
            return Decision(Action.SEND, agent, text, score, answered)
        self._pending[room] = _Pending(agent, text, self._expiry(now))
        return Decision(Action.ASK, agent, text, score, answered)

    def _expiry(self, now: float) -> float:
        return now + self._config.confirm_minutes * 60

    def _best_match(
        self, spoken: str, count: int, agents: list[VoiceAgent]
    ) -> tuple[float, VoiceAgent | None]:
        scored = [(_similarity(spoken, count, agent.name), agent) for agent in agents]
        return max(scored, key=lambda match: match[0], default=(0.0, None))

    def _address(
        self, text: str, agents: list[VoiceAgent]
    ) -> tuple[float | None, VoiceAgent | None, str]:
        """The agent named at the start of the sentence, how well the name matched, and what is
        left after the name."""
        words = text.split()
        best: tuple[float, VoiceAgent | None, int] = (0.0, None, 0)
        for count in range(1, min(MAX_NAME_WORDS, len(words) - 1) + 1):
            similarity, agent = self._best_match(" ".join(words[:count]), count, agents)
            if similarity > best[0]:
                best = (similarity, agent, count)
        similarity, named, count = best
        if named is None or similarity < self._config.name_similarity:
            return None, None, text.strip()
        return similarity, named, " ".join(words[count:]).strip(" ,:;-")

    def _last_spoken(self, agents: list[VoiceAgent], now: float) -> VoiceAgent | None:
        """The agent that answered last, if that was within the window."""
        window = self._config.window_minutes * 60
        recent = [a for a in agents if a.last_spoke is not None and now - a.last_spoke <= window]
        return max(recent, key=lambda a: a.last_spoke or 0.0, default=None)


def listening_paragraph(answer: str) -> str | None:
    """The last paragraph for listening of an answer, without its marker."""
    paragraphs = [paragraph.strip() for paragraph in re.split(r"\n\s*\n", answer)]
    marked = [p for p in paragraphs if p.startswith(LISTEN_MARKER)]
    return marked[-1].removeprefix(LISTEN_MARKER).strip() if marked else None


def _reply_file(session_id: str) -> Path:
    return state_dir() / "voice-replies" / session_id


@dataclass(frozen=True)
class ExpectedReply:
    """A request spoken to an agent that is not answered yet: where, what, through which voice route
    AIfred handed it over (`None`: through none) and when (Unix time)."""

    room: str
    text: str
    route: str | None
    time: float


def expected_replies(config: VoiceConfig, session_id: str, now: float) -> list[ExpectedReply]:
    """The requests spoken to the agent that are not answered yet, oldest first; one waited for
    longer than reply_wait_minutes is forgotten."""
    path = _reply_file(session_id)
    if not path.is_file():
        return []
    oldest = now - config.reply_wait_minutes * 60
    replies = [ExpectedReply(**entry) for entry in json.loads(path.read_text(encoding="utf-8"))]
    return [reply for reply in replies if reply.time >= oldest]


def _store_replies(session_id: str, replies: list[ExpectedReply]) -> None:
    path = _reply_file(session_id)
    if replies:
        write_atomically(path, json.dumps([asdict(reply) for reply in replies]))
    else:
        path.unlink()


def expect_reply(
    config: VoiceConfig, session_id: str, room: str, text: str, route: str | None, now: float
) -> None:
    """The agent got this request spoken in this room: the answer that takes it in is announced
    there, under the same voice route as the request. A list in a file, since the hook that sees
    the answer is a process of its own and a second request may come before the first is
    answered."""
    replies = expected_replies(config, session_id, now)
    _store_replies(session_id, [*replies, ExpectedReply(room, text, route, now)])


def take_in_replies(
    config: VoiceConfig, session_id: str, turn: Turn, now: float
) -> list[ExpectedReply]:
    """The open requests this turn took in, no longer open; the others wait for a later turn."""
    replies = expected_replies(config, session_id, now)
    taken = [reply for reply in replies if took_in(turn, reply.text)]
    if taken:
        _store_replies(session_id, [reply for reply in replies if reply not in taken])
    return taken


def forget_replies(session_id: str) -> None:
    """The agent is stopped: no answer of it is waited for any more."""
    _reply_file(session_id).unlink(missing_ok=True)


def took_in(turn: Turn, text: str) -> bool:
    """Whether the request was started with or typed into during this turn and the agent has
    taken it in (what is typed ahead and still waits is not)."""
    taken = [turn.prompt] + [i.text for i in turn.interjections if not i.pending]
    return text.strip() in taken
