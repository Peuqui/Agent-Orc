"""End-to-end tests of the HTTP API with a real tmux server and a throwaway home."""

import asyncio
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import aiohttp
import pytest
import uvicorn
import yaml
from aiohttp import web
from fastapi.testclient import TestClient
from starlette.testclient import WebSocketTestSession
from starlette.websockets import WebSocketDisconnect

from agent_orc import __version__
from agent_orc.api import BUILD_ID_FILE, BUILD_ID_HEADER, LEVELS_CACHE_SECONDS, create_app
from agent_orc.approvals import (
    Decision,
    close_request,
    open_request,
    open_requests,
    read_auto_yes_given,
    wait_for_decision,
)
from agent_orc.auth import new_credentials
from agent_orc.catalog import CatalogBackend, CatalogError, read_catalog
from agent_orc.config import (
    AgentProfile,
    Config,
    DictationConfig,
    HostConfig,
    PowerConfig,
    ServerConfig,
    WakeConfig,
    default_config_text,
    parse_config,
)
from agent_orc.context import begin_compaction, end_compaction, store_activity, store_status
from agent_orc.effort import agent_settings_file, write_agent_settings
from agent_orc.events import ChangeNotifier
from agent_orc.gpu_orc_client import GpuOrcError, Hold, TrafficLight
from agent_orc.handover import (
    HandoverSwitches,
    read_interrupts,
    read_state,
    take_resume_request,
    write_handover_switches,
    write_state,
)
from agent_orc.history import claude_project_dir
from agent_orc.hosts import HostLink
from agent_orc.listen import prepare_socket
from agent_orc.power import PowerAction, machine_commands
from agent_orc.push import agent_message, deliver
from agent_orc.schedule import mark_limited, read_scheduled
from agent_orc.sessions import SESSION_ENV, SessionManager
from agent_orc.state import state_dir
from agent_orc.terminal import WS_CLOSE_SERVICE_RESTART, attach_environment
from agent_orc.wake import magic_packet
from tests.conftest import Device, FakeClock, FakePushService, FakeStt
from tests.screens import NO_SUBAGENTS_SCREEN, SUBAGENTS_SCREEN
from tests.test_card_gate import free_port

PASSWORD = "richtig-langes-passwort"


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    (home / "projects").mkdir(parents=True)
    (home / "private").mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    monkeypatch.delenv("XDG_STATE_HOME", raising=False)
    return home


# Asks for a confirmation after "/model ...", as Claude does for a conversation with content.
SWAPPER_SCRIPT = (
    'echo "{start}"; while read line; do case "$line" in '
    '/model*) echo "Switch model?"; read answer; echo "confirmed";; esac; done'
)


# Draws the list of running subagents, waits for a line, and draws the screen anew without them.
LISTER_SCRIPT = (
    f"cat <<'EOF'\n{SUBAGENTS_SCREEN}\nEOF\n"
    f"read line; printf '\\033[H\\033[2J'; cat <<'EOF'\n{NO_SUBAGENTS_SCREEN}\nEOF\n"
    "exec cat"
)


@pytest.fixture
def config(home: Path, socket_name: str) -> Config:
    raw: dict[str, Any] = yaml.safe_load(default_config_text())
    subagents_line = raw["agents"]["claude"]["subagents_line"]
    raw["server"]["cookie_secure"] = False  # TestClient talks plain HTTP
    raw["files"]["base_dir"] = str(home / "projects")
    raw["tmux"]["socket_name"] = socket_name
    raw["agents"] = {
        "sleeper": {
            "label": "Sleeper",
            "start": ["sleep", "60"],
            "resume": ["sleep", "61"],
            "settings": {},
            "effort": {
                "levels": ["low", "high"],
                "default": "low",
                "ultracode": True,
            },
            "permission": {
                "modes": ["default", "plan"],
                "default": "default",
            },
        },
        # Switches its reasoning in place, like Claude with /effort.
        "switcher": {
            "label": "Switcher",
            "start": ["sleep", "60"],
            "resume": ["sleep", "61"],
            "settings": {},
            "effort": {
                "levels": ["low", "high"],
                "default": "low",
                "ultracode": True,
                "live": {
                    "command": "/effort {level}",
                    "ultracode_command": "/effort ultracode {state}",
                    "protected_file": str(home / "user-settings.json"),
                },
            },
        },
        "talker": {
            "label": "Talker",
            "start": ["sleep", "60"],
            "resume": ["sleep", "61"],
            "conversations": {
                "source": "claude",
                "resume": ["sh", "-c", "echo resumed {conversation}; sleep 60"],
            },
        },
        # Two models with different levels: "wide" takes low/high/max, "narrow" low/medium only.
        "narrow": {
            "label": "Narrow",
            "models": ["printf", "wide\\nnarrow\\n"],
            "start": ["sh", "-c", "echo started {model}; exec cat"],
            "resume": ["sh", "-c", "echo resumed {model}; exec cat"],
            "settings": {},
            "effort": {
                "levels": ["low", "medium", "high", "max"],
                "default": "high",
                "levels_command": [
                    "sh",
                    "-c",
                    "[ {model} = wide ] && echo low high max || echo low medium",
                ],
            },
        },
        # Keeps its conversations where "talker" does: switching between them resumes.
        "talker_too": {
            "label": "Talker too",
            "start": ["sleep", "63"],
            "resume": ["sleep", "62"],
            "conversations": {"source": "claude", "resume": ["sleep", "64"]},
        },
        # Offers models, "thinker" with a note: it takes two levels, "plain" none (lclaude --levels)
        "chooser": {
            "label": "Chooser",
            "hint": "Stop the other model first.",
            "models": ["printf", "thinker\\tfree until Friday\\nplain\\n"],
            "start": ["sh", "-c", 'echo "started {model} [$ORC_EFFORT]"; exec cat'],
            "resume": ["sh", "-c", 'echo "resumed {model} [$ORC_EFFORT]"; exec cat'],
            "env": {"ORC_EFFORT": "{effort}"},
            "settings": {},
            "effort": {
                "levels": ["low", "medium", "high"],
                "default": "medium",
                "levels_command": ["sh", "-c", "[ {model} = thinker ] && echo low high || true"],
            },
        },
        # Like "chooser", but switches its model in place, like Claude with /model.
        "swapper": {
            "label": "Swapper",
            "models": ["printf", "thinker\\nplain\\n"],
            "start": ["sh", "-c", SWAPPER_SCRIPT.replace("{start}", "started {model}")],
            "resume": ["sh", "-c", 'echo "resumed {model}"; exec cat'],
            "settings": {},
            "clear_command": "/clear",
            "compact_command": "/compact",
            "effort": {
                "levels": ["low", "high"],
                "default": "low",
                "live": {
                    "command": "/effort {level}",
                    "ultracode_command": "/effort ultracode {state}",
                    "protected_file": str(home / "user-settings.json"),
                },
            },
            "model_live": {
                "command": "/model {model}",
                "confirm": "Switch model?",
                "protected_file": str(home / "user-settings.json"),
            },
        },
        # Shows its name and the suffix it got in its environment ("none" for a folder's first).
        "named": {
            "label": "Named",
            "start": ["sh", "-c", 'echo "named {name} [${ORC_SUFFIX-none}]"; exec cat'],
            "resume": ["true"],
            "env": {"ORC_SUFFIX": "{suffix}"},
        },
        # Shows what Claude Code shows with two subagents running; after a line of input, with none.
        "lister": {
            "label": "Lister",
            "start": ["sh", "-c", LISTER_SCRIPT],
            "resume": ["true"],
            "subagents_line": subagents_line,
        },
        "shell": {
            "label": "Shell",
            "start": ["sh", "-c", "echo READY; exec cat"],
            "resume": ["true"],
            "terminal": True,
            "keep_warm": {"prompt": "Keep-alive: one word.", "lead_minutes": 5},
        },
    }
    return Config.model_validate(raw)


@pytest.fixture
def anonymous(config: Config, clock: FakeClock) -> TestClient:
    return TestClient(create_app(config, new_credentials(PASSWORD), static_dir=None, clock=clock))


@pytest.fixture
def client(anonymous: TestClient) -> TestClient:
    assert anonymous.post("/api/login", json={"password": PASSWORD}).status_code == 204
    return anonymous


def test_everything_requires_login(anonymous: TestClient) -> None:
    for method, url in [
        ("GET", "/api/me"),
        ("GET", "/api/sessions"),
        ("DELETE", "/api/sessions/x/undelivered/y"),
        ("GET", "/api/files?path=/"),
        ("GET", "/api/trash"),
        ("DELETE", "/api/trash"),
        ("GET", "/api/conversations/all"),
        ("POST", "/api/conversations/delete"),
    ]:
        assert anonymous.request(method, url).status_code == 401, url


def test_login_cookie_is_http_only_and_strict(anonymous: TestClient) -> None:
    response = anonymous.post("/api/login", json={"password": PASSWORD})
    cookie = response.headers["set-cookie"].lower()
    assert "httponly" in cookie
    assert "samesite=strict" in cookie
    assert anonymous.get("/api/me").json() == {"authenticated": True, "version": __version__}


def test_logout(client: TestClient) -> None:
    client.post("/api/logout")
    assert client.get("/api/me").status_code == 401


def test_lockout_after_failed_logins(anonymous: TestClient, clock: FakeClock) -> None:
    for _ in range(5):
        assert anonymous.post("/api/login", json={"password": "wrong"}).status_code == 401
    locked = anonymous.post("/api/login", json={"password": PASSWORD})
    assert locked.status_code == 429
    assert int(locked.headers["retry-after"]) > 0
    clock.advance(15 * 60 + 1)
    assert anonymous.post("/api/login", json={"password": PASSWORD}).status_code == 204


def test_session_expires(client: TestClient, clock: FakeClock) -> None:
    clock.advance(31 * 86400)
    assert client.get("/api/me").status_code == 401


def test_folder_session_and_trash_flow(client: TestClient, home: Path) -> None:
    projects = home / "projects"
    created = client.post("/api/files/folder", json={"parent": str(projects), "name": "demo"})
    assert created.status_code == 200
    demo = Path(created.json()["path"])
    assert demo == projects / "demo"

    start = {
        "profile": "sleeper",
        "path": str(demo),
        "resume": False,
        "effort": None,
        "ultracode": False,
        "conversation": None,
    }
    session = client.post("/api/sessions", json=start)
    assert session.status_code == 200
    assert session.json()["running"] is True
    assert [s["path"] for s in client.get("/api/sessions").json()] == [str(demo)]

    # A folder with a running agent can neither be trashed nor renamed.
    assert client.post("/api/files/trash", json={"path": str(demo)}).status_code == 409
    rename = client.post("/api/files/rename", json={"path": str(demo), "new_name": "x"})
    assert rename.status_code == 409

    assert client.delete(f"/api/sessions/{session.json()['id']}").status_code == 204
    trashed = client.post("/api/files/trash", json={"path": str(demo)})
    assert trashed.status_code == 200
    assert not demo.exists()

    entries = client.get("/api/trash").json()
    assert [entry["original_path"] for entry in entries] == [str(demo)]
    restored = client.post("/api/trash/restore", json={"id": entries[0]["id"]})
    assert restored.status_code == 200
    assert demo.is_dir()


def test_second_agent_in_same_folder_is_refused(client: TestClient, home: Path) -> None:
    body = {
        "profile": "sleeper",
        "path": str(home / "projects"),
        "resume": False,
        "effort": None,
        "ultracode": False,
        "conversation": None,
    }
    assert client.post("/api/sessions", json=body).status_code == 200
    assert client.post("/api/sessions", json=body).status_code == 409


def test_unknown_profile_and_missing_folder(client: TestClient, home: Path) -> None:
    base = {
        "path": str(home / "projects"),
        "resume": False,
        "effort": None,
        "ultracode": False,
        "conversation": None,
    }
    unknown = {**base, "profile": "nope"}
    assert client.post("/api/sessions", json=unknown).status_code == 404
    missing = {**base, "profile": "sleeper", "path": str(home / "projects" / "missing")}
    assert client.post("/api/sessions", json=missing).status_code == 400


def test_base_dir_and_home_cannot_be_trashed(client: TestClient, home: Path) -> None:
    assert client.post("/api/files/trash", json={"path": str(home / "projects")}).status_code == 403


def test_outside_scope_until_unlocked(client: TestClient, home: Path, clock: FakeClock) -> None:
    private = str(home / "private")
    assert client.get("/api/files", params={"path": private}).status_code == 403

    assert client.post("/api/scope/unlock", json={"password": "wrong"}).status_code == 401
    unlocked = client.post("/api/scope/unlock", json={"password": PASSWORD})
    assert unlocked.json()["root"] == str(home)
    assert unlocked.json()["unlock_minutes"] == 10
    assert client.get("/api/files", params={"path": private}).status_code == 200

    clock.advance(10 * 60 + 1)
    assert client.get("/api/files", params={"path": private}).status_code == 403


def test_the_base_directory_is_set_in_the_app_and_kept(
    client: TestClient, home: Path, config: Config, clock: FakeClock
) -> None:
    assert client.get("/api/scope").json()["password_required"] is True
    new = {"path": str(home / "private"), "password": PASSWORD}
    assert client.put("/api/scope/base-dir", json={**new, "password": "wrong"}).status_code == 401
    # No folder, or none in the home directory, cannot be it.
    assert (
        client.put("/api/scope/base-dir", json={**new, "path": str(home / "none")}).status_code
        == 422
    )
    assert client.put("/api/scope/base-dir", json={**new, "path": "/etc"}).status_code == 422
    assert client.get("/api/scope").json()["base_dir"] == str(home / "projects")

    changed = client.put("/api/scope/base-dir", json=new).json()
    assert changed["base_dir"] == str(home / "private")
    assert client.get("/api/files", params={"path": str(home / "projects")}).status_code == 403

    # A restart reads it from the state, not from the config.
    restarted = TestClient(
        create_app(config, new_credentials(PASSWORD), static_dir=None, clock=clock)
    )
    restarted.post("/api/login", json={"password": PASSWORD})
    assert restarted.get("/api/scope").json()["base_dir"] == str(home / "private")


def test_on_a_socket_the_base_directory_needs_no_password(trusted: TestClient, home: Path) -> None:
    assert trusted.get("/api/scope").json()["password_required"] is False
    changed = trusted.put(
        "/api/scope/base-dir", json={"path": str(home / "private"), "password": ""}
    )
    assert changed.json()["base_dir"] == str(home / "private")


def test_restore_outside_scope_needs_unlock(client: TestClient, home: Path) -> None:
    client.post("/api/scope/unlock", json={"password": PASSWORD})
    (home / "private" / "note.txt").write_text("x")
    client.post("/api/files/trash", json={"path": str(home / "private" / "note.txt")})
    client.post("/api/scope/lock")
    entry_id = client.get("/api/trash").json()[0]["id"]
    assert client.post("/api/trash/restore", json={"id": entry_id}).status_code == 403


def test_editor_roundtrip_with_conflict(client: TestClient, home: Path) -> None:
    path = str(home / "projects" / "notes.md")
    created = client.put(
        "/api/files/content", json={"path": path, "content": "eins", "expected_version": None}
    )
    assert created.status_code == 200
    loaded = client.get("/api/files/content", params={"path": path}).json()
    assert loaded["content"] == "eins"
    # A string: a nanosecond timestamp would lose precision as a JavaScript number.
    assert isinstance(loaded["version"], str)

    stale = str(int(loaded["version"]) - 1)
    conflict = client.put(
        "/api/files/content", json={"path": path, "content": "zwei", "expected_version": stale}
    )
    assert conflict.status_code == 409
    assert conflict.json()["error"] == "FileConflictError"

    saved = client.put(
        "/api/files/content",
        json={"path": path, "content": "zwei", "expected_version": loaded["version"]},
    )
    assert saved.status_code == 200
    assert Path(path).read_text() == "zwei"


def test_list_files_and_invalid_name(client: TestClient, home: Path) -> None:
    (home / "projects" / "a.txt").write_text("x")
    listing = client.get("/api/files", params={"path": str(home / "projects")}).json()
    assert [entry["name"] for entry in listing] == ["a.txt"]
    bad = client.post("/api/files/folder", json={"parent": str(home / "projects"), "name": "../x"})
    assert bad.status_code == 422


def test_a_file_is_uploaded_and_a_taken_name_gets_a_number(client: TestClient, home: Path) -> None:
    folder = home / "projects"
    params = {"folder": str(folder), "name": "Aufnahme 1.wav"}
    first = client.post("/api/files/upload", params=params, content=b"eins")
    second = client.post("/api/files/upload", params=params, content=b"zwei")
    assert first.status_code == second.status_code == 200
    # The name stays as it is; the second one does not overwrite the first.
    assert Path(first.json()["path"]) == folder / "Aufnahme 1.wav"
    assert Path(second.json()["path"]) == folder / "Aufnahme 1-2.wav"
    assert (folder / "Aufnahme 1.wav").read_bytes() == b"eins"
    assert (folder / "Aufnahme 1-2.wav").read_bytes() == b"zwei"
    # A path in the name does not leave the folder.
    sneaky = client.post(
        "/api/files/upload", params={"folder": str(folder), "name": "../../x.txt"}, content=b"x"
    )
    assert Path(sneaky.json()["path"]) == folder / "x.txt"
    # Without the login it is refused (a client of its own: this one's cookie is the login).
    stranger = TestClient(client.app)
    assert stranger.post("/api/files/upload", params=params, content=b"x").status_code == 401


def test_an_upload_goes_through_the_other_machines_app_without_being_held(
    mini: TestClient, home: Path
) -> None:
    folder = home / "projects"

    def chunks() -> Iterator[bytes]:
        # No length is known: the body is handed on in chunks.
        for number in range(8):
            yield bytes([number]) * 100_000

    params = {"folder": str(folder), "name": ".env local"}
    unknown_length = mini.post("/hosts/Aragon/api/files/upload", params=params, content=chunks())
    known_length = mini.post("/hosts/Aragon/api/files/upload", params=params, content=b"x" * 5)
    assert unknown_length.status_code == known_length.status_code == 200
    assert Path(unknown_length.json()["path"]) == folder / ".env local"
    assert (folder / ".env local").stat().st_size == 800_000
    assert (folder / ".env local-2").read_bytes() == b"x" * 5


def test_a_dropped_folder_keeps_its_structure(
    client: TestClient, home: Path, tmp_path: Path
) -> None:
    folder = home / "projects"
    params = {"folder": str(folder), "name": "main.py", "subfolder": "proj/src/app"}
    stored = client.post("/api/files/upload", params=params, content=b"print()")
    assert Path(stored.json()["path"]) == folder / "proj" / "src" / "app" / "main.py"
    assert (folder / "proj" / "src" / "app" / "main.py").read_bytes() == b"print()"
    # Into the same folder again: the file gets a number, the folder is not replaced.
    again = client.post("/api/files/upload", params=params, content=b"neu")
    assert Path(again.json()["path"]).name == "main-2.py"
    # Neither ".." nor a link that leads out of the scope.
    up = {"folder": str(folder), "name": "x", "subfolder": "proj/../.."}
    assert client.post("/api/files/upload", params=up, content=b"x").status_code == 422
    (folder / "link").symlink_to(tmp_path)
    out = {"folder": str(folder), "name": "x", "subfolder": "link"}
    assert client.post("/api/files/upload", params=out, content=b"x").status_code == 403
    assert not (tmp_path / "x").exists()


def test_umlauts_and_spaces_in_an_uploaded_name_stay(client: TestClient, home: Path) -> None:
    folder = home / "projects"
    for name in ("Erzählerin.mp3", "Ärger Übung ß.mp3"):
        stored = client.post(
            "/api/files/upload", params={"folder": str(folder), "name": name}, content=b"x"
        )
        assert Path(stored.json()["path"]).name == name
        assert (folder / name).read_bytes() == b"x"


def test_files_are_moved_and_copied_into_a_folder(client: TestClient, home: Path) -> None:
    projects = home / "projects"
    (projects / "ziel").mkdir()
    (projects / "a.txt").write_text("a")
    (projects / "b.txt").write_text("b")
    moved = client.post(
        "/api/files/transfer",
        json={"paths": [str(projects / "a.txt")], "folder": str(projects / "ziel")},
    )
    assert moved.json() == {"paths": [str(projects / "ziel" / "a.txt")]}
    assert not (projects / "a.txt").exists()
    copied = client.post(
        "/api/files/transfer",
        json={
            "paths": [str(projects / "b.txt")],
            "folder": str(projects / "ziel"),
            "as_copy": True,
        },
    )
    assert copied.status_code == 200
    assert (projects / "b.txt").exists() and (projects / "ziel" / "b.txt").exists()
    # A folder into itself, and into a file, are refused.
    inside = client.post(
        "/api/files/transfer",
        json={"paths": [str(projects / "ziel")], "folder": str(projects / "ziel")},
    )
    assert inside.status_code == 422
    not_a_folder = client.post(
        "/api/files/transfer",
        json={"paths": [str(projects / "b.txt")], "folder": str(projects / "b.txt")},
    )
    assert not_a_folder.status_code == 400


def test_the_base_folder_and_what_is_outside_the_scope_are_not_moved(
    client: TestClient, home: Path
) -> None:
    (home / "projects" / "ziel").mkdir()
    base = client.post(
        "/api/files/transfer",
        json={"paths": [str(home / "projects")], "folder": str(home / "projects" / "ziel")},
    )
    assert base.status_code == 403
    outside = client.post(
        "/api/files/transfer",
        json={"paths": [str(home / "elsewhere.txt")], "folder": str(home / "projects" / "ziel")},
    )
    assert outside.status_code == 403


def test_a_folder_with_a_running_agent_is_not_moved_but_may_be_copied(
    client: TestClient, home: Path
) -> None:
    (home / "projects" / "ziel").mkdir()
    agent_folder = home / "projects" / "agent"
    agent_folder.mkdir()
    start_in(client, agent_folder, "sleeper")
    request = {"paths": [str(agent_folder)], "folder": str(home / "projects" / "ziel")}
    assert client.post("/api/files/transfer", json=request).status_code == 409
    copied = client.post("/api/files/transfer", json={**request, "as_copy": True})
    assert copied.status_code == 200
    assert agent_folder.exists()


def test_an_empty_folder_is_made_with_the_ones_on_the_way(
    client: TestClient, home: Path, tmp_path: Path
) -> None:
    folder = home / "projects"
    made = client.post(
        "/api/files/directory", json={"folder": str(folder), "subfolder": "proj/src/leer"}
    )
    assert made.status_code == 200
    assert (folder / "proj" / "src" / "leer").is_dir()
    # Again, with a file in it: nothing is touched.
    (folder / "proj" / "src" / "leer" / "a.txt").write_text("x")
    again = client.post(
        "/api/files/directory", json={"folder": str(folder), "subfolder": "proj/src/leer"}
    )
    assert again.status_code == 200
    assert (folder / "proj" / "src" / "leer" / "a.txt").read_text() == "x"
    up = {"folder": str(folder), "subfolder": "proj/../.."}
    assert client.post("/api/files/directory", json=up).status_code == 422
    (folder / "link").symlink_to(tmp_path)
    out = {"folder": str(folder), "subfolder": "link/neu"}
    assert client.post("/api/files/directory", json=out).status_code == 403
    assert not (tmp_path / "neu").exists()


def test_an_upload_needs_a_folder_in_scope(client: TestClient, home: Path) -> None:
    outside = client.post(
        "/api/files/upload", params={"folder": str(home), "name": "a.txt"}, content=b"x"
    )
    assert outside.status_code == 403
    (home / "projects" / "a.txt").write_text("x")
    not_a_folder = client.post(
        "/api/files/upload",
        params={"folder": str(home / "projects" / "a.txt"), "name": "b.txt"},
        content=b"x",
    )
    assert not_a_folder.status_code == 400


def test_folders_and_files_may_have_spaces_and_umlauts(client: TestClient, home: Path) -> None:
    projects = home / "projects"
    created = client.post(
        "/api/files/folder", json={"parent": str(projects), "name": "Mein Ärger-Projekt"}
    )
    assert created.status_code == 200
    assert (projects / "Mein Ärger-Projekt").is_dir()
    (projects / "a.txt").write_text("x")
    renamed = client.post(
        "/api/files/rename", json={"path": str(projects / "a.txt"), "new_name": "Übung 1 (neu).txt"}
    )
    assert Path(renamed.json()["path"]) == projects / "Übung 1 (neu).txt"
    refused = client.post(
        "/api/files/rename", json={"path": str(projects / "Übung 1 (neu).txt"), "new_name": "a/b"}
    )
    assert refused.status_code == 422


def test_empty_trash(client: TestClient, home: Path) -> None:
    (home / "projects" / "a.txt").write_text("x")
    client.post("/api/files/trash", json={"path": str(home / "projects" / "a.txt")})
    assert client.delete("/api/trash").status_code == 204
    assert client.get("/api/trash").json() == []


