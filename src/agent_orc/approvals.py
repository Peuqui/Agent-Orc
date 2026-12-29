"""Permission requests of an agent, answered from the web app instead of the terminal.

Claude Code runs the PermissionRequest hook (`agent-orc agent-permission`) whenever it asks the
user, and shows its own prompt in the terminal at the same time: whichever answers first
decides. The hook leaves the request as a file and waits for a decision file next to it.

A no or Esc given in the terminal ends the hook. After a yes given there, Claude lets the hook
wait on while the tool runs (seen with Claude Code 2.1.346). So the agent's next hooks close it:
the tool ran, failed or was denied (matched by tool and input, as the permission hook gets no
tool use id), or the agent's turn ended, after which nothing can wait any more. A request whose
hook is gone (killed) is ignored.

A background subagent's request outlives the main agent's turns: Claude shows its dialog only
once the hook has returned (seen with Claude Code 2.1.352), so the web app is the one place to
answer it, and ending the hook early would bring up the dialog where the chat view does not show
it. Its tool call closes it, or Claude ends the hook when the subagent is stopped.

While a request holds up the terminal, the server types nothing into it: the text and its Enter
would answer the dialog. A message sent then is the answer itself (api.py).

An agent whose switch says so (switches.py) gets its yes from the server after a countdown
(auto_yes_seconds in shared_settings.py), unless the user answers or holds the request first: always
only this once, never "don't ask again". Commands the config lists, questions and plans still wait,
and their card says why. Each such yes is kept for the answers view, which says what was allowed
without the user.

The answers are those of the terminal: yes (maybe with "don't ask again"), or no with what Claude
should do instead, or no without a word, which stops Claude as Esc does. Claude's plan approval
(ExitPlanMode) is answered with the permission mode to work on in, or with what to change.
"""

import hashlib
import json
import os
import re
import signal
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from agent_orc.state import state_dir, write_atomically

APPROVALS_DIR = "approvals"
REQUEST_SUFFIX = ".request.json"
DECISION_SUFFIX = ".decision.json"
# Marks a request whose automatic yes the user stopped; a file, so a restart does not start it anew.
HELD_SUFFIX = ".held"
# What the server said yes to by itself, per agent.
AUTO_YES_FILE = "auto-yes-given.json"
# The answers view shows the last requests only; older ones need no keeping.
MAX_AUTO_YES_KEPT = 200
# Tool input fields that say what a request is about, in order of preference.
SUBJECT_FIELDS = ("command", "file_path", "url", "pattern", "path")
MAX_SUBJECT_CHARS = 500
# How much of its line is shown on each side of a word that makes the user decide.
PLACE_CHARS = 60
# Text that `cat` only writes into a text file: `cat > brief.md <<'E'`, the text, `E`. Nothing in it
# runs. Narrow on purpose: the delimiter is quoted (else the shell runs `$(...)` in the text), the
# line holds no other heredoc (its text would come first) and ends with this one.
WRITTEN_TEXT = re.compile(
    r"""
    (?P<line>^(?:(?:(?!<<)[^\n])*(?:;|&&|\|\|))?[ \t]*
        cat[ \t]*>{1,2}[ \t]*[^\s;|&()<>`]+\.(?:md|txt)["']?[ \t]*
        <<[ \t]*(?P<quote>["'])(?P<end>\w+)(?P=quote)[ \t]*\n)
    (?:.*?\n)??
    (?=(?P=end)(?:\n|\Z))
    """,
    re.VERBOSE | re.MULTILINE | re.DOTALL,
)
# Claude's request to leave plan mode; it takes an allowance only with its input handed back.
PLAN_APPROVAL_TOOL = "ExitPlanMode"
# Claude's question with answers to choose from: a yes says nothing to it.
QUESTION_TOOL = "AskUserQuestion"
# The permission mode Claude plans in, which an approved plan leaves.
PLAN_MODE = "plan"
# Only a process running this command is ended as a waiting hook (pids get reused).
HOOK_COMMAND = "agent-permission"
# How often the waiting hook looks for the user's decision.
DECISION_POLL_SECONDS = 0.5


class ApprovalNotFoundError(LookupError):
    pass


@dataclass(frozen=True)
class ApprovalRequest:
    id: str
    session: str
    tool: str
    # What the tool would do: the command, the file, ...
    subject: str
    description: str | None
    # The waiting hook; a request without it is stale.
    pid: int
    # Tool and input, to recognise the tool call once it ran without the web app.
    call: str
    # When the agent asked, in seconds since the epoch.
    asked_at: float
    # What Claude Code offers instead of asking again ("Yes, and don't ask again for ..."), as it
    # sent them: permission update entries (addRules, setMode, addDirectories, ...). Optional in
    # the hook input; a request without them can only be allowed or denied once.
    suggestions: list[dict[str, Any]] = field(default_factory=list)
    # The plan in Markdown, for a plan approval.
    plan: str | None = None
    # Claude's id of the subagent that asks; None for the main agent.
    agent: str | None = None
    # Everything the tool was called with: what the card shows is cut short.
    input: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Decision:
    allow: bool
    # The suggestion of the request to apply with the allowance, as Claude Code sent it.
    suggestion: dict[str, Any] | None = None
    # The permission mode a plan approval lets Claude work on in.
    mode: str | None = None
    # With a denial: what Claude should do instead. A denial without it stops Claude.
    message: str | None = None

    @property
    def stops(self) -> bool:
        return not self.allow and self.message is None


