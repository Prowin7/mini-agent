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
    "anthropic": "ANTHROPIC_API_KEY",
    "openai": "OPENAI_API_KEY",
}


class ConfigError(Exception):
    """Raised when required settings are missing or invalid. Never contains the key."""


@dataclass(frozen=True)
class Config:
    provider: str
    model: str
    api_key: str = field(repr=False)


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
