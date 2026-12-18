"""Agent sessions, each one a tmux session on Agent-Orc's own tmux server."""

import builtins
import hashlib
import logging
import re
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from agent_orc.approvals import open_requests
from agent_orc.auth import Clock
from agent_orc.config import (
    CONVERSATION_PLACEHOLDER,
    MODEL_PLACEHOLDER,
    NAME_PLACEHOLDER,
    SETTINGS_PLACEHOLDER,
    AgentProfile,
    TerminalConfig,
)
from agent_orc.dialogs import dialog_on_screen
from agent_orc.effort import agent_settings_file
from agent_orc.history import has_conversation

logger = logging.getLogger(__name__)

# Every agent gets its session id in this environment variable, so helpers it runs
# (e.g. the status line command) know which session they belong to.
SESSION_ENV = "AGENT_ORC_SESSION"
PROFILE_OPTION = "@orc_profile"
PATH_OPTION = "@orc_path"
# The model chosen at start (profiles with a choice); a restart takes the same.
MODEL_OPTION = "@orc_model"
# Sets a further agent in a folder apart from the first (empty for the first one).
SUFFIX_OPTION = "@orc_suffix"
# What a suffix may hold: it becomes part of the tmux session name (no '.' or ':') and of the
# agent's name elsewhere (e.g. its AI-Connect peer name), so it stays as typed in both.
SUFFIX_PATTERN = re.compile(r"[A-Za-z0-9_-]+")
# Marks a folder's terminal apart from its agent in the session name.
TERMINAL_ID_SUFFIX = "-terminal"
FIELD_SEPARATOR = "\t"
LIST_FORMAT = FIELD_SEPARATOR.join(
    [
        "#{session_name}",
        "#{" + PROFILE_OPTION + "}",
        "#{" + PATH_OPTION + "}",
        "#{" + MODEL_OPTION + "}",
        "#{" + SUFFIX_OPTION + "}",
        "#{pane_dead}",
        "#{pane_dead_status}",
        "#{session_created}",
    ]
)
MILLISECONDS_PER_SECOND = 1000
# tmux's wait after Esc for the rest of a key sequence (see SessionManager.start); a browser
# terminal sends a sequence in one piece, so a few milliseconds are plenty.
TMUX_ESCAPE_MS = 10
# How often a session asked to exit is looked at.
EXIT_POLL_SECONDS = 0.2
# tmux reports a missing server on stderr; that state simply means "no sessions".
NO_SERVER_MARKERS = ("no server running", "error connecting")
# Claude Code draws its input field between two rules; the top one may carry a label after them.
INPUT_RULE_PREFIX = "──"
# Its mark before the text in the field, and the one in the top rule of a field that shows only
# the end of a long text ("─── ↑ 51 more ───").
INPUT_PROMPT_MARK = "❯"
INPUT_SCROLLED_MARK = "↑"
# How much of a submitted text's end is looked for in the input field.
SUBMIT_CHECK_TAIL_CHARS = 40
# What tmux knows of a pane's terminal, logged when a text did not get through (see pane_state).
PANE_STATE_FORMAT = (
    "alternate=#{alternate_on} mouse=#{mouse_any_flag} in_mode=#{pane_in_mode}"
    " input_off=#{pane_input_off} clients=#{session_attached}"
    " size=#{window_width}x#{window_height}"
)
# How much of the typed text goes to that log, as it was typed.
TYPED_LOG_CHARS = 400


class SessionError(RuntimeError):
    pass


class UnknownProfileError(SessionError):
    pass


class SessionAlreadyRunningError(SessionError):
    pass


class SessionNotFoundError(SessionError):
    pass


class InvalidSuffixError(SessionError):
    pass


class MissingModelError(SessionError):
    """The command needs a model that was not chosen, e.g. a session started before the profile
    offered a choice."""


@dataclass(frozen=True)
class AgentSession:
    id: str
    profile: str
    path: Path
    running: bool
    exit_status: int | None
    # Unix time the tmux session was created.
    created: float
    # A plain terminal (profile setting), which may run next to the folder's agent.
    terminal: bool
    # The model chosen at start, for profiles that offer a choice; None otherwise.
    chosen_model: str | None
    # Sets a further agent in the folder apart from the first; None for the first.
    suffix: str | None

    @property
    def name(self) -> str:
        return agent_name(self.path, self.suffix)


def agent_name(path: Path, suffix: str | None) -> str:
    """The agent's name: its folder's, with the suffix of a further agent in the folder."""
    return path.name if suffix is None else f"{path.name}-{suffix}"