def approvals_dir() -> Path:
    return state_dir() / APPROVALS_DIR


def _request_file(request_id: str) -> Path:
    return approvals_dir() / f"{request_id}{REQUEST_SUFFIX}"


def _decision_file(request_id: str) -> Path:
    return approvals_dir() / f"{request_id}{DECISION_SUFFIX}"


def _held_file(request_id: str) -> Path:
    return approvals_dir() / f"{request_id}{HELD_SUFFIX}"


def subject_of(tool_input: dict[str, Any]) -> str:
    for name in SUBJECT_FIELDS:
        value = tool_input.get(name)
        if isinstance(value, str):
            return value[:MAX_SUBJECT_CHARS]
    return json.dumps(tool_input)[:MAX_SUBJECT_CHARS]


def call_key(tool: str, tool_input: dict[str, Any]) -> str:
    text = json.dumps([tool, tool_input], sort_keys=True)
    return hashlib.sha256(text.encode()).hexdigest()


def open_request(session: str, hook: dict[str, Any]) -> ApprovalRequest:
    tool_input: dict[str, Any] = hook["tool_input"]
    description = tool_input.get("description")
    request = ApprovalRequest(
        id=uuid.uuid4().hex,
        session=session,
        tool=hook["tool_name"],
        subject=subject_of(tool_input),
        description=description if isinstance(description, str) else None,
        pid=os.getpid(),
        call=call_key(hook["tool_name"], tool_input),
        asked_at=time.time(),
        suggestions=hook.get("permission_suggestions") or [],
        plan=tool_input["plan"] if hook["tool_name"] == PLAN_APPROVAL_TOOL else None,
        agent=hook.get("agent_id"),
        input=tool_input,
    )
    write_atomically(_request_file(request.id), json.dumps(asdict(request)))
    return request


@dataclass(frozen=True)
class Place:
    """Where in a command a word stands that makes the user decide, with what surrounds it."""

    before: str
    word: str
    after: str


@dataclass(frozen=True)
class AutoYesRefusal:
    """Why a request waits for the user although its agent's switch says yes."""

    kind: Literal["held", "question", "plan", "command"]
    # For a command: every place with one of the listed words, in order.
    places: list[Place] = field(default_factory=list)


def _listed_words(command: str, words: list[str]) -> list[Place]:
    """Every place of one of the words in the command, also behind a path, in a chain or in
    quotes, with the rest of its line (cut to PLACE_CHARS on each side)."""
    if not words:
        return []
    any_word = "|".join(re.escape(word) for word in words)
    places = []
    for found in re.finditer(rf"(?<![\w-])(?:{any_word})(?![\w-])", command):
        before = command[: found.start()].rpartition("\n")[2].lstrip()
        after = command[found.end() :].partition("\n")[0].rstrip()
        if len(before) > PLACE_CHARS:
            before = "…" + before[-PLACE_CHARS:]
        if len(after) > PLACE_CHARS:
            after = after[:PLACE_CHARS] + "…"
        places.append(Place(before, found.group(), after))
    return places


def auto_yes_refusal(request: ApprovalRequest, always_ask: list[str]) -> AutoYesRefusal | None:
    """Why an agent's switch may not say yes to this request; None if it may. Not to a held one, to
    a question or a plan, whose answer is a choice, and not to a shell command with one of the words
    `always_ask` in it. Text it only writes into a text file does not count (a brief that says "no
    rm"); any other word that only looks like the command makes the user decide once too often."""
    if request.tool == QUESTION_TOOL:
        return AutoYesRefusal("question")
    if request.tool == PLAN_APPROVAL_TOOL:
        return AutoYesRefusal("plan")
    command = request.input.get("command")
    places = (
        _listed_words(WRITTEN_TEXT.sub(r"\g<line>", command), always_ask)
        if isinstance(command, str)
        else []
    )
    if places:
        return AutoYesRefusal("command", places)
    return AutoYesRefusal("held") if _held_file(request.id).is_file() else None


@dataclass(frozen=True)
class AutoYes:
    """A request the server answered with yes after the countdown."""

    # The request's id.
    id: str
    # When it was answered, as Claude writes times (ISO, UTC, milliseconds), which compare as text.
    time: str
    tool: str
    subject: str


def auto_yes_to(request: ApprovalRequest) -> AutoYes:
    now = datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    return AutoYes(request.id, now, request.tool, request.subject)


def read_auto_yes_given() -> dict[str, list[AutoYes]]:
    """Per agent, oldest first; empty before the first."""
    path = state_dir() / AUTO_YES_FILE
    if not path.is_file():
        return {}
    stored: dict[str, list[dict[str, str]]] = json.loads(path.read_text(encoding="utf-8"))
    return {session: [AutoYes(**given) for given in entries] for session, entries in stored.items()}


