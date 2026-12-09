"""Loads agent settings from environment variables (and the agent's own .env file)."""

from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

AGENT_ROOT = Path(__file__).resolve().parent.parent
AGENT_ENV_FILE = AGENT_ROOT / ".env"

PROVIDER_ENV_VAR = "MINI_AGENT_PROVIDER"
MODEL_ENV_VAR = "MINI_AGENT_MODEL"

# Each provider's own standard API key variable, as its SDK expects.
PROVIDER_KEY_VARS = {
    "gemini": "GEMINI_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
    "openai": "OPENAI_API_KEY",
}


class ConfigError(Exception):
    """Raised when required settings are missing or invalid. Never contains the key."""


# Budgets (Decision 10).
MAX_TOOL_CALLS = 30
MAX_REPAIR_ATTEMPTS = 3
COMMAND_TIMEOUT_SECONDS = 120
MODEL_TIMEOUT_SECONDS = 120  # one model request; a hung API call must not block the run forever
MAX_OUTPUT_CHARS = 10_000
KEEP_RECENT_TOOL_RESULTS = 6  # older large tool results are cleared before each model call
SUMMARIZE_AT_INPUT_TOKENS = 50_000  # above this, the history is replaced by a summary
MAX_SUMMARIES = 3  # per run
MAX_NOTES_PER_RUN = 3  # repo notes the agent may save in one run
NOTES_KEPT = 10  # newest repo notes kept and shown at the start of a run
HELPER_MAX_QUESTIONS = 2  # ask_helper calls per run; each costs one main tool call
HELPER_MAX_TOOL_CALLS = 8  # the helper's own read calls per question
HELPER_ANSWER_CHARS = 1_500

# The only commands the agent may ever run (exact match, no extra arguments).
ALLOWED_COMMANDS = (
    "pytest",
    "python -m pytest",
    "python3 -m pytest",
    "npm test",
)


@dataclass(frozen=True)
class Config:
    provider: str
    model: str
    api_key: str = field(repr=False)
    max_tool_calls: int = MAX_TOOL_CALLS
    max_repair_attempts: int = MAX_REPAIR_ATTEMPTS
    command_timeout_seconds: int = COMMAND_TIMEOUT_SECONDS
    model_timeout_seconds: int = MODEL_TIMEOUT_SECONDS
    max_output_chars: int = MAX_OUTPUT_CHARS
    keep_recent_tool_results: int = KEEP_RECENT_TOOL_RESULTS
    summarize_at_input_tokens: int = SUMMARIZE_AT_INPUT_TOKENS
    max_summaries: int = MAX_SUMMARIES
    max_notes_per_run: int = MAX_NOTES_PER_RUN
    notes_kept: int = NOTES_KEPT
    helper_max_questions: int = HELPER_MAX_QUESTIONS
    helper_max_tool_calls: int = HELPER_MAX_TOOL_CALLS
    helper_answer_chars: int = HELPER_ANSWER_CHARS
    allowed_commands: tuple = ALLOWED_COMMANDS


def load_env_file():
    """Load the agent's .env file. Real environment variables win over the file.

    Only the agent's own .env is read, never one inside the target repository.
    """
    load_dotenv(AGENT_ENV_FILE, override=False)


def load_config(environ):
    """Build a Config from a mapping of environment variables."""
    provider = environ.get(PROVIDER_ENV_VAR, "").strip().lower()
    if not provider:
        raise ConfigError(f"{PROVIDER_ENV_VAR} is not set. Supported: {supported_providers()}.")
    if provider not in PROVIDER_KEY_VARS:
        raise ConfigError(f"Unknown provider '{provider}'. Supported: {supported_providers()}.")

    model = environ.get(MODEL_ENV_VAR, "").strip()
    if not model:
        raise ConfigError(f"{MODEL_ENV_VAR} is not set.")

    key_var = PROVIDER_KEY_VARS[provider]
    api_key = environ.get(key_var, "").strip()
    if not api_key:
        raise ConfigError(f"{key_var} is not set (required for provider '{provider}').")

    return Config(provider=provider, model=model, api_key=api_key)


def supported_providers():
    return ", ".join(sorted(PROVIDER_KEY_VARS))
