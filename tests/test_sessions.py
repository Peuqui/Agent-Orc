"""Tests against a real tmux server on a throwaway socket."""

import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from agent_orc.approvals import open_request
from agent_orc.config import AgentProfile, ConversationsConfig, TerminalConfig
from agent_orc.history import claude_project_dir
from agent_orc.sessions import (
    TMUX_ESCAPE_MS,
    AgentSession,
    MissingModelError,
    SessionAlreadyRunningError,
    SessionManager,
    SessionNotFoundError,
    UnknownProfileError,
    build_command,
    exact_target,
    input_holds,
    lines_above_input,
    session_id_for,
    text_left_in_input,
    text_pieces,
)

AGENTS = {
    "sleeper": AgentProfile(label="Sleeper", start=["sleep", "60"], resume=["sleep", "61"]),
    "failing": AgentProfile(label="Failing", start=["sh", "-c", "exit 3"], resume=["true"]),
    "killed": AgentProfile(label="Killed", start=["sh", "-c", "kill -KILL $$"], resume=["true"]),
    "echo": AgentProfile(
        label="Echo", start=["sh", "-c", "echo started {name}; sleep 60"], resume=["sleep", "60"]
    ),
    # Keeps its conversations where Claude Code does, so "continue" needs one in the folder.
    "claude-like": AgentProfile(
        label="Claude-like",
        start=["sh", "-c", "echo started; sleep 60"],
        resume=["sh", "-c", "echo continued; sleep 60"],
        conversations=ConversationsConfig(source="claude", resume=["sleep", "62"]),
    ),
    "reader": AgentProfile(label="Reader", start=["cat"], resume=["cat"]),
    "chooser": AgentProfile(
        label="Chooser",
        start=["sh", "-c", 'echo "started {model} $ORC_EFFORT"; sleep 60'],
        resume=["sh", "-c", 'echo "resumed {model} $ORC_EFFORT"; sleep 60'],
    ),
    "terminal": AgentProfile(
        label="Terminal", start=["sleep", "60"], resume=["sleep", "60"], terminal=True
    ),
}


@pytest.fixture
def manager(socket_name: str, home: Path) -> SessionManager:
    terminal = TerminalConfig(
        keys=[],
        submit_delay_ms=50,
        text_history_lines=200,
        type_chunk_chars=50,
        type_chunk_delay_ms=5,
    )
    return SessionManager(socket_name, AGENTS, terminal, home, time.time)


@pytest.fixture
def home(tmp_path: Path) -> Path:
    return tmp_path / "home"


@pytest.fixture
def workdir(tmp_path: Path) -> Path:
    folder = tmp_path / "my.project"
    folder.mkdir()
    return folder


def tmux_query(socket_name: str, *arguments: str) -> str:
    return subprocess.run(
        ["tmux", "-L", socket_name, *arguments], capture_output=True, text=True, check=True
    ).stdout.strip()


def pane_command(socket_name: str, session_id: str) -> str:
    return tmux_query(
        socket_name, "display-message", "-p", "-t", f"={session_id}:", "#{pane_start_command}"
    )


def wait_until_exited(manager: SessionManager, path: Path) -> AgentSession:
    for _ in range(50):
        session = manager.find(path, terminal=False, suffix=None)
        assert session is not None
        if not session.running:
            return session
        time.sleep(0.1)
    raise AssertionError("agent did not exit")


def test_list_without_server_is_empty(manager: SessionManager) -> None:
    assert manager.list() == []


def test_start_list_stop(manager: SessionManager, workdir: Path) -> None:
    session = manager.start("sleeper", workdir, resume=False)
    assert session.running
    assert session.profile == "sleeper"
    assert session.path == workdir
    assert manager.list() == [session]

    manager.stop(session.id)
    assert manager.list() == []


def test_resume_uses_resume_command(
    manager: SessionManager, socket_name: str, workdir: Path
) -> None:
    session = manager.start("sleeper", workdir, resume=True)
    command = tmux_query(
        socket_name, "display-message", "-p", "-t", exact_target(session.id),
        "#{pane_start_command}",
    )  # fmt: skip
    assert "61" in command


