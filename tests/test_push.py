import base64
import io
import json
import re
import stat
from pathlib import Path

import pytest
import yaml

from agent_orc import cli
from agent_orc.approvals import Decision
from agent_orc.config import PushConfig, default_config_text
from agent_orc.context import BUSY, IDLE, activity_file, store_activity
from agent_orc.push import (
    MAX_TEXT_CHARS,
    OUTBOX_DIR,
    OUTBOX_KEEP_NANOSECONDS,
    VAPID_KEY_FILE,
    add_subscription,
    agent_message,
    application_server_key,
    deliver,
    outbox_since,
    read_subscriptions,
    remove_subscription,
    send_to_all,
)
from agent_orc.sessions import SESSION_ENV, SessionNotFoundError
from tests.conftest import Device, FakePushService, start_agent

PUSH_CONFIG = PushConfig(
    contact="mailto:test@example.org", time_to_live_seconds=60, timeout_seconds=5
)


@pytest.fixture(autouse=True)
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    return tmp_path / "state" / "agent-orc"


def test_vapid_key_is_created_once_and_private(state: Path) -> None:
    key = application_server_key()
    # The uncompressed P-256 point: 65 bytes.
    assert len(base64.urlsafe_b64decode(key + "=")) == 65
    assert application_server_key() == key
    assert stat.S_IMODE((state / VAPID_KEY_FILE).stat().st_mode) == 0o600


def test_subscriptions_are_replaced_by_endpoint_and_removed() -> None:
    add_subscription({"endpoint": "https://push/a", "keys": {"p256dh": "1", "auth": "1"}})
    add_subscription({"endpoint": "https://push/b", "keys": {"p256dh": "2", "auth": "2"}})
    add_subscription({"endpoint": "https://push/a", "keys": {"p256dh": "3", "auth": "3"}})
    assert [s["keys"]["p256dh"] for s in read_subscriptions()] == ["2", "3"]
    remove_subscription("https://push/b")
    assert [s["endpoint"] for s in read_subscriptions()] == ["https://push/a"]


def test_message_text_is_shortened() -> None:
    message = agent_message("done", "s-1", "project", "x" * (MAX_TEXT_CHARS + 50))
    assert len(message["text"]) == MAX_TEXT_CHARS


def test_every_device_gets_the_encrypted_signed_message(push_service: FakePushService) -> None:
    phone, laptop = Device(f"{push_service.url}/phone"), Device(f"{push_service.url}/laptop")
    add_subscription(phone.subscription)
    add_subscription(laptop.subscription)
    message = agent_message("done", "s-1", "weather-station", "All 18 tests pass.")
    assert send_to_all(message, PUSH_CONFIG) == 2
    received = {path: (headers, body) for path, headers, body in push_service.received}
    for path, device in (("/phone", phone), ("/laptop", laptop)):
        headers, body = received[path]
        assert device.decrypt(body) == message
        assert headers["authorization"].startswith("vapid t=")
        assert headers["ttl"] == "60"


def test_only_the_newest_message_of_an_agent_waits_for_a_device(
    push_service: FakePushService,
) -> None:
    add_subscription(Device(f"{push_service.url}/phone").subscription)
    done = agent_message("done", "s-1", "garden", "Two beds are free.")
    waiting = agent_message("waiting", "s-1", "garden", "May I?")
    other_agent = agent_message("done", "s-2", "weather", "")
    other_machine = {**done, "host": "far"}
    without_agent = [agent_message(kind, "", "", "") for kind in ("reset", "test")]
    for message in (done, waiting, other_agent, other_machine, *without_agent):
        send_to_all(message, PUSH_CONFIG)
    topics = [headers["topic"] for _, headers, _ in push_service.received]
    assert topics[0] == topics[1]
    assert len(set(topics)) == 5
    assert all(re.fullmatch(r"[A-Za-z0-9_-]{1,32}", topic) for topic in topics)


def test_gone_devices_are_dropped_and_failing_ones_kept(push_service: FakePushService) -> None:
    gone, failing, fine = (Device(f"{push_service.url}/{name}") for name in ("gone", "fail", "ok"))
    for device in (gone, failing, fine):
        add_subscription(device.subscription)
    push_service.status_by_path = {"/gone": 410, "/fail": 500}
    assert send_to_all(agent_message("waiting", "s-1", "p", "May I?"), PUSH_CONFIG) == 1
    endpoints = [s["endpoint"] for s in read_subscriptions()]
    assert endpoints == [f"{push_service.url}/fail", f"{push_service.url}/ok"]


def hook_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, socket_name: str) -> None:
    """The config the hooks read: push on, and the tmux of the agents' sessions."""
    config = yaml.safe_load(default_config_text())
    config["push"] = PUSH_CONFIG.model_dump()
    config["tmux"]["socket_name"] = socket_name
    (tmp_path / "config" / "agent-orc").mkdir(parents=True)
    (tmp_path / "config" / "agent-orc" / "config.yaml").write_text(yaml.safe_dump(config))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))


