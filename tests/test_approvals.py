import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from agent_orc.approvals import (
    PLAN_APPROVAL_TOOL,
    ApprovalNotFoundError,
    AutoYesRefusal,
    Decision,
    InvalidAnswerError,
    Place,
    approvals_dir,
    auto_yes_refusal,
    close_request,
    close_turn_requests,
    decide,
    hold,
    hook_answer,
    open_request,
    open_requests,
    subject_of,
)
from agent_orc.context import BUSY, IDLE, activity_file, store_activity
from agent_orc.sessions import SESSION_ENV

TOOL_INPUT = {"command": "rm probe-file.txt", "description": "Remove the probe file"}
# As Claude Code sends it (hooks reference, PermissionRequest input).
SUGGESTION = {
    "type": "addRules",
    "rules": [{"toolName": "Bash", "ruleContent": "rm probe-file.txt"}],
    "behavior": "allow",
    "destination": "localSettings",
}
HOOK_INPUT = {
    "hook_event_name": "PermissionRequest",
    "tool_name": "Bash",
    "tool_input": TOOL_INPUT,
    "permission_suggestions": [SUGGESTION],
}
# As Claude Code sends it: the plan injected from its file (hooks reference, ExitPlanMode).
PLAN_INPUT = {"plan": "## Plan\nCreate hallo.txt.", "planFilePath": "/home/u/.claude/plans/a.md"}
PLAN_HOOK_INPUT = {
    "hook_event_name": "PermissionRequest",
    "tool_name": PLAN_APPROVAL_TOOL,
    "tool_input": PLAN_INPUT,
}
WAIT_STEPS = 100
WAIT_STEP_SECONDS = 0.05


@pytest.fixture(autouse=True)
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    return tmp_path / "state"


def test_subject_is_what_the_tool_would_do() -> None:
    assert subject_of({"command": "git push", "description": "Push"}) == "git push"
    assert subject_of({"file_path": "/w/a.py", "content": "x"}) == "/w/a.py"
    assert subject_of({"query": "tmux"}) == '{"query": "tmux"}'


def test_request_is_listed_until_closed_and_decided_once() -> None:
    request = open_request("garden-1", HOOK_INPUT)
    assert open_requests() == [request]
    assert (request.tool, request.subject, request.description) == (
        "Bash",
        "rm probe-file.txt",
        "Remove the probe file",
    )
    assert request.suggestions == [SUGGESTION]
    close_request(request.id)
    assert open_requests() == []
    with pytest.raises(ApprovalNotFoundError):
        decide(request, allow=True)


def test_an_answered_request_is_gone_before_its_hook_takes_the_answer() -> None:
    request = open_request("garden-1", HOOK_INPUT)
    decide(request, allow=True)
    assert open_requests() == []


def test_a_request_without_suggestions_can_be_answered_once_only() -> None:
    without = {key: value for key, value in HOOK_INPUT.items() if key != "permission_suggestions"}
    request = open_request("garden-1", without)
    assert request.suggestions == []
    with pytest.raises(InvalidAnswerError):
        decide(request, allow=True, suggestion=0)


def test_a_suggestion_applies_only_to_an_allowance() -> None:
    request = open_request("garden-1", HOOK_INPUT)
    with pytest.raises(InvalidAnswerError):
        decide(request, allow=False, suggestion=0)
    with pytest.raises(InvalidAnswerError):
        decide(request, allow=True, suggestion=1)


def test_request_of_a_vanished_hook_is_ignored() -> None:
    request = open_request("garden-1", HOOK_INPUT)
    ended = subprocess.Popen(["true"])
    ended.wait()
    stored = approvals_dir() / f"{request.id}.request.json"
    stored.write_text(json.dumps({**json.loads(stored.read_text()), "pid": ended.pid}))
    assert open_requests() == []


def decision_of(decision: Decision, tool_input: dict[str, str] = TOOL_INPUT) -> dict[str, object]:
    answer: dict[str, object] = hook_answer(decision, tool_input)["hookSpecificOutput"]["decision"]
    return answer


def test_a_denial_without_a_word_stops_claude_and_one_with_words_tells_it() -> None:
    assert Decision(allow=False).stops
    assert decision_of(Decision(allow=False)) == {"behavior": "deny", "interrupt": True}
    instead = Decision(allow=False, message="Use git status instead.")
    assert not instead.stops
    assert decision_of(instead) == {"behavior": "deny", "message": "Use git status instead."}
    assert decision_of(Decision(allow=True)) == {"behavior": "allow"}


def test_an_allowance_with_a_suggestion_hands_it_back_as_claude_sent_it() -> None:
    answer = decision_of(Decision(allow=True, suggestion=SUGGESTION))
    assert answer == {"behavior": "allow", "updatedPermissions": [SUGGESTION]}