def test_agent_runs_in_folder_with_name_placeholder(
    manager: SessionManager, socket_name: str, workdir: Path
) -> None:
    session = manager.start("echo", workdir, resume=False)
    target = exact_target(session.id)
    for _ in range(50):
        pane = tmux_query(socket_name, "capture-pane", "-p", "-t", target)
        if "started my.project" in pane:
            break
        time.sleep(0.1)
    assert "started my.project" in pane
    cwd = tmux_query(socket_name, "display-message", "-p", "-t", target, "#{pane_current_path}")
    assert Path(cwd) == workdir


def test_exited_agent_stays_visible_with_status(manager: SessionManager, workdir: Path) -> None:
    manager.start("failing", workdir, resume=False)
    session = wait_until_exited(manager, workdir)
    assert session.exit_status == 3


def test_agent_killed_by_signal_has_no_exit_status(manager: SessionManager, workdir: Path) -> None:
    manager.start("killed", workdir, resume=False)
    assert wait_until_exited(manager, workdir).exit_status is None


def test_exited_session_is_started_again_in_place(manager: SessionManager, workdir: Path) -> None:
    exited = manager.start("failing", workdir, resume=False)
    wait_until_exited(manager, workdir)
    session = manager.start("sleeper", workdir, resume=False)
    assert session.running
    # Same id: open terminals and workspace columns stay valid.
    assert (session.id, session.profile) == (exited.id, "sleeper")
    assert len(manager.list()) == 1


def test_restart_resumes_a_running_agent_in_its_session(
    manager: SessionManager, workdir: Path, socket_name: str
) -> None:
    session = manager.start("sleeper", workdir, resume=False)
    restarted = manager.restart(session, {}, None)
    assert (restarted.id, restarted.running) == (session.id, True)
    target = f"={session.id}:"
    command = tmux_query(
        socket_name, "display-message", "-p", "-t", target, "#{pane_start_command}"
    )
    assert command == "sleep 61"


def test_only_one_running_agent_per_folder(manager: SessionManager, workdir: Path) -> None:
    manager.start("sleeper", workdir, resume=False)
    with pytest.raises(SessionAlreadyRunningError):
        manager.start("echo", workdir, resume=False)


def test_unknown_profile(manager: SessionManager, workdir: Path) -> None:
    with pytest.raises(UnknownProfileError):
        manager.start("nope", workdir, resume=False)


def test_stop_unknown_session(manager: SessionManager) -> None:
    with pytest.raises(SessionNotFoundError):
        manager.stop("does-not-exist")


def test_session_id_is_tmux_safe_and_unique() -> None:
    first = session_id_for(Path("/a/my.project"), terminal=False, suffix=None)
    second = session_id_for(Path("/b/my.project"), terminal=False, suffix=None)
    assert first != second
    assert "." not in first and ":" not in first
    # The folder's terminal is a session of its own next to the agent.
    assert session_id_for(Path("/a/my.project"), terminal=True, suffix=None) not in (first, second)


SETTINGS = Path("/state/agents/demo-1.settings.json")


def test_build_command_replaces_placeholders() -> None:
    assert build_command(["x", "--name", "{name}"], "demo", None, SETTINGS) == [
        "x",
        "--name",
        "demo",
    ]
    assert build_command(["x", "{model}"], "demo", "qwen", SETTINGS) == ["x", "qwen"]
    assert build_command(["x", "--settings", "{settings}"], "demo", None, SETTINGS) == [
        "x",
        "--settings",
        "/state/agents/demo-1.settings.json",
    ]


def test_build_command_refuses_a_missing_model() -> None:
    with pytest.raises(MissingModelError):
        build_command(["x", "--model", "{model}"], "demo", None, SETTINGS)


def test_server_passes_mouse_clipboard_focus_and_a_short_escape(
    manager: SessionManager, workdir: Path, socket_name: str
) -> None:
    manager.start("sleeper", workdir, resume=False)
    # Wheel scrolling and focus changes reach the agent; its copies (OSC 52) reach the browser.
    assert tmux_query(socket_name, "show-options", "-gv", "mouse") == "on"
    assert tmux_query(socket_name, "show-options", "-gv", "set-clipboard") == "on"
    assert tmux_query(socket_name, "show-options", "-sv", "focus-events") == "on"
    assert tmux_query(socket_name, "show-options", "-sv", "escape-time") == str(TMUX_ESCAPE_MS)


