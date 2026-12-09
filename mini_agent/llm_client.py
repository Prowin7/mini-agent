"""Talks to the model. create_client() picks the provider's client; all clients share chat().

agent_loop only sees the neutral types in models.py (Message, ToolSpec, ToolCall, ChatResponse).
Each client translates them to and from its provider's format.
Provider SDKs are imported only when that provider is used, so only one needs to be installed.
"""

import importlib
import time

from mini_agent.models import ChatResponse, Message, ToolCall

GEMINI_REFUSAL_REASONS = [
    "SAFETY",
    "RECITATION",
    "BLOCKLIST",
    "PROHIBITED_CONTENT",
    "SPII",
    "IMAGE_SAFETY",
    "MODEL_ARMOR",
]
LOCAL_ID_PREFIX = "local-call-"
# google-genai sends requests with httpx2 when it is installed, else httpx.
HTTP_LIBRARIES = ["httpx2", "httpx"]
# Temporary errors (overloaded, rate limited) are retried twice: wait 2s, then 5s.
RETRY_STATUS_CODES = [429, 503]
RETRY_WAIT_SECONDS = [2, 5]


class LLMError(Exception):
    """The model could not be reached or returned an error. Never contains the API key."""


class LLMClient:
    """Shared interface. Every provider client implements chat()."""

    # Set by agent_loop to log retries, so a wait never looks like a hang. Takes one message string.
    on_retry = None

    def chat(self, system, messages, tools):
        """Send the conversation and return one ChatResponse.

        system:   the system prompt (str)
        messages: list of Message
        tools:    list of ToolSpec the model may call (may be empty)
        """
        raise NotImplementedError


def assistant_message(response):
    """Turn a ChatResponse into the Message to append to the conversation."""
    return Message(role="assistant", text=response.text, tool_calls=response.tool_calls, raw=response.raw)


