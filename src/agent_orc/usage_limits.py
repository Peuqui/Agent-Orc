"""The Claude account's usage limits for the agents: a file any session reads without cost, and a
notice typed into working sessions when a limit runs full or a reset is about to lapse. The user
hears of both as well, by a push message to the devices.

The figures come from Claude Code itself (`claude -p` with the control request `get_usage`, what
its /usage shows): no tokens, and the account's credentials stay with Claude Code. Unlike the
status line (context.claude_rate_limits) it names the limits of single models too. The request is
not a documented interface: when an update changes it, the file says so (`error`) and the old
figures are marked as outdated, never passed on as current.

Resets the user may redeem and offers that run for a while are not in that answer. The user keeps
them in RESETS_FILE; nothing here redeems a reset.
"""

import asyncio
import json
import logging
import subprocess
import time
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from agent_orc.config import UsageConfig
from agent_orc.sessions import AgentSession
from agent_orc.state import state_dir, write_atomically

logger = logging.getLogger(__name__)

USAGE_FILE = "usage.json"
HISTORY_FILE = "usage-history.jsonl"
TOLD_FILE = "usage-told.json"
PUSHED_FILE = "usage-pushed.json"
RESETS_FILE = "usage-resets.yaml"  # in the config directory
REQUEST_ID = "usage"
REQUEST = {
    "type": "control_request",
    "request_id": REQUEST_ID,
    "request": {"subtype": "get_usage", "skip_behaviors": True},
}
HOUR = 3600
# A rate from less time than this is noise.
MIN_RATE_SPAN = HOUR / 2
# A figure lower by more than this (points) means the limit was reset, not rounding.
RESET_DROP = 1.0
# Without a success for this many polls the figures are outdated.
OUTDATED_POLLS = 2.5


class UsageError(Exception):
    """The limits cannot be read."""


@dataclass(frozen=True)
class Limit:
    key: str
    label: str
    percent: float
    resets_at: float | None


class Reset(BaseModel):
    """A reset the user may redeem. A day without a time counts from its beginning when warning
    of the end, and is listed until it is over."""

    model_config = ConfigDict(extra="forbid")
    label: str
    count: int = Field(default=1, ge=1)
    expires: datetime | date


class Offer(BaseModel):
    model_config = ConfigDict(extra="forbid")
    label: str
    until: datetime | date


class Extras(BaseModel):
    model_config = ConfigDict(extra="forbid")
    resets: list[Reset] = []
    offers: list[Offer] = []


def _begins(end: datetime | date) -> float:
    if isinstance(end, datetime):
        return end.timestamp()
    return datetime(end.year, end.month, end.day).timestamp()


def _over(end: datetime | date) -> float:
    if isinstance(end, datetime):
        return end.timestamp()
    return _begins(end + timedelta(days=1))


def read_extras(path: Path, now: float) -> Extras:
    """The user's resets and offers that still hold; none without the file."""
    if not path.is_file():
        return Extras()
    try:
        extras = Extras.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")) or {})
    except (yaml.YAMLError, ValidationError) as error:
        raise UsageError(f"{path} cannot be read: {error}") from error
    return Extras(
        resets=[reset for reset in extras.resets if _over(reset.expires) > now],
        offers=[offer for offer in extras.offers if _over(offer.until) > now],
    )