def test_a_terminal_runs_next_to_the_folders_agent(manager: SessionManager, workdir: Path) -> None:
    agent = manager.start("sleeper", workdir, resume=False)
    terminal = manager.start("terminal", workdir, resume=False)
    assert (agent.terminal, terminal.terminal) == (False, True)
    assert agent.id != terminal.id
    assert {s.id for s in manager.list()} == {agent.id, terminal.id}
    # Still one of each per folder.
    with pytest.raises(SessionAlreadyRunningError):
        manager.start("echo", workdir, resume=False)
    with pytest.raises(SessionAlreadyRunningError):
        manager.start("terminal", workdir, resume=False)
    assert manager.find(workdir, terminal=True, suffix=None) == terminal
    assert manager.find(workdir, terminal=False, suffix=None) == agent


def test_further_agents_in_a_folder_are_set_apart_by_their_suffix(
    manager: SessionManager, workdir: Path, socket_name: str
) -> None:
    first = manager.start("sleeper", workdir, resume=False)
    review = manager.start("sleeper", workdir, resume=False, suffix="Review")
    assert len({first.id, review.id}) == 2
    assert (first.name, review.name) == ("my.project", "my.project-Review")
    assert manager.find(workdir, terminal=False, suffix="Review") == review
    with pytest.raises(SessionAlreadyRunningError):
        manager.start("sleeper", workdir, resume=False, suffix="Review")
    # A restart keeps the agent apart: same id, same suffix. Without a conversation of its own
    # it starts anew ("sleep 60"), as the folder's last one ("sleep 61") belongs to the first.
    restarted = manager.restart(review, {}, None)
    assert (restarted.id, restarted.suffix) == (review.id, "Review")
    assert pane_command(socket_name, review.id) == "sleep 60"
    assert pane_command(socket_name, manager.restart(first, {}, None).id) == "sleep 61"


def test_chosen_model_and_environment_stay_with_the_session(
    manager: SessionManager, workdir: Path, socket_name: str
) -> None:
    session = manager.start("chooser", workdir, False, None, "qwen", {"ORC_EFFORT": "medium"})
    assert session.chosen_model == "qwen"

    def screen() -> str:
        for _ in range(50):
            text = manager.text(session.id, 50)
            if "qwen" in text:
                return text
            time.sleep(0.1)
        raise AssertionError("the agent printed nothing")

    assert "started qwen medium" in screen()
    # A restart takes the same model, and the environment it is given now.
    restarted = manager.restart(session, {"ORC_EFFORT": "xhigh"}, None)
    assert restarted.chosen_model == "qwen"
    for _ in range(50):
        if "resumed qwen xhigh" in manager.text(session.id, 50):
            break
        time.sleep(0.1)
    assert "resumed qwen xhigh" in manager.text(session.id, 50)


def test_text_is_cut_into_pieces() -> None:
    assert text_pieces("abcdefg", 3) == ["abc", "def", "g"]
    assert text_pieces("abc", 3) == ["abc"]
    assert text_pieces("", 3) == []


def test_a_long_line_is_typed_in_pieces_and_arrives_whole(
    manager: SessionManager, workdir: Path
) -> None:
    session = manager.start("reader", workdir, resume=False)
    line = "".join(f"{number:04d}-" for number in range(60))
    manager.type_line(session.id, line)
    for _ in range(50):
        # cat prints the line again once it is submitted: the echo and its output.
        if manager.text(session.id, 50).count(line) == 2:
            break
        time.sleep(0.1)
    assert manager.text(session.id, 50).count(line) == 2


RULE = "─" * 40


def agent_screen(field: str) -> str:
    """A Claude Code screen: the sent line stands in the history above the input field."""
    return "\n".join(["❯ eine Nachricht", "● Antwort", RULE, f"❯ {field}", RULE, "  auto mode"])


def test_text_in_the_input_field_counts_as_left_there() -> None:
    assert text_left_in_input(agent_screen("eine Nachricht"), "eine Nachricht")


def test_text_only_in_the_history_counts_as_submitted() -> None:
    assert not text_left_in_input(agent_screen(""), "eine Nachricht")


def test_the_lines_above_the_input_field_are_what_the_agent_shows_it_does() -> None:
    screen = "\n".join(["● Antwort", "", "* Marinating… (3s)", "", RULE, "❯ ", RULE, "  auto mode"])
    assert lines_above_input(screen) == ["● Antwort", "", "* Marinating… (3s)", ""]
    assert lines_above_input("❯ eine Nachricht") is None