def test_serves_pwa_next_to_api(config: Config, clock: FakeClock, tmp_path: Path) -> None:
    static = tmp_path / "static"
    static.mkdir()
    (static / "index.html").write_text("<title>Agent-Orc</title>")
    (static / BUILD_ID_FILE).write_text("build-1")
    app = create_app(config, new_credentials(PASSWORD), static_dir=static, clock=clock)
    client = TestClient(app)
    page = client.get("/")
    assert "Agent-Orc" in page.text
    assert page.headers[BUILD_ID_HEADER] == "build-1"
    # Asked for anew each time, so no page of an older version starts from the cache.
    assert page.headers["Cache-Control"] == "no-cache"
    assert client.get("/", headers={"If-None-Match": page.headers["ETag"]}).status_code == 304
    me = client.get("/api/me")
    assert me.status_code == 401
    # Also on API answers, which an open app keeps polling.
    assert me.headers[BUILD_ID_HEADER] == "build-1"
    # An update replaced the files while the server kept running.
    (static / BUILD_ID_FILE).write_text("build-2")
    assert client.get("/api/me").headers[BUILD_ID_HEADER] == "build-2"


START_PAGE = (
    '<title>Agent-Orc</title><script type="module" crossorigin src="./assets/index-1.js"></script>'
    '<link rel="stylesheet" crossorigin href="./assets/index-1.css">'
)


def test_a_start_page_without_its_scripts_asks_the_browser_to_try_again(
    config: Config, clock: FakeClock, tmp_path: Path
) -> None:
    static = tmp_path / "static"
    (static / "assets").mkdir(parents=True)
    (static / BUILD_ID_FILE).write_text("build-1")
    client = TestClient(
        create_app(config, new_credentials(PASSWORD), static_dir=static, clock=clock)
    )

    # A version being installed: the files are there one after the other.
    for stage in ("nothing", "page only", "page and script"):
        if stage != "nothing":
            (static / "index.html").write_text(START_PAGE)
        if stage == "page and script":
            (static / "assets" / "index-1.js").write_text("//")
        for url in ("/", "/index.html"):
            answer = client.get(url)
            assert answer.status_code == 503, (stage, url)
            assert answer.headers["Retry-After"] == "2"
            assert answer.headers["Cache-Control"] == "no-store"
            # It reloads by itself (not by a meta refresh, which Chrome ignores after a reload).
            assert "location.reload()" in answer.text
        assert client.get("/assets/index-1.css").status_code == 404

    (static / "assets" / "index-1.css").write_text("/**/")
    done = client.get("/")
    assert done.status_code == 200 and "Agent-Orc" in done.text
    assert client.get("/index.html").status_code == 200


