"""The agents' switches, shared by every device: keeping warm (off by default), answers as summaries
only (every text by default) and answering permission requests with yes by itself (off by default).
Kept across restarts of the service, which a deploy would otherwise switch off for every agent; they
still belong to the agent's session: the server drops those of a session that no longer runs and
resets them when an agent starts anew."""

import json
from dataclasses import dataclass, field, fields

from agent_orc.state import state_dir, write_atomically

SWITCHES_FILE = "switches.json"


@dataclass
class Switches:
    """Per switch, the ids of the agents it is on for."""

    keep_warm: set[str] = field(default_factory=set)
    summaries: set[str] = field(default_factory=set)
    auto_yes: set[str] = field(default_factory=set)

    def copy(self) -> "Switches":
        return Switches(set(self.keep_warm), set(self.summaries), set(self.auto_yes))

    def drop(self, session_id: str) -> None:
        for agents in (self.keep_warm, self.summaries, self.auto_yes):
            agents.discard(session_id)

    def keep_only(self, session_ids: set[str]) -> None:
        for agents in (self.keep_warm, self.summaries, self.auto_yes):
            agents.intersection_update(session_ids)


def read_switches() -> Switches:
    path = state_dir() / SWITCHES_FILE
    if not path.is_file():
        return Switches()
    stored: dict[str, list[str]] = json.loads(path.read_text(encoding="utf-8"))
    return Switches(**{f.name: set(stored[f.name]) for f in fields(Switches)})


def write_switches(switches: Switches) -> None:
    stored = {f.name: sorted(getattr(switches, f.name)) for f in fields(Switches)}
    write_atomically(state_dir() / SWITCHES_FILE, json.dumps(stored))
