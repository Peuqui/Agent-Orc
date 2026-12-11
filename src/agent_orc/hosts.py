"""Other machines' Agent-Orc, reached through SSH tunnels and handed on under /hosts/<name>/.

Every machine runs an Agent-Orc of its own that listens on a socket without a login (see
listen.py). This one keeps an SSH tunnel to each socket open and passes the requests for
/hosts/<name>/api/... on to it as they are: the other machine's API (with its live streams and
terminals) is then reachable through this one's login, which is the only one there is. The pages
there are this app's own (api.py): one interface, which holds what belongs to the user.
"""

import asyncio
import errno
import logging
import os
import signal
import socket
import time
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Iterable
from pathlib import Path
from typing import Any, Literal

import aiohttp
from fastapi import Request, WebSocket
from fastapi.responses import Response, StreamingResponse
from starlette.types import ASGIApp, Receive, Scope, Send
from starlette.websockets import WebSocketState

from agent_orc.config import HostConfig
from agent_orc.events import until_stopped
from agent_orc.listen import SocketFolderError, prepare_socket

logger = logging.getLogger(__name__)

# The address the other Agent-Orc is asked at; only the socket decides where it goes.
UPSTREAM = "http://host/"
# The pause between attempts to open a tunnel doubles from the first to the last.
RECONNECT_FIRST_SECONDS = 2.0
RECONNECT_LAST_SECONDS = 30.0
# ssh gives up a tunnel whose machine stays silent for this long times three.
ALIVE_INTERVAL_SECONDS = 15
# ssh watches a standing tunnel, not one that is still being made (a machine that took the
# connection but never answers keeps it for ever): the local socket must show within this time.
TUNNEL_SETUP_SECONDS = 20.0
TUNNEL_SETUP_POLL_SECONDS = 0.2
# A tunnel that ssh keeps but whose Agent-Orc stays silent while the machine takes SSH connections
# is stale (the machine slept and woke up; ssh notices only after three missed alive messages).
# It is ended at once, but not within the setup time of a new one, and not more often than this
# (a machine whose Agent-Orc is really off would otherwise get a new tunnel at every look).
STALE_RESTART_PAUSE_SECONDS = 60.0
CONNECT_TIMEOUT_SECONDS = 5
# ssh gives up on a way that does not answer after this long, so the next way is tried soon.
SSH_CONNECT_TIMEOUT_SECONDS = 5
ONLINE_CHECK_SECONDS = 3
# A machine that does not answer within this time is taken as off (one that is there refuses or
# answers at once).
PROBE_SECONDS = 0.5
# Errors of a connection that say there is no way to the machine at all (not that it refuses).
UNREACHABLE_ERRNOS = frozenset(
    {errno.EHOSTUNREACH, errno.ENETUNREACH, errno.ENETDOWN, errno.EHOSTDOWN}
)

# What one machine is like, from this one: its Agent-Orc answers; the machine is there and takes SSH
# connections but its Agent-Orc does not answer; the machine is there but nothing listens on its SSH
# port (a WSL that is not running); or the machine is not there at all (off, no network).
HostState = Literal["online", "service_off", "ssh_down", "off"]
Connection = Literal["open", "refused", "off"]
WS_CLOSE_UNREACHABLE = 1011
# Close codes that only say how a connection ended and must not be sent.
WS_CLOSE_RESERVED = {1005, 1006, 1015}
# Of the headers, those that belong to one connection only.
HOP_BY_HOP = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailer",
    "transfer-encoding",
    "upgrade",
}
# Not handed on to the other machine: where the request was addressed, the login here (nothing
# there is asked for), and the length (forward sets it again when the request has one).
NOT_FORWARDED = HOP_BY_HOP | {"host", "cookie", "content-length"}


class HostUnreachableError(RuntimeError):
    """The tunnel to the machine is down or its Agent-Orc does not answer."""


class UnknownHostError(LookupError):
    """No machine of this name is configured."""


