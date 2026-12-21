"""Command line entry point: `agent-orc setup | set-password | serve` and the agents' hooks."""

import argparse
import asyncio
import getpass
import json
import logging
import os
import signal
import socket
import sys
import time
from datetime import date
from importlib.resources import files
from pathlib import Path
from typing import Any

import uvicorn
from pydantic import ValidationError

from agent_orc import __version__
from agent_orc.announce import announce
from agent_orc.answers import read_turns, request_queued
from agent_orc.api import create_app
from agent_orc.approvals import (
    close_answered,
    close_request,
    close_turn_requests,
    hook_answer,
    open_request,
    wait_for_decision,
)
from agent_orc.auth import load_credentials, new_credentials, save_credentials
from agent_orc.backends import (
    BACKEND_VARIABLE,
    EFFORT_VARIABLE,
    BackendError,
    backend_named,
    choose_model,
    exec_claude,
    free_cards_message,
    levels_of,
    models_lines,
    prepare_launch,
    split_effort,
    ttl_of,
)
from agent_orc.catalog import CatalogError
from agent_orc.config import (
    CONFIG_FILE_NAME,
    CREDENTIALS_FILE_NAME,
    Config,
    config_dir,
    load_config,
)
from agent_orc.context import (
    begin_compaction,
    end_compaction,
    status_line,
    store_activity,
    store_status,
)
from agent_orc.events import SHUTDOWN_GRACE_SECONDS
from agent_orc.handover import SESSION_START_SUBCOMMAND, take_resume_request
from agent_orc.listen import SocketFolderError, prepare_socket
from agent_orc.llama_swap import LlamaSwapError
from agent_orc.push import agent_message, deliver
from agent_orc.schedule import mark_limited
from agent_orc.sessions import SESSION_ENV, SessionManager, SessionNotFoundError
from agent_orc.setup import run_setup
from agent_orc.usage_limits import current_line, read_usage
from agent_orc.voice import expected_replies, listening_paragraph, take_in_replies


def set_password() -> None:
    password = getpass.getpass("New password: ")
    if password != getpass.getpass("Repeat password: "):
        sys.exit("Passwords do not match.")
    if not password:
        sys.exit("Password must not be empty.")
    path = config_dir() / CREDENTIALS_FILE_NAME
    save_credentials(path, new_credentials(password))
    print(f"Wrote {path}. All existing logins are now invalid.")


def check_config() -> None:
    # A new version may expect a different config: deploy runs this before the restart, so a
    # config that no longer fits keeps the running service instead of stopping it.
    path = config_dir() / CONFIG_FILE_NAME
    try:
        load_config(path)
    except ValidationError as error:
        sys.exit(f"{path} does not fit this version of Agent-Orc:\n{error}")
    print(f"{path} fits this version.")


def log_from_info() -> None:
    """The server's own messages from INFO on, to stderr, which systemd keeps in the journal.
    Without a handler of its own only warnings came through (Python's last resort), and the info
    (an agent's activity changing, see api.py) was lost. Other libraries keep their own level."""
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(message)s"))
    own = logging.getLogger("agent_orc")
    own.addHandler(handler)
    own.setLevel(logging.INFO)
    # Handled here: not again by Python's last resort.
    own.propagate = False


class Server(uvicorn.Server):
    """Tells the app's live streams to end as the stop begins: otherwise the stop waits for them
    in vain and cancels them, which uvicorn logs as an error for each."""

    def __init__(self, config: uvicorn.Config, stopping: asyncio.Event) -> None:
        super().__init__(config)
        self.stopping = stopping

    async def shutdown(self, sockets: list[socket.socket] | None = None) -> None:
        self.stopping.set()
        await super().shutdown(sockets)


