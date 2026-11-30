"""A record of what was said to the agents on the Echo Dot, as the recognition heard it and what
Agent-Orc made of it: to compare with what was meant, and to show a spoken request in the
agent's answers."""

import json
import re
import uuid
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from agent_orc.state import state_dir

SECONDS_PER_DAY = 24 * 60 * 60


@dataclass(frozen=True)
class VoiceEntry:
    id: str
    time: str
    room: str
    # The words as recognised.
    heard: str
    # What Agent-Orc did with them (voice.Action's value).
    action: str
    agent_id: str | None
    agent: str | None
    # The text for the agent, without its name; once sent, as it was typed in (with
    # VoiceConfig.typed_prefix): the answers find the request it started by that text.
    request: str
    # How well the spoken name matched; None when none was spoken.
    score: float | None
    # For a yes: the entry of the sentence it confirms.
    source: str | None


def _log_file() -> Path:
    return state_dir() / "voice-log.jsonl"


def _recordings_dir() -> Path:
    return state_dir() / "voice-recordings"


def _recording_path(entry_id: str) -> Path:
    return _recordings_dir() / f"{entry_id}.wav"


def store_recording(entry_id: str, recording: bytes) -> None:
    """The WAV of what was said, next to the entry (same id)."""
    _recordings_dir().mkdir(parents=True, exist_ok=True)
    _recording_path(entry_id).write_bytes(recording)


def recording_file(entry_id: str) -> Path:
    """Only an entry's id names a recording: nothing else reaches the folder's other files."""
    if re.fullmatch(r"[0-9a-f]{32}", entry_id) is None:
        raise FileNotFoundError(entry_id)
    path = _recording_path(entry_id)
    if not path.is_file():
        raise FileNotFoundError(entry_id)
    return path


def new_entry(now: float, **fields: Any) -> VoiceEntry:
    time = datetime.fromtimestamp(now, UTC).isoformat()
    return VoiceEntry(id=uuid.uuid4().hex, time=time, **fields)


def append_entry(entry: VoiceEntry, keep: int) -> None:
    """Adds the entry; of the older ones only the newest `keep` stay, with their recordings."""
    path = _log_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(asdict(entry), ensure_ascii=False) + "\n")
    entries = read_entries()
    if len(entries) > keep:
        _keep_only(entries[len(entries) - keep :], entries)


def forget_agent(agent_id: str) -> None:
    """Drops the recordings of what was said to an agent that is gone. The lines stay, to measure
    the recognition by (append_entry keeps the newest of them); a sentence another agent was sent
    on from keeps its recording too, since that one still shows it."""
    entries = read_entries()
    still_shown = {e["source"] for e in entries if e["agent_id"] != agent_id and e["source"]}
    for entry in entries:
        if entry["agent_id"] == agent_id and entry["id"] not in still_shown:
            _recording_path(entry["id"]).unlink(missing_ok=True)


def drop_old_recordings(now: float, days: int) -> None:
    """Recordings older than `days` go; the lines stay."""
    oldest = now - days * SECONDS_PER_DAY
    for path in _recordings_dir().glob("*.wav"):
        if path.stat().st_mtime < oldest:
            path.unlink()


def _keep_only(kept: list[dict[str, Any]], entries: list[dict[str, Any]]) -> None:
    """Keeps these entries and the sentences they were sent on from; drops the rest."""
    kept_ids = {entry["id"] for entry in kept} | {
        entry["source"] for entry in kept if entry["source"]
    }
    for entry in entries:
        if entry["id"] not in kept_ids:
            _recording_path(entry["id"]).unlink(missing_ok=True)
    lines = [json.dumps(e, ensure_ascii=False) + "\n" for e in entries if e["id"] in kept_ids]
    _log_file().write_text("".join(lines), encoding="utf-8")


def read_entries() -> list[dict[str, Any]]:
    path = _log_file()
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def requests_to_agent(agent_id: str) -> list[dict[str, Any]]:
    """What was spoken to this agent and sent on, oldest first: the confirmed request, with the
    sentence it was said in (its words as recognised and how its name matched)."""
    entries = read_entries()
    by_id = {entry["id"]: entry for entry in entries}
    requests = []
    for entry in entries:
        if entry["action"] != "sent" or entry["agent_id"] != agent_id:
            continue
        spoken = by_id.get(entry["source"] or "", entry)
        requests.append(
            {
                "id": spoken["id"],
                "time": entry["time"],
                "request": entry["request"],
                "heard": spoken["heard"],
                "score": spoken["score"],
                # Gone with its agent or its age (forget_agent, drop_old_recordings).
                "recording": _recording_path(spoken["id"]).is_file(),
            }
        )
    return requests
