import io
import shlex
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from mini_agent import agent_loop
from mini_agent.agent_loop import AgentLoop, run_agent
from mini_agent.command_runner import CommandRunner
from mini_agent.config import Config
from mini_agent.context import SUMMARY_REQUEST, cleared_text
from mini_agent.llm_client import LLMError
from mini_agent.models import ChatResponse, Message, RepoContext, Skill, ToolCall
from mini_agent.repo_inspector import DETECTED, PICK_FROM_LIST, SUGGEST_AND_CONFIRM
from mini_agent.run_log import RunLog
from mini_agent.tools import Tools
from mini_agent.workspace import Workspace, WorkspaceError

SECRET = "configured-secret-key-123456"
CHECK = f"{shlex.quote(sys.executable)} check.py"
CHECK_SCRIPT = """import sys
source = open("calc.py").read()
if "return a + b" in source:
    print("1 passed")
    sys.exit(0)
print("FAILED test_add: add(2, 3) != 5")
sys.exit(1)
"""
NAMED_CHECK = f"{shlex.quote(sys.executable)} check_named.py"
# Prints pytest-style failure names: test_old always fails; test_mult fails when add multiplies.
NAMED_CHECK_SCRIPT = """import sys
failures = ["test_calc.py::test_old"]
if "a * b" in open("calc.py").read():
    failures.append("test_calc.py::test_mult")
print("=== short test summary info ===")
for test_id in failures:
    print("FAILED " + test_id + " - boom")
print("=== failed ===")
sys.exit(1)
"""
FIX = {"path": "calc.py", "old_text": "return a - b", "new_text": "return a + b"}
WRONG_FIX = {"path": "calc.py", "old_text": "return a - b", "new_text": "return a * b"}