def serve() -> None:
    directory = config_dir()
    config = load_config(directory / CONFIG_FILE_NAME)
    socket = config.server.socket
    # On a socket nobody logs in: the folder's rights and SSH are the access control.
    credentials = None if socket else load_credentials(directory / CREDENTIALS_FILE_NAME)
    static_dir = Path(str(files("agent_orc").joinpath("static")))
    if not (static_dir / "index.html").is_file():
        sys.exit(f"Frontend not built: no index.html in {static_dir} (run: npm run build)")
    log_from_info()
    logging.getLogger(__name__).info("Agent-Orc %s", __version__)
    app = create_app(config, credentials, static_dir=static_dir)
    # The standard asyncio loop, not uvloop: uvloop runs preexec_fn before setsid(), which
    # breaks claiming the terminal PTY (see terminal.py); the tests also run on asyncio.
    if socket is not None:
        try:
            prepare_socket(socket)
        except SocketFolderError as error:
            sys.exit(str(error))
        where: dict[str, Any] = {"uds": str(socket)}
    else:
        assert config.server.host is not None and config.server.port is not None
        where = {"host": config.server.host, "port": config.server.port}
    server_config = uvicorn.Config(
        app, loop="asyncio", timeout_graceful_shutdown=SHUTDOWN_GRACE_SECONDS, **where
    )
    Server(server_config, app.state.stopping).run()


def statusline() -> None:
    """Status line command for Claude Code: store the session status, print a short line."""
    status = json.load(sys.stdin)
    # Set by Agent-Orc for every agent it starts; the command is only configured there.
    store_status(os.environ[SESSION_ENV], status)
    print(status_line(status))


def usage() -> None:
    """The Claude account's usage limits in one line, as the server last measured them."""
    config = load_config(config_dir() / CONFIG_FILE_NAME)
    if config.usage is None:
        sys.exit("The section `usage` is not in the config: nothing is measured.")
    measured = read_usage()
    if measured is None:
        sys.exit("No measurement yet.")
    print(current_line(measured, time.time(), config.usage.poll_minutes))


def agent_busy() -> None:
    """Hook command (Claude: UserPromptSubmit): the agent starts working."""
    session_id = os.environ[SESSION_ENV]
    store_activity(session_id, busy=True)
    close_turn_requests(session_id)


def agent_free_cards() -> None:
    """Hook command (Claude: UserPromptSubmit): GPU-Orc frees the graphics cards for the model of
    an agent on a backend (backends.py); what it did or what went wrong is shown to the user, and
    the input goes on whatever GPU-Orc answers."""
    if BACKEND_VARIABLE not in os.environ:
        return
    config = load_config(config_dir() / CONFIG_FILE_NAME)
    message = free_cards_message(config, os.environ)
    if message is not None:
        print(json.dumps({"systemMessage": message}))


def agent_session_start() -> None:
    """Hook command (Claude: SessionStart after /clear): a handover to a fresh session left the
    request to read the handover for this new conversation; it goes into the context before any
    turn runs, so it comes first."""
    prompt = take_resume_request(os.environ[SESSION_ENV])
    if prompt is not None:
        output = {"hookEventName": "SessionStart", "additionalContext": prompt}
        print(json.dumps({"hookSpecificOutput": output}))


def agent_compacting() -> None:
    """Hook command (Claude: PreCompact): the agent starts shrinking its context."""
    begin_compaction(os.environ[SESSION_ENV])


def agent_compacted() -> None:
    """Hook command (Claude: PostCompact): the agent has shrunk its context; nothing was
    answered, so the user's devices hear nothing."""
    end_compaction(os.environ[SESSION_ENV])


def agent_idle() -> None:
    """Hook command (Claude: Stop): the agent finished its answer; tells the user's devices."""
    hook = json.load(sys.stdin)
    session_id = os.environ[SESSION_ENV]
    # Something queued during the answer starts the next one right away: the agent works on.
    if not request_queued(Path(hook["transcript_path"])):
        store_activity(session_id, busy=False)
    close_turn_requests(session_id)
    # Absent when the answer ended without text (e.g. interrupted).
    answer = hook.get("last_assistant_message") or ""
    _notify("done", answer)
    _announce_voice_reply(hook, answer)


