import io
import json

import pytest

from mini_agent.models import ChatResponse, CommandResult, ToolCall, ToolResult
from mini_agent.output.run_log import REDACTED, RunLog, redact_text

SECRET = "my-configured-key-123456"


@pytest.fixture
def log(tmp_path):
    run_log = RunLog(secrets=[SECRET], logs_dir=tmp_path, console=io.StringIO())
    yield run_log
    run_log.close()


def read_events(run_log):
    events = []
    for line in run_log.jsonl_path.read_text().splitlines():
        events.append(json.loads(line))
    return events


def screen(run_log):
    return run_log.console.getvalue()


# --- files and events ---

def test_creates_jsonl_and_text_files(log, tmp_path):
    log.info("setup", "starting")
    assert log.jsonl_path.parent == tmp_path
    assert log.jsonl_path.suffix == ".jsonl"
    assert log.text_path.suffix == ".log"
    assert "starting" in log.text_path.read_text()


def test_each_event_is_one_json_line_with_sequence(log):
    log.info("setup", "one")
    log.info("plan", "two")
    events = read_events(log)
    assert [events[0]["seq"], events[1]["seq"]] == [1, 2]
    assert events[1]["phase"] == "plan"
    assert events[1]["kind"] == "info"


def test_two_logs_in_same_second_do_not_overwrite(tmp_path):
    first = RunLog(secrets=[], logs_dir=tmp_path, console=io.StringIO())
    second = RunLog(secrets=[], logs_dir=tmp_path, console=io.StringIO())
    assert first.jsonl_path != second.jsonl_path
    first.close()
    second.close()


# --- redaction ---

def test_configured_secret_is_redacted_everywhere(log):
    log.event("info", "setup", f"key is {SECRET}", body=f"body {SECRET}", data={"nested": [f"x {SECRET}"]})
    assert SECRET not in log.jsonl_path.read_text()
    assert SECRET not in log.text_path.read_text()
    assert SECRET not in screen(log)
    assert REDACTED in log.jsonl_path.read_text()


def test_key_patterns_are_redacted():
    gemini_like = "AIza" + "A" * 35
    openai_like = "sk-" + "b" * 30
    text = redact_text(f"{gemini_like} and {openai_like}", [])
    assert gemini_like not in text
    assert openai_like not in text


def test_short_secrets_are_ignored(tmp_path):
    run_log = RunLog(secrets=["abc", ""], logs_dir=tmp_path, console=io.StringIO())
    run_log.info("setup", "abc stays")
    assert "abc stays" in run_log.jsonl_path.read_text()
    run_log.close()


# --- tool calls ---

def test_tool_call_summary_and_data(log):
    call = ToolCall(id="c1", name="read_file", arguments={"path": "calc.py"})
    log.tool_call("plan", call, ToolResult(ok=True, output="    1 | x = 1"))
    event = read_events(log)[0]
    assert event["summary"] == "read_file calc.py -> ok"
    assert event["data"]["arguments"] == {"path": "calc.py"}
    assert event["data"]["output_for_model"] == "    1 | x = 1"


def test_failed_tool_call_shows_error(log):
    call = ToolCall(id="c1", name="list_files", arguments={})
    log.tool_call("plan", call, ToolResult(ok=False, output="Error: nope"))
    assert read_events(log)[0]["summary"] == "list_files -> error"


def test_command_keeps_full_output_beyond_model_cut(log):
    long_output = "line\n" * 5000
    command_result = CommandResult(
        command="pytest", exit_code=1, stdout=long_output, stderr="", duration_seconds=1.5, timed_out=False
    )
    result = ToolResult(ok=True, output="cut for model", truncated=True, command_result=command_result)
    log.tool_call("verify", ToolCall(id="c1", name="run_command", arguments={"command": "pytest"}), result)

    event = read_events(log)[0]
    assert event["data"]["command"]["stdout"] == long_output
    assert event["data"]["command"]["exit_code"] == 1
    assert event["data"]["truncated_for_model"] is True
    assert "exit code: 1" in log.text_path.read_text()


def test_screen_is_short_but_text_file_is_full(log):
    lines = []
    for number in range(50):
        lines.append(str(number))
    body = "\n".join(lines)
    log.event("info", "edit", "big", body=body)
    assert "more lines in the log file" in screen(log)
    assert "    49" in log.text_path.read_text()
    assert "    49" not in screen(log)


# --- model replies ---

def test_model_reply_records_tokens_and_calls(log):
    response = ChatResponse(
        text="I will read the file.",
        tool_calls=(ToolCall(id="c1", name="read_file", arguments={"path": "a.py"}),),
        stop_reason="tool_use",
        input_tokens=100,
        output_tokens=20,
    )
    log.model_reply("plan", response)
    event = read_events(log)[0]
    assert event["summary"] == "stop=tool_use, tokens in/out=100/20, calls: read_file"
    assert event["body"] == "I will read the file."
    assert event["data"]["tool_calls"][0]["arguments"] == {"path": "a.py"}