def test_the_start_page_of_another_machine_waits_for_the_installation_too(
    config: Config, clock: FakeClock, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("agent_orc.api.keep_tunnel_open", idle_tunnel)
    static = tmp_path / "pwa"
    (static / "assets").mkdir(parents=True)
    (static / "index.html").write_text(START_PAGE)
    (static / BUILD_ID_FILE).write_text("this-build")
    hosts = {"Aragon": HostConfig(ssh=[["nowhere"]], socket="unused")}
    app = create_app(
        config.model_copy(update={"hosts": hosts}),
        new_credentials(PASSWORD),
        static_dir=static,
        clock=clock,
    )
    with TestClient(app) as client:
        assert client.post("/api/login", json={"password": PASSWORD}).status_code == 204
        assert client.get("/hosts/Aragon/").status_code == 503
        (static / "assets" / "index-1.js").write_text("//")
        (static / "assets" / "index-1.css").write_text("/**/")
        assert client.get("/hosts/Aragon/").status_code == 200


def test_answers_go_on_while_the_build_id_is_gone_for_a_moment(
    config: Config, clock: FakeClock, tmp_path: Path
) -> None:
    static = tmp_path / "static"
    static.mkdir()
    (static / "index.html").write_text("<title>Agent-Orc</title>")
    (static / BUILD_ID_FILE).write_text("build-1")
    client = TestClient(
        create_app(config, new_credentials(PASSWORD), static_dir=static, clock=clock)
    )
    # An update is replacing the files: no id to send for a moment, but no error either.
    (static / BUILD_ID_FILE).unlink()
    answer = client.get("/api/me")
    assert answer.status_code == 401 and BUILD_ID_HEADER not in answer.headers
    (static / BUILD_ID_FILE).write_text("build-2")
    assert client.get("/api/me").headers[BUILD_ID_HEADER] == "build-2"


@pytest.fixture
def trusted(config: Config, home: Path, clock: FakeClock) -> TestClient:
    """The server on a socket: nobody logs in."""
    on_socket = config.model_copy(update={"server": ServerConfig(socket=home / "run" / "orc.sock")})
    return TestClient(create_app(on_socket, None, static_dir=None, clock=clock))


def test_on_a_socket_nothing_asks_for_a_login(trusted: TestClient, home: Path) -> None:
    assert trusted.get("/api/me").json() == {"authenticated": True, "version": __version__}
    assert trusted.get("/api/sessions").status_code == 200
    assert trusted.post("/api/login", json={"password": "x"}).status_code == 404
    # Unlocking the files outside the project folder needs no password either.
    assert trusted.post("/api/scope/unlock", json={"password": ""}).status_code == 200


def test_a_socket_and_a_login_belong_together(config: Config, home: Path) -> None:
    on_socket = config.model_copy(update={"server": ServerConfig(socket=home / "orc.sock")})
    with pytest.raises(ValueError, match="exactly when"):
        create_app(on_socket, new_credentials(PASSWORD), static_dir=None)
    with pytest.raises(ValueError, match="exactly when"):
        create_app(config, None, static_dir=None)


ORIGIN = {"origin": "http://testserver"}
MAX_TERMINAL_FRAMES = 500


def start_shell(client: TestClient, folder: Path, workspace: str | None = None) -> str:
    folder.mkdir(exist_ok=True)
    body = {
        "profile": "shell",
        "path": str(folder),
        "resume": False,
        "effort": None,
        "ultracode": False,
        "conversation": None,
        "workspace": workspace,
    }
    session_id: str = client.post("/api/sessions", json=body).json()["id"]
    return session_id


def read_until(terminal: WebSocketTestSession, text: str) -> str:
    received = ""
    for _ in range(MAX_TERMINAL_FRAMES):
        received += terminal.receive_bytes().decode(errors="replace")
        if text in received:
            return received
    raise AssertionError(f"{text!r} not seen in terminal output")


START_COLS = 90
START_ROWS = 25


def terminal_url(session_id: str) -> str:
    return f"/api/sessions/{session_id}/terminal?cols={START_COLS}&rows={START_ROWS}"


def refused_code(client: TestClient, session_id: str, headers: dict[str, str]) -> int:
    url = terminal_url(session_id)
    connect = client.websocket_connect(url, headers=headers)
    with pytest.raises(WebSocketDisconnect) as refused, connect:
        pass
    code: int = refused.value.code
    return code


def test_terminal_refuses_anonymous_foreign_origin_and_unknown_session(
    anonymous: TestClient, home: Path
) -> None:
    assert refused_code(anonymous, "x", ORIGIN) == 4401
    anonymous.post("/api/login", json={"password": PASSWORD})
    session_id = start_shell(anonymous, home / "projects")
    assert refused_code(anonymous, session_id, {"origin": "https://evil.example"}) == 4403
    assert refused_code(anonymous, "unknown", ORIGIN) == 4404


def tmux_client_size(socket_name: str) -> str:
    return subprocess.run(
        ["tmux", "-L", socket_name, "list-clients", "-F", "#{client_width}x#{client_height}"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()  # fmt: skip


def end_from_the_server(terminal: WebSocketTestSession, socket_name: str) -> int:
    """Ends the open terminal the way a restart of Agent-Orc does (the tmux client goes while its
    session lives on) and returns the close code the browser gets.

    A test that simply leaves its `with` cancels the app at once, while it still winds the tmux
    client down, and now and then that cancellation comes out as a CancelledError of the test.
    Once the server has ended the terminal itself, there is nothing left to cancel."""
    client_pid = subprocess.run(
        ["tmux", "-L", socket_name, "list-clients", "-F", "#{client_pid}"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()  # fmt: skip
    os.kill(int(client_pid), signal.SIGTERM)
    with pytest.raises(WebSocketDisconnect) as closed:
        for _ in range(MAX_TERMINAL_FRAMES):
            terminal.receive_bytes()
    code: int = closed.value.code
    return code


def test_terminal_roundtrip_resize_and_detach(
    client: TestClient, home: Path, socket_name: str
) -> None:
    session_id = start_shell(client, home / "projects")
    with client.websocket_connect(terminal_url(session_id), headers=ORIGIN) as term:
        read_until(term, "READY")
        # Attached at the size the browser sent along, before any resize message.
        assert tmux_client_size(socket_name) == f"{START_COLS}x{START_ROWS}"
        term.send_text(json.dumps({"type": "input", "data": "hallo-orc\r"}))
        read_until(term, "hallo-orc")

        term.send_text(json.dumps({"type": "resize", "cols": 101, "rows": 31}))
        # tmux redraws after the resize, so each received frame is a chance to re-check.
        for _ in range(MAX_TERMINAL_FRAMES):
            if tmux_client_size(socket_name) == "101x31":
                break
            term.receive_bytes()
        assert tmux_client_size(socket_name) == "101x31"
        # Ended by the server (the tmux client goes, the session lives on), see end_from_the_server.
        end_from_the_server(term, socket_name)

    # Closing the terminal only detaches: the agent keeps running.
    assert client.get("/api/sessions").json()[0]["running"] is True


def test_terminal_input_of_a_long_text_arrives_whole(
    client: TestClient, home: Path, socket_name: str
) -> None:
    session_id = start_shell(client, home / "projects")
    text = "".join(f"{number:04d}-" for number in range(120))
    with client.websocket_connect(terminal_url(session_id), headers=ORIGIN) as term:
        read_until(term, "READY")
        term.send_text(json.dumps({"type": "input", "data": text + "\r"}))
        # cat prints the line again once it is submitted: the echo and its output.
        for _ in range(50):
            if client.get(f"/api/sessions/{session_id}/text").json()["text"].count(text) == 2:
                break
            time.sleep(0.1)
        end_from_the_server(term, socket_name)
    assert client.get(f"/api/sessions/{session_id}/text").json()["text"].count(text) == 2


def test_tmux_client_does_not_inherit_tmux(monkeypatch: pytest.MonkeyPatch) -> None:
    # Started by hand in a tmux window, the server inherits TMUX; passed on, tmux may take the
    # attach for nesting and refuse it (depends on reused PTY numbers, so checked directly).
    monkeypatch.setenv("TMUX", "/tmp/tmux-1000/default,1234,0")
    environment = attach_environment()
    assert "TMUX" not in environment
    assert environment["TERM"] == "xterm-256color"


def test_terminal_closes_when_session_stops(client: TestClient, home: Path) -> None:
    session_id = start_shell(client, home / "projects")
    with client.websocket_connect(terminal_url(session_id), headers=ORIGIN) as term:
        read_until(term, "READY")
        client.delete(f"/api/sessions/{session_id}")
        with pytest.raises(WebSocketDisconnect) as closed:
            for _ in range(MAX_TERMINAL_FRAMES):
                term.receive_bytes()
    # A normal close: the browser offers to reconnect but does not try by itself.
    assert closed.value.code == 1000


def test_terminal_of_a_running_agent_asks_to_reconnect(
    client: TestClient, home: Path, socket_name: str
) -> None:
    session_id = start_shell(client, home / "projects")
    with client.websocket_connect(terminal_url(session_id), headers=ORIGIN) as term:
        read_until(term, "READY")
        closed = end_from_the_server(term, socket_name)
    assert closed == WS_CLOSE_SERVICE_RESTART
    assert client.get("/api/sessions").json()[0]["running"] is True


def test_sessions_report_model_and_context(
    client: TestClient, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(home / "state"))
    start = {
        "profile": "sleeper",
        "path": str(home / "projects"),
        "resume": False,
        "effort": None,
        "ultracode": False,
        "conversation": None,
    }
    session_id = client.post("/api/sessions", json=start).json()["id"]
    listed = client.get("/api/sessions").json()[0]
    assert listed["model"] is None and listed["context_tokens"] is None

    usage = {"input_tokens": 10, "cache_creation_input_tokens": 20, "cache_read_input_tokens": 300}
    status = {
        "model": {"display_name": "Opus 5.5 (1M context)"},
        "context_window": {"current_usage": usage, "used_percentage": 7},
    }
    store_status(session_id, status)
    listed = client.get("/api/sessions").json()[0]
    assert listed["model"] == "Opus 5.5 (1M context)"
    assert listed["context_tokens"] == 330
    assert listed["context_percent"] == 7


def test_agent_knows_its_session_id(client: TestClient, home: Path, socket_name: str) -> None:
    start = {
        "profile": "sleeper",
        "path": str(home / "projects"),
        "resume": False,
        "effort": None,
        "ultracode": False,
        "conversation": None,
    }
    session_id = client.post("/api/sessions", json=start).json()["id"]
    environment = subprocess.run(
        ["tmux", "-L", socket_name, "show-environment", "-t", f"={session_id}", SESSION_ENV],
        capture_output=True, text=True, check=True,
    ).stdout.strip()  # fmt: skip
    assert environment == f"{SESSION_ENV}={session_id}"


def test_agents_list_their_effort_levels(client: TestClient) -> None:
    agents = {agent["name"]: agent for agent in client.get("/api/agents").json()}
    assert agents["sleeper"]["effort_levels"] == ["low", "high"]
    assert agents["shell"]["effort_levels"] == []


def test_invalid_effort_is_rejected(client: TestClient, home: Path) -> None:
    body = {
        "profile": "sleeper",
        "path": str(home / "projects"),
        "resume": False,
        "effort": "max",
        "ultracode": False,
        "conversation": None,
    }
    response = client.post("/api/sessions", json=body)
    assert response.status_code == 422
    assert response.json()["error"] == "InvalidEffortError"


def test_effort_is_stored_for_each_agent(client: TestClient, home: Path) -> None:
    folder = home / "projects"
    folder_settings = folder / ".claude" / "settings.local.json"
    folder_settings.parent.mkdir()
    folder_settings.write_text(json.dumps({"effortLevel": "max", "ultracode": True}))
    query = {"profile": "sleeper", "path": str(folder)}
    # An agent without a level of its own shows the configured one.
    assert client.get("/api/effort", params=query).json() == {"effort": "low", "ultracode": False}

    start = {
        "profile": "sleeper",
        "path": str(folder),
        "resume": False,
        "effort": "high",
        "ultracode": False,
        "conversation": None,
    }
    first = client.post("/api/sessions", json=start).json()["id"]
    review = client.post("/api/sessions", json={**start, "effort": None, "suffix": "Review"}).json()
    # Each agent gets its own values, stated in full over the folder's older ones.
    assert agent_settings(first) == {
        "effortLevel": "high",
        "ultracode": False,
        "permissions": {"defaultMode": "default"},
    }
    assert agent_settings(review["id"])["effortLevel"] == "low"
    # Agent-Orc leaves the folder's own settings alone.
    assert json.loads(folder_settings.read_text()) == {"effortLevel": "max", "ultracode": True}
    assert client.get("/api/effort", params=query).json() == {"effort": "high", "ultracode": False}
    reviewer = {**query, "suffix": "Review"}
    assert client.get("/api/effort", params=reviewer).json() == {
        "effort": "low",
        "ultracode": False,
    }


def test_changing_effort_resumes_the_agent(
    client: TestClient, home: Path, socket_name: str
) -> None:
    folder = home / "projects"
    start = {
        "profile": "sleeper",
        "path": str(folder),
        "resume": False,
        "effort": None,
        "ultracode": False,
        "conversation": None,
    }
    session_id = client.post("/api/sessions", json=start).json()["id"]
    change = {"effort": "low", "ultracode": True, "immediately": False}
    with client.websocket_connect(terminal_url(session_id), headers=ORIGIN) as terminal:
        changed = client.post(f"/api/sessions/{session_id}/effort", json=change)
        # Restarted in its own session: the open terminal stays attached to the same id.
        assert tmux_client_size(socket_name) == f"{START_COLS}x{START_ROWS}"
        end_from_the_server(terminal, socket_name)
    # The agent never reported to be busy, so the change applies at once.
    assert changed.json() == {"applied": True}
    assert [s["id"] for s in client.get("/api/sessions").json()] == [session_id]
    # Resumed with the profile's resume command, still running like a real agent.
    command = subprocess.run(
        ["tmux", "-L", socket_name, "display-message", "-p", "-t", f"={session_id}:",
         "#{pane_start_command}"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()  # fmt: skip
    assert command == "sleep 61"
    assert agent_settings(session_id) == {
        "effortLevel": "low",
        "ultracode": True,
        "permissions": {"defaultMode": "default"},
    }
    assert client.get("/api/sessions").json()[0]["ultracode"] is True

    # There is no "agent's own default" any more: an agent with levels always has one.
    refused = client.post(
        f"/api/sessions/{session_id}/effort",
        json={"effort": None, "ultracode": False, "immediately": False},
    )
    assert refused.status_code == 422


def test_effort_for_agent_without_effort_setting(client: TestClient, home: Path) -> None:
    body = {
        "profile": "shell",
        "path": str(home / "projects"),
        "resume": False,
        "effort": "low",
        "ultracode": False,
        "conversation": None,
    }
    assert client.post("/api/sessions", json=body).status_code == 422
    assert not (home / "projects" / ".claude").exists()


def test_reasoning_switches_in_place_without_restart(
    client: TestClient, home: Path, socket_name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("agent_orc.effort.PROTECT_SECONDS", 0.3)
    start = {
        "profile": "switcher",
        "path": str(home / "projects"),
        "resume": False,
        "effort": None,
        "ultracode": False,
        "conversation": None,
    }
    session_id = client.post("/api/sessions", json=start).json()["id"]
    target = f"={session_id}:"

    def pane(field: str) -> str:
        return subprocess.run(
            ["tmux", "-L", socket_name, "display-message", "-p", "-t", target, field],
            capture_output=True, text=True, check=True,
        ).stdout.strip()  # fmt: skip

    process = pane("#{pane_pid}")
    url = f"/api/sessions/{session_id}/effort"
    store_activity(session_id, busy=True)
    # A busy agent waits for the end of its answer, even when asked to switch now.
    now = {"effort": "high", "ultracode": True, "immediately": True}
    assert client.post(url, json=now).json() == {"applied": False}
    store_activity(session_id, busy=False)
    assert client.post(url, json=now).json() == {"applied": True}
    # Typed into the running agent (the terminal echoes it), which keeps running.
    screen = subprocess.run(
        ["tmux", "-L", socket_name, "capture-pane", "-p", "-t", target],
        capture_output=True, text=True, check=True,
    ).stdout  # fmt: skip
    assert "/effort high" in screen
    assert "/effort ultracode on" in screen
    assert pane("#{pane_pid}") == process
    agents = {agent["name"]: agent for agent in client.get("/api/agents").json()}
    assert agents["switcher"]["effort_live"] is True
    assert agents["sleeper"]["effort_live"] is False
    assert agents["swapper"]["model_live"] is True
    assert agents["chooser"]["model_live"] is False


def test_effort_change_waits_for_a_busy_agent(
    client: TestClient, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(home / "state"))
    folder = home / "projects"
    start = {
        "profile": "sleeper",
        "path": str(folder),
        "resume": False,
        "effort": None,
        "ultracode": False,
        "conversation": None,
    }
    session_id = client.post("/api/sessions", json=start).json()["id"]
    store_activity(session_id, busy=True)
    url = f"/api/sessions/{session_id}/effort"

    assert client.post(
        url, json={"effort": "high", "ultracode": False, "immediately": False}
    ).json() == {"applied": False}
    listed = client.get("/api/sessions").json()[0]
    assert listed["busy"] is True
    assert (listed["effort_pending"], listed["pending_effort"]) == (True, "high")
    # Not applied yet: the agent keeps the level it started with.
    assert agent_settings(session_id)["effortLevel"] == "low"

    # A wrong level is refused right away, not only when the change would be applied.
    wrong = client.post(url, json={"effort": "ultra", "ultracode": False, "immediately": False})
    assert wrong.status_code == 422

    assert client.delete(url).status_code == 204
    assert client.get("/api/sessions").json()[0]["effort_pending"] is False

    # "Immediately" ignores the busy state on purpose.
    assert client.post(
        url, json={"effort": "high", "ultracode": False, "immediately": True}
    ).json() == {"applied": True}
    assert agent_settings(session_id) == {
        "effortLevel": "high",
        "ultracode": False,
        "permissions": {"defaultMode": "default"},
    }


def test_restart_resumes_a_busy_agent_with_its_waiting_effort(
    client: TestClient, home: Path, socket_name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(home / "state"))
    folder = home / "projects"
    start = {
        "profile": "sleeper",
        "path": str(folder),
        "resume": False,
        "effort": None,
        "ultracode": False,
        "conversation": None,
    }
    session_id = client.post("/api/sessions", json=start).json()["id"]
    store_activity(session_id, busy=True)
    change = {"effort": "high", "ultracode": False, "immediately": False}
    assert client.post(f"/api/sessions/{session_id}/effort", json=change).json() == {
        "applied": False
    }
    with client.websocket_connect(terminal_url(session_id), headers=ORIGIN) as terminal:
        restarted = client.post(f"/api/sessions/{session_id}/restart")
        # Restarted in its own session: the open terminal stays attached to the same id.
        assert tmux_client_size(socket_name) == f"{START_COLS}x{START_ROWS}"
        end_from_the_server(terminal, socket_name)
    assert restarted.json()["id"] == session_id
    command = subprocess.run(
        ["tmux", "-L", socket_name, "display-message", "-p", "-t", f"={session_id}:",
         "#{pane_start_command}"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()  # fmt: skip
    assert command == "sleep 61"
    listed = client.get("/api/sessions").json()[0]
    assert (listed["busy"], listed["effort_pending"]) == (False, False)
    assert agent_settings(session_id)["effortLevel"] == "high"

    assert client.post("/api/sessions/unknown/restart").status_code == 404


def test_restart_goes_on_with_the_agents_own_conversation(
    client: TestClient, home: Path, socket_name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(home / "state"))
    start = {
        "profile": "talker_too",
        "path": str(home / "projects"),
        "resume": False,
        "effort": None,
        "ultracode": False,
        "conversation": None,
    }
    session_id = client.post("/api/sessions", json=start).json()["id"]
    transcript = home / "conversation-0001.jsonl"
    transcript.write_text("{}\n")
    store_status(session_id, {"model": {"display_name": "M"}, "transcript_path": str(transcript)})
    client.post(f"/api/sessions/{session_id}/restart")
    command = subprocess.run(
        ["tmux", "-L", socket_name, "display-message", "-p", "-t", f"={session_id}:",
         "#{pane_start_command}"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()  # fmt: skip
    # Its own conversation by id (the profile's conversations.resume), not the folder's last.
    assert command == "sleep 64"


def test_pending_effort_applies_when_the_agent_is_done(
    config: Config, clock: FakeClock, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(home / "state"))
    monkeypatch.setattr("agent_orc.api.AGENT_CHECK_SECONDS", 0.1)
    folder = home / "projects"
    # The context manager runs the app's lifespan, i.e. the background watcher.
    with TestClient(
        create_app(config, new_credentials(PASSWORD), static_dir=None, clock=clock)
    ) as client:
        client.post("/api/login", json={"password": PASSWORD})
        start = {
            "profile": "sleeper",
            "path": str(folder),
            "resume": False,
            "effort": None,
            "ultracode": False,
            "conversation": None,
        }
        session_id = client.post("/api/sessions", json=start).json()["id"]
        store_activity(session_id, busy=True)
        url = f"/api/sessions/{session_id}/effort"
        client.post(url, json={"effort": "low", "ultracode": False, "immediately": False})
        time.sleep(0.5)
        assert client.get("/api/sessions").json()[0]["effort_pending"] is True

        store_activity(session_id, busy=False)
        for _ in range(30):
            if not client.get("/api/sessions").json()[0]["effort_pending"]:
                break
            time.sleep(0.1)
        assert client.get("/api/sessions").json()[0]["effort_pending"] is False
        assert agent_settings(session_id)["effortLevel"] == "low"


def test_resume_a_chosen_earlier_conversation(
    client: TestClient, home: Path, socket_name: str
) -> None:
    folder = home / "projects"
    conversation_id = "1b0c8f2e-0000-4000-8000-00000000abcd"
    transcripts = claude_project_dir(home, folder)
    transcripts.mkdir(parents=True)
    title = {"type": "ai-title", "aiTitle": "Lander bauen"}
    (transcripts / f"{conversation_id}.jsonl").write_text(json.dumps(title) + "\n")

    query = {"profile": "talker", "path": str(folder)}
    listed = client.get("/api/conversations", params=query).json()
    assert [(c["id"], c["title"]) for c in listed] == [(conversation_id, "Lander bauen")]
    assert client.get("/api/conversations", params={**query, "profile": "shell"}).json() == []

    base = {
        "profile": "talker",
        "path": str(folder),
        "resume": True,
        "effort": None,
        "ultracode": False,
        "conversation": None,
    }
    unknown = client.post("/api/sessions", json={**base, "conversation": "not-there"})
    assert unknown.status_code == 404

    started = client.post("/api/sessions", json={**base, "conversation": conversation_id})
    assert started.status_code == 200
    target = f"={started.json()['id']}:"
    for _ in range(50):
        pane = subprocess.run(
            ["tmux", "-L", socket_name, "capture-pane", "-p", "-t", target],
            capture_output=True, text=True, check=True,
        ).stdout  # fmt: skip
        if conversation_id in pane:
            break
        time.sleep(0.1)
    assert f"resumed {conversation_id}" in pane


def test_session_text_for_copying(client: TestClient, home: Path) -> None:
    session_id = start_shell(client, home / "projects")
    for _ in range(50):
        text = client.get(f"/api/sessions/{session_id}/text").json()["text"]
        if "READY" in text:
            break
        time.sleep(0.1)
    assert "READY" in text
    assert client.get("/api/sessions/unknown/text").status_code == 404


def test_dictation(config: Config, clock: FakeClock, fake_stt: FakeStt) -> None:
    dictation = DictationConfig(stt_url=fake_stt.url, language="de", timeout_seconds=5)
    app = create_app(
        config.model_copy(update={"dictation": dictation}),
        new_credentials(PASSWORD),
        static_dir=None,
        clock=clock,
    )
    client = TestClient(app)

    def dictate(device: str) -> Any:
        return client.post(
            f"/api/dictation?device={device}",
            content=b"opus",
            headers={"Content-Type": "audio/webm"},
        )

    assert dictate("cpu").status_code == 401
    client.post("/api/login", json={"password": PASSWORD})
    assert client.get("/api/dictation").json() == {
        "language": "de",
        "stt": True,
        "service": {
            "gpu": "whisper large-v3",
            "cpu": "parakeet int8",
            "gpu_loaded": False,
            "gpu_loaded_any": True,
            "cpu_loaded": True,
            "gpu_ttl_remaining_seconds": 1794,
        },
    }
    assert dictate("cpu").json() == {"text": "Hallo Welt", "device": "cpu"}
    assert dictate("auto").status_code == 200
    assert dictate("tpu").status_code == 422
    fake_stt.status = 503
    fake_stt.answer = {"error": "no GPU with enough VRAM"}
    full = dictate("cuda")
    assert full.status_code == 503
    assert full.json()["error"] == "GpuUnavailableError"


def test_quota_per_reporting_profile(
    config: Config, clock: FakeClock, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    reporting = config.agents["sleeper"].model_copy(update={"quota": "claude"})
    agents = {**config.agents, "sleeper": reporting}
    app = create_app(
        config.model_copy(update={"agents": agents}),
        new_credentials(PASSWORD),
        static_dir=None,
        clock=clock,
    )
    client = TestClient(app)
    client.post("/api/login", json={"password": PASSWORD})
    assert client.get("/api/quota").json() == [
        {"profile": "sleeper", "label": "Sleeper", "windows": {}}
    ]
    limits = {"seven_day": {"used_percentage": 39, "resets_at": 1791554400}}
    store_status("x-1", {"model": {"display_name": "M"}, "rate_limits": limits})
    assert client.get("/api/quota").json()[0]["windows"] == limits


def test_ultracode_only_for_agents_offering_it(client: TestClient, home: Path) -> None:
    agents = {agent["name"]: agent for agent in client.get("/api/agents").json()}
    assert (agents["sleeper"]["ultracode"], agents["talker"]["ultracode"]) == (True, False)
    start = {
        "profile": "talker",
        "path": str(home / "projects"),
        "resume": False,
        "effort": None,
        "ultracode": True,
        "conversation": None,
    }
    refused = client.post("/api/sessions", json=start)
    assert refused.status_code == 422
    assert refused.json()["error"] == "InvalidEffortError"


def test_permission_mode_is_stored_for_the_agent(client: TestClient, home: Path) -> None:
    body = {
        "profile": "sleeper",
        "path": str(home / "projects"),
        "resume": False,
        "effort": None,
        "ultracode": False,
        "conversation": None,
    }
    session_id = client.post("/api/sessions", json=body).json()["id"]
    agents = {agent["name"]: agent for agent in client.get("/api/agents").json()}
    assert agents["sleeper"]["permission_modes"] == ["default", "plan"]
    # An agent without a mode of its own starts in the configured default.
    assert client.get("/api/sessions").json()[0]["permission_mode"] == "default"
    assert agent_settings(session_id)["permissions"] == {"defaultMode": "default"}
    url = f"/api/sessions/{session_id}/permission-mode"
    assert client.put(url, json={"mode": "plan"}).status_code == 204
    assert client.get("/api/sessions").json()[0]["permission_mode"] == "plan"
    # It takes effect at the next start.
    client.post(f"/api/sessions/{session_id}/restart")
    assert agent_settings(session_id)["permissions"] == {"defaultMode": "plan"}
    refused = client.put(url, json={"mode": "bypassPermissions"})
    assert refused.status_code == 422
    assert refused.json()["error"] == "InvalidPermissionModeError"


def test_permission_request_is_answered_from_the_card(
    client: TestClient, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(home / "state"))
    session_id = start_shell(client, home / "projects")
    suggestion = {
        "type": "addRules",
        "rules": [{"toolName": "Bash", "ruleContent": "git push:*"}],
        "behavior": "allow",
        "destination": "localSettings",
    }
    hook = {
        "tool_name": "Bash",
        "tool_input": {"command": "git push"},
        "permission_suggestions": [suggestion],
    }
    request = open_request(session_id, hook)
    listed = client.get("/api/sessions").json()[0]["approvals"]
    assert [(a["id"], a["tool"], a["subject"], a["suggestions"]) for a in listed] == [
        (request.id, "Bash", "git push", [suggestion])
    ]
    url = f"/api/sessions/{session_id}/approval"
    assert client.post(url, json={"request": "other", "allow": True}).status_code == 404
    refused = client.post(url, json={"request": request.id, "allow": False, "suggestion": 0})
    assert refused.status_code == 422
    answered = client.post(url, json={"request": request.id, "allow": True, "suggestion": 0})
    assert answered.status_code == 204
    assert wait_for_decision(request.id) == Decision(allow=True, suggestion=suggestion)
    # No, and what to do instead.
    denied = open_request(session_id, hook)
    hint = "Push to a branch instead."
    instead = {"request": denied.id, "allow": False, "message": hint}
    assert client.post(url, json=instead).status_code == 204
    told = parse_config(default_config_text()).approvals.instead_prompt.format(message=hint)
    assert wait_for_decision(denied.id) == Decision(allow=False, message=told)


def test_a_plan_is_approved_with_a_mode_of_the_profile(
    client: TestClient, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(home / "state"))
    body = {
        "profile": "sleeper",
        "path": str(home / "projects"),
        "resume": False,
        "effort": None,
        "ultracode": False,
        "conversation": None,
    }
    session_id = client.post("/api/sessions", json=body).json()["id"]
    plan = {"plan": "## Plan\nCreate hallo.txt.", "planFilePath": "/p/a.md"}
    request = open_request(session_id, {"tool_name": "ExitPlanMode", "tool_input": plan})
    listed = client.get("/api/sessions").json()[0]["approvals"]
    # The profile's modes, but planning.
    assert [(a["plan"], a["modes"]) for a in listed] == [(plan["plan"], ["default"])]
    url = f"/api/sessions/{session_id}/approval"
    for mode in ("plan", "bypassPermissions"):
        refused = client.post(url, json={"request": request.id, "allow": True, "mode": mode})
        assert refused.json()["error"] == "InvalidPermissionModeError"
    without = client.post(url, json={"request": request.id, "allow": True})
    assert without.json()["error"] == "InvalidAnswerError"
    approved = client.post(url, json={"request": request.id, "allow": True, "mode": "default"})
    assert approved.status_code == 204
    assert wait_for_decision(request.id) == Decision(allow=True, mode="default")


def test_changes_of_an_agents_project(client: TestClient, home: Path) -> None:
    folder = home / "projects"
    for arguments in (["init", "-q"], ["commit", "-q", "--allow-empty", "-m", "start"]):
        subprocess.run(
            ["git", "-C", str(folder), "-c", "user.name=T", "-c", "user.email=t@e.org", *arguments],
            check=True,
        )
    (folder / "plan.md").write_text("# Plan\n")
    session_id = start_shell(client, home / "projects")
    assert client.get(f"/api/sessions/{session_id}/changes").json() == [
        {"path": "plan.md", "status": "??"}
    ]
    diff = client.get(f"/api/sessions/{session_id}/changes/diff", params={"path": "plan.md"})
    assert diff.json() == {"text": "+# Plan\n", "truncated": False}
    other = client.get(f"/api/sessions/{session_id}/changes/diff", params={"path": "x"})
    assert other.status_code == 404


def report_context(session_id: str, percent: int, transcript: Path | None = None) -> None:
    status: dict[str, Any] = {
        "model": {"display_name": "Opus"},
        "context_window": {
            "current_usage": {"input_tokens": percent * 10},
            "used_percentage": percent,
        },
    }
    if transcript is not None:
        status["transcript_path"] = str(transcript)
    store_status(session_id, status)


def answered_at(transcript: Path, at: float) -> Path:
    """A transcript whose last answer came at `at` and wrote to the cache for an hour."""
    stamp = datetime.fromtimestamp(at, UTC).isoformat().replace("+00:00", "Z")
    usage = {"cache_creation": {"ephemeral_1h_input_tokens": 500, "ephemeral_5m_input_tokens": 0}}
    entry = {"type": "assistant", "timestamp": stamp, "message": {"usage": usage}}
    transcript.write_text(json.dumps(entry) + "\n")
    return transcript


def test_handover_is_advised_then_due_and_typed_even_into_a_working_agent(
    client: TestClient,
    clock: FakeClock,
    home: Path,
    socket_name: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(home / "state"))
    session_id = start_shell(client, home / "projects")
    transcript = answered_at(home / "conversation.jsonl", clock())
    report_context(session_id, 70, transcript)
    store_activity(session_id, busy=True)
    listed = client.get("/api/sessions").json()[0]
    assert listed["handover"] == {"recommended": False, "due": False, "progress": None}
    assert listed["cache"] == {
        "last_request": clock(),
        "window_seconds": 3600,
        "kind": "prompt_cache",
        "warning_seconds": 10 * 60,
    }

    report_context(session_id, 78, transcript)
    handover = client.get("/api/sessions").json()[0]["handover"]
    assert (handover["recommended"], handover["due"]) == (True, False)
    report_context(session_id, 85, transcript)
    handover = client.get("/api/sessions").json()[0]["handover"]
    assert (handover["recommended"], handover["due"]) == (True, True)

    # Waiting for a permission, the text would answer the prompt.
    request = open_request(session_id, {"tool_name": "Bash", "tool_input": {"command": "ls"}})
    url = f"/api/sessions/{session_id}/handover"
    assert client.post(url).status_code == 409
    close_request(request.id)
    # Working, it takes the request in at its next step.
    assert client.post(url).status_code == 204
    screen = subprocess.run(
        ["tmux", "-L", socket_name, "capture-pane", "-p", "-t", f"={session_id}:"],
        capture_output=True, text=True, check=True,
    ).stdout  # fmt: skip
    assert "context is nearly full" in screen
    assert client.get("/api/sessions").json()[0]["handover"]["progress"] == "asked"


def automatic_handovers(
    config: Config,
    clock: FakeClock,
    monkeypatch: pytest.MonkeyPatch,
    auto: bool,
    fresh: bool = False,
) -> TestClient:
    monkeypatch.setattr("agent_orc.api.AGENT_CHECK_SECONDS", 0.1)
    write_handover_switches(HandoverSwitches(auto=auto, fresh=fresh))
    return TestClient(create_app(config, new_credentials(PASSWORD), static_dir=None, clock=clock))


def progress_becomes(client: TestClient, wanted: str | None) -> bool:
    for _ in range(30):
        if client.get("/api/sessions").json()[0]["handover"]["progress"] == wanted:
            return True
        time.sleep(0.1)
    return False


def test_automatic_handover_runs_once_per_filling(
    config: Config, clock: FakeClock, home: Path, socket_name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(home / "state"))
    with automatic_handovers(config, clock, monkeypatch, auto=True) as client:
        client.post("/api/login", json={"password": PASSWORD})
        session_id = start_shell(client, home / "projects")
        # Advised, but not due yet: nothing is typed.
        report_context(session_id, 78)
        store_activity(session_id, busy=True)
        time.sleep(0.5)
        assert client.get("/api/sessions").json()[0]["handover"]["progress"] is None
        # Due while it waits for a permission: only once that is answered.
        request = open_request(session_id, {"tool_name": "Bash", "tool_input": {"command": "ls"}})
        report_context(session_id, 85)
        time.sleep(0.5)
        assert client.get("/api/sessions").json()[0]["handover"]["progress"] is None
        close_request(request.id)
        # Typed into the working agent; it is still working, so it writes it now.
        assert progress_becomes(client, "working")
        assert wait_for_text(client, session_id, "context is nearly full")
        store_activity(session_id, busy=False)
        assert progress_becomes(client, "done")
        # The user goes on with the agent, still nearly full: not asked again.
        store_activity(session_id, busy=True)
        time.sleep(0.5)
        store_activity(session_id, busy=False)
        time.sleep(0.5)
        assert client.get("/api/sessions").json()[0]["handover"]["progress"] == "done"
        # A status without usage (a new turn before its first answer) is no new filling.
        store_status(session_id, {"model": {"display_name": "Opus"}, "context_window": {}})
        time.sleep(0.5)
        report_context(session_id, 85)
        time.sleep(0.5)
        assert client.get("/api/sessions").json()[0]["handover"]["progress"] == "done"
        # Compacted, the context is small again; the next filling is asked for anew.
        report_context(session_id, 30)
        assert progress_becomes(client, None)
        report_context(session_id, 85)
        assert progress_becomes(client, "asked")


def test_a_written_handover_is_not_asked_again_after_a_restart(
    config: Config, clock: FakeClock, home: Path, socket_name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(home / "state"))

    def screen(session_id: str) -> str:
        return subprocess.run(
            ["tmux", "-L", socket_name, "capture-pane", "-p", "-t", f"={session_id}:"],
            capture_output=True, text=True, check=True,
        ).stdout  # fmt: skip

    with automatic_handovers(config, clock, monkeypatch, auto=True) as client:
        client.post("/api/login", json={"password": PASSWORD})
        session_id = start_shell(client, home / "projects")
        report_context(session_id, 85)
        store_activity(session_id, busy=True)
        assert progress_becomes(client, "working")
        store_activity(session_id, busy=False)
        assert progress_becomes(client, "done")
        asked_once = screen(session_id)
    # The service restarts (a deploy); the agent is still nearly full.
    with automatic_handovers(config, clock, monkeypatch, auto=True) as client:
        client.post("/api/login", json={"password": PASSWORD})
        time.sleep(0.5)
        assert client.get("/api/sessions").json()[0]["handover"]["progress"] == "done"
        assert screen(session_id) == asked_once


def test_an_early_handover_by_hand_is_a_plain_request_and_ends_with_the_next_input(
    config: Config, clock: FakeClock, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(home / "state"))
    with automatic_handovers(config, clock, monkeypatch, auto=True) as client:
        client.post("/api/login", json={"password": PASSWORD})
        session_id = start_shell(client, home / "projects")
        report_context(session_id, 30)
        store_activity(session_id, busy=False)
        assert client.post(f"/api/sessions/{session_id}/handover").status_code == 204
        assert wait_for_text(client, session_id, "Write a handover document")
        assert "nearly full" not in client.get(f"/api/sessions/{session_id}/text").json()["text"]
        store_activity(session_id, busy=True)
        assert progress_becomes(client, "working")
        store_activity(session_id, busy=False)
        assert progress_becomes(client, "done")
        time.sleep(0.5)
        assert client.get("/api/sessions").json()[0]["handover"]["progress"] == "done"
        # Far from full, it does not count for the filling: the user's next input ends it.
        store_activity(session_id, busy=True)
        assert progress_becomes(client, None)


def test_without_automatic_handovers_the_advice_comes_early_and_once(
    config: Config, clock: FakeClock, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(home / "state"))
    with automatic_handovers(config, clock, monkeypatch, auto=False) as client:
        client.post("/api/login", json={"password": PASSWORD})
        session_id = start_shell(client, home / "projects")
        # From the advice share on, also while the agent works.
        report_context(session_id, 78)
        store_activity(session_id, busy=True)
        assert progress_becomes(client, "advised")
        # Due, it is not typed, and the advice stays the one already given.
        report_context(session_id, 85)
        store_activity(session_id, busy=False)
        time.sleep(0.5)
        assert client.get("/api/sessions").json()[0]["handover"]["progress"] == "advised"


def test_automatic_handover_setting_is_kept(
    client: TestClient, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(home / "state"))
    settings = {
        "auto": True,
        "fresh": True,
        "advice_percent": 75,
        "compact_percent": 92,
        "reserve_percent": 12,
    }
    assert client.get("/api/handover").json() == settings
    assert client.put("/api/handover", json={"auto": False, "fresh": False}).status_code == 204
    assert client.get("/api/handover").json() == {**settings, "auto": False, "fresh": False}


def stopped_turn(*stopped_at: float) -> str:
    """A transcript with one request, stopped at these times (seconds since the epoch)."""
    texts = [("request", stopped_at[0] - 1, "Work")]
    texts += [(f"stop{at}", at, "[Request interrupted by user]") for at in stopped_at]
    entries = [
        {
            "type": "user",
            "uuid": uuid,
            "timestamp": datetime.fromtimestamp(at, UTC).isoformat().replace("+00:00", "Z"),
            "message": {"role": "user", "content": [{"type": "text", "text": text}]},
        }
        for uuid, at, text in texts
    ]
    return "".join(json.dumps(entry) + "\n" for entry in entries)


@pytest.mark.parametrize(
    ("hooked", "woken_by_another_hook"), [(True, False), (True, True), (False, False)]
)
def test_a_handover_to_a_fresh_session_clears_and_has_the_new_one_read_it(
    config: Config,
    clock: FakeClock,
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    hooked: bool,
    woken_by_another_hook: bool,
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(home / "state"))
    with automatic_handovers(config, clock, monkeypatch, auto=True, fresh=True) as client:
        client.post("/api/login", json={"password": PASSWORD})
        session_id = start_shell(client, home / "projects")
        old = home / ".claude" / "projects" / "-p" / "old.jsonl"
        old.parent.mkdir(parents=True)
        old.write_text("", encoding="utf-8")
        report_context(session_id, 85, old)
        store_activity(session_id, busy=True)
        # Asked to write the handover to its file and stop, not to go on.
        assert progress_becomes(client, "working")
        assert wait_for_text(client, session_id, "hand over to a fresh session")
        assert wait_for_text(client, session_id, ".agent-orc/handover.md")
        assert not wait_for_text(client, session_id, "/clear")
        # The agent writes it but works on (an agent asked mid-work tends to): once the file has
        # settled it is interrupted, then a new conversation and the request to read the handover.
        monkeypatch.setattr("agent_orc.handover.SETTLED_SECONDS", 0)
        # /clear in Claude Code: the new conversation's SessionStart hook takes the request to
        # read the handover into its context. Another hook may wake it at once (AI-Connect with a
        # message that came during the handover): the request is typed all the same, into that
        # turn, not held back until it ends. An agent started without the hook in its settings
        # (Claude Code reads hooks at start) gets it typed right after /clear.
        if hooked:
            session_start = {"type": "command", "command": "agent-orc agent-session-start"}
            hooks = {"SessionStart": [{"matcher": "clear", "hooks": [session_start]}]}
            write_agent_settings(session_id, {"hooks": hooks})
        type_line = SessionManager.type_line
        taken: list[str | None] = []

        def clear_starts_a_conversation(manager: SessionManager, session: str, line: str) -> None:
            type_line(manager, session, line)
            if line == "/clear":
                taken.append(take_resume_request(session))
                if woken_by_another_hook:
                    store_activity(session, busy=True)

        monkeypatch.setattr(SessionManager, "type_line", clear_starts_a_conversation)
        handover = home / "projects" / ".agent-orc" / "handover.md"
        handover.parent.mkdir(exist_ok=True)
        handover.write_text("# Übergabe\n", encoding="utf-8")
        # Esc alone is no proof: nothing is cleared while the agent still counts as working.
        assert progress_becomes(client, "interrupting")
        assert not wait_for_text(client, session_id, "/clear")
        # The answers view tells this stop from the user's own, an hour before.
        [pressed] = read_interrupts()[session_id]
        old.write_text(stopped_turn(pressed - 3600, pressed + 1), encoding="utf-8")
        [turn] = client.get(f"/api/sessions/{session_id}/answers").json()
        assert [stop["by_handover"] for stop in turn["stops"]] == [False, True]
        store_activity(session_id, busy=False)
        assert progress_becomes(client, "resumed")
        assert wait_for_text(client, session_id, "/clear")
        [request] = taken
        if hooked:
            assert request is not None and request.startswith("This goes on from a handover")
        else:
            assert request is None
        assert wait_for_text(client, session_id, "This goes on from a handover")
        text = client.get(f"/api/sessions/{session_id}/text").json()["text"]
        assert text.index("/clear") < text.index("This goes on from a handover")
        # The new conversation is small: the next filling starts anew.
        report_context(session_id, 10, home / ".claude" / "projects" / "-p" / "new.jsonl")
        assert progress_becomes(client, None)


def test_a_clear_that_does_not_get_through_gives_the_handover_up(
    config: Config, clock: FakeClock, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(home / "state"))
    shortened = config.handover.model_copy(update={"resume_wait_seconds": 1})
    config = config.model_copy(update={"handover": shortened})
    told: list[str] = []
    monkeypatch.setattr("agent_orc.api.deliver", lambda message, push: told.append(message["kind"]))
    with automatic_handovers(config, clock, monkeypatch, auto=True, fresh=True) as client:
        client.post("/api/login", json={"password": PASSWORD})
        session_id = start_shell(client, home / "projects")
        old = home / ".claude" / "projects" / "-p" / "old.jsonl"
        old.parent.mkdir(parents=True)
        old.write_text("", encoding="utf-8")
        session_start = {"type": "command", "command": "agent-orc agent-session-start"}
        write_agent_settings(session_id, {"hooks": {"SessionStart": [{"hooks": [session_start]}]}})
        report_context(session_id, 85, old)
        assert progress_becomes(client, "asked")
        monkeypatch.setattr("agent_orc.handover.SETTLED_SECONDS", 0)
        handover = home / "projects" / ".agent-orc" / "handover.md"
        handover.parent.mkdir(exist_ok=True)
        handover.write_text("# Übergabe\n", encoding="utf-8")
        # The shell takes /clear as typed text: no conversation starts.
        assert progress_becomes(client, "cleared")
        assert progress_becomes(client, "done")
        assert "handover_failed" in told
        # The request is gone, so a later /clear by hand reads no outdated handover.
        assert take_resume_request(session_id) is None
        # Once this filling is over, the next one is asked for again.
        report_context(session_id, 10, old)
        assert progress_becomes(client, None)
        report_context(session_id, 85, old)
        assert progress_becomes(client, "asked")


def test_push_subscription_and_test_message(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    push_service: FakePushService,
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    assert len(client.get("/api/push/key").json()["key"]) == 87
    phone = Device(f"{push_service.url}/phone")
    assert client.post("/api/push/subscriptions", json=phone.subscription).status_code == 204
    assert client.post("/api/push/test").json() == {"delivered": 1}
    assert phone.decrypt(push_service.received[0][2])["kind"] == "test"
    unsubscribe = client.delete("/api/push/subscriptions", params={"endpoint": phone.endpoint})
    assert unsubscribe.status_code == 204
    assert client.post("/api/push/test").json() == {"delivered": 0}


def test_agent_in_its_own_worktree(client: TestClient, home: Path) -> None:
    folder = home / "projects" / "app"
    folder.mkdir()
    for arguments in (["init", "-q"], ["commit", "-q", "--allow-empty", "-m", "start"]):
        subprocess.run(
            ["git", "-C", str(folder), "-c", "user.name=T", "-c", "user.email=t@e.org", *arguments],
            check=True,
        )
    body = {
        "profile": "shell",
        "path": str(folder),
        "resume": False,
        "effort": None,
        "ultracode": False,
        "conversation": None,
        "worktree": "fix-xy",
    }
    started = client.post("/api/sessions", json=body).json()
    assert started["path"] == str(home / "projects" / "app.worktrees" / "fix-xy")
    [listed] = client.get("/api/sessions").json()
    assert listed["worktree"] is True
    # A running agent keeps its worktree.
    refused = client.post(f"/api/sessions/{started['id']}/remove-worktree")
    assert refused.status_code == 409
    bad = client.post("/api/sessions", json={**body, "worktree": "no spaces"})
    assert bad.status_code == 422
    # The base folder itself as the project: its worktree would leave the scope.
    subprocess.run(["git", "-C", str(home / "projects"), "init", "-q"], check=True)
    outside = client.post(
        "/api/sessions", json={**body, "path": str(home / "projects"), "worktree": "y"}
    )
    assert outside.status_code == 403
    assert not (home / "projects.worktrees").exists()


def test_prompt_templates_are_kept(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    assert client.get("/api/prompt-templates").json() == []
    templates = [{"label": "Tests", "text": "Run the tests and fix what fails."}]
    assert client.put("/api/prompt-templates", json=templates).status_code == 204
    assert client.get("/api/prompt-templates").json() == templates


def test_card_order_is_kept(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    assert client.get("/api/card-order").json() == []
    order = {"folders": ["/w/b", "/w/a"]}
    assert client.put("/api/card-order", json=order).status_code == 204
    assert client.get("/api/card-order").json() == ["/w/b", "/w/a"]


def start_agents(client: TestClient, home: Path, count: int) -> list[str]:
    (home / "projects").mkdir(exist_ok=True)
    return [start_shell(client, home / "projects" / f"agent{number}") for number in range(count)]


def test_workspaces_are_kept_and_deleted(
    client: TestClient, home: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    a, b, c = start_agents(client, home, 3)
    empty: dict[str, Any] = {"tabs": [], "active": None}
    # Agents in no workspace show in the unnamed one.
    assert client.get("/api/workspaces").json() == {
        "unnamed": {**empty, "tabs": sorted([a, b, c]), "active": min(a, b, c)},
        "named": {},
    }
    left = {"tabs": [a, b], "active": b}
    assert client.put("/api/workspaces/Links", json=left).status_code == 204
    right: dict[str, Any] = {"tabs": [], "active": None}
    assert client.put("/api/workspaces/Rechts", json=right).status_code == 204
    loose = {"tabs": [c], "active": c}
    assert client.put("/api/unnamed-workspace", json=loose).status_code == 204
    assert client.get("/api/workspaces").json() == {
        "unnamed": loose,
        "named": {"Links": left, "Rechts": right},
    }
    assert client.delete("/api/workspaces/Links").status_code == 204
    assert client.get("/api/workspaces").json() == {
        "unnamed": {**loose, "tabs": [c, a, b]},
        "named": {"Rechts": right},
    }


def test_an_agent_started_for_a_workspace_joins_it_on_the_server(
    client: TestClient, home: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    (a,) = start_agents(client, home, 1)
    right: dict[str, Any] = {"tabs": [], "active": None}
    assert client.put("/api/workspaces/Rechts", json=right).status_code == 204
    folder = home / "projects" / "joined"
    joined = start_shell(client, folder, workspace="Rechts")
    shown = client.get("/api/workspaces").json()
    assert shown["named"]["Rechts"]["tabs"] == [joined]
    assert shown["unnamed"]["tabs"] == [a]


def test_starting_for_an_unknown_workspace_starts_nothing(
    client: TestClient, home: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    folder = home / "projects" / "nowhere"
    folder.mkdir()
    body = {
        "profile": "shell",
        "path": str(folder),
        "resume": False,
        "effort": None,
        "ultracode": False,
        "conversation": None,
        "workspace": "Gibt-es-nicht",
    }
    assert client.post("/api/sessions", json=body).status_code == 404
    assert client.get("/api/sessions").json() == []


def test_an_agent_is_moved_between_workspaces(
    client: TestClient, home: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    a, b = start_agents(client, home, 2)
    left = {"tabs": [a, b], "active": a}
    assert client.put("/api/workspaces/Links", json=left).status_code == 204
    assert client.put(f"/api/sessions/{b}/workspace", json={"workspace": ""}).status_code == 204
    shown = client.get("/api/workspaces").json()
    assert shown["named"]["Links"]["tabs"] == [a]
    assert shown["unnamed"]["tabs"] == [b]
    moved = client.put(f"/api/sessions/{b}/workspace", json={"workspace": "Links"})
    assert moved.status_code == 204
    shown = client.get("/api/workspaces").json()
    assert shown["named"]["Links"]["tabs"] == [a, b]
    assert shown["unnamed"]["tabs"] == []
    unknown = client.put(f"/api/sessions/{b}/workspace", json={"workspace": "Gibt-es-nicht"})
    assert unknown.status_code == 404
    gone = client.put("/api/sessions/gone-123456/workspace", json={"workspace": ""})
    assert gone.status_code == 404


def test_deleting_a_workspace_moves_its_agents_to_the_unnamed_one(
    client: TestClient, home: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    a, b, c = start_agents(client, home, 3)
    left = {"tabs": [a, b], "active": a}
    loose = {"tabs": [c], "active": c}
    client.put("/api/workspaces/Links", json=left)
    client.put("/api/unnamed-workspace", json=loose)
    assert client.delete("/api/workspaces/Links").status_code == 204
    shown = client.get("/api/workspaces").json()
    assert shown["named"] == {}
    assert shown["unnamed"]["tabs"] == [c, a, b]


def test_an_agent_lives_in_one_workspace(
    client: TestClient, home: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    a, b = start_agents(client, home, 2)
    left = {"tabs": [a, b], "active": a}
    assert client.put("/api/workspaces/Links", json=left).status_code == 204
    moved = {"tabs": [a], "active": a}
    assert client.put("/api/unnamed-workspace", json=moved).status_code == 204
    shown = client.get("/api/workspaces").json()
    assert shown["unnamed"] == moved
    assert shown["named"]["Links"] == {
        "tabs": [b],
        "active": b,
    }


def test_a_workspace_shows_no_agent_that_no_longer_exists(
    client: TestClient, home: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    (a,) = start_agents(client, home, 1)
    stored = {
        "tabs": ["gone-123456", a],
        "active": "gone-123456",
    }
    assert client.put("/api/workspaces/Links", json=stored).status_code == 204
    assert client.get("/api/workspaces").json()["named"]["Links"] == {
        "tabs": [a],
        "active": a,
    }


def test_attachment_lands_in_the_agents_folder(client: TestClient, home: Path) -> None:
    session_id = start_shell(client, home / "projects")
    response = client.post(
        f"/api/sessions/{session_id}/attachments",
        params={"name": "foto.jpg"},
        content=b"jpeg",
        headers={"Content-Type": "image/jpeg"},
    )
    relative = response.json()["path"]
    assert relative.startswith(".agent-orc/uploads/")
    assert (home / "projects" / relative).read_bytes() == b"jpeg"
    missing = client.post("/api/sessions/nope/attachments", params={"name": "a"}, content=b"")
    assert missing.status_code == 404


def agent_settings(session_id: str) -> dict[str, Any]:
    """The settings file the agent got at its last start."""
    settings: dict[str, Any] = json.loads(agent_settings_file(session_id).read_text())
    return settings


def test_levels_that_cannot_be_told_show_on_that_agents_card_only(
    config: Config, home: Path, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Its levels come from a command that fails while the file in ORC_LEVELS_BROKEN exists, as the
    # levels command of a backend whose configuration was broken after the start.
    broken = home / "levels-broken"
    monkeypatch.setenv("ORC_LEVELS_BROKEN", str(broken))
    fragile = AgentProfile.model_validate(
        {
            "label": "Fragile",
            "models": ["printf", "thinker\\n"],
            "start": ["sh", "-c", "echo started {model}; exec cat"],
            "resume": ["sh", "-c", "echo resumed {model}; exec cat"],
            "settings": {},
            "effort": {
                "levels": ["low", "high"],
                "default": "low",
                "levels_command": [
                    "sh",
                    "-c",
                    '[ -e "$ORC_LEVELS_BROKEN" ] && { echo template unreadable >&2; exit 1; };'
                    " echo low high",
                ],
            },
        }
    )
    agents = {**config.agents, "fragile": fragile}
    client = TestClient(
        create_app(
            config.model_copy(update={"agents": agents}),
            new_credentials(PASSWORD),
            static_dir=None,
            clock=clock,
        )
    )
    client.post("/api/login", json={"password": PASSWORD})

    def start(name: str, profile: str, model: str) -> str:
        (home / "projects" / name).mkdir()
        body = {
            "profile": profile,
            "path": str(home / "projects" / name),
            "model": model,
            "resume": False,
            "effort": None,
            "ultracode": False,
            "conversation": None,
        }
        session: str = client.post("/api/sessions", json=body).json()["id"]
        return session

    fragile_id = start("f", "fragile", "thinker")
    other_id = start("o", "narrow", "wide")

    def levels() -> dict[str, tuple[list[str], str | None]]:
        listed = client.get("/api/sessions")
        assert listed.status_code == 200
        return {s["id"]: (s["effort_levels"], s["effort_levels_problem"]) for s in listed.json()}

    assert levels()[fragile_id] == (["low", "high"], None)
    broken.touch()
    clock.advance(LEVELS_CACHE_SECONDS + 1)
    listed = levels()
    assert listed[fragile_id] == ([], "template unreadable")
    assert listed[other_id] == (["low", "high", "max"], None)
    # The failure is kept like levels are: not asked again at every refresh of the list.
    broken.unlink()
    assert levels()[fragile_id] == ([], "template unreadable")
    clock.advance(LEVELS_CACHE_SECONDS + 1)
    assert levels()[fragile_id] == (["low", "high"], None)


def wait_for_text(client: TestClient, session_id: str, text: str, count: int = 1) -> bool:
    for _ in range(50):
        if client.get(f"/api/sessions/{session_id}/text").json()["text"].count(text) >= count:
            return True
        time.sleep(0.1)
    return False


def pings_become(client: TestClient, wanted: int) -> bool:
    for _ in range(30):
        if client.get("/api/sessions").json()[0]["keep_warm"]["pings"] == wanted:
            return True
        time.sleep(0.1)
    return False


def test_keep_warm_prompts_a_resting_agent_before_its_cache_expires(
    config: Config, clock: FakeClock, home: Path, socket_name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(home / "state"))
    monkeypatch.setattr("agent_orc.api.AGENT_CHECK_SECONDS", 0.1)
    with TestClient(
        create_app(config, new_credentials(PASSWORD), static_dir=None, clock=clock)
    ) as client:
        client.post("/api/login", json={"password": PASSWORD})
        client.patch("/api/settings", json={"keep_warm_max_pings": 2})
        session_id = start_shell(client, home / "projects")
        transcript = home / "conversation.jsonl"
        # Resting for 57 minutes: within the last five of the hour.
        report_context(session_id, 10, answered_at(transcript, clock() - 57 * 60))
        store_activity(session_id, busy=False)
        entry = client.get("/api/sessions").json()[0]["keep_warm"]
        # The most in a row comes from the shared settings of the menu.
        assert entry == {"available": True, "enabled": False, "pings": 0, "max_pings": 2}

        # Off until switched on: nothing is typed.
        time.sleep(0.5)
        assert "Keep-alive" not in client.get(f"/api/sessions/{session_id}/text").json()["text"]

        url = f"/api/sessions/{session_id}/keep-warm"
        assert client.put(url, json={"enabled": True}).status_code == 204
        assert wait_for_text(client, session_id, "Keep-alive: one word.")
        assert pings_become(client, 1)
        assert client.get("/api/sessions").json()[0]["keep_warm"]["enabled"] is True

        # Answered: the cache is warm again, so it is not asked again, until the end nears.
        store_activity(session_id, busy=True)
        time.sleep(0.5)
        report_context(session_id, 10, answered_at(transcript, clock()))
        store_activity(session_id, busy=False)
        time.sleep(0.5)
        assert client.get("/api/sessions").json()[0]["keep_warm"]["pings"] == 1
        clock.advance(56 * 60)
        assert pings_become(client, 2)

        # At most two in a row; the user's next input starts the count anew.
        store_activity(session_id, busy=True)
        report_context(session_id, 10, answered_at(transcript, clock()))
        store_activity(session_id, busy=False)
        time.sleep(0.5)
        clock.advance(56 * 60)
        time.sleep(0.5)
        assert client.get("/api/sessions").json()[0]["keep_warm"]["pings"] == 2
        text = client.get(f"/api/sessions/{session_id}/text").json()["text"]
        # The terminal shows each line twice: typed, and echoed by `cat`.
        assert text.count("Keep-alive: one word.") == 2 * 2
        # The second prompt is answered, then the user works on: the count starts anew.
        store_activity(session_id, busy=True)
        time.sleep(0.5)
        store_activity(session_id, busy=False)
        time.sleep(0.5)
        # Claude Code shrinks the resting context by itself: no input of the user.
        begin_compaction(session_id)
        time.sleep(0.5)
        end_compaction(session_id)
        time.sleep(0.5)
        assert client.get("/api/sessions").json()[0]["keep_warm"]["pings"] == 2
        store_activity(session_id, busy=True)
        assert pings_become(client, 0)


def local_model_client(config: Config, clock: FakeClock, ttl_command: list[str]) -> TestClient:
    """An app with an agent profile of a local model: keep_warm, and the window from a command."""
    local = AgentProfile.model_validate(
        {
            "label": "Local",
            "models": ["printf", "m\\n"],
            "start": ["sh", "-c", "echo started {model}; exec cat"],
            "resume": ["true"],
            "settings": {},
            "model_ttl_command": ttl_command,
            "keep_warm": {"prompt": "Keep-alive: one word.", "lead_minutes": 5},
        }
    )
    app = create_app(
        config.model_copy(update={"agents": {**config.agents, "local": local}}),
        new_credentials(PASSWORD),
        static_dir=None,
        clock=clock,
    )
    return TestClient(app)


def start_local_model(client: TestClient, folder: Path) -> str:
    folder.mkdir(exist_ok=True)
    body = {
        "profile": "local",
        "path": str(folder),
        "model": "m",
        "resume": False,
        "effort": None,
        "ultracode": False,
        "conversation": None,
    }
    session_id: str = client.post("/api/sessions", json=body).json()["id"]
    return session_id


def answered_locally(transcript: Path, at: float) -> Path:
    """A transcript whose last answer came at `at`; a local model's usage has no cache_creation."""
    stamp = datetime.fromtimestamp(at, UTC).isoformat().replace("+00:00", "Z")
    entry = {"type": "assistant", "timestamp": stamp, "message": {"usage": {"input_tokens": 9}}}
    transcript.write_text(json.dumps(entry) + "\n")
    return transcript


def test_a_local_models_window_is_its_ttl_after_the_last_answer_and_keep_warm_uses_it(
    config: Config, clock: FakeClock, home: Path, socket_name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(home / "state"))
    monkeypatch.setattr("agent_orc.api.AGENT_CHECK_SECONDS", 0.1)
    answer_time = clock() - 57 * 60
    with local_model_client(config, clock, ["sh", "-c", "[ {model} = m ] && echo 3600"]) as client:
        client.post("/api/login", json={"password": PASSWORD})
        session_id = start_local_model(client, home / "projects")
        report_context(session_id, 10, answered_locally(home / "conversation.jsonl", answer_time))
        store_activity(session_id, busy=False)
        card = client.get("/api/sessions").json()[0]
        assert card["cache"]["last_request"] == answer_time
        assert card["cache"]["window_seconds"] == 3600
        assert card["cache"]["kind"] == "model"
        assert card["keep_warm"]["available"] is True

        # Three minutes before the hour is over, within the lead of five: the prompt is typed.
        url = f"/api/sessions/{session_id}/keep-warm"
        assert client.put(url, json={"enabled": True}).status_code == 204
        assert wait_for_text(client, session_id, "Keep-alive: one word.")


def test_a_model_without_a_ttl_has_no_window(
    config: Config, clock: FakeClock, home: Path, socket_name: str
) -> None:
    with local_model_client(config, clock, ["true"]) as client:
        client.post("/api/login", json={"password": PASSWORD})
        session_id = start_local_model(client, home / "projects")
        report_context(session_id, 10, answered_locally(home / "c.jsonl", clock()))
        assert client.get("/api/sessions").json()[0]["cache"] is None


def test_a_failing_ttl_command_leaves_the_list_and_only_that_agent_without_a_window(
    config: Config, clock: FakeClock, home: Path, socket_name: str, caplog: pytest.LogCaptureFixture
) -> None:
    with local_model_client(
        config, clock, ["sh", "-c", "echo server unreachable >&2; exit 1"]
    ) as client:
        client.post("/api/login", json={"password": PASSWORD})
        session_id = start_local_model(client, home / "projects")
        report_context(session_id, 10, answered_locally(home / "c.jsonl", clock()))
        listed = client.get("/api/sessions")
        assert listed.status_code == 200
        assert listed.json()[0]["cache"] is None
    assert "server unreachable" in caplog.text


def test_keep_warm_is_switched_on_and_off_per_agent(client: TestClient, home: Path) -> None:
    session_id = start_shell(client, home / "projects")
    url = f"/api/sessions/{session_id}/keep-warm"
    assert client.get("/api/sessions").json()[0]["keep_warm"]["enabled"] is False
    assert client.put(url, json={"enabled": True}).status_code == 204
    assert client.get("/api/sessions").json()[0]["keep_warm"]["enabled"] is True
    assert client.put(url, json={"enabled": False}).status_code == 204
    assert client.get("/api/sessions").json()[0]["keep_warm"]["enabled"] is False
    assert client.put("/api/sessions/nope/keep-warm", json={"enabled": True}).status_code == 404


def test_the_switches_stay_through_a_restart_but_not_for_a_new_agent(
    client: TestClient, home: Path
) -> None:
    session_id = start_shell(client, home / "projects")
    url = f"/api/sessions/{session_id}/keep-warm"

    def enabled() -> bool:
        return bool(client.get("/api/sessions").json()[0]["keep_warm"]["enabled"])

    client.put(url, json={"enabled": True})
    client.put(f"/api/sessions/{session_id}/answers-mode", json={"all_texts": False})
    # A restart goes on with the agent's conversation: its switches stay.
    assert client.post(f"/api/sessions/{session_id}/restart").status_code == 200
    assert enabled()
    assert client.get("/api/sessions").json()[0]["answers_all"] is False
    assert client.delete(f"/api/sessions/{session_id}").status_code == 204
    # Same folder, same id: the new agent must not inherit the switch.
    assert start_shell(client, home / "projects") == session_id
    assert not enabled()


def test_the_switches_survive_a_restart_of_the_service(
    config: Config, clock: FakeClock, home: Path
) -> None:
    def started() -> TestClient:
        app = create_app(config, new_credentials(PASSWORD), static_dir=None, clock=clock)
        client = TestClient(app)
        client.post("/api/login", json={"password": PASSWORD})
        return client

    client = started()
    session_id = start_shell(client, home / "projects")
    client.put(f"/api/sessions/{session_id}/keep-warm", json={"enabled": True})
    client.put(f"/api/sessions/{session_id}/answers-mode", json={"all_texts": False})
    # A deploy restarts the service; the agent runs on.
    listed = started().get("/api/sessions").json()[0]
    assert listed["keep_warm"]["enabled"] is True
    assert listed["answers_all"] is False


def test_answers_show_every_text_until_the_agent_is_set_to_summaries(
    client: TestClient, home: Path
) -> None:
    session_id = start_shell(client, home / "projects")
    url = f"/api/sessions/{session_id}/answers-mode"

    def answers_all() -> bool:
        return bool(client.get("/api/sessions").json()[0]["answers_all"])

    assert answers_all()
    assert client.put(url, json={"all_texts": False}).status_code == 204
    assert not answers_all()
    # Every device asks the same server; a restart of the agent keeps it.
    assert client.post(f"/api/sessions/{session_id}/restart").status_code == 200
    assert not answers_all()
    assert client.delete(f"/api/sessions/{session_id}").status_code == 204
    assert start_shell(client, home / "projects") == session_id
    assert answers_all()
    assert (
        client.put("/api/sessions/nope/answers-mode", json={"all_texts": True}).status_code == 404
    )


def test_scheduled_prompt_waits_for_its_time_and_an_idle_agent(
    config: Config, clock: FakeClock, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(home / "state"))
    monkeypatch.setattr("agent_orc.api.AGENT_CHECK_SECONDS", 0.1)
    with TestClient(
        create_app(config, new_credentials(PASSWORD), static_dir=None, clock=clock)
    ) as client:
        client.post("/api/login", json={"password": PASSWORD})
        session_id = start_shell(client, home / "projects" / "a")
        assert wait_for_text(client, session_id, "READY")
        url = f"/api/sessions/{session_id}/scheduled"
        planned = client.post(url, json={"text": "later please", "at": clock.now + 60}).json()
        assert planned["reason"] == "user"
        listed = client.get("/api/sessions").json()[0]["scheduled"]
        assert [p["text"] for p in listed] == ["later please"]
        time.sleep(0.5)
        assert "later please" not in client.get(f"/api/sessions/{session_id}/text").json()["text"]

        # Due, but the agent is working: it waits for the end of the answer.
        store_activity(session_id, busy=True)
        clock.advance(61)
        time.sleep(0.5)
        assert client.get("/api/sessions").json()[0]["scheduled"] != []
        store_activity(session_id, busy=False)
        assert wait_for_text(client, session_id, "later please")
        assert client.get("/api/sessions").json()[0]["scheduled"] == []

        # Removed before it is due: never typed.
        removed = client.post(url, json={"text": "never", "at": clock.now + 60}).json()
        assert client.delete(f"/api/scheduled/{removed['id']}").status_code == 204
        assert client.delete(f"/api/scheduled/{removed['id']}").status_code == 404
        assert (
            client.post("/api/sessions/unknown/scheduled", json={"text": "x", "at": 0}).status_code
            == 404
        )


def test_agent_stopped_by_its_limit_resumes_after_the_reset(
    config: Config, clock: FakeClock, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(home / "state"))
    monkeypatch.setattr("agent_orc.api.AGENT_CHECK_SECONDS", 0.1)
    shell = config.agents["shell"].model_copy(update={"quota": "claude"})
    limited_config = config.model_copy(update={"agents": {**config.agents, "shell": shell}})
    with TestClient(
        create_app(limited_config, new_credentials(PASSWORD), static_dir=None, clock=clock)
    ) as client:
        client.post("/api/login", json={"password": PASSWORD})
        session_id = start_shell(client, home / "projects" / "a")
        assert wait_for_text(client, session_id, "READY")
        reset = clock.now + 3600
        store_status(
            session_id,
            {
                "model": {"display_name": "Opus"},
                "rate_limits": {
                    "five_hour": {"used_percentage": 100, "resets_at": reset},
                    "seven_day": {"used_percentage": 50, "resets_at": reset + 86400},
                },
            },
        )
        # What the StopFailure hook (agent-orc agent-limited) leaves behind.
        mark_limited(session_id)
        for _ in range(30):
            planned = client.get("/api/sessions").json()[0]["scheduled"]
            if planned:
                break
            time.sleep(0.1)
        resume = config.limit_resume
        assert [(p["reason"], p["text"], p["at"]) for p in planned] == [
            ("limit", resume.prompt, reset + resume.delay_seconds)
        ]
        clock.advance(3600 + resume.delay_seconds)
        assert wait_for_text(client, session_id, resume.prompt)

        # Stopping the agent drops what it still had planned.
        client.post(f"/api/sessions/{session_id}/scheduled", json={"text": "x", "at": 0})
        client.delete(f"/api/sessions/{session_id}")
        assert client.get("/api/sessions").json() == []
        assert read_scheduled() == []


CARD_HOLD = Hold(
    "vllm-research",
    "vllm-research Messung",
    None,
    None,
    "2026-11-14T20:55:00+01:00",
    "active",
    None,
    None,
    None,
)


def card_gate_app(config: Config, clock: FakeClock, hold: dict[str, Any]) -> TestClient:
    """An app with a card gate whose GPU-Orc is `hold` (the answer of its hold query; the
    "hold" key None: free) and whose backend answers at once."""
    raw = config.model_dump(mode="json")
    raw["backends"] = {
        "local": {
            "label": "Local",
            "base_urls": ["http://127.0.0.1:1"],
            "key": "k",
            "key_variable": "ANTHROPIC_API_KEY",
            "gpu_orc": {"port": 5070},
        }
    }
    raw["card_gate"] = {
        "port": free_port(),
        "refusal": "held: {reason}",
        "resume_prompt": "Cards are free again.",
        "check_seconds": 30,
    }
    gated = Config.model_validate(raw)
    return TestClient(create_app(gated, new_credentials(PASSWORD), static_dir=None, clock=clock))


def fake_gpu_orc(monkeypatch: pytest.MonkeyPatch, hold: dict[str, Any]) -> list[int]:
    """Replace the hold query; the list counts the questions."""
    asked: list[int] = []

    def held(*_: Any) -> Hold | None:
        asked.append(1)
        return hold["hold"]  # type: ignore[no-any-return]

    monkeypatch.setattr("agent_orc.api.held", held)
    monkeypatch.setattr("agent_orc.api.reachable_base_url", lambda *_: "http://127.0.0.1:1")
    monkeypatch.setattr("agent_orc.api.AGENT_CHECK_SECONDS", 0.1)
    return asked


def test_a_session_turned_away_by_the_gate_waits_on_its_card_and_is_woken_after_the_hold(
    config: Config, clock: FakeClock, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(home / "state"))
    hold: dict[str, Any] = {"hold": CARD_HOLD}
    asked = fake_gpu_orc(monkeypatch, hold)
    with card_gate_app(config, clock, hold) as client:
        client.post("/api/login", json={"password": PASSWORD})
        session_id = start_shell(client, home / "projects" / "a")
        assert wait_for_text(client, session_id, "READY")
        assert client.get("/api/sessions").json()[0]["waiting_for_cards"] is None
        client.app.state.turned_away.add(session_id, "local", CARD_HOLD.reason)  # type: ignore[attr-defined]
        # (a) the card says what it waits for
        waiting = client.get("/api/sessions").json()[0]["waiting_for_cards"]
        assert waiting["reason"] == CARD_HOLD.reason
        assert waiting["since"]

        # (b) while the hold lasts, GPU-Orc is asked and nothing is typed
        for _ in range(30):
            if asked:
                break
            time.sleep(0.1)
        assert asked
        time.sleep(0.5)
        assert (
            "Cards are free again."
            not in client.get(f"/api/sessions/{session_id}/text").json()["text"]
        )
        assert client.get("/api/sessions").json()[0]["waiting_for_cards"] is not None

        # (c) the hold ends: the prompt is typed and the entry goes
        hold["hold"] = None
        clock.advance(31)
        assert wait_for_text(client, session_id, "Cards are free again.")
        for _ in range(30):
            if client.get("/api/sessions").json()[0]["waiting_for_cards"] is None:
                break
            time.sleep(0.1)
        assert client.get("/api/sessions").json()[0]["waiting_for_cards"] is None


def test_a_session_that_ended_leaves_the_gates_list_without_being_typed_to(
    config: Config, clock: FakeClock, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(home / "state"))
    hold: dict[str, Any] = {"hold": None}
    asked = fake_gpu_orc(monkeypatch, hold)
    with card_gate_app(config, clock, hold) as client:
        client.post("/api/login", json={"password": PASSWORD})
        session_id = start_shell(client, home / "projects" / "a")
        assert wait_for_text(client, session_id, "READY")
        turned_away = client.app.state.turned_away  # type: ignore[attr-defined]
        client.delete(f"/api/sessions/{session_id}")
        turned_away.add(session_id, "local", "gone")
        for _ in range(30):
            if not turned_away.waiting():
                break
            time.sleep(0.1)
        # (d) removed, and GPU-Orc was not even asked for it
        assert turned_away.waiting() == {}
        assert asked == []


def test_a_further_agent_in_a_folder_needs_a_suffix_and_gets_it(
    client: TestClient, home: Path
) -> None:
    folder = home / "projects" / "a"
    folder.mkdir()
    body = {
        "profile": "named",
        "path": str(folder),
        "resume": False,
        "effort": None,
        "ultracode": False,
        "conversation": None,
    }
    first = client.post("/api/sessions", json=body).json()
    assert wait_for_text(client, first["id"], "named a [none]")
    # The folder has its agent: another one needs a suffix, of allowed characters.
    assert client.post("/api/sessions", json=body).status_code == 409
    assert client.post("/api/sessions", json={**body, "suffix": "a.b"}).status_code == 422
    review = client.post("/api/sessions", json={**body, "suffix": "Review"}).json()
    assert review["id"] != first["id"]
    assert wait_for_text(client, review["id"], "named a-Review [Review]")
    listed = {s["id"]: s["name"] for s in client.get("/api/sessions").json()}
    assert (listed[first["id"]], listed[review["id"]]) == ("a", "a-Review")
    assert client.post("/api/sessions", json={**body, "suffix": "Review"}).status_code == 409


def test_answers_seen_only_go_forward_and_show_on_every_device(
    config: Config, clock: FakeClock, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(home / "state"))
    # As a context manager the client keeps one event loop, as the server has (uvicorn).
    with TestClient(
        create_app(config, new_credentials(PASSWORD), static_dir=None, clock=clock)
    ) as client:
        client.post("/api/login", json={"password": PASSWORD})
        session_id = start_shell(client, home / "projects")
        assert client.get("/api/sessions").json()[0]["answers_seen"] == ""
        url = f"/api/sessions/{session_id}/answers-seen"
        assert client.put(url, json={"time": "2026-10-09T18:00:00.000Z"}).status_code == 204
        # A device that saw less (an older answer) changes nothing.
        assert client.put(url, json={"time": "2026-10-09T17:00:00.000Z"}).status_code == 204
        seen = client.get("/api/sessions").json()[0]["answers_seen"]
        assert seen == "2026-10-09T18:00:00.000Z"
        # Several marks at once (a page marks every answer it shows): the latest time stays.
        times = [f"2026-10-09T19:{minute:02d}:00.000Z" for minute in range(30)]
        with ThreadPoolExecutor() as pool:
            list(pool.map(lambda time: client.put(url, json={"time": time}), times))
        assert client.get("/api/sessions").json()[0]["answers_seen"] == times[-1]
        unknown = {"time": "2026-10-09T18:00:00.000Z"}
        assert client.put("/api/sessions/gone/answers-seen", json=unknown).status_code == 404


def test_message_is_submitted_after_a_long_text(client: TestClient, home: Path) -> None:
    session = start_shell(client, home / "projects" / "a")
    assert wait_for_text(client, session, "READY")
    # Longer than several typed pieces: the Enter must still come after the whole text.
    text = "word " * 200 + "END"
    response = client.post(f"/api/sessions/{session}/message", json={"text": text})
    assert response.status_code == 204
    # cat prints a line only once it is submitted: the echo plus cat's own copy.
    assert wait_for_text(client, session, "END", count=2)
    assert client.post("/api/sessions/gone/message", json={"text": "x"}).status_code == 404


def test_broadcast_types_into_every_chosen_agent(client: TestClient, home: Path) -> None:
    first = start_shell(client, home / "projects" / "a")
    assert wait_for_text(client, first, "READY")
    second = start_shell(client, home / "projects" / "b")
    assert wait_for_text(client, second, "READY")
    response = client.post(
        "/api/broadcast", json={"sessions": [first, second], "text": "commit and push"}
    )
    assert response.status_code == 204
    assert wait_for_text(client, first, "commit and push")
    assert wait_for_text(client, second, "commit and push")
    # An unknown agent is refused before anything is typed.
    refused = client.post("/api/broadcast", json={"sessions": [first, "gone"], "text": "nope"})
    assert refused.status_code == 404
    time.sleep(0.3)
    assert "nope" not in client.get(f"/api/sessions/{first}/text").json()["text"]


def test_broadcast_drafts_type_nothing_and_return_each_agents_text(
    client: TestClient, home: Path
) -> None:
    session = start_shell(client, home / "projects" / "a")
    assert wait_for_text(client, session, "READY")
    response = client.post(
        "/api/broadcast/drafts", json={"sessions": [session], "text": "draft note"}
    )
    assert response.json() == {session: "draft note"}
    time.sleep(0.3)
    assert "draft note" not in client.get(f"/api/sessions/{session}/text").json()["text"]
    refused = client.post("/api/broadcast/drafts", json={"sessions": ["gone"], "text": "x"})
    assert refused.status_code == 404


def test_raw_file_is_served_without_running_its_scripts(client: TestClient, home: Path) -> None:
    picture = home / "projects" / "logo.svg"
    picture.write_text('<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>')
    shown = client.get("/api/files/raw", params={"path": str(picture)})
    assert shown.status_code == 200
    assert shown.content == picture.read_bytes()
    assert shown.headers["content-type"].startswith("image/svg+xml")
    assert shown.headers["content-security-policy"] == "sandbox"
    assert shown.headers["content-disposition"].startswith("inline")
    saved = client.get("/api/files/raw", params={"path": str(picture), "download": True})
    assert saved.headers["content-disposition"].startswith("attachment")
    assert client.get("/api/files/raw", params={"path": str(home / "projects")}).status_code == 404
    secret = home / "private" / "secret.txt"
    secret.write_text("x")
    assert client.get("/api/files/raw", params={"path": str(secret)}).status_code == 403


def test_page_view_runs_scripts_or_has_the_origin(client: TestClient, home: Path) -> None:
    site = home / "projects" / "my site"
    site.mkdir()
    (site / "index.html").write_text('<link rel="stylesheet" href="style.css"><p>Hallo</p>')
    (site / "style.css").write_text("p { color: red }")
    page = client.get(f"/api/files/view{site}/index.html")
    assert page.status_code == 200
    assert page.headers["content-type"].startswith("text/html")
    # By default nothing runs, and the page may load what lies beside it (with the login).
    assert page.headers["content-security-policy"] == "sandbox allow-same-origin"
    assert client.get(f"/api/files/view{site}/style.css").text == "p { color: red }"
    # Scripts only without the origin: never both, or a script could lift the sandbox.
    scripted = client.get(f"/api/files/view{site}/index.html", params={"scripts": True})
    assert scripted.headers["content-security-policy"] == "sandbox allow-scripts"
    assert client.get(f"/api/files/view{site}").status_code == 404
    secret = home / "private" / "secret.html"
    secret.write_text("x")
    assert client.get(f"/api/files/view{secret}").status_code == 403


def test_existing_paths_of_an_agents_output(
    client: TestClient, home: Path, caplog: pytest.LogCaptureFixture
) -> None:
    project = home / "projects" / "demo"
    (project / "src").mkdir(parents=True)
    (project / "src" / "main.py").write_text("print()")
    (home / "private" / "secret.txt").write_text("x")
    candidates = [
        "src/main.py",
        "src",
        str(project / "src" / "main.py"),
        "missing.py",
        # Exists, but outside the scope: not offered.
        "~/private/secret.txt",
        # A ~ with a user that does not exist is skipped, with a warning.
        "~nobody-by-this-name/notes.md",
    ]
    found = client.post(
        "/api/files/existing", json={"base": str(project), "candidates": candidates}
    ).json()
    main = {"path": str(project / "src" / "main.py"), "kind": "file"}
    assert found == {
        "src/main.py": main,
        "src": {"path": str(project / "src"), "kind": "folder"},
        str(project / "src" / "main.py"): main,
    }
    assert "~nobody-by-this-name/notes.md" in caplog.text


def test_a_terminal_opens_next_to_the_folders_agent(client: TestClient, home: Path) -> None:
    folder = home / "projects"
    agent = {
        "profile": "sleeper",
        "path": str(folder),
        "resume": False,
        "effort": None,
        "ultracode": False,
        "conversation": None,
    }
    agent_id = client.post("/api/sessions", json=agent).json()["id"]
    terminal_id = start_shell(client, folder)
    listed = {s["id"]: s["terminal"] for s in client.get("/api/sessions").json()}
    assert listed == {agent_id: False, terminal_id: True}
    agents = {a["name"]: a["terminal"] for a in client.get("/api/agents").json()}
    assert agents["shell"] is True and agents["sleeper"] is False
    # A second agent stays refused, the terminal is only one per folder as well.
    assert client.post("/api/sessions", json=agent).status_code == 409
    assert client.post("/api/sessions", json={**agent, "profile": "shell"}).status_code == 409


def test_extra_keys_arranged_for_every_device(
    client: TestClient, config: Config, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(home / "state"))
    default = client.get("/api/terminal").json()
    assert default["keys_arranged"] is False
    assert default["keys"][0][0]["label"] == config.terminal.keys[0][0].label

    rows = [
        [{"label": "^C", "send": "\x03"}, {"label": "Ctrl", "modifier": "ctrl"}],
        # A text key: Enter follows the text.
        [{"label": "compact", "send": "/compact", "submit": True}],
    ]
    assert client.put("/api/terminal/keys", json=rows).status_code == 204
    arranged = client.get("/api/terminal").json()
    assert arranged["keys_arranged"] is True
    assert [[k["label"] for k in row] for row in arranged["keys"]] == [["^C", "Ctrl"], ["compact"]]
    assert arranged["keys"][1][0] == {
        "label": "compact",
        "send": "/compact",
        "modifier": None,
        "submit": True,
        "title": None,
    }
    # A text key needs its text; a key is either a sequence or a modifier.
    broken = [[{"label": "x", "modifier": "ctrl", "submit": True}]]
    assert client.put("/api/terminal/keys", json=broken).status_code == 422

    assert client.delete("/api/terminal/keys").status_code == 204
    assert client.get("/api/terminal").json() == default


def test_a_chosen_model_gets_its_levels_and_environment(client: TestClient, home: Path) -> None:
    assert client.get("/api/agents/chooser/models").json() == [
        {"name": "thinker", "note": "free until Friday"},
        {"name": "plain", "note": None},
    ]
    assert client.get("/api/agents/chooser/levels", params={"model": "thinker"}).json() == [
        "low",
        "high",
    ]
    assert client.get("/api/agents/chooser/levels", params={"model": "plain"}).json() == []
    agents = {a["name"]: a for a in client.get("/api/agents").json()}
    assert agents["chooser"]["models"] is True and agents["sleeper"]["models"] is False
    assert agents["chooser"]["hint"] == "Stop the other model first."
    assert agents["sleeper"]["hint"] is None

    def start(folder: Path, model: str | None, effort: str | None) -> Any:
        folder.mkdir()
        body = {
            "profile": "chooser",
            "path": str(folder),
            "model": model,
            "resume": False,
            "effort": effort,
            "ultracode": False,
            "conversation": None,
        }
        return client.post("/api/sessions", json=body)

    thinker = start(home / "projects" / "a", "thinker", "high").json()
    assert thinker["chosen_model"] == "thinker"
    assert wait_for_text(client, thinker["id"], "started thinker [high]")
    plain = start(home / "projects" / "b", "plain", None).json()
    # No levels for this model: no level stored and no effort in the environment.
    assert wait_for_text(client, plain["id"], "started plain []")
    listed = {s["id"]: s["effort_levels"] for s in client.get("/api/sessions").json()}
    assert listed == {thinker["id"]: ["low", "high"], plain["id"]: []}

    # A level the model does not take, a model the profile does not offer, or none at all.
    assert start(home / "projects" / "c", "thinker", "medium").status_code == 422
    assert start(home / "projects" / "d", "other", None).status_code == 422
    assert start(home / "projects" / "e", None, None).status_code == 422

    # A restart keeps the model and gives the folder's level again.
    client.post(f"/api/sessions/{thinker['id']}/restart")
    assert wait_for_text(client, thinker["id"], "resumed thinker [high]")


def test_an_agent_without_a_stored_model_is_restarted_with_a_chosen_one(
    client: TestClient, home: Path, socket_name: str
) -> None:
    folder = home / "projects" / "old"
    folder.mkdir()
    body = {
        "profile": "chooser",
        "path": str(folder),
        "model": "thinker",
        "resume": False,
        "effort": "high",
        "ultracode": False,
        "conversation": None,
    }
    session = client.post("/api/sessions", json=body).json()["id"]
    assert wait_for_text(client, session, "started thinker [high]")
    # Started before the choice of models existed: tmux holds no model for it.
    subprocess.run(
        ["tmux", "-L", socket_name, "set-option", "-t", f"={session}:", "@orc_model", ""],
        check=True,
    )
    restart = f"/api/sessions/{session}/restart"
    assert client.post(restart).status_code == 422
    assert client.post(restart, json={"model": "other"}).status_code == 422
    chosen = client.post(restart, json={"model": "thinker"})
    assert chosen.status_code == 200
    assert chosen.json()["chosen_model"] == "thinker"
    assert wait_for_text(client, session, "resumed thinker [high]")
    # From now on the restart keeps it.
    client.post(restart)
    assert client.get("/api/sessions").json()[0]["chosen_model"] == "thinker"


def start_with_model(
    client: TestClient, home: Path, profile: str, model: str, effort: str | None = None
) -> str:
    body = {
        "profile": profile,
        "path": str(home / "projects"),
        "model": model,
        "resume": False,
        "effort": effort,
        "ultracode": False,
        "conversation": None,
    }
    session_id: str = client.post("/api/sessions", json=body).json()["id"]
    return session_id


def pane_process(socket_name: str, session_id: str) -> str:
    target = f"={session_id}:"
    return subprocess.run(
        ["tmux", "-L", socket_name, "display-message", "-p", "-t", target, "#{pane_pid}"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()  # fmt: skip


def test_model_switches_in_place_where_the_agent_can(
    client: TestClient, home: Path, socket_name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("agent_orc.effort.PROTECT_SECONDS", 0.3)
    session_id = start_with_model(client, home, "swapper", "thinker")
    assert wait_for_text(client, session_id, "started thinker")
    process = pane_process(socket_name, session_id)
    url = f"/api/sessions/{session_id}/model"
    assert client.post(url, json={"model": "other"}).status_code == 422
    # Typing into a busy agent would mix with its work: the change waits for the end of the answer.
    store_activity(session_id, busy=True)
    assert client.post(url, json={"model": "plain"}).json() == {"applied": False}
    assert client.get("/api/sessions").json()[0]["pending_model"] == "plain"
    assert client.delete(url).status_code == 204
    assert client.get("/api/sessions").json()[0]["pending_model"] is None
    store_activity(session_id, busy=False)
    assert client.post(url, json={"model": "plain"}).json() == {"applied": True}
    assert client.get("/api/sessions").json()[0]["chosen_model"] == "plain"
    # Typed into the running agent (the terminal echoes it), which keeps running, and its
    # question was answered.
    assert wait_for_text(client, session_id, "/model plain")
    assert wait_for_text(client, session_id, "confirmed")
    assert pane_process(socket_name, session_id) == process


def test_model_and_level_change_together_in_place(
    client: TestClient, home: Path, socket_name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("agent_orc.effort.PROTECT_SECONDS", 0.3)
    session_id = start_with_model(client, home, "swapper", "thinker")
    assert wait_for_text(client, session_id, "started thinker")
    process = pane_process(socket_name, session_id)
    url = f"/api/sessions/{session_id}/model"
    # The model it has: only the level changes, as the card's own control does it.
    assert client.post(url, json={"model": "thinker", "effort": "high"}).json() == {"applied": True}
    assert wait_for_text(client, session_id, "/effort high")
    assert client.get("/api/sessions").json()[0]["effort"] == "high"
    # Another model and level in one go, the agent going on.
    assert client.post(url, json={"model": "plain", "effort": "low"}).json() == {"applied": True}
    assert wait_for_text(client, session_id, "/model plain")
    assert wait_for_text(client, session_id, "/effort low")
    shown = client.get("/api/sessions").json()[0]
    assert (shown["chosen_model"], shown["effort"]) == ("plain", "low")
    assert pane_process(socket_name, session_id) == process
    assert client.post(url, json={"model": "thinker", "effort": "max"}).status_code == 422
    # A busy agent waits for the end of its answer with both.
    store_activity(session_id, busy=True)
    assert client.post(url, json={"model": "thinker", "effort": "high"}).json() == {
        "applied": False
    }
    assert client.get("/api/sessions").json()[0]["pending_model"] == "thinker"


def test_context_is_cleared_or_shrunk_in_place_for_an_idle_agent(
    client: TestClient, home: Path, socket_name: str
) -> None:
    session_id = start_with_model(client, home, "swapper", "thinker")
    assert wait_for_text(client, session_id, "started thinker")
    process = pane_process(socket_name, session_id)
    clear = f"/api/sessions/{session_id}/context/clear"
    store_activity(session_id, busy=True)
    assert client.post(clear).status_code == 409
    store_activity(session_id, busy=False)
    assert client.post(clear).status_code == 204
    assert client.post(f"/api/sessions/{session_id}/context/compact").status_code == 204
    # Typed into the running agent (the terminal echoes it), which keeps running.
    assert wait_for_text(client, session_id, "/clear")
    assert wait_for_text(client, session_id, "/compact")
    assert pane_process(socket_name, session_id) == process
    assert client.post(f"/api/sessions/{session_id}/context/other").status_code == 422
    agents = {agent["name"]: agent for agent in client.get("/api/agents").json()}
    assert agents["swapper"]["context_actions"] == ["clear", "compact"]
    assert agents["chooser"]["context_actions"] == []


def test_context_of_an_agent_without_the_command_is_left_alone(
    client: TestClient, home: Path
) -> None:
    session_id = start_with_model(client, home, "chooser", "thinker", effort="high")
    assert client.post(f"/api/sessions/{session_id}/context/clear").status_code == 422
    assert client.post(f"/api/sessions/{session_id}/context/compact").status_code == 422


def test_pending_model_is_typed_in_when_the_agent_is_done(
    config: Config, clock: FakeClock, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(home / "state"))
    monkeypatch.setattr("agent_orc.api.AGENT_CHECK_SECONDS", 0.1)
    monkeypatch.setattr("agent_orc.effort.PROTECT_SECONDS", 0.3)
    # The context manager runs the app's lifespan, i.e. the background watcher.
    with TestClient(
        create_app(config, new_credentials(PASSWORD), static_dir=None, clock=clock)
    ) as client:
        client.post("/api/login", json={"password": PASSWORD})
        session_id = start_with_model(client, home, "swapper", "thinker")
        store_activity(session_id, busy=True)
        client.post(f"/api/sessions/{session_id}/model", json={"model": "plain"})
        time.sleep(0.5)
        assert client.get("/api/sessions").json()[0]["pending_model"] == "plain"

        store_activity(session_id, busy=False)
        assert wait_for_text(client, session_id, "/model plain")
        # The model is noted once the agent's rewrite of the protected file has been undone.
        for _ in range(30):
            if client.get("/api/sessions").json()[0]["chosen_model"] == "plain":
                break
            time.sleep(0.1)
        assert client.get("/api/sessions").json()[0]["chosen_model"] == "plain"
        assert client.get("/api/sessions").json()[0]["pending_model"] is None


def test_model_change_restarts_an_agent_that_cannot_switch_in_place(
    client: TestClient, home: Path, socket_name: str
) -> None:
    session_id = start_with_model(client, home, "chooser", "thinker", effort="high")
    assert wait_for_text(client, session_id, "started thinker")
    process = pane_process(socket_name, session_id)
    client.put(f"/api/sessions/{session_id}/answers-mode", json={"all_texts": False})
    switched = client.post(f"/api/sessions/{session_id}/model", json={"model": "plain"})
    assert switched.json() == {"applied": True}
    assert client.get("/api/sessions").json()[0]["chosen_model"] == "plain"
    assert wait_for_text(client, session_id, "resumed plain")
    assert pane_process(socket_name, session_id) != process
    # The same agent going on with another model keeps its switches.
    assert client.get("/api/sessions").json()[0]["answers_all"] is False


def test_change_notifier_wakes_listeners_from_other_threads() -> None:
    async def scenario() -> list[str]:
        notifier = ChangeNotifier()
        stream = notifier.stream()
        received = [await anext(stream)]
        await asyncio.to_thread(notifier.notify)
        received.append(await anext(stream))
        await stream.aclose()
        assert not notifier._listeners
        return received

    assert asyncio.run(scenario()) == [": connected\n\n", "data: changed\n\n"]


def test_notebooks_are_kept_renamed_and_deleted(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    assert client.get("/api/notebooks").json() == {}
    ideas = {
        "notes": [{"title": "Link", "text": "https://example.org"}],
        "folders": [{"name": "Code", "notes": [{"title": "Snippet", "text": "```\nls\n```"}]}],
    }
    empty: dict[str, list[object]] = {"notes": [], "folders": []}
    assert client.put("/api/notebooks/Ideen", json=ideas).status_code == 204
    assert client.put("/api/notebooks/Arbeit", json=empty).status_code == 204
    assert client.get("/api/notebooks").json() == {"Ideen": ideas, "Arbeit": empty}
    renamed = client.put("/api/notebooks/Ideen/name", json={"name": "Einfälle"})
    assert renamed.status_code == 204
    # The tab keeps its position.
    assert list(client.get("/api/notebooks").json()) == ["Einfälle", "Arbeit"]
    taken = client.put("/api/notebooks/Einfälle/name", json={"name": "Arbeit"})
    assert taken.status_code == 409
    assert client.put("/api/notebooks/Gibt-es-nicht/name", json={"name": "X"}).status_code == 404
    assert client.delete("/api/notebooks/Arbeit").status_code == 204
    assert client.delete("/api/notebooks/Arbeit").status_code == 404
    assert list(client.get("/api/notebooks").json()) == ["Einfälle"]


def test_deleted_notebooks_folders_and_notes_wait_in_the_trash(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    link = {"title": "Link", "text": "https://example.org"}
    snippet = {"title": "Snippet", "text": "ls"}
    ideas = {"notes": [link], "folders": [{"name": "Code", "notes": [snippet]}]}
    client.put("/api/notebooks/Ideen", json=ideas)
    assert client.delete("/api/notebooks/Ideen/notes/0", params={"folder": 0}).status_code == 204
    assert client.delete("/api/notebooks/Ideen/notes/0").status_code == 204
    assert client.delete("/api/notebooks/Ideen/notes/0").status_code == 404
    assert client.delete("/api/notebooks/Ideen/folders/0").status_code == 204
    assert client.get("/api/notebooks").json() == {"Ideen": {"notes": [], "folders": []}}
    assert client.delete("/api/notebooks/Ideen").status_code == 204
    trash = client.get("/api/notes/trash").json()
    # Newest first; a note remembers its folder.
    assert [(entry["kind"], entry["folder"]) for entry in trash] == [
        ("notebook", None),
        ("folder", None),
        ("note", None),
        ("note", "Code"),
    ]
    snippet_entry, link_entry, folder_entry, notebook_entry = reversed(trash)
    # A note of a notebook that is gone makes it again, and goes back into its folder once
    # that is back.
    restored = client.post(f"/api/notes/trash/{link_entry['id']}/restore", json={})
    assert restored.json() == {"notebook": "Ideen"}
    client.post(f"/api/notes/trash/{folder_entry['id']}/restore", json={})
    client.post(f"/api/notes/trash/{snippet_entry['id']}/restore", json={})
    assert client.get("/api/notebooks").json() == {
        "Ideen": {"notes": [link], "folders": [{"name": "Code", "notes": [snippet]}]}
    }
    # The deleted notebook's name is taken now: it comes back under another.
    taken = client.post(f"/api/notes/trash/{notebook_entry['id']}/restore", json={})
    assert taken.status_code == 409
    renamed = client.post(
        f"/api/notes/trash/{notebook_entry['id']}/restore", json={"name": "Ideen (2)"}
    )
    assert renamed.json() == {"notebook": "Ideen (2)"}
    assert list(client.get("/api/notebooks").json()) == ["Ideen", "Ideen (2)"]
    assert client.get("/api/notes/trash").json() == []
    client.delete("/api/notebooks/Ideen (2)")
    client.delete("/api/notebooks/Ideen/notes/0")
    first, second = client.get("/api/notes/trash").json()
    assert client.delete(f"/api/notes/trash/{first['id']}").status_code == 204
    assert client.delete(f"/api/notes/trash/{first['id']}").status_code == 404
    assert [entry["id"] for entry in client.get("/api/notes/trash").json()] == [second["id"]]
    assert client.delete("/api/notes/trash").status_code == 204
    assert client.get("/api/notes/trash").json() == []


def test_a_note_file_is_stored_served_and_refused_outside_its_folder(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    stored = client.post("/api/notes/files", params={"name": "plan.pdf"}, content=b"%PDF-1.4")
    url = stored.json()["url"]
    assert url.startswith("api/notes/files/") and url.endswith("-plan.pdf")
    shown = client.get("/" + url)
    assert shown.status_code == 200 and shown.content == b"%PDF-1.4"
    # A PDF is for the browser's viewer, which the sandbox of other files would block.
    assert "content-security-policy" not in shown.headers
    picture = client.post("/api/notes/files", params={"name": "a.svg"}, content=b"<svg/>")
    assert client.get("/" + picture.json()["url"]).headers["content-security-policy"] == "sandbox"
    assert client.get("/api/notes/files/nope.png").status_code == 404
    assert client.get("/api/notes/files/..%2Fnotebooks.json").status_code == 404


def test_sending_a_note_brings_its_files_into_the_agents_folder(
    client: TestClient, home: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    session = start_shell(client, home / "projects" / "a")
    assert wait_for_text(client, session, "READY")
    url = client.post("/api/notes/files", params={"name": "foto.png"}, content=b"png").json()["url"]
    text = f"Schau dir das an: ![Foto]({url}) und [Plan]({url})"
    response = client.post("/api/broadcast/drafts", json={"sessions": [session], "text": text})
    assert response.json()[session].startswith("Schau dir das an: @.agent-orc/uploads/")
    copies = list((home / "projects" / "a" / ".agent-orc" / "uploads").glob("*foto*.png"))
    # One copy per link, each with the file's content.
    assert len(copies) == 2 and all(copy.read_bytes() == b"png" for copy in copies)


def test_answers_come_from_the_transcript_the_agent_reports(
    client: TestClient, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(home / "state"))
    session_id = start_shell(client, home / "projects" / "a")
    answers = f"/api/sessions/{session_id}/answers"

    def version() -> str | None:
        listed: str | None = client.get("/api/sessions").json()[0]["transcript_version"]
        return listed

    # Before the agent has reported where its transcript is: nothing.
    assert client.get(answers).json() == []
    assert version() is None
    transcript = home / ".claude" / "projects" / "-a" / "conversation.jsonl"
    transcript.parent.mkdir(parents=True)
    # Claude reports the path at start but creates the file with the first message only.
    store_status(session_id, {"model": {"display_name": "M"}, "transcript_path": str(transcript)})
    assert client.get(answers).json() == []
    assert version() is None
    lines = [
        {
            "type": "user",
            "uuid": "u1",
            "timestamp": "2026-10-06T10:00:00Z",
            "message": {"content": "Frage"},
        },
        {
            "type": "assistant",
            "uuid": "a2",
            "timestamp": "2026-10-06T10:00:05Z",
            "message": {"content": [{"type": "text", "text": "Antwort"}]},
        },
    ]
    transcript.write_text(json.dumps(lines[0]) + "\n", encoding="utf-8")
    first = version()
    # Each entry the agent writes changes it: the answers view loads again only then.
    transcript.write_text("\n".join(json.dumps(line) for line in lines), encoding="utf-8")
    assert first is not None and version() not in (None, first)
    turns = client.get(answers).json()
    shown = [(t["prompt"], [x["text"] for x in t["texts"]]) for t in turns]
    assert shown == [("Frage", ["Antwort"])]
    later = [
        {
            "type": "user",
            "uuid": "u3",
            "timestamp": "2026-10-06T10:01:00Z",
            "message": {"content": "Noch eine"},
        },
        {
            "type": "assistant",
            "uuid": "a4",
            "timestamp": "2026-10-06T10:01:05Z",
            "message": {"content": [{"type": "text", "text": "Zweite"}]},
        },
    ]
    transcript.write_text("\n".join(json.dumps(line) for line in lines + later), encoding="utf-8")
    # From the newest request the view has on: it (which may have grown) and what came after.
    since = client.get(answers, params={"since_turn": "u1"}).json()
    assert [t["id"] for t in since] == ["u1", "u3"]
    assert [t["id"] for t in client.get(answers, params={"since_turn": "u3"}).json()] == ["u3"]
    # A request that is no longer among the last ones: all of them, as without it.
    unknown = client.get(answers, params={"since_turn": "gone"}).json()
    assert [t["id"] for t in unknown] == ["u1", "u3"]
    transcript.write_text("\n".join(json.dumps(line) for line in lines), encoding="utf-8")
    # A path outside Claude's own transcripts is not read, whatever the status says.
    outside = home / "projects" / "secret.jsonl"
    outside.write_text(transcript.read_text(encoding="utf-8"), encoding="utf-8")
    store_status(session_id, {"model": {"display_name": "M"}, "transcript_path": str(outside)})
    assert client.get(answers).json() == []
    assert client.get("/api/sessions/nope/answers").status_code == 404


def test_answers_go_on_across_a_handover_to_a_fresh_session(
    client: TestClient,
    config: Config,
    clock: FakeClock,
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(home / "state"))
    session_id = start_shell(client, home / "projects" / "a")
    folder = home / ".claude" / "projects" / "-a"
    folder.mkdir(parents=True)

    def conversation(name: str, prompt: str, answer: str, minute: int) -> Path:
        path = folder / name
        lines = [
            {"type": "user", "uuid": f"u-{name}", "timestamp": f"2026-10-25T10:{minute:02}:00Z",
             "message": {"content": prompt}},
            {"type": "assistant", "uuid": f"a-{name}",
             "timestamp": f"2026-10-25T10:{minute:02}:05Z",
             "message": {"content": [{"type": "text", "text": answer}]}},
        ]  # fmt: skip
        path.write_text("\n".join(json.dumps(line) for line in lines), encoding="utf-8")
        return path

    before = conversation("before.jsonl", "Frage vorher", "Antwort vorher", 0)
    after = conversation("after.jsonl", "Lies die Übergabe", "Weiter geht's", 30)
    store_status(session_id, {"model": {"display_name": "M"}, "transcript_path": str(after)})
    # What Agent-Orc noted at its /clear (see handover.py).
    state = read_state()
    state.progress[session_id] = "resumed"
    state.previous[session_id] = [str(before)]
    write_state(state)
    # A restart of the service reads it back; the answers run on over both conversations.
    app = create_app(config, new_credentials(PASSWORD), static_dir=None, clock=clock)
    restarted = TestClient(app)
    restarted.post("/api/login", json={"password": PASSWORD})
    answers = restarted.get(f"/api/sessions/{session_id}/answers").json()
    assert [t["prompt"] for t in answers] == ["Frage vorher", "Lies die Übergabe"]


def test_a_picture_of_a_request_is_served_from_the_transcript(
    client: TestClient, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(home / "state"))
    session_id = start_shell(client, home / "projects" / "a")
    picture = {
        "type": "image",
        "source": {"type": "base64", "media_type": "image/png", "data": "cG5nLWJ5dGVz"},
    }
    line = {
        "type": "user",
        "uuid": "u1",
        "timestamp": "2026-10-06T10:00:00Z",
        "message": {"content": [{"type": "text", "text": "Schau"}, picture]},
    }
    transcript = home / ".claude" / "projects" / "-a" / "conversation.jsonl"
    transcript.parent.mkdir(parents=True)
    transcript.write_text(json.dumps(line), encoding="utf-8")
    url = f"/api/sessions/{session_id}/images/u1/0"
    assert client.get(url).status_code == 404  # the agent has not reported its transcript yet
    store_status(session_id, {"model": {"display_name": "M"}, "transcript_path": str(transcript)})
    shown = client.get(url)
    assert shown.status_code == 200 and shown.content == b"png-bytes"
    assert shown.headers["content-type"] == "image/png"
    assert client.get(f"/api/sessions/{session_id}/images/u1/1").status_code == 404
    assert client.get(f"/api/sessions/{session_id}/images/nope/0").status_code == 404
    assert client.get("/api/sessions/nope/images/u1/0").status_code == 404


def test_a_picture_attached_for_an_agent_is_served_by_its_name(
    client: TestClient, home: Path
) -> None:
    folder = home / "projects" / "a"
    session_id = start_shell(client, folder)
    stored = client.post(
        f"/api/sessions/{session_id}/attachments", params={"name": "shot.png"}, content=b"png-bytes"
    ).json()["path"]
    name = Path(stored).name
    shown = client.get(f"/api/sessions/{session_id}/uploads/{name}")
    assert shown.status_code == 200 and shown.content == b"png-bytes"
    # Only pictures of the uploads folder: no other files, no paths out of it, no unknown agents.
    document = client.post(
        f"/api/sessions/{session_id}/attachments", params={"name": "plan.pdf"}, content=b"%PDF"
    ).json()["path"]
    base = f"/api/sessions/{session_id}/uploads"
    assert client.get(f"{base}/{Path(document).name}").status_code == 404
    assert client.get(f"{base}/..%2F..%2Fsecret.png").status_code == 404
    assert client.get(f"{base}/nope.png").status_code == 404
    assert client.get(f"/api/sessions/nope/uploads/{name}").status_code == 404


def test_a_sound_can_be_played_and_sought_in_the_browser(client: TestClient, home: Path) -> None:
    sound = home / "projects" / "ding.wav"
    sound.write_bytes(b"RIFF" + bytes(range(60)))
    whole = client.get("/api/files/raw", params={"path": str(sound)})
    assert whole.status_code == 200 and whole.headers["content-type"] == "audio/x-wav"
    assert whole.headers["accept-ranges"] == "bytes"
    # A player seeks by asking for a part of the file.
    part = client.get("/api/files/raw", params={"path": str(sound)}, headers={"Range": "bytes=4-7"})
    assert part.status_code == 206 and part.content == bytes([0, 1, 2, 3])
    assert part.headers["content-range"] == "bytes 4-7/64"


def test_conversations_are_cleaned_up_within_the_access_scope(
    client: TestClient, home: Path, clock: FakeClock
) -> None:
    def write_conversation(folder: Path, conversation_id: str, age: float) -> Path:
        directory = claude_project_dir(home, folder)
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"{conversation_id}.jsonl"
        path.write_text(
            json.dumps({"type": "user", "cwd": str(folder), "message": {"content": "Hi"}})
        )
        os.utime(path, (clock.now - age, clock.now - age))
        return path

    inside = write_conversation(
        home / "projects" / "a", "1b0c8f2e-0000-4000-8000-000000000001", 86400
    )
    outside = write_conversation(home / "private", "1b0c8f2e-0000-4000-8000-000000000002", 86400)

    def listed() -> list[str]:
        return [p["folder"] for p in client.get("/api/conversations/all").json()]

    def delete(path: Path) -> Any:
        ref = {"directory": path.parent.name, "id": path.stem}
        return client.post("/api/conversations/delete", json={"conversations": [ref]})

    # The base directory only, until the safety switch widens the scope.
    assert listed() == [str(home / "projects" / "a")]
    assert delete(outside).status_code == 403
    client.post("/api/scope/unlock", json={"password": PASSWORD})
    assert sorted(listed()) == sorted([str(home / "projects" / "a"), str(home / "private")])
    # Deleted for good, and it says what that freed.
    size = inside.stat().st_size
    assert delete(inside).json() == {"deleted": 1, "freed_bytes": size}
    assert not inside.exists()
    assert delete(outside).status_code == 200 and not outside.exists()
    assert delete(inside).status_code == 404


def pane_command(socket_name: str, session_id: str) -> str:
    return subprocess.run(
        ["tmux", "-L", socket_name, "display-message", "-p", "-t", f"={session_id}:",
         "#{pane_start_command}"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()  # fmt: skip


def start_in(client: TestClient, folder: Path, profile: str) -> str:
    body = {
        "profile": profile,
        "path": str(folder),
        "resume": False,
        "effort": None,
        "ultracode": False,
        "conversation": None,
    }
    session_id: str = client.post("/api/sessions", json=body).json()["id"]
    return session_id


def test_agent_switches_to_another_profile_in_its_session(
    client: TestClient, home: Path, socket_name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(home / "state"))
    session_id = start_in(client, home / "projects", "sleeper")
    url = f"/api/sessions/{session_id}/profile"
    # Without conversations of its own the old agent has nothing to continue: a fresh start.
    switched = client.post(url, json={"profile": "talker_too"})
    assert switched.json()["id"] == session_id and switched.json()["profile"] == "talker_too"
    assert pane_command(socket_name, session_id) == "sleep 63"
    # Profiles keeping their conversations in the same place go on with the folder's last one.
    transcripts = claude_project_dir(home, home / "projects")
    transcripts.mkdir(parents=True)
    (transcripts / "1b0c8f2e-0000-4000-8000-00000000abcd.jsonl").write_text("{}\n")
    client.post(url, json={"profile": "talker"})
    assert client.post(url, json={"profile": "talker_too"}).status_code == 200
    assert pane_command(socket_name, session_id) == "sleep 62"
    assert client.get("/api/sessions").json()[0]["profile"] == "talker_too"


def test_profile_switch_refuses_what_makes_no_sense(client: TestClient, home: Path) -> None:
    session_id = start_in(client, home / "projects", "sleeper")
    url = f"/api/sessions/{session_id}/profile"
    assert client.post(url, json={"profile": "sleeper"}).status_code == 422  # already that
    assert client.post(url, json={"profile": "shell"}).status_code == 422  # a terminal
    assert client.post(url, json={"profile": "nope"}).status_code == 404
    assert client.post(url, json={"profile": "chooser"}).status_code == 422  # needs a model
    assert client.post(url, json={"profile": "chooser", "model": "plain"}).status_code == 200
    assert client.post("/api/sessions/nope/profile", json={"profile": "sleeper"}).status_code == 404


def test_agents_tell_where_they_keep_their_conversations(client: TestClient) -> None:
    kept = {a["name"]: a["conversations"] for a in client.get("/api/agents").json()}
    assert kept["talker"] == kept["talker_too"] == "claude"
    assert kept["sleeper"] is None


def start_narrow(client: TestClient, folder: Path, model: str, effort: str) -> str:
    body = {
        "profile": "narrow", "path": str(folder), "resume": False, "effort": effort,
        "ultracode": False, "conversation": None, "model": model,
    }  # fmt: skip
    session_id: str = client.post("/api/sessions", json=body).json()["id"]
    return session_id


def test_model_change_takes_the_level_chosen_for_the_new_model(
    client: TestClient, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(home / "state"))
    folder = home / "projects"
    session_id = start_narrow(client, folder, "wide", "max")
    url = f"/api/sessions/{session_id}/model"
    # The folder's "max" is not one the other model takes: without a level the change fails,
    # and the agent stays as it was.
    assert client.post(url, json={"model": "narrow"}).status_code == 422
    assert client.get("/api/sessions").json()[0]["chosen_model"] == "wide"
    # With a level of the new model it goes through and the folder keeps that level.
    assert client.post(url, json={"model": "narrow", "effort": "medium"}).status_code == 200
    changed = client.get("/api/sessions").json()[0]
    assert changed["chosen_model"] == "narrow" and changed["effort"] == "medium"
    # A level the model does not take is refused.
    assert client.post(url, json={"model": "wide", "effort": "medium"}).status_code == 422
    assert client.post(url, json={"model": "wide", "effort": "max"}).status_code == 200


def test_profile_change_takes_the_level_for_the_chosen_model(
    client: TestClient, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(home / "state"))
    session_id = start_in(client, home / "projects", "sleeper")
    url = f"/api/sessions/{session_id}/profile"
    # "max" is not a level the "narrow" model takes.
    refused = client.post(url, json={"profile": "narrow", "model": "narrow", "effort": "max"})
    assert refused.status_code == 422
    assert client.get("/api/sessions").json()[0]["profile"] == "sleeper"
    switched = client.post(url, json={"profile": "narrow", "model": "narrow", "effort": "medium"})
    assert switched.status_code == 200 and switched.json()["profile"] == "narrow"
    assert client.get("/api/sessions").json()[0]["effort"] == "medium"


async def idle_tunnel(*_arguments: object) -> None:
    """Stands in for ssh: the test's "other machine" is already at the tunnel's end."""
    await asyncio.Event().wait()


@pytest.fixture
def other_machine(
    config: Config, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> Iterator[None]:
    """A second Agent-Orc on a socket, at the end of the tunnel to host "Aragon"."""
    # A short path: a socket's address holds 107 bytes.
    state = Path(tempfile.mkdtemp(prefix="orc"))
    monkeypatch.setenv("XDG_STATE_HOME", str(state))
    local_socket = state_dir() / "run" / "host-Aragon.sock"
    prepare_socket(local_socket)
    on_socket = config.model_copy(update={"server": ServerConfig(socket=local_socket)})
    app = create_app(on_socket, None, static_dir=None, clock=clock)
    server = uvicorn.Server(
        uvicorn.Config(app, uds=str(local_socket), log_level="warning", loop="asyncio")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.02)
    assert server.started
    yield
    server.should_exit = True
    thread.join(10)
    shutil.rmtree(state)


@pytest.fixture
def mini(
    config: Config, clock: FakeClock, other_machine: None, monkeypatch: pytest.MonkeyPatch
) -> Iterator[TestClient]:
    """This machine's Agent-Orc, logged in; its hosts: "Aragon" (up) and "Gone" (nothing there)."""
    monkeypatch.setattr("agent_orc.api.keep_tunnel_open", idle_tunnel)
    hosts = {
        "Aragon": HostConfig(
            ssh=[["nowhere"]],
            socket="unused",
            wake=WakeConfig(mac="aa:bb:cc:dd:ee:ff", broadcast="192.168.0.255"),
        ),
        "Gone": HostConfig(ssh=[["nowhere"]], socket="unused"),
    }
    with_hosts = config.model_copy(update={"hosts": hosts})
    # Entered, so the app keeps one event loop (its HTTP sessions belong to it).
    with TestClient(
        create_app(with_hosts, new_credentials(PASSWORD), static_dir=None, clock=clock)
    ) as c:
        assert c.post("/api/login", json={"password": PASSWORD}).status_code == 204
        yield c


def test_another_machines_page_is_this_apps_own_and_only_its_api_is_handed_on(
    config: Config, clock: FakeClock, other_machine: None, monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:  # fmt: skip
    monkeypatch.setattr("agent_orc.api.keep_tunnel_open", idle_tunnel)
    static = tmp_path / "pwa"
    (static / "assets").mkdir(parents=True)
    (static / "index.html").write_text("<p>this app's page</p>")
    (static / "assets" / "app.js").write_text("// this app's script")
    (static / BUILD_ID_FILE).write_text("this-build")
    hosts = {"Aragon": HostConfig(ssh=[["nowhere"]], socket="unused")}
    with_hosts = config.model_copy(update={"hosts": hosts})
    app = create_app(with_hosts, new_credentials(PASSWORD), static_dir=static, clock=clock)
    with TestClient(app) as client:
        assert client.post("/api/login", json={"password": PASSWORD}).status_code == 204
        page = client.get("/hosts/Aragon/")
        assert page.text == "<p>this app's page</p>"
        assert page.headers["cache-control"] == "no-cache"
        assert client.get("/hosts/Aragon/assets/app.js").text == "// this app's script"
        assert client.get("/hosts/Aragon/assets/none.js").status_code == 404
        assert client.get("/hosts/Nowhere/").status_code == 404
        # The API is the other machine's (it has no static files), with this app's build: a
        # reload of the page gets this one.
        answer = client.get("/hosts/Aragon/api/agents")
        assert answer.json()[0]["name"] == "sleeper"
        assert answer.headers[BUILD_ID_HEADER] == "this-build"


def test_another_machines_answer_that_breaks_off_stays_incomplete_and_is_logged(
    config: Config, clock: FakeClock, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    """With the PWA served, so the answer also passes the middleware that names the build."""
    monkeypatch.setattr("agent_orc.api.keep_tunnel_open", idle_tunnel)
    # A short path: a socket's address holds 107 bytes.
    state = Path(tempfile.mkdtemp(prefix="orc"))
    monkeypatch.setenv("XDG_STATE_HOME", str(state))
    tunnel_end = state_dir() / "run" / "host-Aragon.sock"
    prepare_socket(tunnel_end)
    static = tmp_path / "pwa"
    (static / "assets").mkdir(parents=True)
    (static / "index.html").write_text("<p>page</p>")
    (static / BUILD_ID_FILE).write_text("this-build")
    app_socket = state / "app.sock"
    with_hosts = config.model_copy(
        update={
            "server": ServerConfig(socket=app_socket),
            "hosts": {"Aragon": HostConfig(ssh=[["nowhere"]], socket="unused")},
        }
    )

    async def breaks_off(request: web.Request) -> web.StreamResponse:
        answer = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await answer.prepare(request)
        await answer.write(b"data: part\n\n")
        await asyncio.sleep(0.2)
        assert request.transport is not None
        request.transport.close()
        return answer

    async def run() -> None:
        other = web.Application()
        other.router.add_get("/api/events", breaks_off)
        runner = web.AppRunner(other)
        await runner.setup()
        await web.UnixSite(runner, str(tunnel_end)).start()
        app = create_app(with_hosts, None, static_dir=static, clock=clock)
        # Without a logging setup of its own, which would take the records away from caplog.
        server = uvicorn.Server(
            uvicorn.Config(app, uds=str(app_socket), loop="asyncio", log_config=None)
        )
        task = asyncio.create_task(server.serve())
        while not server.started:
            await asyncio.sleep(0.01)
        try:
            connector = aiohttp.UnixConnector(path=str(app_socket))
            async with (
                aiohttp.ClientSession(connector=connector) as client,
                client.get("http://app/hosts/Aragon/api/events") as answer,
            ):
                assert answer.status == 200
                assert answer.headers[BUILD_ID_HEADER] == "this-build"
                with pytest.raises(aiohttp.ClientPayloadError):
                    await answer.read()
        finally:
            server.should_exit = True
            await task
            await runner.cleanup()

    try:
        asyncio.run(run())
    finally:
        shutil.rmtree(state)
    assert "answer to /api/events broke off" in caplog.text
    assert "Exception in ASGI application" not in caplog.text


def test_the_messages_of_another_machines_agents_are_sent_from_here(
    config: Config, clock: FakeClock, other_machine: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("agent_orc.api.keep_tunnel_open", idle_tunnel)
    monkeypatch.setattr("agent_orc.api.HOST_CHECK_SECONDS", 0.05)
    sent: list[dict[str, Any]] = []
    monkeypatch.setattr("agent_orc.api.send_to_all", lambda message, _config: sent.append(message))
    fetched: list[int | None] = []
    fetch = HostLink.outbox

    async def recorded(link: HostLink, after: int | None) -> tuple[int, list[dict[str, Any]]]:
        answer = await fetch(link, after)
        fetched.append(after)
        return answer

    monkeypatch.setattr(HostLink, "outbox", recorded)
    hosts = {"Aragon": HostConfig(ssh=[["nowhere"]], socket="unused")}
    with_hosts = config.model_copy(update={"hosts": hosts})
    app = create_app(with_hosts, new_credentials(PASSWORD), static_dir=None, clock=clock)
    deadline = time.monotonic() + 10
    with TestClient(app):
        # What was left before the other machine was first reached is not sent.
        deliver(agent_message("done", "far-0", "far", "before"), config.push)
        while not fetched and time.monotonic() < deadline:
            time.sleep(0.02)
        # The test's two apps share one state folder: this is the other machine's outbox.
        deliver(agent_message("done", "far-1", "far", "said"), config.push)
        while not sent and time.monotonic() < deadline:
            time.sleep(0.02)
    assert sent == [agent_message("done", "far-1", "far", "said") | {"host": "Aragon"}]


def test_the_settings_a_machine_applies_itself_go_to_it(
    config: Config, clock: FakeClock, other_machine: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("agent_orc.api.keep_tunnel_open", idle_tunnel)
    monkeypatch.setattr("agent_orc.api.HOST_CHECK_SECONDS", 0.05)
    # The test's two apps share one state folder: what reaches the other machine is seen on the way.
    sent: list[tuple[str, str, Any]] = []
    send = HostLink.send

    async def recorded(link: HostLink, method: str, path: str, body: Any) -> None:
        await send(link, method, path, body)
        sent.append((method, path, body))

    monkeypatch.setattr(HostLink, "send", recorded)
    hosts = {"Aragon": HostConfig(ssh=[["nowhere"]], socket="unused")}
    with_hosts = config.model_copy(update={"hosts": hosts})
    app = create_app(with_hosts, new_credentials(PASSWORD), static_dir=None, clock=clock)
    deadline = time.monotonic() + 10

    def arrived(count: int) -> list[tuple[str, str, Any]]:
        while len(sent) < count and time.monotonic() < deadline:
            time.sleep(0.02)
        return sent[:count]

    with TestClient(app) as client:
        assert client.post("/api/login", json={"password": PASSWORD}).status_code == 204
        # Once it is reached; again after a change (the same value again is no change).
        assert [(method, path) for method, path, _body in arrived(2)] == [
            ("PATCH", "api/settings"),
            ("PUT", "api/handover"),
        ]
        client.patch("/api/settings", json={"keep_warm_max_pings": 4})
        client.patch("/api/settings", json={"keep_warm_max_pings": 9})
        assert arrived(4)[2][2]["keep_warm_max_pings"] == 9
        switched = {"auto": not client.get("/api/handover").json()["auto"], "fresh": True}
        client.put("/api/handover", json=switched)
        assert arrived(6)[5] == ("PUT", "api/handover", switched)
    assert len(sent) == 6


CATALOG = {"local": {"models": [{"name": "DeepSeek-vllm", "levels": ["high", "max"]}]}}


def test_a_machine_tells_its_catalog_and_keeps_the_ones_sent_to_it(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("agent_orc.api.machine_name", lambda: "Mini")
    monkeypatch.setattr(
        "agent_orc.api.served_catalog",
        lambda _config, _today: {"local": CatalogBackend.model_validate(CATALOG["local"])},
    )
    own = client.get("/api/catalog").json()
    assert own["machine"] == "Mini"
    assert own["backends"]["local"]["models"][0]["levels"] == ["high", "max"]
    assert client.put("/api/catalogs/Mini", json={"backends": CATALOG}).status_code == 204
    assert read_catalog("Mini").backends["local"].models[0].name == "DeepSeek-vllm"
    assert client.put("/api/catalogs/x.y", json={"backends": CATALOG}).status_code == 422
    unknown_level = {"local": {"models": [{"name": "m", "levels": ["ultra"]}]}}
    assert client.put("/api/catalogs/Mini", json={"backends": unknown_level}).status_code == 422


def test_the_catalogs_go_both_ways_once_a_machine_is_reached(
    config: Config, clock: FakeClock, other_machine: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("agent_orc.api.keep_tunnel_open", idle_tunnel)
    monkeypatch.setattr("agent_orc.api.HOST_CHECK_SECONDS", 0.05)
    monkeypatch.setattr("agent_orc.api.machine_name", lambda: "Mini")
    monkeypatch.setattr(
        "agent_orc.api.served_catalog",
        lambda _config, _today: {"local": CatalogBackend.model_validate(CATALOG["local"])},
    )
    # The test's two apps share one state folder and one name: what goes over is seen on the way.
    sent: list[tuple[str, str, Any]] = []
    fetched: list[str] = []
    send, get_json = HostLink.send, HostLink.get_json

    async def recorded_send(link: HostLink, method: str, path: str, body: Any) -> None:
        await send(link, method, path, body)
        sent.append((method, path, body))

    async def recorded_get(link: HostLink, path: str) -> Any:
        answer = await get_json(link, path)
        fetched.append(path)
        return answer

    monkeypatch.setattr(HostLink, "send", recorded_send)
    monkeypatch.setattr(HostLink, "get_json", recorded_get)
    hosts = {"Aragon": HostConfig(ssh=[["nowhere"]], socket="unused")}
    with_hosts = config.model_copy(update={"hosts": hosts})
    app = create_app(with_hosts, new_credentials(PASSWORD), static_dir=None, clock=clock)
    deadline = time.monotonic() + 10
    with TestClient(app):
        while "api/catalog" not in fetched and time.monotonic() < deadline:
            time.sleep(0.02)
    assert ("PUT", "api/catalogs/Mini", {"backends": CATALOG}) in sent
    assert fetched[0] == "api/catalog"
    assert read_catalog("Mini").backends["local"].models[0].levels == ["high", "max"]


def test_a_catalog_that_cannot_be_taken_is_told_and_the_exchange_goes_on(
    config: Config,
    clock: FakeClock,
    other_machine: None,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr("agent_orc.api.keep_tunnel_open", idle_tunnel)
    monkeypatch.setattr("agent_orc.api.HOST_CHECK_SECONDS", 0.05)
    monkeypatch.setattr("agent_orc.api.CATALOG_SECONDS", 0.05)
    monkeypatch.setattr("agent_orc.api.served_catalog", lambda _config, _today: {})
    answers = [
        {"machine": "Aragon", "backends": {"local": {"models": [{"name": "m", "levels": ["x"]}]}}},
        {"machine": "../Aragon", "backends": CATALOG},
        {"backends": CATALOG},
        {"machine": "Aragon", "backends": CATALOG},
    ]

    async def answer(_link: HostLink, _path: str) -> Any:
        return answers.pop(0) if len(answers) > 1 else answers[0]

    monkeypatch.setattr(HostLink, "get_json", answer)
    hosts = {"Aragon": HostConfig(ssh=[["nowhere"]], socket="unused")}
    with_hosts = config.model_copy(update={"hosts": hosts})
    app = create_app(with_hosts, new_credentials(PASSWORD), static_dir=None, clock=clock)
    deadline = time.monotonic() + 10
    with TestClient(app):
        while len(answers) > 1 and time.monotonic() < deadline:
            time.sleep(0.02)
        while time.monotonic() < deadline:
            try:
                stored = read_catalog("Aragon")
                break
            except CatalogError:
                time.sleep(0.02)
    assert stored.backends["local"].models[0].name == "DeepSeek-vllm"
    assert caplog.text.count("its catalog cannot be taken") == 3


def test_the_hosts_and_whether_they_answer(mini: TestClient) -> None:
    listed = mini.get("/api/hosts").json()
    assert listed["self"] == socket.gethostname()
    states = {host["name"]: host["state"] for host in listed["hosts"]}
    assert states["Aragon"] == "online"
    # Nothing answers there: which of the other states is for the tests of hosts.py (it asks ssh).
    assert states["Gone"] in {"service_off", "ssh_down", "off"}
    # The page offers waking only where the config says how.
    assert {host["name"]: host["can_wake"] for host in listed["hosts"]} == {
        "Aragon": True,
        "Gone": False,
    }


class SentPackets:
    """Stands in for the UDP socket: notes what would go onto the network."""

    def __init__(self) -> None:
        self.sent: list[tuple[bytes, tuple[str, int]]] = []
        self.options: list[tuple[int, int, int]] = []

    def __call__(self, *_arguments: object, **_keywords: object) -> "SentPackets":
        return self

    def __enter__(self) -> "SentPackets":
        return self

    def __exit__(self, *_exception: object) -> None:
        return None

    def setsockopt(self, level: int, option: int, value: int) -> None:
        self.options.append((level, option, value))

    def sendto(self, data: bytes, address: tuple[str, int]) -> None:
        self.sent.append((data, address))


@pytest.fixture
def udp(monkeypatch: pytest.MonkeyPatch) -> SentPackets:
    packets = SentPackets()
    monkeypatch.setattr("agent_orc.wake.socket.socket", packets)
    return packets


def test_wake_sends_one_packet_to_the_configured_broadcast(
    mini: TestClient, udp: SentPackets
) -> None:
    assert mini.post("/api/hosts/Aragon/wake").status_code == 204
    assert udp.sent == [(magic_packet("aa:bb:cc:dd:ee:ff"), ("192.168.0.255", 9))]
    assert (socket.SOL_SOCKET, socket.SO_BROADCAST, 1) in udp.options


def test_the_request_cannot_choose_the_target(mini: TestClient, udp: SentPackets) -> None:
    body = {"mac": "11:22:33:44:55:66", "broadcast": "10.0.0.255", "port": 7}
    assert mini.post("/api/hosts/Aragon/wake", json=body).status_code == 204
    query = "?mac=11:22:33:44:55:66&broadcast=10.0.0.255"
    assert mini.post(f"/api/hosts/Aragon/wake{query}").status_code == 204
    assert udp.sent == [(magic_packet("aa:bb:cc:dd:ee:ff"), ("192.168.0.255", 9))] * 2


def test_wake_refuses_unknown_hosts_and_hosts_without_wake(
    mini: TestClient, udp: SentPackets
) -> None:
    assert mini.post("/api/hosts/Nowhere/wake").status_code == 404
    assert mini.post("/api/hosts/Gone/wake").status_code == 409
    assert udp.sent == []


def test_wake_needs_the_login(mini: TestClient, udp: SentPackets) -> None:
    mini.cookies.clear()
    assert mini.post("/api/hosts/Aragon/wake").status_code == 401
    assert udp.sent == []


def test_another_machines_app_is_handed_on_through_this_ones_login(mini: TestClient) -> None:
    me = mini.get("/hosts/Aragon/api/me").json()
    assert me == {"authenticated": True, "version": __version__}
    assert mini.get("/hosts/Aragon/api/agents").json()[0]["name"] == "sleeper"
    mini.cookies.clear()
    assert mini.get("/hosts/Aragon/api/me").status_code == 401
    assert mini.get("/api/hosts").status_code == 401


def test_a_host_without_an_answer_or_a_name_is_told_so(mini: TestClient) -> None:
    gone = mini.get("/hosts/Gone/api/me")
    assert gone.status_code == 502
    assert gone.json()["error"] == "HostUnreachableError"
    assert mini.get("/hosts/Nowhere/api/me").status_code == 404


def test_the_address_without_a_slash_goes_to_the_one_with(mini: TestClient) -> None:
    redirect = mini.get("/hosts/Aragon", follow_redirects=False)
    assert redirect.status_code == 307
    assert redirect.headers["location"] == "Aragon/"


def test_what_is_sent_reaches_the_other_machine(mini: TestClient, home: Path) -> None:
    folder = home / "projects" / "far"
    folder.mkdir()
    started = mini.post(
        "/hosts/Aragon/api/sessions",
        json={
            "profile": "shell", "path": str(folder), "resume": False, "effort": None,
            "ultracode": False, "conversation": None, "workspace": None,
        },
    )  # fmt: skip
    assert started.status_code == 200
    assert [s["id"] for s in mini.get("/hosts/Aragon/api/sessions").json()] == [
        started.json()["id"]
    ]
    # An error of the other machine arrives as its own.
    assert mini.get("/hosts/Aragon/api/files?path=/no/such/place").status_code == 403


def test_a_file_arrives_as_the_other_machine_sends_it(mini: TestClient, home: Path) -> None:
    (home / "projects" / "far.txt").write_bytes(b"far away\n" * 10000)
    answer = mini.get(
        "/hosts/Aragon/api/files/raw", params={"path": str(home / "projects" / "far.txt")}
    )
    assert answer.status_code == 200
    assert answer.content == b"far away\n" * 10000
    assert answer.headers["content-type"].startswith("text/plain")


def test_a_terminal_works_through_the_tunnel(
    mini: TestClient, home: Path, socket_name: str
) -> None:
    folder = home / "projects" / "far"
    session_id = start_shell(mini, folder)  # on this machine's own server; the shell is shared
    url = f"/hosts/Aragon{terminal_url(session_id)}"
    with mini.websocket_connect(url, headers=ORIGIN) as terminal:
        read_until(terminal, "READY")
        terminal.send_text(json.dumps({"type": "input", "data": "far-away\r"}))
        read_until(terminal, "far-away")
        # Ended by the server, as in the tests above: leaving the `with` would cancel the app
        # while it still winds the tmux client down, and now and then that fails the test.
        assert end_from_the_server(terminal, socket_name) == WS_CLOSE_SERVICE_RESTART
    assert refused_code_at(mini, url, {"origin": "https://evil.example"}) == 4403
    mini.cookies.clear()
    assert refused_code_at(mini, url, ORIGIN) == 4401


def refused_code_at(client: TestClient, url: str, headers: dict[str, str]) -> int:
    with (
        pytest.raises(WebSocketDisconnect) as refused,
        client.websocket_connect(url, headers=headers),
    ):
        pass
    code: int = refused.value.code
    return code


def test_a_card_shows_the_subagents_listed_on_the_agents_screen(
    config: Config,
    clock: FakeClock,
    home: Path,
    socket_name: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(home / "state"))
    monkeypatch.setattr("agent_orc.api.AGENT_CHECK_SECONDS", 0.1)
    with TestClient(
        create_app(config, new_credentials(PASSWORD), static_dir=None, clock=clock)
    ) as client:
        client.post("/api/login", json={"password": PASSWORD})
        start = {
            "profile": "lister",
            "path": str(home / "projects"),
            "resume": False,
            "effort": None,
            "ultracode": False,
            "conversation": None,
        }
        session_id = client.post("/api/sessions", json=start).json()["id"]

        def subagents_become(wanted: bool) -> bool:
            for _ in range(50):
                if client.get("/api/sessions").json()[0]["subagents"] is wanted:
                    return True
                time.sleep(0.1)
            return False

        assert subagents_become(True)
        # The agent itself rests (no hook marked it busy): the subagents are no work of its own.
        assert client.get("/api/sessions").json()[0]["busy"] is False
        subprocess.run(
            ["tmux", "-L", socket_name, "send-keys", "-t", f"={session_id}:", "Enter"], check=True
        )
        assert subagents_become(False)


class FakeSystemctl:
    """Stands in for the command runner: nothing is ever switched off by a test."""

    def __init__(self) -> None:
        self.runs: list[list[str]] = []
        self.result: tuple[int, str] = (0, "")

    async def __call__(self, argv: list[str]) -> tuple[int, str]:
        self.runs.append(argv)
        return self.result


@pytest.fixture
def systemctl(monkeypatch: pytest.MonkeyPatch) -> FakeSystemctl:
    runner = FakeSystemctl()
    monkeypatch.setattr("agent_orc.power.run_command", runner)
    return runner


def target(
    config: Config, clock: FakeClock, power: PowerConfig | None, *, login: bool = True
) -> TestClient:
    allowed = config.model_copy(update={"power": power})
    client = TestClient(
        create_app(allowed, new_credentials(PASSWORD), static_dir=None, clock=clock)
    )
    if login:
        assert client.post("/api/login", json={"password": PASSWORD}).status_code == 204
    return client


def test_the_permissions_follow_the_config(config: Config, clock: FakeClock) -> None:
    for power, expected in [
        (None, {"suspend": False, "poweroff": False}),
        (PowerConfig(), {"suspend": False, "poweroff": False}),
        (PowerConfig(suspend=True), {"suspend": True, "poweroff": False}),
        (PowerConfig(poweroff=True), {"suspend": False, "poweroff": True}),
        (PowerConfig(suspend=True, poweroff=True), {"suspend": True, "poweroff": True}),
    ]:
        with target(config, clock, power) as client:
            assert client.get("/api/power").json() == expected


@pytest.mark.parametrize("action", ["suspend", "poweroff"])
@pytest.mark.parametrize("power", [None, PowerConfig(), PowerConfig(suspend=True, poweroff=True)])
def test_an_action_runs_only_where_the_config_allows_it(
    config: Config,
    clock: FakeClock,
    systemctl: FakeSystemctl,
    action: PowerAction,
    power: PowerConfig | None,
) -> None:
    with target(config, clock, power) as client:
        response = client.post(f"/api/power/{action}")
    if power is not None and getattr(power, action):
        assert response.status_code == 202
        assert systemctl.runs == [machine_commands()[action]]
    else:
        assert response.status_code == 409
        assert systemctl.runs == []


def test_only_the_allowed_action_runs(
    config: Config, clock: FakeClock, systemctl: FakeSystemctl
) -> None:
    with target(config, clock, PowerConfig(suspend=True)) as client:
        assert client.post("/api/power/poweroff").status_code == 409
        assert client.post("/api/power/suspend").status_code == 202
    assert systemctl.runs == [machine_commands()["suspend"]]


def test_the_request_cannot_change_the_command(
    config: Config, clock: FakeClock, systemctl: FakeSystemctl
) -> None:
    with target(config, clock, PowerConfig(suspend=True, poweroff=True)) as client:
        body = {"argv": ["rm", "-rf", "/"], "action": "poweroff", "command": "reboot"}
        assert client.post("/api/power/suspend", json=body).status_code == 202
        assert client.post("/api/power/suspend?command=reboot&argv=x").status_code == 202
        # Not one of the two actions: never reaches a command.
        assert client.post("/api/power/reboot").status_code == 422
        assert client.post("/api/power/suspend --force").status_code in {404, 422}
    assert systemctl.runs == [machine_commands()["suspend"]] * 2


def test_a_failing_command_answers_with_what_it_said(
    config: Config, clock: FakeClock, systemctl: FakeSystemctl
) -> None:
    systemctl.result = (1, "Call to Suspend failed: Interactive authentication required.")
    with target(config, clock, PowerConfig(suspend=True)) as client:
        response = client.post("/api/power/suspend")
    assert response.status_code == 500
    assert "Interactive authentication required" in response.json()["detail"]
    assert "exit code 1" in response.json()["detail"]  # the code too, also with a message


def test_a_failing_command_without_a_message_still_says_so(
    config: Config, clock: FakeClock, systemctl: FakeSystemctl
) -> None:
    systemctl.result = (3, "")
    with target(config, clock, PowerConfig(poweroff=True)) as client:
        response = client.post("/api/power/poweroff")
    assert response.status_code == 500
    assert "exit code 3" in response.json()["detail"]


def test_power_needs_the_login(config: Config, clock: FakeClock, systemctl: FakeSystemctl) -> None:
    with target(config, clock, PowerConfig(suspend=True, poweroff=True), login=False) as client:
        assert client.get("/api/power").status_code == 401
        assert client.post("/api/power/suspend").status_code == 401
        assert client.post("/api/power/poweroff").status_code == 401
    assert systemctl.runs == []


def backend_entry(label: str, url: str) -> dict[str, Any]:
    return {
        "label": label,
        "base_urls": [url],
        "key": "k",
        "key_variable": "ANTHROPIC_API_KEY",
        "gpu_orc": {"port": 5070},
    }


class GpuOrcByAddress:
    """The GPU-Orcs of the tests, by the address the client is made for: each answers /loading
    with its hold, grants like the real one (404 without a hold, 409 for another owner), lets go
    like the real one (nothing without a hold, 409 for another owner without force) or does not
    answer."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.holds: dict[str, Hold | None] = {}
        self.down: set[str] = set()
        self.granted: list[tuple[str, str, str]] = []  # (address, owner, by)
        self.end_requests: list[tuple[str, str, str]] = []  # (address, owner, by)
        self.released: list[tuple[str, str]] = []  # (address, owner of the hold let go of)
        monkeypatch.setattr("agent_orc.gpuorc.GpuOrc", lambda url, token=None: Bound(self, url))
        # The address of a backend is its first address here: nothing is probed.
        monkeypatch.setattr("agent_orc.holds.reachable_base_url", lambda b, *_: b.base_urls[0])


class Bound:
    def __init__(self, orcs: GpuOrcByAddress, url: str) -> None:
        self.orcs = orcs
        self.url = url

    def loading(self) -> TrafficLight:
        if self.url in self.orcs.down:
            raise GpuOrcError(f"GPU-Orc not reachable at {self.url}")
        hold = self.orcs.holds.get(self.url)
        requested = hold is not None and hold.state == "requested"
        return TrafficLight((), None if requested else hold, hold if requested else None)

    def grant_hold(self, owner: str, by: str) -> Hold:
        if self.url in self.orcs.down:
            raise GpuOrcError(f"GPU-Orc not reachable at {self.url}")
        hold = self.orcs.holds.get(self.url)
        if hold is None:
            raise GpuOrcError("GPU-Orc refused /hold/grant (HTTP 404): no hold")
        if hold.owner != owner:
            raise GpuOrcError("GPU-Orc refused /hold/grant (HTTP 409): hold of another owner")
        self.orcs.granted.append((self.url, owner, by))
        return Hold(owner, hold.reason, None, None, hold.since, hold.state, None, by, None)

    def request_hold_end(self, owner: str, by: str) -> Hold | None:
        if self.url in self.orcs.down:
            raise GpuOrcError(f"GPU-Orc not reachable at {self.url}")
        hold = self.orcs.holds.get(self.url)
        if hold is None:
            raise GpuOrcError("GPU-Orc refused /hold/end (HTTP 404): no hold")
        if hold.owner != owner:
            raise GpuOrcError("GPU-Orc refused /hold/end (HTTP 409): hold of another owner")
        self.orcs.end_requests.append((self.url, owner, by))
        if hold.state == "requested":
            self.orcs.holds[self.url] = None
            return None
        # A second request changes nothing: the first person stays.
        asked = replace(hold, end_requested_by=hold.end_requested_by or by)
        self.orcs.holds[self.url] = asked
        return asked

    def release_hold(self, owner: str, force: bool = False) -> None:
        if self.url in self.orcs.down:
            raise GpuOrcError(f"GPU-Orc not reachable at {self.url}")
        hold = self.orcs.holds.get(self.url)
        if hold is None:
            return
        if hold.owner != owner and not force:
            raise GpuOrcError("GPU-Orc refused /hold (HTTP 409): hold of another owner")
        self.orcs.holds[self.url] = None
        self.orcs.released.append((self.url, hold.owner))


REQUESTED_HOLD = Hold(
    "vllm-research",
    "Messung",
    "m",
    "vllm",
    "2026-11-14T20:55:00+01:00",
    "requested",
    None,
    None,
    None,
)


def holds_app(config: Config, clock: FakeClock, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    raw = config.model_dump(mode="json")
    raw["backends"] = {
        "local": backend_entry("Local", "http://mini:8080"),
        "local-vllm": backend_entry("Local vLLM", "http://mini:8000"),  # the same GPU-Orc
        "far": backend_entry("Far", "http://aragon:8080"),
        "cloud": {**backend_entry("Cloud", "https://cloud"), "gpu_orc": None},
    }
    raw["gpu_orc_person"] = "Peuqui"
    app = create_app(
        Config.model_validate(raw), new_credentials(PASSWORD), static_dir=None, clock=clock
    )
    client = TestClient(app)
    assert client.post("/api/login", json={"password": PASSWORD}).status_code == 204
    return client


def test_the_holds_of_each_gpu_orc_are_listed_once_per_gpu_orc(
    config: Config, clock: FakeClock, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    orcs = GpuOrcByAddress(monkeypatch)
    orcs.holds["http://mini:5070"] = REQUESTED_HOLD
    client = holds_app(config, clock, monkeypatch)
    listed = client.get("/api/gpu-orc/holds").json()
    # "local-vllm" is on the same GPU-Orc as "local", "cloud" has none: two entries.
    assert [(e["backend"], e["label"], e["url"]) for e in listed] == [
        ("local", "Local", "http://mini:5070"),
        ("far", "Far", "http://aragon:5070"),
    ]
    assert listed[0]["hold"] == {
        "owner": "vllm-research",
        "reason": "Messung",
        "model": "m",
        "state": "requested",
        "granted_by": None,
        "end_requested_by": None,
        "since": "2026-11-14T20:55:00+01:00",
    }
    assert listed[1]["hold"] is None


def test_an_active_hold_is_listed_as_it_is(
    config: Config, clock: FakeClock, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    orcs = GpuOrcByAddress(monkeypatch)
    orcs.holds["http://aragon:5070"] = CARD_HOLD
    listed = holds_app(config, clock, monkeypatch).get("/api/gpu-orc/holds").json()
    assert listed[1]["hold"]["state"] == "active"


def test_a_gpu_orc_that_does_not_answer_is_listed_with_its_error(
    config: Config, clock: FakeClock, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    orcs = GpuOrcByAddress(monkeypatch)
    orcs.down.add("http://mini:5070")
    listed = holds_app(config, clock, monkeypatch).get("/api/gpu-orc/holds").json()
    assert listed[0]["hold"] is None
    assert "not reachable at http://mini:5070" in listed[0]["error"]
    assert listed[1]["error"] is None


def test_the_hand_over_goes_to_the_gpu_orc_of_the_backend_with_the_configured_name(
    config: Config, clock: FakeClock, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    orcs = GpuOrcByAddress(monkeypatch)
    orcs.holds["http://aragon:5070"] = REQUESTED_HOLD
    client = holds_app(config, clock, monkeypatch)
    answer = client.post(
        "/api/gpu-orc/holds/grant", json={"backend": "far", "owner": "vllm-research"}
    )
    assert answer.status_code == 200
    assert answer.json()["granted_by"] == "Peuqui"
    assert orcs.granted == [("http://aragon:5070", "vllm-research", "Peuqui")]


def test_a_hand_over_without_a_hold_or_for_another_owner_is_refused_with_gpu_orcs_words(
    config: Config, clock: FakeClock, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    orcs = GpuOrcByAddress(monkeypatch)
    orcs.holds["http://aragon:5070"] = REQUESTED_HOLD
    client = holds_app(config, clock, monkeypatch)
    none = client.post("/api/gpu-orc/holds/grant", json={"backend": "local", "owner": "x"})
    assert (none.status_code, none.json()["error"]) == (502, "GpuOrcError")
    assert "HTTP 404" in none.json()["detail"]
    other = client.post("/api/gpu-orc/holds/grant", json={"backend": "far", "owner": "x"})
    assert other.status_code == 502
    assert "HTTP 409" in other.json()["detail"]
    assert orcs.granted == []


def test_a_hand_over_to_a_gpu_orc_that_does_not_answer_or_a_backend_without_one_is_refused(
    config: Config, clock: FakeClock, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    orcs = GpuOrcByAddress(monkeypatch)
    orcs.down.add("http://aragon:5070")
    orcs.holds["http://aragon:5070"] = REQUESTED_HOLD
    client = holds_app(config, clock, monkeypatch)
    down = client.post("/api/gpu-orc/holds/grant", json={"backend": "far", "owner": "o"})
    assert (down.status_code, down.json()["error"]) == (502, "GpuOrcError")
    assert "not reachable" in down.json()["detail"]
    cloud = client.post("/api/gpu-orc/holds/grant", json={"backend": "cloud", "owner": "o"})
    assert (cloud.status_code, cloud.json()["error"]) == (502, "BackendError")
    assert "names no GPU-Orc" in cloud.json()["detail"]


def test_asking_for_the_end_marks_an_active_hold_with_the_configured_person(
    config: Config, clock: FakeClock, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    orcs = GpuOrcByAddress(monkeypatch)
    orcs.holds["http://aragon:5070"] = CARD_HOLD
    client = holds_app(config, clock, monkeypatch)
    answer = client.post(
        "/api/gpu-orc/holds/end", json={"backend": "far", "owner": CARD_HOLD.owner}
    )
    assert answer.status_code == 200
    assert answer.json()["hold"]["end_requested_by"] == "Peuqui"
    assert answer.json()["hold"]["state"] == "active"
    assert orcs.end_requests == [("http://aragon:5070", CARD_HOLD.owner, "Peuqui")]
    # The hold stays, the banner shows who asked.
    listed = client.get("/api/gpu-orc/holds").json()
    assert listed[1]["hold"]["end_requested_by"] == "Peuqui"
    assert orcs.released == []


def test_asking_for_the_end_of_a_requested_hold_withdraws_it_at_once(
    config: Config, clock: FakeClock, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    orcs = GpuOrcByAddress(monkeypatch)
    orcs.holds["http://mini:5070"] = REQUESTED_HOLD
    client = holds_app(config, clock, monkeypatch)
    answer = client.post(
        "/api/gpu-orc/holds/end", json={"backend": "local", "owner": "vllm-research"}
    )
    assert (answer.status_code, answer.json()) == (200, {"hold": None})
    assert [entry["hold"] for entry in client.get("/api/gpu-orc/holds").json()] == [None, None]


def test_asking_for_the_end_never_hits_the_hold_another_owner_took(
    config: Config, clock: FakeClock, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    orcs = GpuOrcByAddress(monkeypatch)
    orcs.holds["http://aragon:5070"] = CARD_HOLD
    client = holds_app(config, clock, monkeypatch)
    other = client.post("/api/gpu-orc/holds/end", json={"backend": "far", "owner": "someone-else"})
    assert (other.status_code, other.json()["error"]) == (502, "GpuOrcError")
    assert "HTTP 409" in other.json()["detail"]
    none = client.post("/api/gpu-orc/holds/end", json={"backend": "local", "owner": "x"})
    assert none.status_code == 502
    assert "HTTP 404" in none.json()["detail"]
    assert orcs.end_requests == []
    assert orcs.holds["http://aragon:5070"] == CARD_HOLD


def test_asking_for_the_end_at_a_gpu_orc_that_does_not_answer_or_a_backend_without_one_is_refused(
    config: Config, clock: FakeClock, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    orcs = GpuOrcByAddress(monkeypatch)
    orcs.down.add("http://aragon:5070")
    client = holds_app(config, clock, monkeypatch)
    down = client.post("/api/gpu-orc/holds/end", json={"backend": "far", "owner": "o"})
    assert (down.status_code, down.json()["error"]) == (502, "GpuOrcError")
    assert "not reachable" in down.json()["detail"]
    cloud = client.post("/api/gpu-orc/holds/end", json={"backend": "cloud", "owner": "o"})
    assert (cloud.status_code, cloud.json()["error"]) == (502, "BackendError")
    assert "names no GPU-Orc" in cloud.json()["detail"]
    assert orcs.end_requests == []


def test_releasing_lets_go_of_the_hold_at_the_gpu_orc_of_the_backend_requested_or_active(
    config: Config, clock: FakeClock, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    orcs = GpuOrcByAddress(monkeypatch)
    orcs.holds["http://aragon:5070"] = CARD_HOLD
    orcs.holds["http://mini:5070"] = REQUESTED_HOLD
    client = holds_app(config, clock, monkeypatch)
    active = client.post(
        "/api/gpu-orc/holds/release", json={"backend": "far", "owner": CARD_HOLD.owner}
    )
    assert active.status_code == 204
    requested = client.post(
        "/api/gpu-orc/holds/release", json={"backend": "local", "owner": "vllm-research"}
    )
    assert requested.status_code == 204
    assert orcs.released == [
        ("http://aragon:5070", CARD_HOLD.owner),
        ("http://mini:5070", "vllm-research"),
    ]
    assert [entry["hold"] for entry in client.get("/api/gpu-orc/holds").json()] == [None, None]


def test_releasing_never_hits_the_hold_another_owner_took_meanwhile(
    config: Config, clock: FakeClock, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    orcs = GpuOrcByAddress(monkeypatch)
    orcs.holds["http://aragon:5070"] = REQUESTED_HOLD
    client = holds_app(config, clock, monkeypatch)
    other = client.post(
        "/api/gpu-orc/holds/release", json={"backend": "far", "owner": "someone-else"}
    )
    assert (other.status_code, other.json()["error"]) == (502, "GpuOrcError")
    assert "HTTP 409" in other.json()["detail"]
    assert orcs.released == []
    assert orcs.holds["http://aragon:5070"] == REQUESTED_HOLD


def test_releasing_at_a_gpu_orc_that_does_not_answer_or_a_backend_without_one_is_refused(
    config: Config, clock: FakeClock, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    orcs = GpuOrcByAddress(monkeypatch)
    orcs.down.add("http://aragon:5070")
    client = holds_app(config, clock, monkeypatch)
    down = client.post("/api/gpu-orc/holds/release", json={"backend": "far", "owner": "o"})
    assert (down.status_code, down.json()["error"]) == (502, "GpuOrcError")
    cloud = client.post("/api/gpu-orc/holds/release", json={"backend": "cloud", "owner": "o"})
    assert (cloud.status_code, cloud.json()["error"]) == (502, "BackendError")
    assert orcs.released == []


def test_the_hold_endpoints_need_the_login(
    anonymous: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert anonymous.get("/api/gpu-orc/holds").status_code == 401
    body = {"backend": "far", "owner": "o"}
    assert anonymous.post("/api/gpu-orc/holds/grant", json=body).status_code == 401
    assert anonymous.post("/api/gpu-orc/holds/end", json=body).status_code == 401
    assert anonymous.post("/api/gpu-orc/holds/release", json=body).status_code == 401


def test_a_message_that_does_not_arrive_is_listed_until_it_is_dropped(
    config: Config, clock: FakeClock, home: Path
) -> None:
    # The fixture's agent writes no conversation, so nothing it is typed ever shows up there.
    terminal = config.terminal.model_copy(
        update={"delivery_check_seconds": 1, "delivery_poll_ms": 50}
    )
    config = config.model_copy(update={"terminal": terminal})
    with TestClient(
        create_app(config, new_credentials(PASSWORD), static_dir=None, clock=clock)
    ) as client:
        client.post("/api/login", json={"password": PASSWORD})
        start = {
            "profile": "talker_too",
            "path": str(home / "projects"),
            "resume": False,
            "effort": None,
            "ultracode": False,
            "conversation": None,
        }
        session_id = client.post("/api/sessions", json=start).json()["id"]
        assert client.get("/api/sessions").json()[0]["undelivered"] == []
        client.post(f"/api/sessions/{session_id}/message", json={"text": "Hallo Agent"})
        lost: list[dict[str, Any]] = []
        for _ in range(100):
            lost = client.get("/api/sessions").json()[0]["undelivered"]
            if lost:
                break
            time.sleep(0.05)
        assert [(u["session_id"], u["text"]) for u in lost] == [(session_id, "Hallo Agent")]
        url = f"/api/sessions/{session_id}/undelivered/{lost[0]['id']}"
        assert client.delete(url).status_code == 204
        # Another device may have dismissed it a moment earlier.
        assert client.delete(url).status_code == 204
        assert client.get("/api/sessions").json()[0]["undelivered"] == []


PUSH_HOOK = {"tool_name": "Bash", "tool_input": {"command": "git push"}}


def typed(client: TestClient, session_id: str, text: str) -> bool:
    """Whether the text reached the terminal, given time to get there."""
    time.sleep(0.3)
    screen: str = client.get(f"/api/sessions/{session_id}/text").json()["text"]
    return text in screen


def test_a_message_while_a_request_waits_is_its_answer(client: TestClient, home: Path) -> None:
    session_id = start_shell(client, home / "projects" / "a")
    assert wait_for_text(client, session_id, "READY")
    request = open_request(session_id, PUSH_HOOK)
    assert client.get("/api/sessions").json()[0]["awaiting_answers"] == 1
    url = f"/api/sessions/{session_id}/message"
    assert client.post(url, json={"text": "lieber nicht"}).status_code == 204
    told = parse_config(default_config_text()).approvals.instead_prompt
    assert wait_for_decision(request.id) == Decision(
        allow=False, message=told.format(message="lieber nicht")
    )
    assert not typed(client, session_id, "lieber nicht")
    # Answered: the next message is typed again.
    close_request(request.id)
    assert client.post(url, json={"text": "danke"}).status_code == 204
    assert wait_for_text(client, session_id, "danke")


def test_a_message_is_not_the_answer_to_a_subagents_request(client: TestClient, home: Path) -> None:
    session_id = start_shell(client, home / "projects" / "a")
    assert wait_for_text(client, session_id, "READY")
    request = open_request(session_id, {**PUSH_HOOK, "agent_id": "a993"})
    listed = client.get("/api/sessions").json()[0]
    assert [entry["id"] for entry in listed["approvals"]] == [request.id]
    assert listed["awaiting_answers"] == 0
    assert "input" not in listed["approvals"][0]
    detail = f"/api/sessions/{session_id}/approval/{request.id}"
    assert client.get(detail).json() == PUSH_HOOK["tool_input"]
    assert client.get(f"/api/sessions/other/approval/{request.id}").status_code == 404
    url = f"/api/sessions/{session_id}/message"
    assert client.post(url, json={"text": "weiter"}).status_code == 204
    assert wait_for_text(client, session_id, "weiter")
    assert [entry.id for entry in open_requests()] == [request.id]


def test_commands_and_several_requests_are_refused(client: TestClient, home: Path) -> None:
    session_id = start_shell(client, home / "projects" / "a")
    assert wait_for_text(client, session_id, "READY")
    url = f"/api/sessions/{session_id}/message"
    first = open_request(session_id, PUSH_HOOK)
    refused = client.post(url, json={"text": "/compact"})
    assert (refused.status_code, refused.json()["error"]) == (409, "AwaitingAnswerError")
    second = open_request(session_id, {"tool_name": "Bash", "tool_input": {"command": "ls"}})
    assert client.post(url, json={"text": "weder noch"}).status_code == 409
    # Nothing else types into the dialog either.
    handover = client.post(f"/api/sessions/{session_id}/handover")
    assert handover.json()["error"] == "AwaitingAnswerError"
    assert not typed(client, session_id, "weder noch")
    assert not typed(client, session_id, "/compact")
    close_request(first.id)
    close_request(second.id)


def test_a_message_is_typed_once_the_agent_works_on_after_a_yes_in_the_terminal(
    config: Config, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shell = config.agents["shell"]
    config.agents["shell"] = shell.model_copy(update={"working_line": re.compile("^✻ ")})
    monkeypatch.setattr("agent_orc.api.shows_work", lambda *_: True)
    with TestClient(create_app(config, new_credentials(PASSWORD), static_dir=None)) as client:
        client.post("/api/login", json={"password": PASSWORD})
        session_id = start_shell(client, home / "projects" / "a")
        assert wait_for_text(client, session_id, "READY")
        request = open_request(session_id, PUSH_HOOK)
        assert client.get("/api/sessions").json()[0]["awaiting_answers"] == 0
        url = f"/api/sessions/{session_id}/message"
        assert client.post(url, json={"text": "und danach?"}).status_code == 204
        assert wait_for_text(client, session_id, "und danach?")
        close_request(request.id)


def test_a_stop_before_the_answer_is_told_to_the_answers_view(
    config: Config, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shell = config.agents["shell"]
    config.agents["shell"] = shell.model_copy(update={"working_line": re.compile("^✻ ")})
    monkeypatch.setattr("agent_orc.api.AGENT_CHECK_SECONDS", 0.05)
    monkeypatch.setattr("agent_orc.api.shows_no_work", lambda *_: ["❯ die Frage"])
    with TestClient(create_app(config, new_credentials(PASSWORD), static_dir=None)) as client:
        client.post("/api/login", json={"password": PASSWORD})
        session_id = start_shell(client, home / "projects" / "a")
        assert client.get("/api/sessions").json()[0]["stopped_early"] is None
        before = time.time()
        store_activity(session_id, busy=True)
        deadline = time.monotonic() + 5
        while client.get("/api/sessions").json()[0]["stopped_early"] is None:
            assert time.monotonic() < deadline
            time.sleep(0.05)
        listed = client.get("/api/sessions").json()[0]
        assert listed["busy"] is False and listed["stopped_early"] >= before


class FieldAgent:
    """A shell standing in for an agent whose input field holds `held` until it is emptied."""

    def __init__(
        self, config: Config, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, held: str
    ) -> None:
        transcript = tmp_path / "conversation.jsonl"
        asked = {
            "type": "user",
            "uuid": "u1",
            "timestamp": "2026-10-06T10:00:00.000Z",
            "message": {"role": "user", "content": "die Frage"},
        }
        transcript.write_text(json.dumps(asked) + "\n", encoding="utf-8")
        shell = config.agents["shell"]
        config.agents["shell"] = shell.model_copy(
            update={"working_line": re.compile("^✻ "), "clear_input_keys": ["Escape", "Escape"]}
        )
        self.held = held
        self.spinner = ""
        self.pressed: list[str] = []
        rule = "─" * 40
        monkeypatch.setattr(
            "agent_orc.sessions.SessionManager.text",
            lambda *_: f"{self.spinner}\n{rule}\n❯ {self.held}\n{rule}\n  auto mode",
        )
        monkeypatch.setattr("agent_orc.sessions.SessionManager.press_keys", self.press)
        monkeypatch.setattr("agent_orc.api.session_transcript", lambda _: transcript)

    def press(self, _session_id: str, keys: list[str]) -> None:
        self.pressed += keys
        self.held = ""


def test_a_request_back_in_the_field_goes_to_the_message_field(
    config: Config, home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = FieldAgent(config, monkeypatch, tmp_path, "die Frage")
    monkeypatch.setattr("agent_orc.api.AGENT_CHECK_SECONDS", 0.05)
    with TestClient(create_app(config, new_credentials(PASSWORD), static_dir=None)) as client:
        client.post("/api/login", json={"password": PASSWORD})
        session_id = start_shell(client, home / "projects" / "a")
        store_activity(session_id, busy=True)
        deadline = time.monotonic() + 5
        while client.get("/api/sessions").json()[0]["taken_back"] is None:
            assert time.monotonic() < deadline
            time.sleep(0.05)
        listed = client.get("/api/sessions").json()[0]
        assert listed["busy"] is False and listed["stopped_early"] is not None
        assert agent.pressed == ["Escape", "Escape"]
        url = f"/api/sessions/{session_id}/taken-back"
        assert client.post(url).json() == {"text": "die Frage"}
        # Given to one page only.
        assert client.post(url).json() == {"text": None}


def test_a_message_is_not_typed_onto_a_request_back_in_the_field(
    config: Config, home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = FieldAgent(config, monkeypatch, tmp_path, "die Frage")
    typed_lines: list[str] = []
    monkeypatch.setattr(
        "agent_orc.sessions.SessionManager.type_line", lambda *args: typed_lines.append(args[2])
    )
    with TestClient(create_app(config, new_credentials(PASSWORD), static_dir=None)) as client:
        client.post("/api/login", json={"password": PASSWORD})
        session_id = start_shell(client, home / "projects" / "a")
        url = f"/api/sessions/{session_id}/message"
        refused = client.post(url, json={"text": "und auf Deutsch"})
        assert refused.status_code == 409 and refused.json()["error"] == "TakenBackError"
        assert typed_lines == [] and agent.pressed == ["Escape", "Escape"]
        taken = client.post(f"/api/sessions/{session_id}/taken-back").json()
        assert taken == {"text": "die Frage"}
        assert client.post(url, json={"text": "nochmal"}).status_code == 204
        assert typed_lines == ["nochmal"]


def test_the_field_of_a_working_agent_is_left_alone(
    config: Config, home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = FieldAgent(config, monkeypatch, tmp_path, "die Frage")
    agent.spinner = "✻ Working…"
    monkeypatch.setattr("agent_orc.sessions.SessionManager.type_line", lambda *_: None)
    with TestClient(create_app(config, new_credentials(PASSWORD), static_dir=None)) as client:
        client.post("/api/login", json={"password": PASSWORD})
        session_id = start_shell(client, home / "projects" / "a")
        url = f"/api/sessions/{session_id}/message"
        assert client.post(url, json={"text": "noch was"}).status_code == 204
        assert agent.pressed == []


def test_a_broadcast_and_a_due_prompt_wait_for_the_answer(
    config: Config, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("agent_orc.api.AGENT_CHECK_SECONDS", 0.1)
    with TestClient(create_app(config, new_credentials(PASSWORD), static_dir=None)) as client:
        client.post("/api/login", json={"password": PASSWORD})
        session_id = start_shell(client, home / "projects" / "a")
        assert wait_for_text(client, session_id, "READY")
        request = open_request(session_id, PUSH_HOOK)
        sent = client.post("/api/broadcast", json={"sessions": [session_id], "text": "alle hoch"})
        assert sent.status_code == 204
        time.sleep(0.5)
        listed = client.get("/api/sessions").json()[0]["scheduled"]
        assert [p["text"] for p in listed] == ["alle hoch"]
        assert not typed(client, session_id, "alle hoch")
        close_request(request.id)
        assert wait_for_text(client, session_id, "alle hoch")


def test_the_dialog_of_an_answered_request_does_not_show_as_a_second_card(
    config: Config, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The terminal shows the dialog until the hook has taken the answer."""
    shell = config.agents["shell"]
    config.agents["shell"] = shell.model_copy(update={"dialog_footer": re.compile("esc to close$")})
    monkeypatch.setattr("agent_orc.api.AGENT_CHECK_SECONDS", 0.05)
    with TestClient(create_app(config, new_credentials(PASSWORD), static_dir=None)) as client:
        client.post("/api/login", json={"password": PASSWORD})
        session_id = start_shell(client, home / "projects" / "a")
        assert wait_for_text(client, session_id, "READY")
        url = f"/api/sessions/{session_id}"
        assert client.post(f"{url}/message", json={"text": "esc to close"}).status_code == 204
        deadline = time.monotonic() + 5
        while client.get("/api/sessions").json()[0]["dialog"] is None:
            assert time.monotonic() < deadline
            time.sleep(0.05)
        hook = {"tool_name": "Bash", "tool_input": {"command": "rm -rf build"}}
        request = open_request(session_id, hook)
        assert client.get("/api/sessions").json()[0]["dialog"] is None
        answer = {"request": request.id, "allow": True}
        assert client.post(f"{url}/approval", json=answer).status_code == 204
        time.sleep(0.2)
        assert client.get("/api/sessions").json()[0]["dialog"] is None
        # A dialog that stays all the same comes back: Claude did not take the answer.
        monkeypatch.setattr("agent_orc.api.DIALOG_ANSWERED_SECONDS", 0)
        assert client.get("/api/sessions").json()[0]["dialog"] is not None


def test_nothing_is_typed_into_a_dialog_and_its_keys_are_pressed(
    config: Config, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shell = config.agents["shell"]
    config.agents["shell"] = shell.model_copy(update={"dialog_footer": re.compile("esc to close$")})
    monkeypatch.setattr("agent_orc.api.AGENT_CHECK_SECONDS", 0.05)
    with TestClient(create_app(config, new_credentials(PASSWORD), static_dir=None)) as client:
        client.post("/api/login", json={"password": PASSWORD})
        session_id = start_shell(client, home / "projects" / "a")
        assert wait_for_text(client, session_id, "READY")
        url = f"/api/sessions/{session_id}"
        assert client.post(f"{url}/dialog-key", json={"key": "enter"}).status_code == 409
        assert client.post(f"{url}/message", json={"text": "esc to close"}).status_code == 204
        deadline = time.monotonic() + 5
        while client.get("/api/sessions").json()[0]["dialog"] is None:
            assert time.monotonic() < deadline
            time.sleep(0.05)
        assert "esc to close" in client.get("/api/sessions").json()[0]["dialog"]["text"]
        refused = client.post(f"{url}/message", json={"text": "hello"})
        assert (refused.status_code, refused.json()["error"]) == (409, "AwaitingAnswerError")
        assert client.post(f"{url}/dialog-key", json={"key": "enter"}).status_code == 204


def test_an_agent_with_the_switch_on_gets_its_yes_after_the_countdown(
    client: TestClient, clock: FakeClock, home: Path
) -> None:
    session_id = start_shell(client, home / "projects")
    url = f"/api/sessions/{session_id}"

    def due_of(request_id: str) -> float | None:
        listed = client.get("/api/sessions").json()[0]["approvals"]
        due: float | None = next(a["auto_yes_at"] for a in listed if a["id"] == request_id)
        return due

    def until(condition: Callable[[], bool]) -> None:
        for _ in range(100):
            if condition():
                return
            time.sleep(0.05)
        raise AssertionError("not in time")

    with client:
        push = open_request(session_id, PUSH_HOOK)
        held = open_request(session_id, {"tool_name": "Write", "tool_input": {"file_path": "/w/a"}})
        delete = open_request(
            session_id, {"tool_name": "Bash", "tool_input": {"command": "rm a.txt"}}
        )
        time.sleep(1)
        assert due_of(push.id) is None
        assert client.put(f"{url}/auto-yes", json={"enabled": True}).status_code == 204
        until(lambda: due_of(push.id) == clock() + 30 and due_of(held.id) is not None)
        assert due_of(delete.id) is None
        # The card says why this one waits.
        refusals = {
            a["id"]: a["auto_yes_refusal"]
            for a in client.get("/api/sessions").json()[0]["approvals"]
        }
        places = [{"before": "", "word": "rm", "after": " a.txt"}]
        assert refusals[delete.id] == {"kind": "command", "places": places}
        assert refusals[push.id] is None
        assert client.post(f"{url}/approval/{held.id}/hold").status_code == 204
        clock.advance(29)
        time.sleep(1)
        assert len(open_requests()) == 3
        clock.advance(1)
        until(lambda: {r.id for r in open_requests()} == {held.id, delete.id})
        assert wait_for_decision(push.id) == Decision(allow=True)
        # Said to the user: when and to what, also after a restart of the service.
        until(lambda: client.get("/api/sessions").json()[0]["auto_yes"]["last_given"] is not None)
        (given,) = read_auto_yes_given()[session_id]
        assert (given.id, given.tool, given.subject) == (push.id, "Bash", push.subject)
        # Well past the time: the held one and the listed command still wait.
        clock.advance(3600)
        time.sleep(1)
        assert {r.id for r in open_requests()} == {held.id, delete.id}
        # Switched off: a new request waits for the user.
        assert client.put(f"{url}/auto-yes", json={"enabled": False}).status_code == 204
        later = open_request(session_id, PUSH_HOOK)
        time.sleep(1)
        assert due_of(later.id) is None
    assert client.post(f"{url}/approval/nope/hold").status_code == 404
    assert client.put("/api/sessions/nope/auto-yes", json={"enabled": True}).status_code == 404