def git(repo, *args):
    result = subprocess.run(
        ["git", "-c", "user.name=test", "-c", "user.email=test@example.com", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


def make_repo(path, files):
    path.mkdir()
    git(path, "init")
    git(path, "config", "user.name", "test")
    git(path, "config", "user.email", "test@example.com")
    for name, content in files.items():
        (path / name).write_text(content)
    git(path, "add", ".")
    git(path, "commit", "-m", "initial")
    return path


class FakeClient:
    """Returns scripted replies in order and records what it was sent."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.requests = []

    def chat(self, system, messages, tools):
        tool_names = []
        for spec in tools:
            tool_names.append(spec.name)
        self.requests.append({"messages": list(messages), "tools": tool_names})
        if not self.replies:
            raise AssertionError("model called more often than the test scripted")
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


call_counter = [0]


def call(name, **arguments):
    call_counter[0] += 1
    return ToolCall(id=f"call-{call_counter[0]}", name=name, arguments=arguments)


def reply(*calls, text="", stop_reason=None):
    if stop_reason is None:
        if calls:
            stop_reason = "tool_use"
        else:
            stop_reason = "end_turn"
    return ChatResponse(text=text, tool_calls=calls, stop_reason=stop_reason, input_tokens=10, output_tokens=5)


def plan(**extra):
    arguments = {"summary": "Fix add in calc.py", "steps": ["change - to +"]}
    arguments.update(extra)
    return call("submit_plan", **arguments)


def last_text(request):
    return request["messages"][-1].text


@pytest.fixture
def repo(tmp_path):
    return make_repo(
        tmp_path / "repo",
        {
            "calc.py": "def add(a, b):\n    return a - b\n",
            "check.py": CHECK_SCRIPT,
            "check_named.py": NAMED_CHECK_SCRIPT,
        },
    )


@pytest.fixture
def make_loop(repo, tmp_path):
    """Build an AgentLoop on the test repo. Returns (loop, client, answers asked)."""
    logs = []

    def build(replies, command_choice=DETECTED, interactive=False, answers=(), test_command=CHECK, skills=(), **config_overrides):
        settings = {"allowed_commands": (CHECK, NAMED_CHECK)}
        settings.update(config_overrides)
        config = Config(provider="gemini", model="test-model", api_key=SECRET, **settings)
        if command_choice != DETECTED:
            test_command = None
        context = RepoContext(
            root=str(repo),
            language="python",
            test_command=test_command,
            test_command_reason="test setup",
            command_choice=command_choice,
            files=["calc.py", "check.py"],
            docs={},
        )
        client = FakeClient(replies)
        workspace = Workspace(repo)
        runner = CommandRunner(workspace.root, config.allowed_commands, 30)
        tools = Tools(workspace, runner, config.max_output_chars, skills)
        log = RunLog([SECRET], tmp_path / "logs", io.StringIO())
        logs.append(log)
        prompts = []
        answer_list = list(answers)

        def ask(prompt):
            prompts.append(prompt)
            return answer_list.pop(0)

        loop = AgentLoop(config, client, tools, runner, context, log, interactive, ask)
        return loop, client, prompts

    yield build
    for log in logs:
        log.close()


# --- main path ---

def test_plan_edit_and_passing_tests(make_loop, repo):
    loop, client, _ = make_loop([
        reply(call("read_file", path="calc.py")),
        reply(plan(files_to_change=["calc.py"])),
        reply(call("edit_file", **FIX)),
        reply(text="Changed - to + in add."),
    ])
    result = loop.run("fix add")

    assert result.status == "done"
    assert "return a + b" in (repo / "calc.py").read_text()
    assert result.plan["files_to_change"] == ["calc.py"]
    assert len(result.test_runs) == 1
    assert result.test_runs[0].exit_code == 0
    assert result.tool_calls_used == 2  # submit_plan is not counted
    assert result.model_summary == "Changed - to + in add."


def test_plan_phase_offers_read_only_tools(make_loop):
    loop, client, _ = make_loop([reply(plan()), reply(call("edit_file", **FIX)), reply(text="done")])
    loop.run("fix add")
    assert client.requests[0]["tools"] == ["list_files", "search", "read_file", "ask_helper", "submit_plan"]
    assert "edit_file" in client.requests[1]["tools"]
    assert "submit_plan" not in client.requests[1]["tools"]


def test_edit_in_plan_phase_is_refused(make_loop, repo):
    loop, client, _ = make_loop([
        reply(call("edit_file", **FIX)),
        reply(plan()),
        reply(text="nothing done"),
    ], command_choice=PICK_FROM_LIST)
    result = loop.run("fix add")
    assert "return a - b" in (repo / "calc.py").read_text()
    refused = client.requests[1]["messages"][-1]
    assert refused.is_error
    assert "not allowed during planning" in refused.text
    assert result.status == "unverified"


def test_plan_reply_carries_edit_instructions(make_loop):
    loop, client, _ = make_loop([reply(plan()), reply(text="done")], command_choice=PICK_FROM_LIST)
    loop.run("fix add")
    plan_result = client.requests[1]["messages"][-1]
    assert plan_result.role == "tool"
    assert plan_result.tool_name == "submit_plan"
    assert "PHASE 2: EDIT" in plan_result.text


def test_old_large_tool_results_are_cleared_in_the_loop(make_loop):
    loop, client, _ = make_loop([
        reply(call("read_file", path="check_named.py")),  # over 200 chars: gets cleared
        reply(call("read_file", path="calc.py")),  # short: kept
        reply(call("read_file", path="check.py")),  # most recent: kept
        reply(plan()),
        reply(call("edit_file", **FIX)),
        reply(text="done"),
    ], keep_recent_tool_results=1)
    result = loop.run("fix add")
    assert result.status == "done"

    sent = client.requests[3]["messages"]
    tool_results = []
    for message in sent:
        if message.role == "tool":
            tool_results.append(message)
    assert tool_results[0].text == cleared_text("read_file")
    assert "return a - b" in tool_results[1].text
    assert "1 passed" in tool_results[2].text

    # By the last call the plan reply is no longer the most recent result, but it is never cleared.
    old_plan_reply = client.requests[5]["messages"][-3]
    assert old_plan_reply.tool_name == "submit_plan"
    assert "PHASE 2: EDIT" in old_plan_reply.text

    full_history = []
    for message in loop.messages:
        if message.role == "tool" and message.tool_name == "read_file":
            full_history.append(message)
    assert "failures" in full_history[0].text  # the loop's own history keeps everything

    log_text = Path(loop.log.jsonl_path).read_text()
    # Logged only when the count goes up (1, then 2 once check.py is old too), not on every call.
    assert log_text.count('"1 old tool results cleared from what the model sees"') == 1
    assert log_text.count('"2 old tool results cleared from what the model sees"') == 1
    assert log_text.count("old tool results cleared") == 2


def big(chat_response):
    """The same reply, reporting enough input tokens to go over a summary limit of 1000."""
    return replace(chat_response, input_tokens=5000)


def test_big_history_is_replaced_by_a_summary(make_loop):
    loop, client, _ = make_loop([
        big(reply(call("read_file", path="calc.py"))),
        reply(text="add in calc.py subtracts; change - to +."),  # the summary
        reply(plan()),
        reply(call("edit_file", **FIX)),
        reply(text="done"),
    ], summarize_at_input_tokens=1000)
    result = loop.run("fix add")

    assert result.status == "done"
    assert loop.summaries_done == 1
    assert last_text(client.requests[1]) == SUMMARY_REQUEST

    after_summary = client.requests[2]["messages"]
    assert len(after_summary) == 1
    assert after_summary[0].role == "user"
    assert "Task: fix add" in after_summary[0].text
    assert "add in calc.py subtracts" in after_summary[0].text
    assert "PHASE 1" in after_summary[0].text


def test_summary_in_edit_phase_carries_facts_and_stops_at_the_cap(make_loop):
    loop, client, _ = make_loop([
        reply(plan()),
        big(reply(call("edit_file", **FIX))),
        reply(text="changed add"),  # the summary
        big(reply(call("read_file", path="calc.py"))),
        reply(text="done"),
    ], summarize_at_input_tokens=1000, max_summaries=1)
    result = loop.run("fix add")

    assert result.status == "done"
    assert len(client.requests) == 5  # no second summary: the cap of 1 is reached

    resume_text = client.requests[3]["messages"][0].text
    assert "Plan: Fix add in calc.py" in resume_text
    assert "Files edited so far: calc.py" in resume_text
    assert "Tests before any edit" in resume_text
    assert "PHASE 2: EDIT" in resume_text
    assert last_text(client.requests[4]) != SUMMARY_REQUEST


def test_failed_summary_call_stops_the_run(make_loop):
    loop, client, _ = make_loop([
        big(reply(call("read_file", path="calc.py"))),
        LLMError("down"),
    ], summarize_at_input_tokens=1000)
    result = loop.run("fix add")
    assert result.status == "error"
    assert "down" in result.error


def test_history_size_is_estimated_when_the_provider_gives_no_count(make_loop):
    loop, client, _ = make_loop([], summarize_at_input_tokens=1000)
    loop.messages = [Message(role="user", text="x" * 8000)]
    loop.last_input_tokens = 0
    assert loop.history_too_big()
    loop.messages = [Message(role="user", text="x" * 400)]
    assert not loop.history_too_big()


SKILL = Skill(name="fix-it", description="How to fix it.", body="Step one.")


def load_skill_call(skill_name):
    call_counter[0] += 1
    return ToolCall(id=f"call-{call_counter[0]}", name="load_skill", arguments={"name": skill_name})


def test_skill_list_is_shown_and_a_skill_can_be_loaded(make_loop):
    loop, client, _ = make_loop([
        reply(load_skill_call("fix-it")),
        reply(plan()),
        reply(call("edit_file", **FIX)),
        reply(text="done"),
    ], skills=[SKILL])
    result = loop.run("fix add")

    assert result.status == "done"
    assert "- fix-it: How to fix it." in client.requests[0]["messages"][0].text
    assert "load_skill" in client.requests[0]["tools"]
    assert last_text(client.requests[1]) == "Skill fix-it:\nStep one."
    assert loop.loaded_skills == ["fix-it"]


def test_summary_keeps_the_skill_list_and_names_loaded_skills(make_loop):
    loop, client, _ = make_loop([
        big(reply(load_skill_call("fix-it"))),
        reply(text="loaded fix-it"),  # the summary
        reply(plan()),
        reply(call("edit_file", **FIX)),
        reply(text="done"),
    ], skills=[SKILL], summarize_at_input_tokens=1000)
    loop.run("fix add")

    resume_text = client.requests[2]["messages"][0].text
    assert "- fix-it: How to fix it." in resume_text
    assert "Skills you loaded (load again if you still need them): fix-it" in resume_text


def test_helper_question_costs_one_main_call_and_keeps_its_reads_out(make_loop):
    loop, client, _ = make_loop([
        reply(call("ask_helper", question="What does add do?")),
        reply(call("read_file", path="calc.py")),  # helper
        reply(text="add subtracts in calc.py."),  # helper's answer
        reply(plan()),
        reply(call("edit_file", **FIX)),
        reply(text="done"),
    ])
    result = loop.run("fix add")

    assert result.status == "done"
    assert result.tool_calls_used == 2  # ask_helper + edit_file; the helper's read is not counted
    helper_reply = client.requests[3]["messages"][-1]
    assert helper_reply.tool_name == "ask_helper"
    assert "add subtracts in calc.py." in helper_reply.text
    for message in client.requests[3]["messages"]:
        assert "return a - b" not in message.text  # the helper's file read never entered the main history


def test_helper_limit_is_enforced_without_calling_the_model(make_loop):
    loop, client, _ = make_loop([
        reply(call("ask_helper", question="q1"), call("ask_helper", question="q2")),
        reply(text="helper answer"),  # helper, first question only
        reply(plan()),
        reply(call("edit_file", **FIX)),
        reply(text="done"),
    ], helper_max_questions=1)
    result = loop.run("fix add")

    assert result.status == "done"
    second = client.requests[2]["messages"][-1]
    assert second.is_error
    assert "helper limit reached (1 per run)" in second.text


def test_text_plan_without_submit_plan_still_moves_on(make_loop):
    loop, client, _ = make_loop([
        reply(text="I will change - to +."),
        reply(call("edit_file", **FIX)),
        reply(text="done"),
    ])
    result = loop.run("fix add")
    assert result.status == "done"
    assert result.plan["summary"] == "I will change - to +."
    assert client.requests[1]["messages"][-1].role == "user"


# --- repair ---

def test_failing_tests_are_sent_back_and_repaired(make_loop, repo):
    loop, client, _ = make_loop([
        reply(plan()),
        reply(call("edit_file", **WRONG_FIX)),
        reply(text="done"),
        reply(call("edit_file", path="calc.py", old_text="return a * b", new_text="return a + b")),
        reply(text="fixed"),
    ])
    result = loop.run("fix add")

    assert result.status == "done"
    assert result.repair_attempts == 1
    assert len(result.test_runs) == 2
    repair_prompt = last_text(client.requests[3])
    assert "repair attempt 1 of 3" in repair_prompt
    assert "FAILED test_add" in repair_prompt


def test_repairs_stop_at_the_limit(make_loop):
    replies = [reply(plan()), reply(text="did nothing")]
    for attempt in range(3):
        # An edit that doesn't fix anything, so each round counts as a real try.
        replies.append(reply(call("write_file", path=f"note{attempt}.txt", content="x")))
        replies.append(reply(text="still nothing"))
    loop, client, _ = make_loop(replies)
    result = loop.run("fix add")

    assert result.status == "tests_failing"
    assert result.repair_attempts == 3
    assert len(result.test_runs) == 4


def test_baseline_runs_before_any_edit(make_loop):
    loop, client, _ = make_loop([reply(plan()), reply(call("edit_file", **FIX)), reply(text="done")])
    result = loop.run("fix add")
    assert result.baseline.command_result.exit_code == 1  # calc.py was still unedited
    assert "FAILED test_add" in result.baseline.command_result.stdout
    assert "Tests before your edits" in client.requests[1]["messages"][-1].text


def test_old_failure_that_still_fails_is_sent_for_repair(make_loop):
    replies = [
        reply(plan()),
        reply(call("edit_file", **FIX)),
        reply(text="done"),
        reply(text="test_old is unrelated to add; leaving it."),
    ]
    loop, client, _ = make_loop(replies, test_command=NAMED_CHECK)
    result = loop.run("fix add")

    repair_prompt = last_text(client.requests[3])
    assert "failing before too: test_calc.py::test_old" in repair_prompt
    assert "only if they are related to the task" in repair_prompt
    # The model made no edits, so repairs stop at once instead of burning all attempts.
    assert result.status == "old_failures_remain"
    assert result.repair_attempts == 1
    assert len(result.test_runs) == 1
    assert result.model_summary == "test_old is unrelated to add; leaving it."


def test_repair_prompt_separates_new_and_old_failures(make_loop):
    replies = [
        reply(plan()),
        reply(call("edit_file", **WRONG_FIX)),
        reply(text="done"),
        reply(call("edit_file", path="calc.py", old_text="return a * b", new_text="return a + b")),
        reply(text="fixed"),
        reply(text="test_old is unrelated"),
    ]
    loop, client, _ = make_loop(replies, test_command=NAMED_CHECK)
    result = loop.run("fix add")
    assert result.status == "old_failures_remain"  # new failure fixed, old one left as unrelated
    assert result.repair_attempts == 2
    repair_prompt = last_text(client.requests[3])
    assert "new failures: test_calc.py::test_mult" in repair_prompt
    assert "failing before too: test_calc.py::test_old" in repair_prompt


def test_giving_up_on_new_failure_stops_as_tests_failing(make_loop):
    loop, client, _ = make_loop([
        reply(plan()),
        reply(call("edit_file", **WRONG_FIX)),
        reply(text="done"),
        reply(text="I can't fix this."),
    ])
    result = loop.run("fix add")
    assert result.status == "tests_failing"
    assert result.repair_attempts == 1
    assert len(result.test_runs) == 1


# --- budgets and stops ---

def test_tool_call_budget_stops_the_run(make_loop):
    replies = []
    for _ in range(5):
        replies.append(reply(call("read_file", path="calc.py")))
    loop, client, _ = make_loop(replies, max_tool_calls=2)
    result = loop.run("fix add")

    assert result.status == "budget_exhausted"
    assert result.tool_calls_used == 2
    assert result.test_runs == ()  # stopped while planning: nothing was edited
    assert "budget" in result.error


def test_budget_in_edit_phase_still_runs_tests(make_loop):
    loop, client, _ = make_loop(
        [reply(plan()), reply(call("edit_file", **FIX)), reply(call("read_file", path="calc.py"))],
        max_tool_calls=1,
    )
    result = loop.run("fix add")
    assert result.status == "budget_exhausted"
    assert len(result.test_runs) == 1
    assert result.test_runs[0].exit_code == 0


def test_refusal_stops(make_loop):
    loop, client, _ = make_loop([reply(text="no", stop_reason="refusal")])
    result = loop.run("fix add")
    assert result.status == "refused"


def test_model_error_stops(make_loop):
    loop, client, _ = make_loop([LLMError("Gemini API error 503 UNAVAILABLE: overloaded")])
    result = loop.run("fix add")
    assert result.status == "error"
    assert "503" in result.error


# --- questions ---

def test_interactive_questions_are_asked_and_answered(make_loop):
    loop, client, prompts = make_loop(
        [reply(plan(questions=["Keep the old name?"])), reply(text="done")],
        command_choice=PICK_FROM_LIST,
        interactive=True,
        answers=["yes, keep it"],
    )
    result = loop.run("fix add")
    assert "Keep the old name?" in prompts[0]
    assert result.questions_and_answers == (("Keep the old name?", "yes, keep it"),)
    assert "A: yes, keep it" in last_text(client.requests[1])


def test_non_interactive_never_asks(make_loop):
    loop, client, prompts = make_loop(
        [reply(plan(questions=["Keep the old name?"])), reply(text="done")],
        command_choice=PICK_FROM_LIST,
        interactive=False,
    )
    result = loop.run("fix add")
    assert prompts == []
    assert result.questions_and_answers == (("Keep the old name?", ""),)
    assert "Nobody can answer" in last_text(client.requests[1])


# --- test command choice ---

def test_model_picks_from_allowed_list(make_loop):
    loop, client, prompts = make_loop(
        [reply(plan(test_command=CHECK)), reply(call("edit_file", **FIX)), reply(text="done")],
        command_choice=PICK_FROM_LIST,
    )
    result = loop.run("fix add")
    assert result.test_command == CHECK
    assert result.status == "done"
    assert prompts == []


def test_suggested_command_runs_after_user_approval(make_loop):
    suggested = f"{shlex.quote(sys.executable)} check.py --verbose"
    loop, client, prompts = make_loop(
        [reply(plan(test_command=suggested)), reply(call("edit_file", **FIX)), reply(text="done")],
        command_choice=SUGGEST_AND_CONFIRM,
        interactive=True,
        answers=["y"],
    )
    result = loop.run("fix add")
    assert "Allow it for this run?" in prompts[0]
    assert result.test_command == suggested
    assert result.status == "done"


def test_suggested_command_declined_is_unverified(make_loop):
    loop, client, prompts = make_loop(
        [reply(plan(test_command="cargo test")), reply(text="done")],
        command_choice=SUGGEST_AND_CONFIRM,
        interactive=True,
        answers=["n"],
    )
    result = loop.run("fix add")
    assert result.status == "unverified"
    assert result.test_runs == ()
    assert "did not approve" in result.test_command_note


def test_suggested_command_not_run_in_non_interactive_mode(make_loop):
    loop, client, prompts = make_loop(
        [reply(plan(test_command="cargo test")), reply(text="done")],
        command_choice=SUGGEST_AND_CONFIRM,
        interactive=False,
    )
    result = loop.run("fix add")
    assert prompts == []
    assert result.status == "unverified"
    assert "non-interactive" in result.test_command_note


# --- run_agent: setup and commit ---

def test_run_agent_works_on_new_branch_and_commits(tmp_path):
    repo = make_repo(tmp_path / "notes-repo", {"notes.txt": "hello\n"})
    start_branch = git(repo, "rev-parse", "--abbrev-ref", "HEAD")
    start_commit = git(repo, "rev-parse", "HEAD")
    client = FakeClient([
        reply(plan(summary="Say bye")),
        reply(call("edit_file", path="notes.txt", old_text="hello", new_text=f"bye {SECRET}")),
        reply(text="done"),
    ])
    config = Config(provider="gemini", model="test-model", api_key=SECRET)
    result = run_agent(repo, "say bye in notes", config, False, client=client, logs_dir=tmp_path / "logs", console=io.StringIO())

    assert result.status == "unverified"
    assert result.branch == "agent/say-bye-in-notes"
    assert git(repo, "rev-parse", "--abbrev-ref", "HEAD") == "agent/say-bye-in-notes"
    assert git(repo, "rev-parse", start_branch) == start_commit  # starting branch untouched
    assert result.commit == git(repo, "rev-parse", "HEAD")
    assert git(repo, "status", "--porcelain") == ""
    assert "Status: unverified" in git(repo, "log", "-1", "--format=%B")
    log_text = Path(result.jsonl_log).read_text()
    assert SECRET not in log_text

    report = Path(result.report_path).read_text()
    assert report == result.report
    assert "- modified: notes.txt" in report
    assert "Status: **unverified**" in report
    patch = Path(result.patch_path).read_text()
    assert "+bye [REDACTED]" in patch  # the model wrote the key into the file; report files never show it
    assert SECRET not in report
    assert SECRET not in patch


def save_note_call(text):
    call_counter[0] += 1
    return ToolCall(id=f"call-{call_counter[0]}", name="save_note", arguments={"text": text})


def test_note_saved_in_one_run_is_shown_in_the_next(tmp_path):
    repo = make_repo(tmp_path / "remember-repo", {"notes.txt": "hello\n"})
    config = Config(provider="gemini", model="test-model", api_key=SECRET)
    memory_dir = tmp_path / "memory"

    first_client = FakeClient([
        reply(plan()),
        reply(save_note_call("notes.txt holds greetings")),
        reply(call("edit_file", path="notes.txt", old_text="hello", new_text="bye")),
        reply(text="done"),
    ])
    run_agent(repo, "say bye", config, False, client=first_client, logs_dir=tmp_path / "logs",
              console=io.StringIO(), memory_dir=memory_dir)
    assert "save_note" not in first_client.requests[0]["tools"]  # not while planning
    assert "save_note" in first_client.requests[1]["tools"]
    assert first_client.requests[2]["messages"][-1].text.startswith("Saved note:")

    second_client = FakeClient([reply(plan()), reply(text="nothing to do")])
    run_agent(repo, "say hi", config, False, client=second_client, logs_dir=tmp_path / "logs",
              console=io.StringIO(), memory_dir=memory_dir)
    first_message = second_client.requests[0]["messages"][0].text
    assert "not checked" in first_message
    assert "notes.txt holds greetings" in first_message
    assert not (repo / "memory").exists()  # nothing written inside the repo


def test_run_with_no_changes_deletes_the_agent_branch(tmp_path):
    repo = make_repo(tmp_path / "quiet-repo", {"notes.txt": "hello\n"})
    start_branch = git(repo, "rev-parse", "--abbrev-ref", "HEAD")
    client = FakeClient([reply(plan(summary="Nothing to do")), reply(text="Already done.")])
    config = Config(provider="gemini", model="test-model", api_key=SECRET)
    result = run_agent(repo, "say hello", config, False, client=client, logs_dir=tmp_path / "logs", console=io.StringIO())

    assert result.commit is None
    assert result.branch_deleted
    assert git(repo, "rev-parse", "--abbrev-ref", "HEAD") == start_branch
    assert git(repo, "branch", "--list", "agent/*") == ""
    assert "deleted the empty branch agent/say-hello" in result.report


def test_model_retries_are_logged(tmp_path):
    repo = make_repo(tmp_path / "retry-repo", {"notes.txt": "hello\n"})

    class RetryingClient(FakeClient):
        def chat(self, system, messages, tools):
            if not self.requests:
                self.on_retry("Gemini API error 503 UNAVAILABLE: busy - retry 1 of 2 in 2s")
            return super().chat(system, messages, tools)

    client = RetryingClient([reply(plan()), reply(text="nothing")])
    config = Config(provider="gemini", model="test-model", api_key=SECRET)
    result = run_agent(repo, "say hi", config, False, client=client, logs_dir=tmp_path / "logs", console=io.StringIO())
    assert "retry 1 of 2 in 2s" in Path(result.text_log).read_text()


def test_run_agent_refuses_dirty_tree_before_anything(tmp_path):
    repo = make_repo(tmp_path / "dirty-repo", {"notes.txt": "hello\n"})
    (repo / "scratch.txt").write_text("my work")
    client = FakeClient([])
    config = Config(provider="gemini", model="test-model", api_key=SECRET)
    with pytest.raises(WorkspaceError):
        run_agent(repo, "say bye", config, False, client=client, logs_dir=tmp_path / "logs", console=io.StringIO())
    assert client.requests == []
    assert git(repo, "branch", "--list", "agent/*") == ""


def test_commit_message_is_short_and_has_status():
    message = agent_loop.commit_message("x" * 100 + "\nsecond line", "done")
    assert message.splitlines()[0] == "agent: " + "x" * 60 + "..."
    assert "Status: done" in message
