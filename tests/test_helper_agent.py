import io
import subprocess

import pytest

from mini_agent.repo.command_runner import CommandRunner
from mini_agent.config import Config
from mini_agent.agent.helper_agent import HELPER_SYSTEM_PROMPT, run_helper
from mini_agent.agent.llm_client import LLMError
from mini_agent.knowledge.memory import RepoMemory
from mini_agent.models import ChatResponse, ToolCall
from mini_agent.output.run_log import RunLog
from mini_agent.repo.tools import Tools
from mini_agent.repo.workspace import Workspace


class FakeClient:
    def __init__(self, replies):
        self.replies = list(replies)
        self.requests = []

    def chat(self, system, messages, tools):
        tool_names = []
        for spec in tools:
            tool_names.append(spec.name)
        self.requests.append({"system": system, "messages": list(messages), "tools": tool_names})
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


def reply(*calls, text=""):
    stop_reason = "end_turn"
    if calls:
        stop_reason = "tool_use"
    return ChatResponse(text=text, tool_calls=calls, stop_reason=stop_reason, input_tokens=10, output_tokens=5)


def read_call(call_id, path="calc.py"):
    return ToolCall(id=call_id, name="read_file", arguments={"path": path})


@pytest.fixture
def setup(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    (repo / "calc.py").write_text("def add(a, b):\n    return a - b\n")
    workspace = Workspace(repo)
    runner = CommandRunner(repo, [], timeout_seconds=10)
    memory = RepoMemory(tmp_path / "memory.md", lambda text: text, 3, 10)
    tools = Tools(workspace, runner, 10_000, (), memory)  # memory on: the helper must still not get save_note
    log = RunLog([], tmp_path / "logs", io.StringIO())
    yield repo, tools, log
    log.close()


def ask(tools, log, client, **config_overrides):
    config = Config(model="m", api_key="k", **config_overrides)
    return run_helper(client, tools, "Where is add?", "Repo context here", config, log)


def test_helper_reads_and_returns_a_labelled_answer(setup):
    repo, tools, log = setup
    client = FakeClient([reply(read_call("1")), reply(text="add is in calc.py, line 1; it subtracts.")])
    result = ask(tools, log, client)

    assert result.ok
    assert result.output.startswith("Helper's answer (it read the repo; not checked by the agent):")
    assert "it subtracts" in result.output
    first_request = client.requests[0]
    assert first_request["system"] == HELPER_SYSTEM_PROMPT
    assert first_request["tools"] == ["list_files", "search", "read_file"]
    assert len(first_request["messages"]) == 1
    assert "Question: Where is add?" in first_request["messages"][0].text
    assert "return a - b" in client.requests[1]["messages"][-1].text


def test_helper_cannot_edit_or_save_notes(setup):
    repo, tools, log = setup
    edit = ToolCall(id="1", name="edit_file", arguments={"path": "calc.py", "old_text": "-", "new_text": "+"})
    note = ToolCall(id="2", name="save_note", arguments={"text": "hi"})
    client = FakeClient([reply(edit, note), reply(text="could not edit")])
    ask(tools, log, client)

    assert "return a - b" in (repo / "calc.py").read_text()
    results = client.requests[1]["messages"][-2:]
    for message in results:
        assert message.is_error
        assert "not available to the helper" in message.text
    assert tools.memory.notes() == []


def test_helper_gets_one_last_turn_after_its_calls_run_out(setup):
    repo, tools, log = setup
    client = FakeClient([
        reply(read_call("1"), read_call("2"), read_call("3")),
        reply(text="answer from two reads"),
    ])
    result = ask(tools, log, client, helper_max_tool_calls=2)

    assert result.ok
    last_results = client.requests[1]["messages"][-3:]
    assert not last_results[0].is_error
    assert not last_results[1].is_error
    assert "tool calls used up" in last_results[2].text


def test_helper_that_keeps_calling_tools_returns_an_error(setup):
    repo, tools, log = setup
    client = FakeClient([reply(read_call("1"), read_call("2")), reply(read_call("3"))])
    result = ask(tools, log, client, helper_max_tool_calls=1)
    assert not result.ok
    assert "used all 1 tool calls without answering" in result.output


def test_helper_model_error_and_empty_answer_are_errors(setup):
    repo, tools, log = setup
    failed = ask(tools, log, FakeClient([LLMError("down")]))
    assert not failed.ok
    assert "the helper failed: down" in failed.output

    empty = ask(tools, log, FakeClient([reply(text="   ")]))
    assert not empty.ok
    assert "no answer" in empty.output


def test_long_answer_is_cut(setup):
    repo, tools, log = setup
    result = ask(tools, log, FakeClient([reply(text="x" * 5000)]), helper_answer_chars=100)
    assert result.ok
    assert result.truncated
    assert len(result.output) < 300
