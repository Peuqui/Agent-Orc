"""What an agent answered, from Claude Code's transcript: per request of the user the texts it
wrote, without its thoughts, tool calls and their results.

The last text of a request is its summary, the ones before are comments between its steps. The
transcript is read from its end, so a long conversation costs no more than the turns shown.
"""

import base64
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from agent_orc.approvals import AutoYes
from agent_orc.history import lines_after, lines_from_end, message_texts, transcript_entry

# Read at most this much of the transcript's end per call (tool results can be large).
SCAN_BYTES = 32 * 1024 * 1024
# The transcript entries that matter here; the user's typing ahead is in the queue operations.
KEPT_TYPES = ("user", "assistant", "queue-operation", "attachment")
# Claude Code wraps pasted text in marks for the model ("<pasted_content id=...>"); the user
# does not type them and does not want to read them.
PASTE_MARK = re.compile(r"</?pasted_content\b[^>]*>")
# Claude Code's entry for the user when the user stops an answer ("... for tool use" at a tool call,
# also when a permission is denied with a message for Claude).
INTERRUPT_MARK = "[Request interrupted by user"


# What Claude Code queues by itself while the agent works: a background task or a subagent that
# ended. Not typed by the user (seen 26.11.2026: no other kind in any transcript).
NOTIFICATION_MARKS = ("<task-notification", "<agent-message")


def _typed_by_user(queued: dict[str, Any]) -> bool:
    content = str(queued.get("content") or "")
    return bool(content) and not content.startswith(NOTIFICATION_MARKS)


def _typed_text(text: str) -> str:
    """What the user wrote, without the marks Claude Code puts around pasted text."""
    return PASTE_MARK.sub("", text).strip()


@dataclass
class AnswerText:
    id: str
    # ISO time as Claude writes it (UTC).
    time: str
    text: str


@dataclass
class Interjection:
    """What the user typed while the agent was answering."""

    id: str
    # When it was typed.
    time: str
    text: str
    # Pictures that came with it (their content is not shown).
    images: int
    # Not yet delivered to the agent (it takes it at its next step).
    pending: bool
    # The answer to a permission request: no, and what to do instead.
    answer: bool = False


@dataclass
class Stop:
    """The answer was stopped here (Esc)."""

    id: str
    time: str
    # Agent-Orc pressed it after the handover was written, not the user.
    by_handover: bool = False


@dataclass
class Turn:
    """One request of the user and what the agent wrote in answer. Without a prompt: what a
    conversation holds before its first request, when something else set the agent to work."""

    id: str
    time: str
    prompt: str
    images: int
    texts: list[AnswerText] = field(default_factory=list)
    interjections: list[Interjection] = field(default_factory=list)
    stops: list[Stop] = field(default_factory=list)
    # Permission requests Agent-Orc answered with yes by itself; not in the transcript.
    auto_yes: list[AutoYes] = field(default_factory=list)


def _entry_text(entry: dict[str, Any]) -> str:
    return "\n\n".join(message_texts(entry)).strip()


def _prompt_parts(prompt: str | list[dict[str, Any]]) -> tuple[str, int]:
    """The text of a prompt and how many pictures came with it: Claude writes a prompt with
    pictures as a list of content blocks."""
    if isinstance(prompt, str):
        return _typed_text(prompt), 0
    texts = [str(block.get("text", "")) for block in prompt if block.get("type") == "text"]
    return _typed_text("\n\n".join(texts)), sum(block.get("type") == "image" for block in prompt)


def _is_stop_mark(entry: dict[str, Any]) -> bool:
    """Claude's entry for the user's stop: a "user" entry, but nothing the user wrote."""
    return entry["type"] == "user" and any(
        text.startswith(INTERRUPT_MARK) for text in message_texts(entry)
    )


def _is_human_message(entry: dict[str, Any]) -> bool:
    if entry["type"] != "user" or _is_stop_mark(entry):
        return False
    content = entry["message"]["content"]
    return bool(_entry_text(entry)) or (isinstance(content, list) and _prompt_parts(content)[1] > 0)


def _handed_over(entry: dict[str, Any]) -> Interjection | None:
    """What the user typed during the answer and the agent has taken: an attachment of the next
    step, written with the time it was typed."""
    attachment = entry["attachment"]
    typed_by_user = attachment.get("origin", {}).get("kind") == "human"
    if attachment.get("type") != "queued_command" or not typed_by_user:
        return None
    text, images = _prompt_parts(attachment["prompt"])
    return Interjection(entry["uuid"], entry["timestamp"], text, images, pending=False)