def check_suffix(suffix: str | None) -> None:
    if suffix is not None and not SUFFIX_PATTERN.fullmatch(suffix):
        raise InvalidSuffixError(suffix)


def session_id_for(path: Path, terminal: bool, suffix: str | None) -> str:
    """Readable, unique tmux session name for a folder's agent or its terminal.

    tmux forbids '.' and ':' in session names, and folder names alone are not
    unique across nested directories, hence the sanitized name plus a path hash.
    """
    readable = re.sub(r"[^A-Za-z0-9_-]", "_", agent_name(path, suffix))
    digest = hashlib.sha1(str(path).encode()).hexdigest()[:6]
    return f"{readable}-{digest}{TERMINAL_ID_SUFFIX if terminal else ''}"


def exact_target(session_id: str) -> str:
    """tmux target matching exactly this session (no prefix match), valid for all commands."""
    return f"={session_id}:"


def build_command(arguments: list[str], name: str, model: str | None, settings: Path) -> list[str]:
    command = [
        argument.replace(NAME_PLACEHOLDER, name).replace(SETTINGS_PLACEHOLDER, str(settings))
        for argument in arguments
    ]
    if model is None:
        if any(MODEL_PLACEHOLDER in argument for argument in command):
            raise MissingModelError(name)
        return command
    return [argument.replace(MODEL_PLACEHOLDER, model) for argument in command]


def environment_options(env: dict[str, str]) -> list[str]:
    """tmux options setting the agent's environment."""
    return [option for name, value in env.items() for option in ("-e", f"{name}={value}")]


def text_pieces(text: str, size: int) -> list[str]:
    """The text cut into pieces of at most `size` characters (typed one after the other)."""
    return [text[start : start + size] for start in range(0, len(text), size)]


def _input_rules(lines: list[str]) -> list[int]:
    """The lines of the rules around the agent's input field (the last two of them count)."""
    return [index for index, line in enumerate(lines) if line.startswith(INPUT_RULE_PREFIX)]


def lines_above_input(screen: str) -> list[str] | None:
    """The screen's lines above the agent's input field, where Claude Code shows what it is doing
    (below its spinner it may show more, such as its task list); None for a screen without such a
    field."""
    lines = screen.splitlines()
    rules = _input_rules(lines)
    if len(rules) < 2:
        return None
    return lines[: rules[-2]]


def lines_below_input(screen: str) -> list[str] | None:
    """The screen's lines below the agent's input field, where Claude Code lists its running
    subagents, workflows and the like (after its mode line); None for a screen without such a
    field."""
    lines = screen.splitlines()
    rules = _input_rules(lines)
    if len(rules) < 2:
        return None
    return lines[rules[-1] + 1 :]


def input_holds(screen: str, text: str) -> bool:
    """Whether the agent's input field holds exactly `text`, nothing added: all of it, or its end
    where the field shows only that. Whitespace does not count: the agent wraps long text."""
    lines = screen.splitlines()
    rules = _input_rules(lines)
    if len(rules) < 2:
        return False
    shown = "".join("".join(lines[rules[-2] + 1 : rules[-1]]).split())
    shown = shown.removeprefix(INPUT_PROMPT_MARK)
    whole = "".join(text.split())
    if INPUT_SCROLLED_MARK in lines[rules[-2]]:
        return shown != "" and whole.endswith(shown)
    return shown == whole


def text_left_in_input(screen: str, text: str) -> bool:
    """Whether the end of `text` still stands in the agent's input field on this screen. An agent
    without such a field never matches. Whitespace does not count: the agent wraps long text."""
    lines = screen.splitlines()
    rules = _input_rules(lines)
    if len(rules) < 2:
        return False
    field = "".join("".join(lines[rules[-2] + 1 : rules[-1]]).split())
    # A backslash at the end turns the Enter into a line break and is not drawn.
    tail = "".join(text.split()).rstrip("\\")[-SUBMIT_CHECK_TAIL_CHARS:]
    return tail != "" and tail in field