class GeminiClient(LLMClient):
    def __init__(self, config, sdk_client=None, sleep=time.sleep):
        """sdk_client and sleep let tests pass fakes; normally the real google-genai client is created."""
        try:
            from google import genai
            from google.genai import errors, types
        except ImportError:
            raise LLMError("Gemini SDK is not installed. Run: pip install google-genai")

        self.types = types
        self.api_error = errors.APIError
        self.network_errors, self.timeout_errors = http_error_classes()
        self.model = config.model
        self.timeout_seconds = config.model_timeout_seconds
        self.sleep = sleep
        self.next_local_id = 1
        if sdk_client is None:
            sdk_client = genai.Client(
                api_key=config.api_key,
                http_options=types.HttpOptions(timeout=self.timeout_seconds * 1000),  # milliseconds
            )
        self.sdk_client = sdk_client

    def chat(self, system, messages, tools):
        request_config = self.types.GenerateContentConfig(
            system_instruction=system,
            tools=self.to_gemini_tools(tools),
            # We run tools ourselves in agent_loop; never let the SDK call Python functions.
            automatic_function_calling=self.types.AutomaticFunctionCallingConfig(disable=True),
        )
        contents = self.to_gemini_contents(messages)
        retries_done = 0
        while True:
            try:
                response = self.sdk_client.models.generate_content(
                    model=self.model,
                    contents=contents,
                    config=request_config,
                )
                return self.from_gemini_response(response)
            except self.api_error as error:
                message = f"Gemini API error {error.code} {error.status}: {error.message}"
                if error.code not in RETRY_STATUS_CODES or retries_done >= len(RETRY_WAIT_SECONDS):
                    raise LLMError(message)
                wait_seconds = RETRY_WAIT_SECONDS[retries_done]
                retries_done += 1
                if self.on_retry is not None:
                    self.on_retry(
                        f"{message} - retry {retries_done} of {len(RETRY_WAIT_SECONDS)} in {wait_seconds}s"
                    )
                self.sleep(wait_seconds)
            except self.network_errors as error:
                if isinstance(error, self.timeout_errors):
                    raise LLMError(f"Gemini did not answer within {self.timeout_seconds}s.")
                raise LLMError(f"Could not reach Gemini: {type(error).__name__}: {error}")

    # --- neutral -> Gemini ---

    def to_gemini_tools(self, tools):
        if not tools:
            return None
        declarations = []
        for spec in tools:
            declarations.append(
                self.types.FunctionDeclaration(
                    name=spec.name,
                    description=spec.description,
                    parameters_json_schema=spec.parameters,
                )
            )
        return [self.types.Tool(function_declarations=declarations)]

    def to_gemini_contents(self, messages):
        """Gemini wants all results of one round of tool calls in a single 'user' entry."""
        contents = []
        previous_was_tool = False
        for message in messages:
            if message.role == "tool":
                part = self.to_function_response_part(message)
                if previous_was_tool:
                    contents[-1].parts.append(part)
                else:
                    contents.append(self.types.Content(role="user", parts=[part]))
                previous_was_tool = True
                continue

            previous_was_tool = False
            if message.role == "user":
                contents.append(self.types.Content(role="user", parts=[self.types.Part(text=message.text)]))
            elif message.role == "assistant":
                contents.append(self.to_model_content(message))
            else:
                raise LLMError(f"Unknown message role: {message.role}")
        return contents

    def to_model_content(self, message):
        # Send Gemini's own reply back unchanged: it carries thought signatures the API requires.
        if message.raw is not None:
            return message.raw
        parts = []
        if message.text:
            parts.append(self.types.Part(text=message.text))
        for call in message.tool_calls:
            function_call = self.types.FunctionCall(
                id=gemini_call_id(call.id),
                name=call.name,
                args=call.arguments,
            )
            parts.append(self.types.Part(function_call=function_call))
        return self.types.Content(role="model", parts=parts)

    def to_function_response_part(self, message):
        if message.is_error:
            payload = {"error": message.text}
        else:
            payload = {"output": message.text}
        return self.types.Part.from_function_response(
            name=message.tool_name,
            response=payload,
            id=gemini_call_id(message.tool_call_id),
        )

    # --- Gemini -> neutral ---

    def from_gemini_response(self, response):
        input_tokens, output_tokens = read_usage(response.usage_metadata)

        if not response.candidates:
            # The prompt itself was blocked; no reply was generated.
            return ChatResponse(
                text="",
                tool_calls=(),
                stop_reason="refusal",
                input_tokens=input_tokens,
                output_tokens=output_tokens,
            )

        candidate = response.candidates[0]
        content = candidate.content
        parts = []
        if content is not None and content.parts:
            parts = content.parts

        text_pieces = []
        tool_calls = []
        for part in parts:
            if part.function_call is not None:
                tool_calls.append(self.to_tool_call(part.function_call))
            elif part.text and not part.thought:
                text_pieces.append(part.text)

        return ChatResponse(
            text="".join(text_pieces),
            tool_calls=tuple(tool_calls),
            stop_reason=gemini_stop_reason(candidate.finish_reason, tool_calls),
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            raw=content,
        )

    def to_tool_call(self, function_call):
        call_id = function_call.id
        if not call_id:
            # Gemini may omit ids; make our own so each result can be matched to its call.
            call_id = f"{LOCAL_ID_PREFIX}{self.next_local_id}"
            self.next_local_id += 1
        arguments = {}
        if function_call.args:
            arguments = dict(function_call.args)
        return ToolCall(id=call_id, name=function_call.name, arguments=arguments)


def http_error_classes():
    """(network errors, timeout errors) of the HTTP libraries the SDK may use."""
    network_errors = []
    timeout_errors = []
    for library_name in HTTP_LIBRARIES:
        try:
            library = importlib.import_module(library_name)
        except ImportError:
            continue
        network_errors.append(library.HTTPError)
        timeout_errors.append(library.TimeoutException)
    return tuple(network_errors), tuple(timeout_errors)


def gemini_call_id(call_id):
    """Ids we invented are not sent to Gemini."""
    if not call_id or call_id.startswith(LOCAL_ID_PREFIX):
        return None
    return call_id


def gemini_stop_reason(finish_reason, tool_calls):
    if tool_calls:
        return "tool_use"
    reason_name = getattr(finish_reason, "value", finish_reason)
    if reason_name == "STOP":
        return "end_turn"
    if reason_name == "MAX_TOKENS":
        return "max_tokens"
    if reason_name in GEMINI_REFUSAL_REASONS:
        return "refusal"
    return "other"


def read_usage(usage):
    """Return (input_tokens, output_tokens). Thinking tokens are billed as output, so they count."""
    if usage is None:
        return 0, 0
    input_tokens = usage.prompt_token_count or 0
    output_tokens = (usage.candidates_token_count or 0) + (usage.thoughts_token_count or 0)
    return input_tokens, output_tokens


# Add a provider: write its client class, then add one line here.
CLIENT_CLASSES = {
    "gemini": GeminiClient,
}


def create_client(config):
    client_class = CLIENT_CLASSES.get(config.provider)
    if client_class is None:
        built = ", ".join(sorted(CLIENT_CLASSES))
        raise LLMError(f"Provider '{config.provider}' is not built yet. Available: {built}.")
    return client_class(config)