class AnswerBrokeOffError(RuntimeError):
    """The upstream's answer ended in the middle (see CloseBrokenOffAnswers)."""


def tunnel_command(local_socket: Path, remote_socket: str, way: list[str]) -> list[str]:
    """The tunnel over one way to the machine (the arguments of ssh, see HostConfig)."""
    return [
        "ssh",
        "-N",
        "-o", "BatchMode=yes",
        "-o", f"ConnectTimeout={SSH_CONNECT_TIMEOUT_SECONDS}",
        "-o", "ExitOnForwardFailure=yes",
        "-o", f"ServerAliveInterval={ALIVE_INTERVAL_SECONDS}",
        "-o", "ServerAliveCountMax=3",
        "-o", "StreamLocalBindUnlink=yes",
        "-L", f"{local_socket}:{remote_socket}",
        *way,
    ]  # fmt: skip


def end_orphan_tunnels(command: list[str]) -> list[int]:
    """Ends the processes that run exactly this command and are not ours: tunnels of an earlier
    Agent-Orc, which a restart of the service leaves behind (systemd ends only its main process).
    The whole command is compared and only the user's own processes are looked at, so nothing
    else is touched; the ones ended are returned."""
    ended: list[int] = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit() or int(entry.name) == os.getpid():
            continue
        try:
            if entry.stat().st_uid != os.getuid():
                continue
            arguments = (entry / "cmdline").read_bytes().rstrip(b"\0").decode().split("\0")
            parent = next(
                int(line.split()[1])
                for line in (entry / "status").read_text().splitlines()
                if line.startswith("PPid:")
            )
        except (OSError, StopIteration):  # gone while looked at
            continue
        if arguments == command and parent != os.getpid():
            os.kill(int(entry.name), signal.SIGTERM)
            ended.append(int(entry.name))
    return ended


async def end_unless_listening(process: asyncio.subprocess.Process, local_socket: Path) -> None:
    """Ends the tunnel's ssh when its local socket stays away, so the next try can start."""
    deadline = time.monotonic() + TUNNEL_SETUP_SECONDS
    while time.monotonic() < deadline:
        if local_socket.exists():
            return
        await asyncio.sleep(TUNNEL_SETUP_POLL_SECONDS)
    logger.warning("host tunnel: no socket after %s s, ending ssh", TUNNEL_SETUP_SECONDS)
    process.terminate()


async def run_tunnel(link: "HostLink", process: asyncio.subprocess.Process) -> bytes:
    """Waits for the tunnel's ssh to end; returns what it wrote to stderr. If the link asks for a
    restart meanwhile (see HostLink.restart_if_stale), ssh is ended."""
    ended = asyncio.create_task(process.communicate())
    restart = asyncio.create_task(link.restart.wait())
    try:
        await asyncio.wait({ended, restart}, return_when=asyncio.FIRST_COMPLETED)
        if restart.done():
            process.terminate()
        _, errors = await ended
        return errors
    finally:
        restart.cancel()
        ended.cancel()