class SessionManager:
    def __init__(
        self,
        socket_name: str,
        agents: dict[str, AgentProfile],
        terminal: TerminalConfig,
        home: Path,
        clock: Clock,
    ) -> None:
        self._socket_name = socket_name
        self._agents = agents
        self._terminal = terminal
        # Where the agents keep their conversations (to see whether a folder has one).
        self._home = home
        self._clock = clock

    def list(self) -> list[AgentSession]:
        result = self._tmux("list-sessions", "-F", LIST_FORMAT, check=False)
        if result.returncode != 0:
            if any(marker in result.stderr for marker in NO_SERVER_MARKERS):
                return []
            raise SessionError(result.stderr.strip())
        return [self._parse_line(line) for line in result.stdout.splitlines()]

    def by_id(self, session_id: str) -> AgentSession | None:
        return next((s for s in self.list() if s.id == session_id), None)

    def find(self, path: Path, terminal: bool, suffix: str | None) -> AgentSession | None:
        """The folder's agent with this suffix (None: the first one), or the folder's terminal."""
        return next(
            (
                s
                for s in self.list()
                if s.path == path and s.terminal == terminal and s.suffix == suffix
            ),
            None,
        )

    def _is_terminal(self, profile_name: str) -> bool:
        profile = self._agents.get(profile_name)
        return profile is not None and profile.terminal

    def start(
        self,
        profile_name: str,
        path: Path,
        resume: bool,
        conversation: str | None = None,
        model: str | None = None,
        env: dict[str, str] | None = None,
        suffix: str | None = None,
    ) -> AgentSession:
        """Start an agent in `path`: the folder's first one, or a further one set apart by
        `suffix`; one terminal runs next to them.

        A session whose agent has already exited is started again in place, so it keeps its
        id (open terminals and workspace columns stay valid). `conversation` resumes that
        earlier conversation (the caller has checked that it exists); `resume` the last one.
        `model` fills {model} (profiles with a choice of models); `env` is set for the agent.
        """
        env = env or {}
        check_suffix(suffix)
        command = self._command(profile_name, path, suffix, resume, conversation, model)
        terminal = self._is_terminal(profile_name)
        existing = self.find(path, terminal, suffix)
        if existing is not None:
            if existing.running:
                raise SessionAlreadyRunningError(existing.id)
            return self._respawn(existing, profile_name, command, model, env)

        session_id = session_id_for(path, terminal, suffix)
        # One tmux invocation, so remain-on-exit is active before the agent can exit
        # and its exit status stays visible. The status bar would only repeat what the
        # app shows and costs a terminal line on small screens. Mouse mode turns wheel
        # and touch scrolling in the browser terminal into scrolling the agent's history.
        # set-clipboard on lets an agent's copy (OSC 52) through to the browser's clipboard,
        # focus-events on tells the agent whether its terminal has the focus (Claude asks).
        # escape-time: how long tmux waits after Esc for the rest of a key sequence; at its
        # default of 500 ms a second Esc or a focus report within that time made one other key
        # of them, and the agent never saw Esc (an interrupt that seemed to go nowhere).
        self._tmux(
            "start-server", ";",
            "set-option", "-s", "escape-time", str(TMUX_ESCAPE_MS), ";",
            "set-option", "-g", "remain-on-exit", "on", ";",
            "set-option", "-g", "status", "off", ";",
            "set-option", "-g", "mouse", "on", ";",
            "set-option", "-g", "set-clipboard", "on", ";",
            "set-option", "-s", "focus-events", "on", ";",
            "new-session", "-d", "-s", session_id, "-c", str(path),
            "-e", f"{SESSION_ENV}={session_id}", *environment_options(env), *command, ";",
            "set-option", "-t", exact_target(session_id), PROFILE_OPTION, profile_name, ";",
            "set-option", "-t", exact_target(session_id), PATH_OPTION, str(path), ";",
            "set-option", "-t", exact_target(session_id), MODEL_OPTION, model or "", ";",
            "set-option", "-t", exact_target(session_id), SUFFIX_OPTION, suffix or "",
        )  # fmt: skip
        session = self.find(path, terminal, suffix)
        if session is None:
            raise SessionError(f"tmux session {session_id} vanished right after start")
        return session

    def restart(
        self,
        session: AgentSession,
        env: dict[str, str],
        conversation: str | None,
        model: str | None = None,
    ) -> AgentSession:
        """Resume a running agent in its own session (it reads some settings only at start),
        with its own `conversation` if known, and the model it was started with, or `model` if
        it has none stored."""
        chosen = session.chosen_model if model is None else model
        command = self._command(
            session.profile, session.path, session.suffix, True, conversation, chosen
        )
        return self._respawn(session, session.profile, command, chosen, env)

    def change_profile(
        self,
        session: AgentSession,
        profile_name: str,
        resume: bool,
        model: str | None,
        env: dict[str, str],
        conversation: str | None,
    ) -> AgentSession:
        """Replace the agent by another profile's in the same session (ending a running one;
        open terminals and workspace columns stay valid). `resume` continues its `conversation`
        (or the folder's last), which only a profile with the same conversations can do."""
        command = self._command(
            profile_name, session.path, session.suffix, resume, conversation, model
        )
        return self._respawn(session, profile_name, command, model, env)

    def _command(
        self,
        profile_name: str,
        path: Path,
        suffix: str | None,
        resume: bool,
        conversation: str | None,
        model: str | None,
    ) -> builtins.list[str]:
        # builtins: inside this class, "list" is the method listing the sessions.
        profile = self._agents.get(profile_name)
        if profile is None:
            raise UnknownProfileError(profile_name)
        if conversation is not None and profile.conversations is not None:
            arguments = [
                argument.replace(CONVERSATION_PLACEHOLDER, conversation)
                for argument in profile.conversations.resume
            ]
        else:
            # The folder's last conversation belongs to its first agent: a further one only goes
            # on with its own (by id, above), so it starts anew without one.
            continues = resume and suffix is None
            if continues and not self._has_conversation_to_continue(profile, path):
                logger.info(
                    "No conversation to continue for session %s in %s: starting a new one",
                    session_id_for(path, profile.terminal, suffix),
                    path,
                )
                continues = False
            arguments = profile.resume if continues else profile.start
        settings = agent_settings_file(session_id_for(path, profile.terminal, suffix))
        return build_command(arguments, agent_name(path, suffix), model, settings)

    def _has_conversation_to_continue(self, profile: AgentProfile, folder: Path) -> bool:
        """Whether "continue the last conversation" has one to continue. A profile that does not
        say where its conversations are kept is trusted to cope itself; Claude Code would end
        with "No conversation found to continue" in a new folder."""
        if profile.conversations is None:
            return True
        return has_conversation(profile.conversations.source, self._home, folder, self._clock)

    def _respawn(
        self,
        session: AgentSession,
        profile_name: str,
        command: builtins.list[str],
        model: str | None,
        env: dict[str, str],
    ) -> AgentSession:
        """Replace the session's process (ending a running one); attached terminals stay."""
        self._exit_by_itself(session)
        self._tmux(
            "respawn-pane", "-k", "-t", exact_target(session.id), "-c", str(session.path),
            "-e", f"{SESSION_ENV}={session.id}", *environment_options(env), *command, ";",
            "set-option", "-t", exact_target(session.id), MODEL_OPTION, model or "", ";",
            "set-option", "-t", exact_target(session.id), PROFILE_OPTION, profile_name,
        )  # fmt: skip
        respawned = self.find(session.path, self._is_terminal(profile_name), session.suffix)
        if respawned is None:
            raise SessionError(f"tmux session {session.id} vanished right after restart")
        return respawned

    def set_model(self, session_id: str, model: str) -> None:
        """Note the model a running agent now runs with (it was switched in place)."""
        self._tmux("set-option", "-t", exact_target(session_id), MODEL_OPTION, model)

    def type_line(self, session_id: str, line: str) -> None:
        """Type a line into the agent and submit it, as the user would."""
        for piece in text_pieces(line, self._terminal.type_chunk_chars):
            self._tmux("send-keys", "-t", exact_target(session_id), "-l", "--", piece)
            time.sleep(self._terminal.type_chunk_delay_ms / MILLISECONDS_PER_SECOND)
        # Enter separately, so the agent sees typed text plus submit, not one pasted block.
        time.sleep(self._terminal.submit_delay_ms / MILLISECONDS_PER_SECOND)
        self.press_enter(session_id)
        self._check_later(self._report_unsubmitted, session_id, line)

    def pane_state(self, session_id: str) -> str:
        """What tmux knows of the pane's terminal (logged when a text did not get through)."""
        return self._tmux(
            "display-message", "-p", "-t", exact_target(session_id), PANE_STATE_FORMAT,
            check=False,
        ).stdout.strip()  # fmt: skip

    def _check_later(self, check: Callable[[str, str], None], session_id: str, line: str) -> None:
        """Run `check` once the submit check time is over (on a thread of its own)."""
        timer = threading.Timer(
            self._terminal.submit_check_ms / MILLISECONDS_PER_SECOND, check, (session_id, line)
        )
        timer.daemon = True
        timer.start()

    def _screen_of_session(self, session_id: str) -> str | None:
        """The screen, or None for a session that is gone (a line may end the agent, e.g. its exit
        command)."""
        try:
            return self.text(session_id, 0)
        except SessionNotFoundError:
            return None

    def _report_unsubmitted(self, session_id: str, line: str) -> None:
        """A submitted text that still stands in the input field: the Enter was lost (seen three
        times in five days, the agent resting, and an Enter by hand went through). Log what is
        known of it - the screen, the text exactly as it was typed (a character that cannot be
        seen may be the reason) and what tmux knows of the pane's terminal - and press Enter once
        more, which is safe: the agent shows its input field with this very text, so no dialog is
        up, and an Enter on an empty field does nothing. The result is looked at after the same
        time (see _report_retried)."""
        screen = self._screen_of_session(session_id)
        if screen is None or not text_left_in_input(screen, line):
            return
        logger.warning(
            "%s: Enter had no effect, text still in the input field after %s ms:\n%s\n"
            "Typed (exactly): %r\nPane: %s\nPressing Enter once more.",
            session_id,
            self._terminal.submit_check_ms,
            screen,
            line[:TYPED_LOG_CHARS],
            self.pane_state(session_id),
        )
        self.press_enter(session_id)
        self._check_later(self._report_retried, session_id, line)

    def _report_retried(self, session_id: str, line: str) -> None:
        """Whether the second Enter took the text; the log tells how often the first is lost and
        whether the second helps (if not, the agent is in a state of its own and the cause must
        be found)."""
        screen = self._screen_of_session(session_id)
        if screen is None:
            return
        if text_left_in_input(screen, line):
            logger.error(
                "%s: The second Enter had no effect either, text still in the input field:\n%s",
                session_id,
                screen,
            )
        else:
            logger.warning("%s: The second Enter took the text.", session_id)

    def press_enter(self, session_id: str) -> None:
        self._tmux("send-keys", "-t", exact_target(session_id), "-l", "\r")

    def press_escape(self, session_id: str) -> None:
        """Esc, as the user would press it: it interrupts the agent's turn."""
        self._tmux("send-keys", "-t", exact_target(session_id), "Escape")

    def press_keys(self, session_id: str, keys: builtins.list[str]) -> None:
        """Keys by their tmux names, one after the other, as the user would press them."""
        for key in keys:
            self._tmux("send-keys", "-t", exact_target(session_id), key)
            time.sleep(self._terminal.submit_delay_ms / MILLISECONDS_PER_SECOND)

    def text(self, session_id: str, history_lines: int) -> str:
        """The session's screen and history as plain text; wrapped lines are joined again."""
        result = self._tmux(
            "capture-pane", "-p", "-J", "-S", f"-{history_lines}", "-t", exact_target(session_id),
            check=False,
        )  # fmt: skip
        if result.returncode != 0:
            raise SessionNotFoundError(session_id)
        return result.stdout.rstrip("\n")

    def stop(self, session_id: str) -> None:
        session = self.by_id(session_id)
        if session is None:
            raise SessionNotFoundError(session_id)
        self._exit_by_itself(session)
        result = self._tmux("kill-session", "-t", exact_target(session_id), check=False)
        if result.returncode != 0:
            raise SessionNotFoundError(session_id)

    def _exit_by_itself(self, session: AgentSession) -> None:
        """Ask a running agent that has an exit command to end by itself, and wait until it has
        (at most `exit_wait_seconds`). Only then can it tidy up after itself, e.g. Claude Code
        closing its Remote Control session in the Claude app; whatever still runs is up to the
        caller to kill."""
        profile = self._agents.get(session.profile)
        if profile is None or profile.exit_command is None or not session.running:
            return
        asks = any(request.session == session.id for request in open_requests()) or (
            profile.dialog_footer is not None
            and dialog_on_screen(self.text(session.id, 0), profile.dialog_footer) is not None
        )
        if asks:
            # The Enter after the command would answer an open dialog with yes (a stop ran the
            # command it asked about): Esc says no first.
            self.press_escape(session.id)
            time.sleep(self._terminal.submit_delay_ms / MILLISECONDS_PER_SECOND)
        self.type_line(session.id, profile.exit_command)
        deadline = time.monotonic() + self._terminal.exit_wait_seconds
        while time.monotonic() < deadline:
            current = self.by_id(session.id)
            if current is None or not current.running:
                return
            time.sleep(EXIT_POLL_SECONDS)

    def _parse_line(self, line: str) -> AgentSession:
        session_id, profile, path, model, suffix, pane_dead, dead_status, created = line.split(
            FIELD_SEPARATOR
        )
        running = pane_dead != "1"
        return AgentSession(
            id=session_id,
            profile=profile,
            path=Path(path),
            running=running,
            # Empty when the process died from a signal, or tmux has not collected it yet.
            exit_status=int(dead_status) if dead_status else None,
            created=float(created),
            terminal=self._is_terminal(profile),
            chosen_model=model or None,
            suffix=suffix or None,
        )

    def _tmux(self, *arguments: str, check: bool = True) -> subprocess.CompletedProcess[str]:
        result = subprocess.run(
            ["tmux", "-L", self._socket_name, *arguments],
            capture_output=True,
            text=True,
        )
        if check and result.returncode != 0:
            raise SessionError(result.stderr.strip())
        return result