def agent_limited() -> None:
    """Hook command (Claude: StopFailure for rate_limit): the usage limit stopped the agent; the
    server plans its resume for when the limit is reset."""
    hook = json.load(sys.stdin)
    session_id = os.environ[SESSION_ENV]
    # StopFailure comes instead of Stop: the agent no longer works.
    store_activity(session_id, busy=False)
    close_turn_requests(session_id)
    mark_limited(session_id)
    _notify("limited", hook.get("last_assistant_message") or "")


def agent_waiting() -> None:
    """Hook command (Claude: Notification): the agent waits for a permission or an answer."""
    hook = json.load(sys.stdin)
    _notify("waiting", hook["message"])


def agent_permission() -> None:
    """Hook command (Claude: PermissionRequest): the user may answer in the web app too."""
    hook = json.load(sys.stdin)
    session_id = os.environ[SESSION_ENV]
    request = open_request(session_id, hook)
    # Claude ends the hook when the user answers in the terminal; the request goes along.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    try:
        # A subagent's request shows no dialog, so Claude sends no notification for it.
        if request.agent is not None:
            _notify("waiting", f"{request.tool}: {request.subject}")
        decision = wait_for_decision(request.id)
    finally:
        close_request(request.id)
    # Claude runs no Stop hook when a denial stops it (seen with Claude Code 2.1.311). A stopped
    # subagent says nothing about the main agent.
    if decision.stops and request.agent is None:
        store_activity(session_id, busy=False)
    print(json.dumps(hook_answer(decision, hook["tool_input"])))


def agent_tool_done() -> None:
    """Hook command (Claude: PostToolUse, PostToolUseFailure, PermissionDenied; async): a
    permission request for this call was answered, maybe in the terminal."""
    hook = json.load(sys.stdin)
    close_answered(os.environ[SESSION_ENV], hook["tool_name"], hook["tool_input"])


def _announce_voice_reply(hook: dict[str, Any], answer: str) -> None:
    """An agent spoken to on the Echo answers there, with its paragraph for listening, once the
    turn that took in the spoken request has ended (a request typed ahead into a busy agent is
    taken in by the turn that is still running, or by the next one). One turn answers every
    request it took in at once, so each room (under its voice route) hears it only once."""
    config = load_config(config_dir() / CONFIG_FILE_NAME)
    if config.voice is None:
        return
    session_id = os.environ[SESSION_ENV]
    now = time.time()
    if not expected_replies(config.voice, session_id, now):
        return
    turns = read_turns(Path(hook["transcript_path"]), 1)
    if not turns:
        return
    taken = take_in_replies(config.voice, session_id, turns[-1], now)
    if not taken:
        return
    assert config.announce is not None
    agent = _agent_name(config)
    text = listening_paragraph(answer) or config.voice.no_summary_line.format(agent=agent)
    for room, route in dict.fromkeys((reply.room, reply.route) for reply in taken):
        announce(config.announce, config_dir(), room, [text], agent, route)


def _agent_name(config: Config) -> str:
    """The name of the agent whose hook runs, from its session: the folder it was started in (with
    its suffix), not the one it stands in right now (the hook's cwd, e.g. a memory folder)."""
    session_id = os.environ[SESSION_ENV]
    sessions = SessionManager(
        config.tmux.socket_name, config.agents, config.terminal, Path.home(), time.time
    )
    session = sessions.by_id(session_id)
    if session is None:
        raise SessionNotFoundError(session_id)
    return session.name


def _notify(kind: str, text: str) -> None:
    config = load_config(config_dir() / CONFIG_FILE_NAME)
    message = agent_message(kind, os.environ[SESSION_ENV], _agent_name(config), text)
    deliver(message, config.push)