def test_a_screen_without_an_input_field_never_matches() -> None:
    assert not text_left_in_input("❯ eine Nachricht", "eine Nachricht")


def test_text_wrapped_by_the_agent_is_still_found() -> None:
    wrapped = "\n".join([RULE, "❯ ein langer", "  Text hier", RULE])
    assert text_left_in_input(wrapped, "ein langer Text hier")


def test_a_trailing_backslash_the_agent_does_not_draw_is_ignored() -> None:
    assert text_left_in_input(agent_screen("endet so"), "endet so \\")


def test_a_line_of_only_backslashes_or_spaces_matches_nothing() -> None:
    assert not text_left_in_input(agent_screen("x"), " \\ ")


def test_a_text_left_in_the_field_logs_the_screen(
    manager: SessionManager, workdir: Path, caplog: pytest.LogCaptureFixture
) -> None:
    session = manager.start("reader", workdir, resume=False)
    screens = {session.id: agent_screen("eine Nachricht")}
    manager.text = lambda session_id, history_lines: screens[session_id]  # type: ignore[method-assign]
    manager._report_unsubmitted(session.id, "eine Nachricht")
    assert "Enter had no effect" in caplog.text
    assert "● Antwort" in caplog.text
    # The text as typed, with what cannot be seen, and the state of the pane's terminal.
    assert "Typed (exactly): 'eine Nachricht'" in caplog.text
    assert "Pane: alternate=" in caplog.text and "clients=" in caplog.text


class CheckTimers:
    """Stands in for threading.Timer: records what would run later, runs nothing."""

    started: list[tuple[float, Callable[..., None], tuple[Any, ...]]] = []

    def __init__(self, interval: float, function: Callable[..., None], args: tuple[Any, ...]):
        self.entry = (interval, function, args)
        self.daemon = False

    def start(self) -> None:
        CheckTimers.started.append(self.entry)


@pytest.fixture
def check_timers(monkeypatch: pytest.MonkeyPatch) -> type[CheckTimers]:
    CheckTimers.started = []
    monkeypatch.setattr("agent_orc.sessions.threading.Timer", CheckTimers)
    return CheckTimers


def test_a_lost_enter_is_pressed_once_more_and_the_result_is_looked_at(
    manager: SessionManager,
    workdir: Path,
    caplog: pytest.LogCaptureFixture,
    check_timers: type[CheckTimers],
) -> None:
    session = manager.start("reader", workdir, resume=False)
    pressed: list[str] = []
    manager.press_enter = lambda session_id: pressed.append(session_id)  # type: ignore[method-assign]
    screens = {session.id: agent_screen("eine Nachricht")}
    manager.text = lambda session_id, history_lines: screens[session_id]  # type: ignore[method-assign]

    manager._report_unsubmitted(session.id, "eine Nachricht")
    assert pressed == [session.id]
    assert "Pressing Enter once more" in caplog.text
    # One more look, after the same time, and nothing after that: no loop.
    assert [entry[1] for entry in check_timers.started] == [manager._report_retried]
    assert check_timers.started[0][0] == manager._terminal.submit_check_ms / 1000
    assert check_timers.started[0][2] == (session.id, "eine Nachricht")

    # The second Enter took the text: said so (at warning level, so it is counted).
    caplog.clear()
    screens[session.id] = agent_screen("")
    manager._report_retried(session.id, "eine Nachricht")
    assert "The second Enter took the text" in caplog.text
    assert [record.levelname for record in caplog.records] == ["WARNING"]
    assert len(pressed) == 1

    # It did not: an error with the screen, and still no third Enter.
    caplog.clear()
    screens[session.id] = agent_screen("eine Nachricht")
    manager._report_retried(session.id, "eine Nachricht")
    assert "had no effect either" in caplog.text
    assert [record.levelname for record in caplog.records] == ["ERROR"]
    assert len(pressed) == 1 and len(check_timers.started) == 1