def test_an_approved_plan_hands_its_input_back_with_the_mode() -> None:
    answer = decision_of(Decision(allow=True, mode="acceptEdits"), PLAN_INPUT)
    assert answer == {
        "behavior": "allow",
        "updatedInput": PLAN_INPUT,
        "updatedPermissions": [
            {"type": "setMode", "mode": "acceptEdits", "destination": "session"}
        ],
    }


def test_a_plan_request_carries_the_plan_and_is_approved_with_a_mode() -> None:
    plan = open_request("garden-1", PLAN_HOOK_INPUT)
    assert plan.plan == PLAN_INPUT["plan"]
    assert open_request("garden-1", HOOK_INPUT).plan is None
    with pytest.raises(InvalidAnswerError):
        decide(plan, allow=True)
    decide(plan, allow=False, message="Write Servus instead.")


def test_answers_that_do_not_fit_the_request_are_refused() -> None:
    request = open_request("garden-1", HOOK_INPUT)
    plan = open_request("garden-1", PLAN_HOOK_INPUT)
    with pytest.raises(InvalidAnswerError):
        decide(request, allow=True, mode="acceptEdits")
    with pytest.raises(InvalidAnswerError):
        decide(plan, allow=False, mode="acceptEdits")
    with pytest.raises(InvalidAnswerError):
        decide(request, allow=True, message="Fine.")