def test_hooks_store_the_activity_and_notify(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    push_service: FakePushService,
    socket_name: str,
) -> None:
    hook_config(tmp_path, monkeypatch, socket_name)
    garden = start_agent(socket_name, tmp_path / "w" / "garden-planner")
    monkeypatch.setenv(SESSION_ENV, garden)
    phone = Device(f"{push_service.url}/phone")
    add_subscription(phone.subscription)

    transcript = tmp_path / "t.jsonl"
    request = {"type": "user", "timestamp": "2026-10-27T07:00:00.000Z", "origin": {"kind": "human"}}
    transcript.write_text(json.dumps(request) + "\n")
    stop = {
        "cwd": str(tmp_path / "w" / "garden-planner"),
        "transcript_path": str(transcript),
        "last_assistant_message": "Two beds are free.",
    }
    store_activity(garden, busy=True)
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(stop)))
    cli.agent_idle()
    assert activity_file(garden).read_text() == IDLE
    notification = {"cwd": stop["cwd"], "message": "Claude needs your permission"}
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(notification)))
    cli.agent_waiting()

    done, waiting = (phone.decrypt(body) for _, _, body in push_service.received)
    assert done == agent_message("done", garden, "garden-planner", "Two beds are free.")
    assert waiting["kind"] == "waiting"
    assert waiting["text"] == "Claude needs your permission"

    # Typed while the agent answered: Claude takes it right after the Stop hook, the agent works on.
    store_activity(garden, busy=True)
    queued = {"type": "queue-operation", "operation": "enqueue", "content": "And the roses?"}
    with transcript.open("a") as file:
        file.write(json.dumps(queued) + "\n")
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(stop)))
    cli.agent_idle()
    assert activity_file(garden).read_text() == BUSY


def test_a_subagents_request_notifies_by_itself(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    push_service: FakePushService,
    socket_name: str,
) -> None:
    # Claude sends no Notification for it: it shows no dialog while the hook waits.
    hook_config(tmp_path, monkeypatch, socket_name)
    garden = start_agent(socket_name, tmp_path / "w" / "garden-planner")
    monkeypatch.setenv(SESSION_ENV, garden)
    monkeypatch.setattr("agent_orc.cli.wait_for_decision", lambda _: Decision(allow=True))
    phone = Device(f"{push_service.url}/phone")
    add_subscription(phone.subscription)
    request = {"tool_name": "Bash", "tool_input": {"command": "rm -f old.log"}}
    for hook in ({**request, "agent_id": "a993"}, request):
        monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(hook)))
        cli.agent_permission()

    [(_, _, body)] = push_service.received
    assert phone.decrypt(body) == agent_message(
        "waiting", garden, "garden-planner", "Bash: rm -f old.log"
    )


@pytest.mark.parametrize(("suffix", "name"), [(None, "garden-planner"), ("2", "garden-planner-2")])
def test_a_push_names_the_agent_not_the_folder_it_stands_in(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    push_service: FakePushService,
    socket_name: str,
    suffix: str | None,
    name: str,
) -> None:
    # The agent stood in a memory folder when its answer ended; the push named "memory" (seen
    # 30.11.2026), and a further agent of the folder by the folder alone.
    hook_config(tmp_path, monkeypatch, socket_name)
    session_id = start_agent(socket_name, tmp_path / "w" / "garden-planner", suffix)
    monkeypatch.setenv(SESSION_ENV, session_id)
    phone = Device(f"{push_service.url}/phone")
    add_subscription(phone.subscription)
    notification = {"cwd": "/home/mp/.claude/projects/-w-garden-planner/memory", "message": "?"}
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(notification)))
    cli.agent_waiting()
    [(_, _, body)] = push_service.received
    assert phone.decrypt(body)["folder"] == name


def test_a_hook_of_a_session_agent_orc_does_not_know_fails_loudly(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    push_service: FakePushService,
    socket_name: str,
) -> None:
    hook_config(tmp_path, monkeypatch, socket_name)
    start_agent(socket_name, tmp_path / "w" / "garden-planner")
    monkeypatch.setenv(SESSION_ENV, "gone-1")
    add_subscription(Device(f"{push_service.url}/phone").subscription)
    notification = {"cwd": str(tmp_path / "w" / "garden-planner"), "message": "?"}
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(notification)))
    with pytest.raises(SessionNotFoundError, match="gone-1"):
        cli.agent_waiting()
    assert push_service.received == []


def test_a_message_waits_in_the_outbox_for_the_zentrale(state: Path) -> None:
    # Without a time the Zentrale starts from now: what was left before is not sent again.
    deliver(agent_message("done", "s-1", "early", ""), PUSH_CONFIG)
    start, none = outbox_since(None)
    assert none == []
    first = agent_message("done", "s-2", "far", "")
    second = agent_message("waiting", "s-3", "farther", "")
    deliver(first, PUSH_CONFIG)
    deliver(second, PUSH_CONFIG)
    after, messages = outbox_since(start)
    assert messages == [first, second]
    assert outbox_since(after) == (after, [])


def test_an_old_message_leaves_the_outbox(state: Path) -> None:
    deliver(agent_message("done", "s-1", "far", ""), PUSH_CONFIG)
    [left] = (state / OUTBOX_DIR).glob("*.json")
    at = int(left.stem.split("-")[0])
    left.rename(left.with_name(f"{at - OUTBOX_KEEP_NANOSECONDS - 1}-old.json"))
    assert outbox_since(0)[1] == []
    assert list((state / OUTBOX_DIR).glob("*.json")) == []