def _permission_answer(entry: dict[str, Any], instead_prompt: str) -> Interjection | None:
    """What the user answered a permission request instead of yes: Claude writes it as the failed
    result of the tool call, in the words of `instead_prompt` (config, Claude's own by default)."""
    content = entry["message"]["content"]
    if not isinstance(content, list):
        return None
    before, _, after = instead_prompt.partition("{message}")
    for block in content:
        result = block.get("content")
        if block.get("type") != "tool_result" or not isinstance(result, str):
            continue
        if result.startswith(before) and result.endswith(after):
            words = _typed_text(result[len(before) : len(result) - len(after)])
            return Interjection(
                entry["uuid"], entry["timestamp"], words, 0, pending=False, answer=True
            )
    return None


def read_turns(transcript: Path, limit: int, instead_prompt: str | None = None) -> list[Turn]:
    """The last `limit` requests with their texts, oldest first. A request that is still being
    answered is included with what the agent has written so far. With `instead_prompt`, also
    what the user answered permission requests."""
    entries: list[dict[str, Any]] = []
    prompts = 0
    for line in lines_from_end(transcript, SCAN_BYTES):
        entry = transcript_entry(line, transcript)
        if entry is None:
            continue
        # What subagents write is not the agent's own answer; the summary of a compaction and
        # Claude Code's note about a usage limit are written as user entries, but neither asked
        # nor answered anything.
        skipped = (
            entry.get("isSidechain") or entry.get("isCompactSummary") or "usageLimitNote" in entry
        )
        if skipped or entry.get("type") not in KEPT_TYPES:
            continue
        entries.append(entry)
        if _is_human_message(entry):
            prompts += 1
            if prompts == limit:
                break
    entries.reverse()
    turns: list[Turn] = []
    # Typed during an answer and not yet taken, in the order typed (a message with pictures has
    # no text here, it only holds the place).
    waiting: list[dict[str, Any]] = []

    def turn_of(entry: dict[str, Any]) -> Turn:
        """The turn the entry belongs to. A fresh session after a handover may begin with a
        notification: the request to read the handover, and what the user types, are then only
        handed to the running answer, and the conversation has no request at all."""
        if not turns:
            turns.append(Turn(entry["uuid"], entry["timestamp"], "", 0))
        return turns[-1]

    for entry in entries:
        if entry["type"] == "queue-operation":
            _queue_operation(entry, waiting)
        elif entry["type"] == "attachment":
            handed = _handed_over(entry)
            if handed is not None:
                turn_of(entry).interjections.append(handed)
        elif _is_stop_mark(entry):
            turn_of(entry).stops.append(Stop(entry["uuid"], entry["timestamp"]))
        elif _is_human_message(entry):
            content = entry["message"]["content"]
            images = _prompt_parts(content)[1] if isinstance(content, list) else 0
            prompt = _typed_text(_entry_text(entry))
            _take_as_request(prompt, waiting)
            turns.append(Turn(entry["uuid"], entry["timestamp"], prompt, images))
        elif entry["type"] == "user" and instead_prompt is not None:
            answered = _permission_answer(entry, instead_prompt)
            if answered is not None:
                turn_of(entry).interjections.append(answered)
        elif _entry_text(entry):
            text = AnswerText(id=entry["uuid"], time=entry["timestamp"], text=_entry_text(entry))
            turn_of(entry).texts.append(text)
    if turns:
        for entry in waiting:
            if _typed_by_user(entry):
                time = entry["timestamp"]
                turns[-1].interjections.append(
                    Interjection(
                        f"queued-{time}", time, _typed_text(entry["content"]), 0, pending=True
                    )
                )
    return turns


def add_auto_yes(turns: list[Turn], given: list[AutoYes]) -> None:
    """Puts each yes into the turn that ran when it was given; older ones than the turns are left
    out."""
    for entry in given:
        turn = next((turn for turn in reversed(turns) if turn.time <= entry.time), None)
        if turn is not None:
            turn.auto_yes.append(entry)


def unanswered_request(transcript: Path) -> str | None:
    """The text of the newest request as long as nothing answered or stopped it."""
    turns = read_turns(transcript, 1)
    if not turns or turns[-1].texts or turns[-1].stops:
        return None
    return turns[-1].prompt


def waiting_messages(transcript: Path) -> list[Interjection]:
    """What the user typed while the agent works and the agent has not taken yet, oldest first:
    Claude hands it over only once the running step ends, which may take minutes."""
    return [i for turn in read_turns(transcript, 1) for i in turn.interjections if i.pending]


def _take_as_request(prompt: str, waiting: list[dict[str, Any]]) -> None:
    """A queued message that begins a request of its own has been taken. Claude does not always
    write the "dequeue" for it (seen 30.11.2026: "enqueue", then right away the user entry), and
    without this it would show as waiting to be delivered although it was answered long ago."""
    taken = next((e for e in waiting if _typed_text(str(e.get("content") or "")) == prompt), None)
    if taken is not None:
        waiting.remove(taken)