BACKEND_USAGE = (
    "usage: agent-orc backend models <backend> | levels <backend> <model> | ttl <backend> <model>"
    " | run <backend> [<model>] [claude arguments]"
)


def run_backend(arguments: list[str]) -> None:
    """`agent-orc backend ...`: Claude Code on a backend other than Anthropic's (backends.py)."""
    config = load_config(config_dir() / CONFIG_FILE_NAME)
    try:
        match arguments:
            case ["models", name]:
                print("\n".join(models_lines(backend_named(config, name), date.today())))
            case ["levels", name, model]:
                print(" ".join(levels_of(backend_named(config, name), model)))
            case ["ttl", name, model]:
                ttl = ttl_of(backend_named(config, name), model)
                if ttl is not None:
                    print(ttl)
            case ["run", name, *rest]:
                backend = backend_named(config, name)
                if rest and not rest[0]:
                    raise BackendError("the model is empty: name one or leave it out")
                named = None if not rest or rest[0].startswith("-") else rest[0]
                wanted, claude_arguments = split_effort(
                    rest if named is None else rest[1:], os.environ.get(EFFORT_VARIABLE)
                )
                if named is None and not sys.stdin.isatty():
                    raise BackendError("name a model: this is not a terminal to choose in")
                model = named or choose_model(models_lines(backend, date.today()), date.today())
                launch = prepare_launch(
                    name,
                    backend,
                    model,
                    wanted,
                    claude_arguments,
                    date.today(),
                    gate=config.card_gate,
                    session_id=os.environ.get(SESSION_ENV),
                )
                exec_claude(launch)
            case _:
                sys.exit(BACKEND_USAGE)
    except (BackendError, LlamaSwapError, CatalogError) as error:
        sys.exit(f"agent-orc backend: {error}")


COMMANDS = {
    "setup": (run_setup, "first-run setup: config and password in ~/.config/agent-orc/"),
    "set-password": (set_password, "change the login password"),
    "check-config": (check_config, "check that the config fits this version (deploy runs it)"),
    "serve": (serve, "run the web server"),
    "usage": (usage, "print the Claude account's usage limits in one line"),
    "statusline": (statusline, "status line command for agent sessions (JSON on stdin)"),
    "agent-busy": (agent_busy, "hook command: the agent started working"),
    "agent-idle": (agent_idle, "hook command: the agent finished its answer"),
    "agent-free-cards": (agent_free_cards, "hook command: free the graphics cards for the model"),
    SESSION_START_SUBCOMMAND: (
        agent_session_start,
        "hook command: a new conversation starts (the request after a handover)",
    ),
    "agent-compacting": (agent_compacting, "hook command: the agent starts shrinking its context"),
    "agent-compacted": (agent_compacted, "hook command: the agent has shrunk its context"),
    "agent-limited": (agent_limited, "hook command: the usage limit stopped the agent"),
    "agent-waiting": (agent_waiting, "hook command: the agent waits for the user"),
    "agent-tool-done": (agent_tool_done, "hook command: a tool call ran, failed or was denied"),
    "agent-permission": (agent_permission, "hook command: a permission request for the web app"),
}
BACKEND_HELP = (
    "start Claude Code on another backend (local models, DashScope); see backends in the config"
)


def main() -> None:
    # Its arguments go partly on to Claude Code, so argparse does not see them.
    if sys.argv[1:2] == ["backend"]:
        run_backend(sys.argv[2:])
        return
    parser = argparse.ArgumentParser(prog="agent-orc", description="Agent orchestrator")
    parser.add_argument("--version", action="version", version=f"agent-orc {__version__}")
    subcommands = parser.add_subparsers(dest="command", required=True)
    for name, (_, help_text) in COMMANDS.items():
        subcommands.add_parser(name, help=help_text)
    subcommands.add_parser("backend", help=BACKEND_HELP)
    arguments = parser.parse_args()
    COMMANDS[arguments.command][0]()
