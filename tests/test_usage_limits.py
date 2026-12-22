"""The Claude account's usage limits for the agents (usage_limits.py)."""

import json
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

from agent_orc.config import UsageConfig, default_config_text, parse_config
from agent_orc.state import state_dir
from agent_orc.usage_limits import (
    HISTORY_FILE,
    HOUR,
    TOLD_FILE,
    UsageError,
    UsageWatcher,
    model_windows,
    parse_limits,
    percent_per_hour,
    read_extras,
    read_usage,
    report,
)

NOW = datetime(2026, 12, 21, 22, 0).timestamp()
CONFIG = UsageConfig(
    command=["claude"],
    timeout_seconds=1,
    poll_minutes=10,
    history_days=1,
    rate_hours=6,
    labels={"weekly_all": "All"},
    thresholds=[85, 95],
    threshold_text="{label} at {percent}.",
    refilled_text="{label} refilled.",
    reset_notice_hours=24,
    reset_text="{count} {label} until {expires}.",
    push_thresholds=[90, 95],
    reset_push_hours=[24, 4],
)


def answer(week: float, fable: float) -> str:
    """As Claude Code 2.1.354 prints it (the parts that matter)."""

    def limit(kind: str, percent: float, scope: Any) -> dict[str, Any]:
        return {
            "kind": kind,
            "percent": round(percent),
            "percent_precise": percent,
            "resets_at": "2026-12-25T14:00:00+00:00",
            "scope": scope,
        }

    fable_scope = {"model": {"display_name": "Fable", "id": None}, "surface": None}
    limits = [limit("weekly_all", week, None), limit("weekly_scoped", fable, fable_scope)]
    response = {"rate_limits_available": True, "rate_limits": {"limits": limits}}
    return "\n".join(
        [
            json.dumps({"type": "system", "subtype": "init"}),
            json.dumps(
                {
                    "type": "control_response",
                    "response": {"request_id": "usage", "response": response},
                }
            ),
        ]
    )


class Setup:
    def __init__(self, extras_file: Path) -> None:
        self.now = NOW
        self.output: str | UsageError = answer(74.3, 51)
        self.sessions = ["a", "b"]
        self.working = ["a"]
        self.typed: list[tuple[str, str]] = []
        self.pushed: list[tuple[str, str, str]] = []
        self.extras_file = extras_file
        self.watcher = self.new_watcher()

    def new_watcher(self) -> UsageWatcher:
        return UsageWatcher(
            CONFIG,
            self.extras_file,
            lambda: [SimpleNamespace(id=name) for name in self.sessions],  # type: ignore[misc]
            lambda session: session.id in self.working,
            lambda session, line: self.typed.append((session, line)),
            lambda kind, labels, text: self.pushed.append((kind, labels, text)),
            ask=self.ask,
            clock=lambda: self.now,
        )

    def ask(self, _: UsageConfig) -> str:
        if isinstance(self.output, UsageError):
            raise self.output
        return self.output

    def poll(self, week: float, fable: float = 10, hours: float = 1) -> None:
        self.now += hours * HOUR
        self.output = answer(week, fable)
        self.watcher.poll_once()


@pytest.fixture
def setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Setup:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    return Setup(tmp_path / "resets.yaml")


def test_the_answer_names_the_limits_of_all_models_and_of_one() -> None:
    week, fable = parse_limits(answer(74.3, 51), CONFIG.labels)
    assert (week.key, week.label, week.percent) == ("weekly_all", "All", 74.3)
    assert (fable.key, fable.label, fable.percent) == ("weekly_scoped:fable", "Fable", 51)
    assert week.resets_at == datetime.fromisoformat("2026-12-25T14:00:00+00:00").timestamp()


@pytest.mark.parametrize(
    "output",
    [
        "",
        "no json",
        "[]",
        '{"response": {"request_id": "usage", "subtype": "error", "error": "unknown"}}',
        '{"response": {"request_id": "usage", "response": {"rate_limits": null}}}',
        '{"response": {"request_id": "usage", "response": {"rate_limits": {"limits": []}}}}',
    ],
)
def test_an_answer_of_another_form_is_an_error(output: str) -> None:
    with pytest.raises(UsageError):
        parse_limits(output, {})


def test_an_account_without_a_plan_is_said() -> None:
    usage = {"rate_limits_available": False, "rate_limits": None}
    output = json.dumps({"response": {"request_id": "usage", "response": usage}})
    with pytest.raises(UsageError, match="not signed in"):
        parse_limits(output, {})


def history(*percents: float) -> list[dict[str, Any]]:
    return [{"at": NOW + i * HOUR, "percent": {"w": p}} for i, p in enumerate(percents)]


def test_the_rate_counts_from_the_last_reset_and_within_the_hours_asked_for() -> None:
    assert percent_per_hour(history(10, 12, 16), "w", 0) == 3
    assert percent_per_hour(history(10, 12, 16), "w", NOW + HOUR) == 4
    assert percent_per_hour(history(90, 99, 0, 5), "w", 0) == 5
    assert percent_per_hour(history(99, 0), "w", 0) is None
    assert percent_per_hour(history(10), "w", 0) is None
    assert percent_per_hour([], "w", 0) is None


