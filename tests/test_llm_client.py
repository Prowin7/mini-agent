import pytest

pytest.importorskip("google.genai")

from google.genai import errors, types  # noqa: E402

from mini_agent.config import Config  # noqa: E402
from mini_agent.llm_client import (  # noqa: E402
    GeminiClient,
    LLMError,
    assistant_message,
    create_client,
)
from mini_agent.models import Message, ToolCall, ToolSpec  # noqa: E402

FAKE_KEY = "fake-gemini-key"
READ_TOOL = ToolSpec(
    name="read_file",
    description="Read a file.",
    parameters={"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
)


class FakeModels:
    """Stands in for sdk_client.models; records requests and returns queued responses."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []

    def generate_content(self, model, contents, config):
        self.requests.append({"model": model, "contents": contents, "config": config})
        next_response = self.responses.pop(0)
        if isinstance(next_response, Exception):
            raise next_response
        return next_response


class FakeSdkClient:
    def __init__(self, responses):
        self.models = FakeModels(responses)


def gemini_config():
    return Config(provider="gemini", model="gemini-test-model", api_key=FAKE_KEY)


def make_client(responses, waits=None):
    """waits collects the retry sleeps instead of really sleeping."""
    if waits is None:
        waits = []
    sdk_client = FakeSdkClient(responses)
    return GeminiClient(gemini_config(), sdk_client=sdk_client, sleep=waits.append), sdk_client.models


def gemini_response(parts, finish_reason="STOP", prompt_tokens=10, output_tokens=5, thought_tokens=0):
    return types.GenerateContentResponse(
        candidates=[
            types.Candidate(
                content=types.Content(role="model", parts=parts),
                finish_reason=finish_reason,
            )
        ],
        usage_metadata=types.GenerateContentResponseUsageMetadata(
            prompt_token_count=prompt_tokens,
            candidates_token_count=output_tokens,
            thoughts_token_count=thought_tokens,
        ),
    )


# --- factory ---

def test_factory_returns_gemini_client():
    client = create_client(gemini_config())
    assert isinstance(client, GeminiClient)


def test_factory_rejects_providers_not_built_yet():
    config = Config(provider="openai", model="m", api_key="k")
    with pytest.raises(LLMError, match="not built yet"):
        create_client(config)


# --- responses ---

def test_text_reply():
    client, _ = make_client([gemini_response([types.Part(text="Hello")])])
    response = client.chat("system", [Message(role="user", text="hi")], [])
    assert response.text == "Hello"
    assert response.tool_calls == ()
    assert response.stop_reason == "end_turn"
    assert response.input_tokens == 10
    assert response.output_tokens == 5


def test_thinking_tokens_count_as_output():
    client, _ = make_client([gemini_response([types.Part(text="x")], output_tokens=5, thought_tokens=7)])
    assert client.chat("s", [Message(role="user", text="hi")], []).output_tokens == 12


def test_thought_text_is_not_returned():
    parts = [types.Part(text="secret reasoning", thought=True), types.Part(text="Answer")]
    client, _ = make_client([gemini_response(parts)])
    assert client.chat("s", [Message(role="user", text="hi")], []).text == "Answer"


def test_tool_call_with_id():
    call = types.FunctionCall(id="abc", name="read_file", args={"path": "calc.py"})
    client, _ = make_client([gemini_response([types.Part(function_call=call)])])
    response = client.chat("s", [Message(role="user", text="hi")], [READ_TOOL])
    assert response.stop_reason == "tool_use"
    assert response.tool_calls == (ToolCall(id="abc", name="read_file", arguments={"path": "calc.py"}),)


def test_tool_calls_without_ids_get_unique_local_ids():
    calls = [
        types.Part(function_call=types.FunctionCall(name="read_file", args={"path": "a.py"})),
        types.Part(function_call=types.FunctionCall(name="read_file", args={"path": "b.py"})),
    ]
    client, _ = make_client([gemini_response(calls)])
    tool_calls = client.chat("s", [Message(role="user", text="hi")], [READ_TOOL]).tool_calls
    assert tool_calls[0].id != tool_calls[1].id


def test_max_tokens_stop_reason():
    client, _ = make_client([gemini_response([types.Part(text="cut")], finish_reason="MAX_TOKENS")])
    assert client.chat("s", [Message(role="user", text="hi")], []).stop_reason == "max_tokens"


def test_safety_stop_is_refusal():
    client, _ = make_client([gemini_response([], finish_reason="SAFETY")])
    assert client.chat("s", [Message(role="user", text="hi")], []).stop_reason == "refusal"


def test_blocked_prompt_with_no_candidates_is_refusal():
    client, _ = make_client([types.GenerateContentResponse(candidates=[])])
    response = client.chat("s", [Message(role="user", text="hi")], [])
    assert response.stop_reason == "refusal"
    assert response.text == ""


def test_api_error_becomes_llm_error_without_key():
    error = errors.ClientError(400, {"error": {"code": 400, "message": "bad model", "status": "INVALID_ARGUMENT"}})
    client, _ = make_client([error])
    with pytest.raises(LLMError, match="bad model") as error_info:
        client.chat("s", [Message(role="user", text="hi")], [])
    assert FAKE_KEY not in str(error_info.value)


def api_error(code, status):
    return errors.APIError(code, {"error": {"code": code, "message": "busy", "status": status}})


def test_503_is_retried_then_succeeds():
    waits = []
    notices = []
    client, models = make_client(
        [api_error(503, "UNAVAILABLE"), api_error(429, "RESOURCE_EXHAUSTED"), gemini_response([types.Part(text="ok")])],
        waits,
    )
    client.on_retry = notices.append
    response = client.chat("s", [Message(role="user", text="hi")], [])
    assert response.text == "ok"
    assert waits == [2, 5]
    assert len(models.requests) == 3
    assert "retry 1 of 2 in 2s" in notices[0]
    assert "429" in notices[1]


def test_retries_stop_after_two():
    waits = []
    client, models = make_client([api_error(503, "UNAVAILABLE")] * 3, waits)
    with pytest.raises(LLMError, match="503"):
        client.chat("s", [Message(role="user", text="hi")], [])
    assert waits == [2, 5]
    assert len(models.requests) == 3


def test_other_errors_are_not_retried():
    waits = []
    client, models = make_client([api_error(400, "INVALID_ARGUMENT")], waits)
    with pytest.raises(LLMError, match="400"):
        client.chat("s", [Message(role="user", text="hi")], [])
    assert waits == []
    assert len(models.requests) == 1


def http_library():
    """The HTTP library google-genai uses here (httpx2 if installed, else httpx)."""
    try:
        import httpx2

        return httpx2
    except ImportError:
        import httpx

        return httpx


def test_timeout_becomes_llm_error():
    client, _ = make_client([http_library().ReadTimeout("timed out")])
    with pytest.raises(LLMError, match="did not answer within 120s"):
        client.chat("s", [Message(role="user", text="hi")], [])


def test_connection_failure_becomes_llm_error():
    client, _ = make_client([http_library().ConnectError("no route to host")])
    with pytest.raises(LLMError, match="Could not reach Gemini: ConnectError"):
        client.chat("s", [Message(role="user", text="hi")], [])


def test_real_sdk_client_gets_request_timeout(monkeypatch):
    from google import genai

    created = {}

    def fake_sdk_client(**kwargs):
        created.update(kwargs)
        return FakeSdkClient([])

    monkeypatch.setattr(genai, "Client", fake_sdk_client)
    GeminiClient(gemini_config())
    assert created["http_options"].timeout == 120_000  # milliseconds


# --- requests ---

def test_request_sends_system_tools_and_disables_auto_calling():
    client, fake = make_client([gemini_response([types.Part(text="ok")])])
    client.chat("be careful", [Message(role="user", text="hi")], [READ_TOOL])
    request = fake.requests[0]
    assert request["model"] == "gemini-test-model"
    assert request["config"].system_instruction == "be careful"
    assert request["config"].automatic_function_calling.disable is True
    declaration = request["config"].tools[0].function_declarations[0]
    assert declaration.name == "read_file"
    assert declaration.parameters_json_schema == READ_TOOL.parameters


def test_no_tools_sends_none():
    client, fake = make_client([gemini_response([types.Part(text="ok")])])
    client.chat("s", [Message(role="user", text="hi")], [])
    assert fake.requests[0]["config"].tools is None


def test_full_tool_round_trip_replays_raw_reply_and_groups_results():
    signed_call = types.Part(
        function_call=types.FunctionCall(id="c1", name="read_file", args={"path": "a.py"}),
        thought_signature=b"signature",
    )
    second_call = types.Part(function_call=types.FunctionCall(id="c2", name="read_file", args={"path": "b.py"}))
    client, fake = make_client([gemini_response([signed_call, second_call]), gemini_response([types.Part(text="done")])])

    conversation = [Message(role="user", text="read both")]
    first = client.chat("s", conversation, [READ_TOOL])
    conversation.append(assistant_message(first))
    conversation.append(Message(role="tool", tool_call_id="c1", tool_name="read_file", text="A"))
    conversation.append(Message(role="tool", tool_call_id="c2", tool_name="read_file", text="oops", is_error=True))
    client.chat("s", conversation, [READ_TOOL])

    contents = fake.requests[1]["contents"]
    assert len(contents) == 3
    assert contents[1].parts[0].thought_signature == b"signature"
    results = contents[2].parts
    assert contents[2].role == "user"
    assert results[0].function_response.id == "c1"
    assert results[0].function_response.response == {"output": "A"}
    assert results[1].function_response.response == {"error": "oops"}


def test_local_ids_are_not_sent_back():
    client, fake = make_client([gemini_response([types.Part(text="ok")])])
    messages = [
        Message(role="user", text="hi"),
        Message(role="assistant", tool_calls=(ToolCall(id="local-call-1", name="read_file", arguments={}),)),
        Message(role="tool", tool_call_id="local-call-1", tool_name="read_file", text="x"),
    ]
    client.chat("s", messages, [READ_TOOL])
    contents = fake.requests[0]["contents"]
    assert contents[1].parts[0].function_call.id is None
    assert contents[2].parts[0].function_response.id is None


def test_unknown_role_is_rejected():
    client, _ = make_client([gemini_response([types.Part(text="ok")])])
    with pytest.raises(LLMError, match="Unknown message role"):
        client.chat("s", [Message(role="robot", text="hi")], [])