def test_a_submitted_text_gets_no_second_enter(
    manager: SessionManager,
    workdir: Path,
    check_timers: type[CheckTimers],
) -> None:
    session = manager.start("reader", workdir, resume=False)
    pressed: list[str] = []
    manager.press_enter = lambda session_id: pressed.append(session_id)  # type: ignore[method-assign]
    manager.text = lambda session_id, history_lines: agent_screen("")  # type: ignore[method-assign]
    manager._report_unsubmitted(session.id, "eine Nachricht")
    assert pressed == [] and check_timers.started == []


def test_a_screen_without_the_input_field_gets_no_second_enter(
    manager: SessionManager,
    workdir: Path,
    check_timers: type[CheckTimers],
) -> None:
    # A dialog instead of the field (a permission question, say): an Enter there would answer it.
    session = manager.start("reader", workdir, resume=False)
    pressed: list[str] = []
    manager.press_enter = lambda session_id: pressed.append(session_id)  # type: ignore[method-assign]
    dialog = "Do you want to proceed?\n❯ 1. Yes\n  2. No\neine Nachricht"
    manager.text = lambda session_id, history_lines: dialog  # type: ignore[method-assign]
    manager._report_unsubmitted(session.id, "eine Nachricht")
    assert pressed == [] and check_timers.started == []


def test_typing_a_line_starts_the_first_check_after_the_check_time(
    manager: SessionManager, workdir: Path, check_timers: type[CheckTimers]
) -> None:
    session = manager.start("reader", workdir, resume=False)
    manager.press_enter = lambda session_id: None  # type: ignore[method-assign]
    manager.type_line(session.id, "eine Nachricht")
    assert [entry[1] for entry in check_timers.started] == [manager._report_unsubmitted]
    assert check_timers.started[0][0] == manager._terminal.submit_check_ms / 1000


def test_a_submitted_text_logs_nothing(
    manager: SessionManager, workdir: Path, caplog: pytest.LogCaptureFixture
) -> None:
    session = manager.start("reader", workdir, resume=False)
    manager.text = lambda session_id, history_lines: agent_screen("")  # type: ignore[method-assign]
    manager._report_unsubmitted(session.id, "eine Nachricht")
    assert caplog.text == ""


def test_a_session_gone_before_the_check_logs_nothing(
    manager: SessionManager, caplog: pytest.LogCaptureFixture
) -> None:
    manager._report_unsubmitted("no-such-session", "/exit")
    assert caplog.text == ""


def test_a_line_that_looks_like_a_tmux_option_is_typed_as_text(
    manager: SessionManager, workdir: Path
) -> None:
    session = manager.start("reader", workdir, resume=False)
    line = "-o is typed, not parsed"
    manager.type_line(session.id, line)
    for _ in range(50):
        if manager.text(session.id, 50).count(line) == 2:
            break
        time.sleep(0.1)
    assert manager.text(session.id, 50).count(line) == 2


def exit_agents(marker: Path) -> dict[str, AgentProfile]:
    """An agent that tidies up when told to quit, and one that takes no notice."""
    return {
        "polite": AgentProfile(
            label="Polite",
            start=["sh", "-c", f'read line; echo "$line" > {marker}; exit 0'],
            resume=["sleep", "60"],
            exit_command="quit",
        ),
        "deaf": AgentProfile(
            label="Deaf", start=["sleep", "60"], resume=["true"], exit_command="quit"
        ),
    }


def exiting_manager(
    socket_name: str, marker: Path, wait_seconds: int, home: Path
) -> SessionManager:
    terminal = TerminalConfig(
        keys=[],
        submit_delay_ms=50,
        text_history_lines=200,
        type_chunk_chars=50,
        type_chunk_delay_ms=5,
        exit_wait_seconds=wait_seconds,
    )
    return SessionManager(socket_name, exit_agents(marker), terminal, home, time.time)


def test_stop_lets_an_agent_with_an_exit_command_end_by_itself(
    socket_name: str, workdir: Path, tmp_path: Path
) -> None:
    marker = tmp_path / "tidied-up"
    manager = exiting_manager(socket_name, marker, 5, tmp_path)
    session = manager.start("polite", workdir, resume=False)

    started = time.monotonic()
    manager.stop(session.id)

    # It read the exit command and ended on its own, well before the time it was given.
    assert marker.read_text().strip() == "quit"
    assert time.monotonic() - started < 3
    assert manager.list() == []