def test_the_file_says_how_full_how_fast_and_until_when(setup: Setup) -> None:
    setup.poll(70, 50)
    setup.poll(75, 50)
    usage = read_usage()
    assert usage is not None
    week, fable = usage["limits"]
    assert (week["percent_per_hour"], week["full_in_hours"]) == (5, 5)
    assert (fable["percent_per_hour"], fable["full_at"]) == (0, None)
    assert usage["error"] is None
    assert "All 75 % (+5.0 %/h, 100 % ~22.12. 05:00, Reset 25.12." in usage["line"]
    assert setup.typed == []


def test_a_limit_that_resets_before_it_is_full_has_no_end(setup: Setup) -> None:
    setup.poll(10)
    setup.poll(10.1)
    usage = read_usage()
    assert usage is not None
    assert usage["limits"][0]["full_at"] is None


def test_old_measurements_are_dropped(setup: Setup) -> None:
    setup.poll(10)
    setup.poll(20, hours=25)
    lines = (state_dir() / HISTORY_FILE).read_text(encoding="utf-8").splitlines()
    assert [json.loads(line)["percent"]["weekly_all"] for line in lines] == [20]


def test_a_failure_marks_the_figures_as_outdated_until_it_works_again(setup: Setup) -> None:
    setup.poll(74)
    setup.output = UsageError("gone")
    setup.watcher.poll_once()
    usage = read_usage()
    assert usage is not None and usage["error"] == "gone"
    assert usage["limits"][0]["percent"] == 74
    assert report(usage, setup.now, 10).startswith("OUTDATED by 0 min (gone)\n")
    setup.poll(75)
    usage = read_usage()
    assert usage is not None
    assert report(usage, setup.now, 10).startswith("Kontingent, gemessen ")
    # The server stopped measuring without a word.
    assert report(usage, setup.now + HOUR, 10).startswith("OUTDATED by 60 min")


def test_the_report_is_a_table(setup: Setup) -> None:
    setup.extras_file.write_text(
        "resets:\n- {label: Free, expires: 2026-12-24T09:00:00}\n"
        "- {label: Fable, count: 2, expires: 2027-03-09}\n"
        "offers:\n- {label: 2x, until: 2027-01-04T01:00:00}\n"
    )
    setup.poll(74, 51)
    usage = read_usage()
    assert usage is not None
    usage["measured_at"] = "2026-12-21T23:35:00"
    for limit in usage["limits"]:
        limit["resets_at"] = "2026-12-25T15:00:00"
    usage["limits"][0] |= {"percent_per_hour": 4.1, "full_at": "2026-12-22T03:58:28"}
    now = datetime(2026, 12, 21, 23, 40).timestamp()
    assert report(usage, now, 10).splitlines() == [
        "Kontingent, gemessen 21.12. 23:35",
        "",
        "              pro Std.  voll um       Reset",
        "All     74 %  +4.1 %    22.12. 03:58  25.12. 15:00",
        "Fable   51 %  –         –             25.12. 15:00",
        "",
        "Einlösbar",
        "  1× Free   bis 24.12. 09:00",
        "  2× Fable  bis 09.03.",
        "",
        "Läuft gerade",
        "  2x  bis 04.01. 01:00",
    ]


def told(setup: Setup) -> list[tuple[str, str]]:
    """What was typed since the last look, without the line of all figures."""
    typed = [(session, text.split(" 2")[0].split(" 1")[0]) for session, text in setup.typed]
    setup.typed.clear()
    return typed


def test_the_limit_of_a_model_is_shown_as_a_window_while_it_is_current(setup: Setup) -> None:
    assert model_windows(setup.now, 10) == {}
    setup.poll(74.3, 51.7)
    resets_at = datetime.fromisoformat("2026-12-25T14:00:00+00:00").timestamp()
    fable = {"Fable": {"used_percentage": 51.7, "resets_at": resets_at}}
    assert model_windows(setup.now, 10) == fable
    assert model_windows(setup.now + HOUR, 10) == {}
    setup.output = UsageError("gone")
    setup.watcher.poll_once()
    assert model_windows(setup.now, 10) == {}


def test_a_working_session_is_told_once_per_threshold(setup: Setup) -> None:
    setup.poll(84.9)
    assert told(setup) == []
    setup.poll(86)
    setup.poll(87)
    assert told(setup) == [("a", "All at 86.")]
    # Neither a restart nor a figure that wavers repeats it.
    setup.watcher = setup.new_watcher()
    setup.poll(84.5)
    setup.poll(88)
    assert told(setup) == []
    # A session that begins to work later is told as well, once for both thresholds.
    setup.working = ["b"]
    setup.poll(96)
    assert told(setup) == [("b", "All at 96.")]