async def keep_tunnel_open(link: "HostLink", on_ended: Callable[[], None]) -> None:
    """Runs the tunnel to the machine, and again whenever it ends, until cancelled. `on_ended` is
    called each time it ended: the machine may be gone, which is worth looking at at once.

    The ways to it are tried in their order: one that fails is followed at once by the next; once
    all have failed, the first is tried again after a pause. A tunnel that held a while starts
    again from the first way (the cable may be back). A tunnel the link ended as stale is followed
    at once by the first way, without a pause."""
    name, local_socket = link.name, link.local_socket
    commands = [tunnel_command(local_socket, link.config.socket, way) for way in link.config.ssh]
    delay = RECONNECT_FIRST_SECONDS
    for command in commands:
        for orphan in end_orphan_tunnels(command):
            logger.warning("host %s: ended tunnel %s of an earlier run", name, orphan)
    way = 0
    while True:
        try:
            prepare_socket(local_socket)
        except SocketFolderError as error:
            logger.error("host %s: %s", name, error)
            return
        started = time.monotonic()
        link.restart.clear()
        try:
            process = await asyncio.create_subprocess_exec(
                *commands[way],
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE,
            )
        except OSError as error:
            logger.error("host %s: ssh does not start: %s", name, error)
        else:
            link.tunnel_up_since = started
            setup_watch = asyncio.create_task(end_unless_listening(process, local_socket))
            try:
                errors = await run_tunnel(link, process)
            finally:
                link.tunnel_up_since = None
                setup_watch.cancel()
                if process.returncode is None:
                    process.terminate()
                    await process.wait()
            logger.warning(
                "host %s: tunnel ended (exit %s): %s",
                name,
                process.returncode,
                errors.decode(errors="replace").strip(),
            )
            on_ended()
            if link.restart.is_set():
                delay = RECONNECT_FIRST_SECONDS
                way = 0
                continue  # a stale tunnel: the machine is there, so the first way at once
        if time.monotonic() - started > RECONNECT_LAST_SECONDS:
            delay = RECONNECT_FIRST_SECONDS  # it held for a while: begin again quickly
            way = 0
        else:
            way = (way + 1) % len(commands)
            if way != 0:
                continue  # the next way at once
        await asyncio.sleep(delay)
        delay = min(delay * 2, RECONNECT_LAST_SECONDS)


def connection_result(error: BaseException) -> Literal["refused", "off"]:
    """What a failed connection says about the machine, whatever a library wrapped it in (the
    chain of causes is followed): refused or reset means the machine is there and nothing listens;
    no answer in time, no route or no name means it is not there. Nothing needs a `ping` program."""
    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, ConnectionRefusedError | ConnectionResetError):
            return "refused"
        if isinstance(current, TimeoutError | socket.gaierror):
            return "off"
        if isinstance(current, OSError) and current.errno in UNREACHABLE_ERRNOS:
            return "off"
        current = current.__cause__ or current.__context__
    return "off"


async def probe(address: str, port: int) -> Connection:
    """Whether a connection to the address is taken (`open`), refused (`refused`) or goes nowhere
    (`off`), within a short time."""
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection(address, port), PROBE_SECONDS)
    except (OSError, TimeoutError) as error:
        return connection_result(error)
    writer.close()
    return "open"


