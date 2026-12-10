"""A read-only helper the main agent can ask one question, so many file reads stay out of its history.

The helper gets a fresh conversation, only list_files / search / read_file, its own small tool budget,
and returns a short text answer. It cannot edit, run commands, save notes or ask another helper.
"""

from mini_agent.agent.context import clear_old_tool_results
from mini_agent.agent.llm_client import LLMError, assistant_message
from mini_agent.models import Message, ToolResult, ToolSpec
from mini_agent.repo.tools import truncate_middle

HELPER = "helper"  # phase name in the log
HELPER_TOOLS = ["list_files", "search", "read_file"]

HELPER_SYSTEM_PROMPT = """You answer one question about a repository by reading it.
- You can only list, search and read files. You cannot edit, run commands or ask anyone.
- Read only what the question needs.
- Answer short and specific: file paths, function names, line numbers. Say what you could not find.
- Never read, print or write secrets."""

ASK_HELPER_SPEC = ToolSpec(
    name="ask_helper",
    description=(
        "Hand a question that needs reading many files to a read-only helper; get back a short answer. "
        "Costs one tool call. The answer is not checked: read a file yourself before editing it."
    ),
    parameters={
        "type": "object",
        "properties": {
            "question": {"type": "string", "description": "One clear question about the code."},
        },
        "required": ["question"],
    },
)


def run_helper(client, tools, question, repo_context_text, config, log):
    """Run one helper conversation. Returns a ToolResult for the main agent; never raises."""
    specs = []
    for spec in tools.specs(plan_phase=True):
        if spec.name in HELPER_TOOLS:
            specs.append(spec)
    max_calls = config.helper_max_tool_calls
    messages = [
        Message(
            role="user",
            text=(
                f"Question: {question}\n\n{repo_context_text}\n\n"
                f"You have {max_calls} tool calls. Then reply with your answer and no tool calls."
            ),
        )
    ]
    log.info(HELPER, f"question: {question}")
    calls_used = 0
    out_of_calls = False

    while True:
        try:
            messages_to_send = clear_old_tool_results(messages, config.keep_recent_tool_results)
            response = client.chat(HELPER_SYSTEM_PROMPT, messages_to_send, specs)
        except LLMError as error:
            log.event("error", HELPER, f"helper model call failed: {error}")
            return ToolResult(ok=False, output=f"Error: the helper failed: {error}")
        log.model_reply(HELPER, response)
        messages.append(assistant_message(response))

        if not response.tool_calls:
            answer = response.text.strip()
            if response.stop_reason == "refusal" or not answer:
                return ToolResult(ok=False, output="Error: the helper gave no answer.")
            shown_answer, truncated = truncate_middle(answer, config.helper_answer_chars)
            output = f"Helper's answer (it read the repo; not checked by the agent):\n{shown_answer}"
            return ToolResult(ok=True, output=output, truncated=truncated)
        if out_of_calls:
            return ToolResult(ok=False, output=f"Error: the helper used all {max_calls} tool calls without answering.")

        for call in response.tool_calls:
            if calls_used >= max_calls:
                out_of_calls = True
                result = ToolResult(ok=False, output="Error: tool calls used up. Answer now with what you have.")
            elif call.name not in HELPER_TOOLS:
                result = ToolResult(ok=False, output=f"Error: '{call.name}' is not available to the helper.")
            else:
                calls_used += 1
                result = tools.execute(call.name, call.arguments, plan_phase=True)
            log.tool_call(HELPER, call, result)
            tool_result = Message(
                role="tool",
                text=result.output,
                tool_call_id=call.id,
                tool_name=call.name,
                is_error=not result.ok,
            )
            messages.append(tool_result)