def _queue_operation(entry: dict[str, Any], waiting: list[dict[str, Any]]) -> None:
    """Claude queues what the user types while it works: "enqueue" when typed, then either
    "dequeue" (it becomes a request of its own, the next user entry) or "remove" (it is handed to
    the running answer, as an attachment of its next step)."""
    operation = entry.get("operation")
    if operation == "enqueue":
        waiting.append(entry)
    elif operation == "dequeue" and waiting:
        waiting.pop(0)
    elif operation == "remove":
        taken = next((e for e in waiting if e.get("content") == entry.get("content")), None)
        if taken is not None:
            waiting.remove(taken)


def request_queued(transcript: Path) -> bool:
    """Whether something queued during the answer that just ended waits to be taken: typed by the
    user or a notification. Claude takes it as a request of its own right after this answer, and
    for typed text without running UserPromptSubmit again (it ran when the text was queued)."""
    since_turn_began: list[dict[str, Any]] = []
    # The turn began with a request taken from the queue, or with one sent while it rested. What
    # was queued at that moment can stand in the file before the request.
    turn_began: str | None = None
    for line in lines_from_end(transcript, SCAN_BYTES):
        entry = transcript_entry(line, transcript)
        if entry is None or entry.get("isSidechain"):
            continue
        if turn_began is not None and entry.get("timestamp", turn_began) < turn_began:
            break
        if entry.get("type") == "queue-operation":
            if entry.get("operation") == "dequeue":
                break
            since_turn_began.append(entry)
        elif entry.get("type") == "user" and "origin" in entry and turn_began is None:
            turn_began = entry["timestamp"]
    waiting: list[dict[str, Any]] = []
    for entry in reversed(since_turn_began):
        _queue_operation(entry, waiting)
    return bool(waiting)


# Lines Claude Code does not write to the conversation as typed: a command ("/mcp" shows up only
# after it ran, as "<command-name>") and the shell mode ("!ls").
UNRECORDED_PREFIXES = ("/", "!")


def _without_whitespace(text: str) -> str:
    return "".join(_typed_text(text).split())


def typed_line_arrived(transcript: Path, text: str, offset: int) -> bool:
    """Whether the agent took `text`, typed when the transcript was `offset` bytes long: as a
    request of its own (a "user" entry) or, while it works, queued (an "enqueue"). Only what was
    written after the typing counts. By position, not by time: Claude appends some entries with
    an earlier time (a hook's result with the time of its tool call, seen 11 s before a message
    queued ahead of it). Claude writes the text as typed, so only whitespace is left out of the
    comparison (a dictation often begins with a space, and the agent wraps long lines)."""
    wanted = _without_whitespace(text)
    for line in lines_after(transcript, offset):
        entry = transcript_entry(line, transcript)
        if entry is None or entry.get("isSidechain"):
            continue
        if entry.get("type") == "user":
            arrived = _entry_text(entry)
        elif entry.get("type") == "queue-operation" and entry.get("operation") == "enqueue":
            arrived = str(entry.get("content") or "")
        else:
            continue
        if _without_whitespace(arrived) == wanted:
            return True
    return False


# Pictures shown in the answers; anything else in a transcript is not served.
IMAGE_TYPES = ("image/png", "image/jpeg", "image/gif", "image/webp")


def interrupted_at(transcript: Path) -> str | None:
    """When the user stopped the last answer (Esc), as Claude writes the time (UTC); None if the
    conversation's newest entry is anything else. Claude runs no Stop hook for such a stop."""
    for line in lines_from_end(transcript, SCAN_BYTES):
        entry = transcript_entry(line, transcript)
        if (
            entry is None
            or entry.get("isSidechain")
            or entry.get("type") not in ("user", "assistant")
        ):
            continue
        return str(entry["timestamp"]) if _is_stop_mark(entry) else None
    return None


def _image_blocks(entry: dict[str, Any]) -> list[dict[str, Any]]:
    """The pictures of a request or of what was typed during an answer, in the order they came."""
    attachment = entry["type"] == "attachment"
    content = entry["attachment"]["prompt"] if attachment else entry["message"]["content"]
    if not isinstance(content, list):
        return []
    return [block for block in content if block.get("type") == "image"]


def read_image(transcript: Path, entry_id: str, index: int) -> tuple[bytes, str]:
    """The picture `index` (counted from 0) of the entry with this id, and its media type."""
    for line in lines_from_end(transcript, SCAN_BYTES):
        # Cheap check on the raw line first; the picture's data makes lines large.
        if entry_id not in line:
            continue
        entry = transcript_entry(line, transcript)
        if entry is None or entry.get("uuid") != entry_id:
            continue
        if entry.get("type") not in ("user", "attachment"):
            continue
        blocks = _image_blocks(entry)
        if index >= len(blocks):
            break
        source = blocks[index]["source"]
        if source["media_type"] not in IMAGE_TYPES:
            break
        return base64.b64decode(source["data"]), source["media_type"]
    raise FileNotFoundError(f"{entry_id}/{index}")