def write_auto_yes_given(given: dict[str, list[AutoYes]]) -> None:
    stored = {session: [asdict(entry) for entry in entries] for session, entries in given.items()}
    write_atomically(state_dir() / AUTO_YES_FILE, json.dumps(stored))


def close_request(request_id: str) -> None:
    _request_file(request_id).unlink(missing_ok=True)
    _decision_file(request_id).unlink(missing_ok=True)
    _held_file(request_id).unlink(missing_ok=True)


def hold(request: ApprovalRequest) -> None:
    """The request waits for the user, whatever its agent's switch says."""
    _held_file(request.id).touch()


def wait_for_decision(request_id: str) -> Decision:
    """Blocks until the user decided in the web app."""
    path = _decision_file(request_id)
    while not path.is_file():
        time.sleep(DECISION_POLL_SECONDS)
    return Decision(**json.loads(path.read_text(encoding="utf-8")))


def hook_answer(decision: Decision, tool_input: dict[str, Any]) -> dict[str, Any]:
    """The PermissionRequest hook output Claude Code takes as the user's answer; a suggestion goes
    back as Claude Code sent it, which applies it as the terminal's "don't ask again" would. An
    approved plan needs its input back, or Claude Code ignores the answer (seen with 2.1.311)."""
    answer: dict[str, Any] = {"behavior": "allow" if decision.allow else "deny"}
    if decision.message is not None:
        answer["message"] = decision.message
    elif decision.stops:
        answer["interrupt"] = True
    if decision.suggestion is not None:
        answer["updatedPermissions"] = [decision.suggestion]
    elif decision.mode is not None:
        answer["updatedInput"] = tool_input
        answer["updatedPermissions"] = [
            {"type": "setMode", "mode": decision.mode, "destination": "session"}
        ]
    return {"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": answer}}


def _hook_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def open_requests() -> list[ApprovalRequest]:
    """Requests whose hook still waits for an answer; an answered one is gone at once, not only
    once its hook took the answer (up to DECISION_POLL_SECONDS later), so the page that answered
    no longer shows it on its next look."""
    directory = approvals_dir()
    if not directory.is_dir():
        return []
    requests = []
    for path in directory.glob(f"*{REQUEST_SUFFIX}"):
        try:
            stored = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            # Its hook finished while the directory was being read.
            continue
        requests.append(ApprovalRequest(**json.loads(stored)))
    return [
        request
        for request in requests
        if _hook_alive(request.pid) and not _decision_file(request.id).is_file()
    ]


class InvalidAnswerError(ValueError):
    """The answer does not fit the request: a suggestion it does not have, a suggestion or mode
    with a denial, a plan approved without a mode or another request with one, or a message with
    an allowance."""


def _check_answer(
    request: ApprovalRequest,
    allow: bool,
    suggestion: int | None,
    mode: str | None,
    message: str | None,
) -> None:
    if suggestion is not None and (not allow or not 0 <= suggestion < len(request.suggestions)):
        raise InvalidAnswerError(f"no suggestion {suggestion} to apply with this answer")
    is_plan = request.plan is not None
    if allow and is_plan and mode is None:
        raise InvalidAnswerError("a plan is approved with the mode to work on in")
    if mode is not None and (not allow or not is_plan):
        raise InvalidAnswerError("a mode goes only with an approved plan")
    if message is not None and allow:
        raise InvalidAnswerError("a message goes only with a denial")


def decide(
    request: ApprovalRequest,
    allow: bool,
    suggestion: int | None = None,
    mode: str | None = None,
    message: str | None = None,
) -> None:
    """The user's answer; ``suggestion``: the index of one of the request's suggestions to apply,
    ``mode``: the mode an approved plan lets Claude work on in, ``message``: with a denial, what
    Claude should do instead."""
    if not _request_file(request.id).is_file():
        raise ApprovalNotFoundError(request.id)
    _check_answer(request, allow, suggestion, mode, message)
    entry = None if suggestion is None else request.suggestions[suggestion]
    decision = Decision(allow, entry, mode, message)
    write_atomically(_decision_file(request.id), json.dumps(asdict(decision)))


def _end_hook(request: ApprovalRequest) -> None:
    """End the hook still waiting for an answer the user gave in the terminal."""
    command = Path(f"/proc/{request.pid}/cmdline")
    try:
        is_hook = HOOK_COMMAND in command.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        is_hook = False
    if is_hook:
        # Its handler exits quietly; Claude has its answer already.
        os.kill(request.pid, signal.SIGTERM)
    close_request(request.id)


def close_answered(session: str, tool: str, tool_input: dict[str, Any]) -> None:
    """The tool call ran, failed or was denied: its question has been answered."""
    key = call_key(tool, tool_input)
    for request in open_requests():
        if request.session == session and request.call == key:
            _end_hook(request)


def close_turn_requests(session: str) -> None:
    """The main agent's turn ended or a new one began: none of its own questions is open any
    more. Those of its subagents go on."""
    for request in open_requests():
        if request.session == session and request.agent is None:
            _end_hook(request)
