import pytest

from mini_agent.config import ConfigError, load_config

FAKE_KEY = "sk-test-not-a-real-key"


def valid_env():
    return {
        "MINI_AGENT_MODEL": "some-model",
        "GEMINI_API_KEY": FAKE_KEY,
    }


def test_loads_valid_config():
    config = load_config(valid_env())
    assert config.model == "some-model"
    assert config.api_key == FAKE_KEY


def test_missing_model():
    env = valid_env()
    env["MINI_AGENT_MODEL"] = "   "
    with pytest.raises(ConfigError, match="MINI_AGENT_MODEL"):
        load_config(env)


def test_missing_key_names_the_variable():
    env = valid_env()
    del env["GEMINI_API_KEY"]
    with pytest.raises(ConfigError, match="GEMINI_API_KEY"):
        load_config(env)


def test_key_from_other_service_is_not_used():
    env = valid_env()
    del env["GEMINI_API_KEY"]
    env["OPENAI_API_KEY"] = FAKE_KEY
    with pytest.raises(ConfigError, match="GEMINI_API_KEY"):
        load_config(env)


def test_key_not_in_repr():
    config = load_config(valid_env())
    assert FAKE_KEY not in repr(config)


def test_allowed_commands_are_the_fixed_list():
    config = load_config(valid_env())
    assert config.allowed_commands == ("pytest", "python -m pytest", "python3 -m pytest", "npm test")