def start_hook(state: Path) -> subprocess.Popen[str]:
    environment = {**os.environ, "XDG_STATE_HOME": str(state), SESSION_ENV: "garden-1"}
    hook = subprocess.Popen(
        [sys.executable, "-c", "from agent_orc.cli import main; main()", "agent-permission"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        env=environment,
    )
    assert hook.stdin is not None
    hook.stdin.write(json.dumps(HOOK_INPUT))
    hook.stdin.close()
    for _ in range(WAIT_STEPS):
        if open_requests():
            return hook
        time.sleep(WAIT_STEP_SECONDS)
    raise AssertionError("the hook did not open its request")


def test_hook_answers_claude_with_the_users_decision(state: Path) -> None:
    hook = start_hook(state)
    decide(open_requests()[0], allow=True)
    assert hook.wait(timeout=10) == 0
    assert hook.stdout is not None
    assert json.loads(hook.stdout.read()) == hook_answer(Decision(allow=True), TOOL_INPUT)
    assert open_requests() == []
    assert list(approvals_dir().iterdir()) == []


def test_hook_applies_the_suggestion_the_user_chose(state: Path) -> None:
    hook = start_hook(state)
    decide(open_requests()[0], allow=True, suggestion=0)
    assert hook.wait(timeout=10) == 0
    assert hook.stdout is not None
    decision = json.loads(hook.stdout.read())["hookSpecificOutput"]["decision"]
    assert decision == {"behavior": "allow", "updatedPermissions": [SUGGESTION]}


def test_a_denial_that_stops_claude_lets_the_agent_rest(state: Path) -> None:
    # Claude runs no Stop hook after it: the hook marks the agent resting itself.
    store_activity("garden-1", busy=True)
    hook = start_hook(state)
    decide(open_requests()[0], allow=False, message="Remove the other file.")
    assert hook.wait(timeout=10) == 0
    assert activity_file("garden-1").read_text() == BUSY
    hook = start_hook(state)
    decide(open_requests()[0], allow=False)
    assert hook.wait(timeout=10) == 0
    assert activity_file("garden-1").read_text() == IDLE


def test_hook_ended_by_a_signal_takes_its_request_along(state: Path) -> None:
    hook = start_hook(state)
    hook.send_signal(signal.SIGTERM)
    hook.wait(timeout=10)
    assert list(approvals_dir().iterdir()) == []


def run_tool_done(state: Path, tool_input: dict[str, str]) -> None:
    """What Claude's PostToolUse hook runs once the tool call is done."""
    environment = {**os.environ, "XDG_STATE_HOME": str(state), SESSION_ENV: "garden-1"}
    hook_input = {"hook_event_name": "PostToolUse", "tool_name": "Bash", "tool_input": tool_input}
    subprocess.run(
        [sys.executable, "-c", "from agent_orc.cli import main; main()", "agent-tool-done"],
        input=json.dumps(hook_input),
        text=True,
        env=environment,
        check=True,
    )


def test_request_answered_in_the_terminal_leaves_once_its_tool_ran(state: Path) -> None:
    hook = start_hook(state)
    # Another tool call of the agent does not answer this request.
    run_tool_done(state, {"command": "ls"})
    assert len(open_requests()) == 1
    run_tool_done(state, TOOL_INPUT)
    assert hook.wait(timeout=10) == 0
    assert open_requests() == []
    assert list(approvals_dir().iterdir()) == []


def test_a_subagents_request_outlives_the_main_agents_turn(state: Path) -> None:
    own = open_request("garden-1", HOOK_INPUT)
    of_subagent = open_request("garden-1", {**HOOK_INPUT, "agent_id": "a993"})
    close_turn_requests("garden-1")
    assert [request.id for request in open_requests()] == [of_subagent.id]
    assert own.agent is None and of_subagent.agent == "a993"


def test_requests_leave_when_the_agents_turn_ends(state: Path) -> None:
    hook = start_hook(state)
    other = open_request("other-agent", HOOK_INPUT)
    close_turn_requests("garden-1")
    assert hook.wait(timeout=10) == 0
    # Its request carries this test's pid, which runs no hook: only the file goes.
    assert [request.session for request in open_requests()] == ["other-agent"]
    close_turn_requests(other.session)
    assert open_requests() == []


def test_a_request_says_when_it_was_asked() -> None:
    before = time.time()
    request = open_request("garden-1", HOOK_INPUT)
    assert before <= request.asked_at <= time.time()
    assert open_requests()[0].asked_at == request.asked_at


@pytest.mark.parametrize(
    ("command", "answered"),
    [
        ("git push", True),
        ("npm run format", True),
        ("docker run --rm image", True),
        ("ssh-keygen -l -f key.pub", True),
        ("rm a.txt", False),
        ("cd /w && rm -rf build", False),
        ("cd /w;rm a", False),
        ("/bin/rm a", False),
        ("bash -c 'rm a'", False),
        ("echo $(ssh host ls)", False),
        ("ls\nrm a", False),
    ],
)
def test_commands_of_the_list_wait_for_the_user(command: str, answered: bool) -> None:
    hook = {"tool_name": "Bash", "tool_input": {"command": command}}
    refusal = auto_yes_refusal(open_request("garden-1", hook), ["rm", "ssh"])
    assert (refusal is None) is answered


BRIEF = "# Brief\n\nLimits: no rm, no ssh.\nrm\n"


@pytest.mark.parametrize(
    ("command", "answered"),
    [
        (f"cat > brief.md <<'E'\n{BRIEF}E", True),
        (f'cd /w; D=/w/d && cat >> $D/brief.txt <<"END"\n{BRIEF}END\nls', True),
        (f"cat > \"$D/a.md\" <<'E'\n{BRIEF}E\ncat > b.md <<'E'\n{BRIEF}E\n", True),
        ("cat > a.md <<'E'\nE\nrm a", False),
        (f"cat > a.md <<'E'\n{BRIEF}E\nrm a", False),
        (f"rm a; cat > a.md <<'E'\n{BRIEF}E", False),
        # The shell runs what an unquoted heredoc has in $(...).
        (f"cat > a.md <<E\n{BRIEF}E", False),
        # A script, or text another program takes in, may run.
        (f"cat > a.sh <<'E'\n{BRIEF}E", False),
        (f"bash <<'E'\n{BRIEF}E", False),
        (f"cat <<'E' | bash\n{BRIEF}E", False),
        (f"cat > a.md <<'E' && rm b\n{BRIEF}E", False),
        ("bash <<'A'; cat > a.md <<'E'\nrm a\nA\ntext\nE", False),
        # The text ends at its delimiter alone on a line, or is not taken for text at all.
        ("cat > a.md <<'E'\ntext\nE\nrm a\nE", False),
        (f"cat > a.md <<'E'\n{BRIEF} E", False),
    ],
)
def test_text_only_written_into_a_text_file_does_not_wait(command: str, answered: bool) -> None:
    hook = {"tool_name": "Bash", "tool_input": {"command": command}}
    refusal = auto_yes_refusal(open_request("garden-1", hook), ["rm", "ssh"])
    assert (refusal is None) is answered


def test_questions_and_plans_wait_for_the_user_and_other_tools_do_not() -> None:
    question = {"tool_name": "AskUserQuestion", "tool_input": {"questions": []}}
    write = {"tool_name": "Write", "tool_input": {"file_path": "/w/a", "content": "rm a"}}
    assert auto_yes_refusal(open_request("garden-1", question), []) == AutoYesRefusal("question")
    plan = open_request("garden-1", PLAN_HOOK_INPUT)
    assert auto_yes_refusal(plan, []) == AutoYesRefusal("plan")
    written = open_request("garden-1", write)
    assert auto_yes_refusal(written, ["rm"]) is None
    hold(written)
    assert auto_yes_refusal(written, ["rm"]) == AutoYesRefusal("held")


def test_a_refused_command_names_every_place_that_decided_it() -> None:
    # The first word stands far behind where the card cuts the command short.
    command = (
        "cat >> notes.md <<'E'\n" + "text\n" * 200 + "E\n  rm -f a; ls\n" + "x" * 80 + " ssh b"
    )
    hook = {"tool_name": "Bash", "tool_input": {"command": command}}
    refusal = auto_yes_refusal(open_request("garden-1", hook), ["rm", "ssh"])
    long_before = "…" + "x" * 59 + " "
    places = [Place("", "rm", " -f a; ls"), Place(long_before, "ssh", " b")]
    assert refusal == AutoYesRefusal("command", places)