def test_stop_kills_an_agent_that_does_not_exit_when_asked(
    socket_name: str, workdir: Path, tmp_path: Path
) -> None:
    manager = exiting_manager(socket_name, tmp_path / "unused", 1, tmp_path)
    session = manager.start("deaf", workdir, resume=False)

    started = time.monotonic()
    manager.stop(session.id)

    # It waited for the time it was given, then killed it.
    assert time.monotonic() - started >= 1
    assert manager.list() == []


def test_restart_lets_an_agent_with_an_exit_command_end_by_itself(
    socket_name: str, workdir: Path, tmp_path: Path
) -> None:
    marker = tmp_path / "tidied-up"
    manager = exiting_manager(socket_name, marker, 5, tmp_path)
    session = manager.start("polite", workdir, resume=False)

    restarted = manager.restart(session, {}, None)

    assert marker.read_text().strip() == "quit"
    assert (restarted.id, restarted.running) == (session.id, True)


def add_conversation(home: Path, folder: Path) -> None:
    directory = claude_project_dir(home, folder)
    directory.mkdir(parents=True)
    (directory / "0b6c1a5e-1111-4222-8333-444455556666.jsonl").write_text("{}\n")


def test_restart_without_conversation_in_folder_starts_a_new_one(
    manager: SessionManager, socket_name: str, workdir: Path
) -> None:
    session = manager.start("claude-like", workdir, resume=False)
    restarted = manager.restart(session, {}, None)
    assert "started" in pane_command(socket_name, restarted.id)


def test_restart_with_conversation_in_folder_continues_it(
    manager: SessionManager, socket_name: str, workdir: Path, home: Path
) -> None:
    session = manager.start("claude-like", workdir, resume=False)
    add_conversation(home, workdir)
    restarted = manager.restart(session, {}, None)
    assert "continued" in pane_command(socket_name, restarted.id)


def test_restart_of_profile_without_conversations_keeps_resume(
    manager: SessionManager, socket_name: str, workdir: Path
) -> None:
    session = manager.start("sleeper", workdir, resume=False)
    restarted = manager.restart(session, {}, None)
    assert pane_command(socket_name, restarted.id) == "sleep 61"


def test_start_resuming_in_folder_without_conversation_starts_a_new_one(
    manager: SessionManager, socket_name: str, workdir: Path
) -> None:
    session = manager.start("claude-like", workdir, resume=True)
    assert "started" in pane_command(socket_name, session.id)


def test_the_pane_state_names_what_tmux_knows_of_the_terminal(
    manager: SessionManager, workdir: Path
) -> None:
    session = manager.start("reader", workdir, resume=False)
    state = manager.pane_state(session.id)
    assert state.startswith("alternate=") and "clients=" in state and "size=" in state


@pytest.mark.parametrize("asking", [True, False])
def test_stop_says_no_to_an_open_request_before_the_exit_command(
    socket_name: str, workdir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, asking: bool
) -> None:
    manager = exiting_manager(socket_name, tmp_path / "tidied-up", 1, tmp_path)
    session = manager.start("deaf", workdir, resume=False)
    if asking:
        open_request(session.id, {"tool_name": "Bash", "tool_input": {"command": "ls"}})
    keys: list[str] = []
    monkeypatch.setattr(manager, "press_escape", lambda _: keys.append("Esc"))
    monkeypatch.setattr(manager, "type_line", lambda _, line: keys.append(line))

    manager.stop(session.id)

    assert keys == (["Esc", "quit"] if asking else ["quit"])


def test_the_field_holds_a_text_only_as_it_was() -> None:
    assert input_holds(agent_screen("eine lange\n  Nachricht"), "eine lange Nachricht")
    assert not input_holds(agent_screen("eine Nachricht, ergänzt"), "eine Nachricht")
    assert not input_holds(agent_screen("Nachricht"), "eine Nachricht")
    assert not input_holds(agent_screen(""), "eine Nachricht")
    assert not input_holds("❯ eine Nachricht", "eine Nachricht")


def test_a_field_showing_only_the_end_of_a_long_text_still_holds_it() -> None:
    screen = "\n".join(["─── ↑ 51 more " + "─" * 20, "  Ende der Nachricht", RULE])
    assert input_holds(screen, "Anfang, Mitte und Ende der Nachricht")
    assert not input_holds(screen, "Anfang und Ende einer anderen")
