from mini_agent.agent.context import cleared_text, clear_old_tool_results, estimate_tokens
from mini_agent.models import Message, ToolCall

LONG = "x" * 201
SHORT = "y" * 200


def tool(name, text, call_id="c"):
    return Message(role="tool", text=text, tool_call_id=call_id, tool_name=name)


def test_keeps_the_last_six_tool_results():
    messages = []
    for index in range(8):
        messages.append(tool("read_file", LONG, call_id=str(index)))

    trimmed = clear_old_tool_results(messages)

    assert trimmed[0].text == cleared_text("read_file")
    assert trimmed[1].text == cleared_text("read_file")
    for message in trimmed[2:]:
        assert message.text == LONG


def test_short_results_are_kept():
    messages = [tool("edit_file", SHORT)]
    for index in range(6):
        messages.append(tool("read_file", LONG, call_id=str(index)))

    trimmed = clear_old_tool_results(messages)

    assert trimmed[0].text == SHORT


def test_load_skill_and_submit_plan_are_never_cleared():
    messages = [tool("load_skill", LONG), tool("submit_plan", LONG)]
    for index in range(6):
        messages.append(tool("read_file", LONG, call_id=str(index)))

    trimmed = clear_old_tool_results(messages)

    assert trimmed[0].text == LONG
    assert trimmed[1].text == LONG


def test_user_and_assistant_messages_are_untouched():
    messages = [Message(role="user", text=LONG), Message(role="assistant", text=LONG)]
    for index in range(7):
        messages.append(tool("search", LONG, call_id=str(index)))

    trimmed = clear_old_tool_results(messages)

    assert trimmed[0].text == LONG
    assert trimmed[1].text == LONG
    assert trimmed[2].text == cleared_text("search")


def test_original_list_is_not_changed():
    messages = []
    for index in range(7):
        messages.append(tool("read_file", LONG, call_id=str(index)))

    clear_old_tool_results(messages)

    assert messages[0].text == LONG


def test_cleared_message_keeps_its_call_id_and_error_flag():
    first = Message(role="tool", text=LONG, tool_call_id="abc", tool_name="run_command", is_error=True)
    messages = [first]
    for index in range(6):
        messages.append(tool("read_file", LONG, call_id=str(index)))

    trimmed = clear_old_tool_results(messages)

    assert trimmed[0].tool_call_id == "abc"
    assert trimmed[0].tool_name == "run_command"
    assert trimmed[0].is_error is True


def test_estimate_tokens_counts_text_and_tool_arguments():
    call = ToolCall(id="1", name="read_file", arguments={"path": "a.py"})
    messages = [Message(role="user", text="x" * 40), Message(role="assistant", tool_calls=(call,))]
    expected = (40 + len(str({"path": "a.py"}))) // 4
    assert estimate_tokens(messages) == expected