def ask_claude(config: UsageConfig) -> str:
    """What Claude Code prints to the request. Blocking."""
    try:
        result = subprocess.run(
            config.command,
            input=json.dumps(REQUEST) + "\n",
            capture_output=True,
            text=True,
            timeout=config.timeout_seconds,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise UsageError(f"Claude Code did not answer: {error}") from error
    if result.returncode != 0:
        raise UsageError(
            f"Claude Code failed ({result.returncode}): {result.stderr.strip()[-300:]}"
        )
    return result.stdout


def parse_limits(output: str, labels: dict[str, str]) -> list[Limit]:
    """The limits in Claude Code's answer. `labels` names the kinds that are for all models; one
    for a single model has that model's name."""
    try:
        for line in output.splitlines():
            response = json.loads(line).get("response") or {}
            if response.get("request_id") == REQUEST_ID:
                usage = response["response"]
                if not usage["rate_limits_available"]:
                    raise UsageError("Claude Code names no limits: not signed in to a plan")
                limits = [_limit(entry, labels) for entry in usage["rate_limits"]["limits"]]
                break
        else:
            raise UsageError("Claude Code gave no answer to get_usage")
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        raise UsageError(f"Claude Code's answer has another form: {error!r}") from error
    if not limits:
        raise UsageError("Claude Code names no limits")
    return limits


def _limit(entry: dict[str, Any], labels: dict[str, str]) -> Limit:
    kind = entry["kind"]
    model = ((entry["scope"] or {}).get("model") or {}).get("display_name")
    resets_at = entry["resets_at"]
    return Limit(
        key=f"{kind}:{model.lower()}" if model else kind,
        label=model or labels.get(kind, kind),
        percent=float(entry["percent_precise"]),
        resets_at=None if resets_at is None else datetime.fromisoformat(resets_at).timestamp(),
    )


def _threshold_key(limit: Limit, threshold: float) -> str:
    return f"{limit.key}>={threshold:g}"


Sample = dict[str, Any]  # {"at": time, "percent": {key: percent}}


def percent_per_hour(history: list[Sample], key: str, since: float) -> float | None:
    """How fast a limit filled since then, or since its last reset; None while too little is
    known. `history` is ordered, oldest first."""
    points: list[tuple[float, float]] = []
    for sample in reversed(history):
        if sample["at"] < since or key not in sample["percent"]:
            break
        percent = sample["percent"][key]
        if points and percent > points[-1][1] + RESET_DROP:
            break
        points.append((sample["at"], percent))
    if not points or points[0][0] - points[-1][0] < MIN_RATE_SPAN:
        return None
    rate = (points[0][1] - points[-1][1]) / ((points[0][0] - points[-1][0]) / HOUR)
    return max(rate, 0.0)


def _iso(moment: float) -> str:
    return datetime.fromtimestamp(moment).astimezone().isoformat(timespec="seconds")


def _short(moment: float) -> str:
    return datetime.fromtimestamp(moment).strftime("%d.%m. %H:%M")


def _short_end(end: datetime | date) -> str:
    return _short(end.timestamp()) if isinstance(end, datetime) else end.strftime("%d.%m.")


def describe(
    limits: list[Limit], extras: Extras, history: list[Sample], now: float, rate_hours: float
) -> dict[str, Any]:
    """The content of USAGE_FILE."""
    entries, parts = [], []
    for limit in limits:
        rate = percent_per_hour(history, limit.key, now - rate_hours * HOUR)
        full_at = now + (100 - limit.percent) / rate * HOUR if rate else None
        if full_at is not None and limit.resets_at is not None and full_at >= limit.resets_at:
            full_at = None
        entries.append(
            {
                **asdict(limit),
                "resets_at": None if limit.resets_at is None else _iso(limit.resets_at),
                "percent_per_hour": None if rate is None else round(rate, 2),
                # None: not before the limit resets by itself, or not known yet (no rate).
                "full_at": None if full_at is None else _iso(full_at),
                "full_in_hours": None if full_at is None else round((full_at - now) / HOUR, 1),
            }
        )
        details = [f"{rate:+.1f} %/h"] if rate is not None else []
        details += [f"100 % ~{_short(full_at)}"] if full_at is not None else []
        details += [f"Reset {_short(limit.resets_at)}"] if limit.resets_at is not None else []
        parts.append(f"{limit.label} {limit.percent:.0f} % ({', '.join(details)})")
    parts += [f"{r.count}× {r.label} (bis {_short_end(r.expires)})" for r in extras.resets]
    parts += [f"{offer.label} (bis {_short_end(offer.until)})" for offer in extras.offers]
    return {
        "measured_at": _iso(now),
        "error": None,
        "line": f"{_short(now)}: {' · '.join(parts)}",
        "rate_hours": rate_hours,
        "limits": entries,
        **extras.model_dump(mode="json"),
    }


def read_usage() -> dict[str, Any] | None:
    path = state_dir() / USAGE_FILE
    if not path.is_file():
        return None
    usage: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return usage


def _outdated(usage: dict[str, Any], now: float, poll_minutes: float) -> bool:
    age = now - datetime.fromisoformat(usage["measured_at"]).timestamp()
    return usage["error"] is not None or age > OUTDATED_POLLS * poll_minutes * 60


def model_windows(now: float, poll_minutes: float) -> dict[str, dict[str, Any]]:
    """The limits of single models by the model's name, in the form of the status line's windows
    (context.claude_rate_limits), which has only those for all models; none that are outdated."""
    usage = read_usage()
    if usage is None or _outdated(usage, now, poll_minutes):
        return {}
    windows = {}
    for limit in usage["limits"]:
        if ":" not in limit["key"] or limit["resets_at"] is None:
            continue
        resets_at = datetime.fromisoformat(limit["resets_at"]).timestamp()
        if resets_at > now:
            windows[limit["label"]] = {
                "used_percentage": limit["percent"],
                "resets_at": round(resets_at),
            }
    return windows


def _aligned(rows: Sequence[tuple[str, ...]]) -> list[str]:
    """The rows as columns, each as wide as its longest cell."""
    widths = [max(map(len, column)) for column in zip(*rows, strict=True)]
    return [
        "  ".join(cell.ljust(width) for cell, width in zip(row, widths, strict=True)).rstrip()
        for row in rows
    ]


def _short_iso(end: str) -> str:
    """An end as USAGE_FILE has it: a moment, or a day without a time."""
    return _short_end(datetime.fromisoformat(end) if "T" in end else date.fromisoformat(end))


def report(usage: dict[str, Any], now: float, poll_minutes: float) -> str:
    """What `agent-orc usage` prints; it says when the figures are old (also when the server,
    which would note a failure, does not run)."""
    lines = [f"Kontingent, gemessen {_short_iso(usage['measured_at'])}"]
    if _outdated(usage, now, poll_minutes):
        age = now - datetime.fromisoformat(usage["measured_at"]).timestamp()
        reason = usage["error"] or "no newer measurement"
        lines.insert(0, f"OUTDATED by {age / 60:.0f} min ({reason})")
    rows = [("", "", "pro Std.", "voll um", "Reset")]
    for limit in usage["limits"]:
        rate = limit["percent_per_hour"]
        rows.append(
            (
                limit["label"],
                f"{limit['percent']:3.0f} %",
                "–" if rate is None else f"{rate:+.1f} %",
                # Not before the reset at this rate, or no rate yet.
                "–" if limit["full_at"] is None else _short_iso(limit["full_at"]),
                "–" if limit["resets_at"] is None else _short_iso(limit["resets_at"]),
            )
        )
    lines += ["", *_aligned(rows)]
    ends = [
        (f"{reset['count']}× {reset['label']}", f"bis {_short_iso(reset['expires'])}")
        for reset in usage["resets"]
    ]
    if ends:
        lines += ["", "Einlösbar", *(f"  {line}" for line in _aligned(ends))]
    offers = [(offer["label"], f"bis {_short_iso(offer['until'])}") for offer in usage["offers"]]
    if offers:
        lines += ["", "Läuft gerade", *(f"  {line}" for line in _aligned(offers))]
    return "\n".join(lines)


class UsageWatcher:
    def __init__(
        self,
        config: UsageConfig,
        extras_file: Path,
        list_sessions: Callable[[], list[AgentSession]],
        is_working: Callable[[AgentSession], bool],
        type_line: Callable[[str, str], None],
        push: Callable[[str, str, str], None],
        ask: Callable[[UsageConfig], str] = ask_claude,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._config = config
        self._extras_file = extras_file
        self._list_sessions = list_sessions
        self._is_working = is_working
        self._type_line = type_line
        self._push = push  # kind of the message (push-sw.js), what it is about, text
        self._ask = ask
        self._clock = clock
        self._failing = False

    def poll_once(self) -> None:
        """Measure, write the files, and tell the working sessions what is due. Blocking."""
        try:
            limits = parse_limits(self._ask(self._config), self._config.labels)
            now = self._clock()
            extras = read_extras(self._extras_file, now)
        except UsageError as error:
            self._note_failure(str(error))
            return
        if self._failing:
            logger.info("usage limits: can be read again")
            self._failing = False
        history = self._add_to_history(limits, now)
        usage = describe(limits, extras, history, now, self._config.rate_hours)
        write_atomically(state_dir() / USAGE_FILE, json.dumps(usage, ensure_ascii=False, indent=1))
        self._tell_user(limits, extras, usage["line"], now)
        self._tell(limits, extras, usage["line"], now)

    def _note_failure(self, message: str) -> None:
        if not self._failing:
            logger.warning("usage limits: %s", message)
            self._failing = True
        usage = read_usage()
        if usage is not None:
            write_atomically(
                state_dir() / USAGE_FILE,
                json.dumps({**usage, "error": message}, ensure_ascii=False, indent=1),
            )

    def _add_to_history(self, limits: list[Limit], now: float) -> list[Sample]:
        path = state_dir() / HISTORY_FILE
        lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
        oldest = now - self._config.history_days * 24 * HOUR
        history = [sample for sample in map(json.loads, lines) if sample["at"] >= oldest]
        history.append({"at": round(now), "percent": {li.key: li.percent for li in limits}})
        write_atomically(path, "".join(json.dumps(sample) + "\n" for sample in history))
        return history

    def _tell_user(self, limits: list[Limit], extras: Extras, line: str, now: float) -> None:
        """What is due as push messages, each once; one for all limits and one for all resets, as a
        second one would replace the first on the device."""
        path = state_dir() / PUSHED_FILE
        pushed = set(json.loads(path.read_text(encoding="utf-8")) if path.is_file() else [])
        holding = self._warn_user(limits, line, pushed)
        holding |= self._remind_user(extras, line, now, pushed)
        write_atomically(path, json.dumps(sorted(holding)))

    def _warn_user(self, limits: list[Limit], line: str, pushed: set[str]) -> set[str]:
        """At each of the push thresholds, anew after the limit was reset; returns the keys of
        those that hold."""
        holding, due = set(), []
        for limit in limits:
            thresholds = self._config.push_thresholds
            keys = {_threshold_key(limit, t) for t in thresholds if limit.percent >= t}
            if keys - pushed:
                due.append(f"{limit.label} {limit.percent:.0f} %")
            # A figure that wavers around a threshold is not told twice.
            holding |= keys | (
                pushed
                & {_threshold_key(limit, t) for t in thresholds} - self._undone(limit, thresholds)
            )
        if due:
            self._push("usage", ", ".join(due), line)
        return holding

    def _remind_user(self, extras: Extras, line: str, now: float, pushed: set[str]) -> set[str]:
        """At each of the hours before a reset lapses, for as long as it is listed; returns the
        keys of those that hold."""
        holding, due = set(), []
        for reset in extras.resets:
            left = (_begins(reset.expires) - now) / HOUR
            keys = {
                f"{reset.label} {reset.expires.isoformat()} {hours:g}"
                for hours in self._config.reset_push_hours
                if left <= hours
            }
            holding |= keys
            if keys - pushed:
                due.append(reset)
        if due:
            ends = ", ".join(f"{reset.label}: {_short_end(reset.expires)}" for reset in due)
            self._push("reset", ", ".join(reset.label for reset in due), f"{ends}\n{line}")
        return holding

    def _due(self, limits: list[Limit], extras: Extras, now: float) -> list[tuple[set[str], str]]:
        """The notices that hold now: the keys each settles, and its text."""
        due = []
        for limit in limits:
            crossed = [t for t in self._config.thresholds if limit.percent >= t]
            if crossed:
                # One notice when a limit passed several thresholds since the last one.
                text = self._config.threshold_text.format(
                    label=limit.label, percent=round(limit.percent)
                )
                due.append(({_threshold_key(limit, t) for t in crossed}, text))
        for reset in extras.resets:
            if _begins(reset.expires) - now <= self._config.reset_notice_hours * HOUR:
                text = self._config.reset_text.format(
                    label=reset.label, count=reset.count, expires=_short_end(reset.expires)
                )
                due.append(({f"reset {reset.label} {reset.expires.isoformat()}"}, text))
        return due

    def _tell(self, limits: list[Limit], extras: Extras, line: str, now: float) -> None:
        """Each session once per threshold and reset, and once when a limit it was told of was
        reset; from then on its thresholds count anew. A resting session is told when it works."""
        due = self._due(limits, extras, now)
        path = state_dir() / TOLD_FILE
        stored = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        present = self._list_sessions()
        told = {session.id: set(stored.get(session.id, [])) for session in present}
        try:
            for session in present:
                known = told[session.id]
                if not self._is_working(session):
                    continue
                refilled = {
                    limit.label: gone
                    for limit in limits
                    if (gone := self._undone(limit, self._config.thresholds) & known)
                }
                texts = [self._config.refilled_text.format(label=label) for label in refilled]
                texts += [text for keys, text in due if keys - known]
                if texts:
                    logger.info("usage limits: telling %s: %s", session.id, " ".join(texts))
                    self._type_line(session.id, " ".join([*texts, line]))
                    told[session.id] = known.difference(*refilled.values()).union(
                        *(keys for keys, _ in due)
                    )
        finally:
            # Also when typing into one failed: the others are not told again.
            write_atomically(path, json.dumps({key: sorted(keys) for key, keys in told.items()}))

    @staticmethod
    def _undone(limit: Limit, thresholds: list[float]) -> set[str]:
        """The thresholds clearly above the limit's figure (not by rounding)."""
        return {
            _threshold_key(limit, threshold)
            for threshold in thresholds
            if limit.percent < threshold - RESET_DROP
        }

    async def run(self) -> None:
        """Poll until cancelled."""
        while True:
            try:
                await asyncio.to_thread(self.poll_once)
            except Exception:
                # Keep measuring; the next poll tries again.
                logger.exception("watching the usage limits failed")
            await asyncio.sleep(self._config.poll_minutes * 60)