def test_a_session_told_of_a_threshold_learns_that_the_limit_was_reset(setup: Setup) -> None:
    setup.poll(96)
    told(setup)
    # Resting while it happened: told once it works again, and the thresholds count anew.
    setup.working = []
    setup.poll(2)
    assert told(setup) == []
    setup.working = ["a", "b"]
    setup.poll(3)
    setup.poll(4)
    assert told(setup) == [("a", "All refilled.")]
    setup.poll(85)
    assert told(setup) == [("a", "All at 85."), ("b", "All at 85.")]


def test_what_an_ended_session_was_told_is_forgotten(setup: Setup) -> None:
    setup.poll(96)
    setup.sessions = ["b"]
    setup.poll(96)
    assert list(json.loads((state_dir() / TOLD_FILE).read_text(encoding="utf-8"))) == ["b"]


def test_a_reset_about_to_lapse_is_told_once(setup: Setup) -> None:
    setup.extras_file.write_text(
        "resets:\n- {label: Free, expires: 2026-12-24}\n"
        "- {label: Fable, count: 2, expires: 2027-03-09}\n"
        "offers:\n- {label: 2x, until: 2027-01-04T01:00:00+01:00}\n"
    )
    setup.poll(10)
    assert setup.typed == []
    # A day without a time: from 24 hours before its beginning on.
    setup.poll(10, hours=25.5)
    setup.poll(10)
    assert len(setup.typed) == 1
    assert setup.typed[0][1].startswith("1 Free until 24.12..")
    usage = read_usage()
    assert usage is not None
    assert "1× Free (bis 24.12.) · 2× Fable (bis 09.03.) · 2x (bis 04.01." in usage["line"]


def test_the_user_is_warned_once_per_push_threshold_until_the_limit_is_reset(setup: Setup) -> None:
    def pushed() -> list[tuple[str, str]]:
        messages = [(kind, about) for kind, about, _ in setup.pushed]
        setup.pushed.clear()
        return messages

    # No agent has to work for it.
    setup.working = []
    setup.poll(70, 89.9)
    assert pushed() == []
    setup.poll(75, 91)
    assert pushed() == [("usage", "Fable 91 %")]
    # Neither a restart nor a figure that wavers repeats it.
    setup.watcher = setup.new_watcher()
    setup.poll(75, 89.6)
    setup.poll(75, 92)
    assert pushed() == []
    # Both at once are one message; several thresholds passed as well.
    setup.poll(96, 95)
    assert pushed() == [("usage", "All 96 %, Fable 95 %")]
    setup.poll(40, 0)
    setup.poll(50, 90)
    assert pushed() == [("usage", "Fable 90 %")]


def test_the_user_is_reminded_of_a_reset_at_each_hour_until_it_is_removed(setup: Setup) -> None:
    setup.working = []
    setup.extras_file.write_text(
        "resets:\n- {label: Free, expires: 2026-12-22T22:30:00}\n"
        "- {label: Week, expires: 2026-12-22T22:45:00}\n- {label: Late, expires: 2027-03-09}\n"
    )
    setup.now = datetime(2026, 12, 21, 21, 0).timestamp()
    setup.poll(10)
    assert setup.pushed == []
    setup.poll(10)
    setup.watcher = setup.new_watcher()
    setup.poll(10)
    [(kind, labels, text)] = setup.pushed
    assert kind == "reset"
    assert labels == "Free, Week"
    assert text.startswith("Free: 22.12. 22:30, Week: 22.12. 22:45\n21.12. 23:00: All 10 %")
    setup.poll(10, hours=19)
    assert [labels for _, labels, _ in setup.pushed] == ["Free, Week", "Free, Week"]
    # Redeemed and removed: no more reminders.
    setup.extras_file.write_text("")
    setup.poll(10)
    assert len(setup.pushed) == 2


def test_resets_are_listed_until_their_day_is_over_and_a_broken_file_is_said(
    tmp_path: Path,
) -> None:
    path = tmp_path / "resets.yaml"
    assert read_extras(path, NOW).resets == []
    path.write_text("resets:\n- {label: Free, expires: 2026-12-24}\n")
    assert len(read_extras(path, datetime(2026, 12, 24, 23, 59).timestamp()).resets) == 1
    assert read_extras(path, datetime(2026, 12, 25).timestamp()).resets == []
    path.write_text("resets:\n- {label: Free}\n")
    with pytest.raises(UsageError, match="cannot be read"):
        read_extras(path, NOW)


def test_the_shipped_section_is_valid_once_switched_on() -> None:
    lines = default_config_text().splitlines()
    start = lines.index("# usage:")
    section = lines[start : lines.index("", start)]
    raw = yaml.safe_load(default_config_text())
    raw |= yaml.safe_load("\n".join(line.removeprefix("# ") for line in section))
    usage = parse_config(yaml.safe_dump(raw)).usage
    assert usage is not None and usage.thresholds[-1] == 95