async def ssh_address(way: list[str]) -> tuple[str, int]:
    """Where `ssh` would connect over this way (`ssh -G` resolves an alias of ~/.ssh/config)."""
    process = await asyncio.create_subprocess_exec(
        "ssh",
        "-G",
        *way,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    output, _ = await process.communicate()
    settings: dict[str, str] = {}
    for line in output.decode(errors="replace").splitlines():
        key, _, value = line.partition(" ")
        settings.setdefault(key, value)  # the first of a repeated setting counts, as in ssh
    return settings["hostname"], int(settings["port"])


class HostLink:
    """The way to one machine's Agent-Orc: HTTP over the local end of its tunnel."""

    def __init__(self, name: str, local_socket: Path, config: HostConfig) -> None:
        self.name = name
        self.local_socket = local_socket
        self.config = config
        self._addresses: list[tuple[str, int]] | None = None
        self._session: aiohttp.ClientSession | None = None
        # Set by keep_tunnel_open while its ssh runs (time.monotonic of the start).
        self.tunnel_up_since: float | None = None
        # Set to have keep_tunnel_open end the running ssh and open the tunnel again at once.
        self.restart = asyncio.Event()
        self._last_restart: float | None = None

    def session(self) -> aiohttp.ClientSession:
        # Made on first use, inside the running loop. A connection is not kept after its request:
        # a tunnel that came up again would leave a kept one dead.
        if self._session is None:
            self._session = aiohttp.ClientSession(
                connector=aiohttp.UnixConnector(path=str(self.local_socket), force_close=True),
                timeout=aiohttp.ClientTimeout(total=None, sock_connect=CONNECT_TIMEOUT_SECONDS),
                # Handed on as it came, with its Content-Encoding.
                auto_decompress=False,
            )
        return self._session

    async def is_online(self) -> bool:
        check = aiohttp.ClientTimeout(total=ONLINE_CHECK_SECONDS)
        try:
            async with self.session().get(f"{UPSTREAM}api/me", timeout=check) as response:
                return response.status == 200
        except (aiohttp.ClientError, OSError, TimeoutError):
            return False

    async def state(self) -> HostState:
        """Whether its Agent-Orc answers; if not, why the machine is out of reach."""
        if await self.is_online():
            return "online"
        if self._addresses is None:
            self._addresses = [await ssh_address(way) for way in self.config.ssh]
        # The machine is as near as its nearest way.
        found = {await probe(*address) for address in self._addresses}
        if "open" in found:
            self.restart_if_stale()
            return "service_off"
        if "refused" in found:
            return "ssh_down"
        return "off"

    def restart_if_stale(self) -> None:
        """Called when the machine takes SSH connections but its Agent-Orc is silent: a tunnel that
        has been up longer than it needs to be set up, and that was not restarted for this reason
        just now, is stale and is ended (keep_tunnel_open opens it again)."""
        now = time.monotonic()
        if self.tunnel_up_since is None or now - self.tunnel_up_since < TUNNEL_SETUP_SECONDS:
            return
        recently = self._last_restart is not None and (
            now - self._last_restart < STALE_RESTART_PAUSE_SECONDS
        )
        if recently:
            return
        logger.warning(
            "host %s: tunnel stale (ssh answers, Agent-Orc does not through it), restarting",
            self.name,
        )
        self._last_restart = now
        self.restart.set()

    async def outbox(self, after: int | None) -> tuple[int, list[dict[str, Any]]]:
        """The agents' messages the machine left since `after` (a time of its clock), and the
        time to ask from next (see push.py)."""
        query = "" if after is None else f"?after={after}"
        check = aiohttp.ClientTimeout(total=ONLINE_CHECK_SECONDS)
        try:
            async with self.session().get(
                f"{UPSTREAM}api/push/outbox{query}", timeout=check
            ) as response:
                response.raise_for_status()
                answer = await response.json()
        except (aiohttp.ClientError, OSError, TimeoutError) as error:
            raise HostUnreachableError(self.name) from error
        return answer["after"], answer["messages"]

    async def get_json(self, path: str) -> Any:
        """What the machine's app answers to a GET, as JSON (an answer other than a success is an
        error)."""
        check = aiohttp.ClientTimeout(total=ONLINE_CHECK_SECONDS)
        try:
            async with self.session().get(f"{UPSTREAM}{path}", timeout=check) as response:
                response.raise_for_status()
                return await response.json()
        except (aiohttp.ClientError, OSError, TimeoutError) as error:
            raise HostUnreachableError(self.name) from error

    async def send(self, method: str, path: str, body: Any) -> None:
        """A change for the machine's app, as JSON (an answer other than a success is an error)."""
        check = aiohttp.ClientTimeout(total=ONLINE_CHECK_SECONDS)
        try:
            async with self.session().request(
                method, f"{UPSTREAM}{path}", json=body, timeout=check
            ) as response:
                response.raise_for_status()
        except (aiohttp.ClientError, OSError, TimeoutError) as error:
            raise HostUnreachableError(self.name) from error

    async def close(self) -> None:
        if self._session is not None:
            await self._session.close()


def _upstream_url(path: str, query: str) -> str:
    return f"{UPSTREAM}{path}" + (f"?{query}" if query else "")


def response_headers(headers: Iterable[tuple[str, str]]) -> dict[str, str]:
    """The upstream's answer headers that go on to the caller. Only an API is handed on (the other
    machine's, llama-swap's), which never redirects, so no address in them needs rewriting."""
    return {name: value for name, value in headers if name.lower() not in HOP_BY_HOP}


async def chunks(upstream: aiohttp.ClientResponse) -> AsyncGenerator[bytes]:
    """The upstream's answer as it arrives (the card gate streams with it as well). One that breaks
    off is logged and raises AnswerBrokeOffError: the machine went away, or its tunnel was ended."""
    try:
        async for chunk in upstream.content.iter_any():
            yield chunk
    except aiohttp.ClientError as error:
        logger.warning("answer to %s broke off: %s", upstream.url.path, error)
        raise AnswerBrokeOffError from error
    finally:
        upstream.close()


class CloseBrokenOffAnswers:
    """Middleware for an app that hands answers on with `chunks`: one that broke off ends here
    without its end being sent, so the server closes the connection and the caller sees an
    incomplete answer, not a short one. The app must have no `app.middleware("http")`: that
    sends the end all the same."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await self.app(scope, receive, send)
        except AnswerBrokeOffError:
            return  # logged where it broke off


def request_headers(request: Request) -> list[tuple[str, str]]:
    """The request's headers that go on to the upstream (the card gate uses them as well)."""
    return [(name, value) for name, value in request.headers.items() if name not in NOT_FORWARDED]


def _has_body(request: Request) -> bool:
    headers = request.headers
    return headers.get("content-length", "0") != "0" or "transfer-encoding" in headers


async def _body_of(request: Request) -> AsyncIterator[bytes]:
    async for chunk in request.stream():
        yield chunk


async def forward(request: Request, link: HostLink, path: str, stopping: asyncio.Event) -> Response:
    """The request for /hosts/<name>/<path> as the other machine's Agent-Orc answers it; its
    answer is streamed back, so live streams (server-sent events) arrive as they are sent, until
    this server stops."""
    headers = request_headers(request)
    # The body goes on as it arrives, so a large upload does not fill this machine's memory. A
    # length that is known goes along (without one the body is sent in chunks).
    length = request.headers.get("content-length")
    if length is not None:
        headers.append(("content-length", length))
    try:
        upstream = await link.session().request(
            request.method,
            _upstream_url(path, request.url.query),
            headers=headers,
            data=_body_of(request) if _has_body(request) else None,
            allow_redirects=False,
        )
    except (aiohttp.ClientError, OSError, TimeoutError) as error:
        raise HostUnreachableError(link.name) from error
    return StreamingResponse(
        until_stopped(chunks(upstream), stopping),
        status_code=upstream.status,
        headers=response_headers(upstream.headers.items()),
    )


def _close_code(code: int | None) -> int:
    return WS_CLOSE_UNREACHABLE if code is None or code in WS_CLOSE_RESERVED else code


async def forward_websocket(websocket: WebSocket, link: HostLink, path: str) -> None:
    """Joins the browser's WebSocket to the other machine's, message for message; when one ends
    the other is closed with the same code (the app tells a gone session from a restart by it)."""
    await websocket.accept()
    try:
        upstream = await link.session().ws_connect(
            _upstream_url(path, websocket.url.query), max_msg_size=0
        )
    except (aiohttp.ClientError, OSError, TimeoutError):
        await websocket.close(WS_CLOSE_UNREACHABLE)
        return

    async def to_upstream() -> None:
        while True:
            message = await websocket.receive()
            if message["type"] == "websocket.disconnect":
                return
            if message.get("text") is not None:
                await upstream.send_str(message["text"])
            elif message.get("bytes") is not None:
                await upstream.send_bytes(message["bytes"])

    async def to_client() -> None:
        async for message in upstream:
            if message.type == aiohttp.WSMsgType.TEXT:
                await websocket.send_text(message.data)
            elif message.type == aiohttp.WSMsgType.BINARY:
                await websocket.send_bytes(message.data)
            else:
                return

    tasks = [asyncio.create_task(to_upstream()), asyncio.create_task(to_client())]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        code = upstream.close_code
        await upstream.close()
        if websocket.client_state == WebSocketState.CONNECTED:
            await websocket.close(_close_code(code))
