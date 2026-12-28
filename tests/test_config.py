"""Tests for TOML + env configuration loading and validation."""

from pathlib import Path

import pytest

from voicebot.config import ConfigError, load_config

VALID_TOML = """
[general]
guild_id = 999888777
inactivity_timeout_sec = 300
max_message_chars = 350
log_level = "DEBUG"

[tts]
default_provider = "elevenlabs"

[tts.elevenlabs]
api_key_env = "EL_KEY"
model_id = "eleven_flash_v2_5"
output_format = "mp3_44100_128"

[[bots]]
name = "alice-bot"
token_env = "TOKEN_ALICE"
voice_id = "voice_a"

[[bots]]
name = "bob-bot"
token_env = "TOKEN_BOB"
voice_id = "voice_b"
[bots.voice_settings]
stability = 0.7
speed = 1.1
"""


def test_load_valid_config(tmp_path: Path) -> None:
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(VALID_TOML, encoding="utf-8")

    env = {
        "EL_KEY": "secret-elevenlabs-key",
        "TOKEN_ALICE": "discord-token-1",
        "TOKEN_BOB": "discord-token-2",
    }
    config = load_config(config_path=cfg_file, env_path=None, environ=env)

    assert config.general.guild_id == 999888777
    assert config.general.inactivity_timeout_sec == 300
    assert config.tts.elevenlabs is not None
    assert config.tts.elevenlabs.api_key == "secret-elevenlabs-key"
    assert len(config.bots) == 2
    assert config.bots[0].provider == "elevenlabs"
    assert config.bots[0].token == "discord-token-1"
    assert config.bots[1].voice_settings.speed == 1.1


def test_missing_env_vars_raises(tmp_path: Path) -> None:
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(VALID_TOML, encoding="utf-8")

    with pytest.raises(ConfigError, match="Missing required environment variables"):
        load_config(config_path=cfg_file, env_path=None, environ={"TOKEN_ALICE": "t1"})


def test_duplicate_bot_name_raises(tmp_path: Path) -> None:
    bad_toml = VALID_TOML.replace('name = "bob-bot"', 'name = "alice-bot"')
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(bad_toml, encoding="utf-8")

    with pytest.raises(ConfigError, match="Duplicate bot name"):
        load_config(
            config_path=cfg_file,
            env_path=None,
            environ={"EL_KEY": "k", "TOKEN_ALICE": "t1", "TOKEN_BOB": "t2"},
        )


def test_legacy_owner_user_id_is_ignored(tmp_path: Path) -> None:
    legacy_toml = VALID_TOML.replace(
        'voice_id = "voice_a"',
        'owner_user_id = 101\nvoice_id = "voice_a"',
    )
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(legacy_toml, encoding="utf-8")

    config = load_config(
        config_path=cfg_file,
        env_path=None,
        environ={"EL_KEY": "k", "TOKEN_ALICE": "t1", "TOKEN_BOB": "t2"},
    )
    assert len(config.bots) == 2


def test_missing_file_raises(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="Config file not found"):
        load_config(config_path=tmp_path / "nonexistent.toml", env_path=None, environ={})


def test_persona_slash_command_latin_and_cyrillic(tmp_path: Path) -> None:
    toml_with_cmds = VALID_TOML.replace(
        'name = "alice-bot"',
        'name = "alice-bot"\ncommand = "/алиса"',
    ).replace(
        'name = "bob-bot"',
        'name = "bob-bot"\ncommand = "bob_voice"',
    )
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(toml_with_cmds, encoding="utf-8")

    config = load_config(
        config_path=cfg_file,
        env_path=None,
        environ={"EL_KEY": "k", "TOKEN_ALICE": "t1", "TOKEN_BOB": "t2"},
    )
    assert config.bots[0].command == "алиса"
    assert config.bots[1].command == "bob_voice"


def test_invalid_slash_command_raises(tmp_path: Path) -> None:
    for bad in ("Alice", "two words", "stop", "leave"):
        toml_bad = VALID_TOML.replace(
            'name = "alice-bot"',
            f'name = "alice-bot"\ncommand = "{bad}"',
        )
        cfg_file = tmp_path / "config.toml"
        cfg_file.write_text(toml_bad, encoding="utf-8")
        with pytest.raises(ConfigError):
            load_config(
                config_path=cfg_file,
                env_path=None,
                environ={"EL_KEY": "k", "TOKEN_ALICE": "t1", "TOKEN_BOB": "t2"},
            )


def test_api_config_defaults_to_none(tmp_path: Path) -> None:
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(VALID_TOML, encoding="utf-8")

    config = load_config(
        config_path=cfg_file,
        env_path=None,
        environ={"EL_KEY": "k", "TOKEN_ALICE": "t1", "TOKEN_BOB": "t2"},
    )
    assert config.api is None


def test_api_config_disabled_skips_token_and_owner(tmp_path: Path) -> None:
    toml_with_api = VALID_TOML + '\n[api]\nenabled = false\n'
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(toml_with_api, encoding="utf-8")

    config = load_config(
        config_path=cfg_file,
        env_path=None,
        environ={"EL_KEY": "k", "TOKEN_ALICE": "t1", "TOKEN_BOB": "t2"},
    )
    assert config.api is not None
    assert config.api.enabled is False
    assert config.api.token == ""
    assert config.api.owner_user_id is None


def test_api_config_enabled_loads_token_and_owner(tmp_path: Path) -> None:
    toml_with_api = (
        VALID_TOML
        + '\n[api]\nenabled = true\nhost = "0.0.0.0"\nport = 9000\n'
        + 'token_env = "API_SECRET"\nowner_user_id = 42\n'
    )
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(toml_with_api, encoding="utf-8")

    config = load_config(
        config_path=cfg_file,
        env_path=None,
        environ={
            "EL_KEY": "k",
            "TOKEN_ALICE": "t1",
            "TOKEN_BOB": "t2",
            "API_SECRET": "super-secret-token",
        },
    )
    assert config.api is not None
    assert config.api.enabled is True
    assert config.api.host == "0.0.0.0"
    assert config.api.port == 9000
    assert config.api.owner_user_id == 42
    assert config.api.token == "super-secret-token"


def test_api_config_enabled_requires_owner_user_id(tmp_path: Path) -> None:
    toml_with_api = VALID_TOML + '\n[api]\nenabled = true\n'
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(toml_with_api, encoding="utf-8")

    with pytest.raises(ConfigError, match="owner_user_id"):
        load_config(
            config_path=cfg_file,
            env_path=None,
            environ={
                "EL_KEY": "k",
                "TOKEN_ALICE": "t1",
                "TOKEN_BOB": "t2",
                "VOICEBOT_API_TOKEN": "secret",
            },
        )


def test_api_config_enabled_requires_env_token(tmp_path: Path) -> None:
    toml_with_api = VALID_TOML + '\n[api]\nenabled = true\nowner_user_id = 42\n'
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(toml_with_api, encoding="utf-8")

    with pytest.raises(ConfigError, match="VOICEBOT_API_TOKEN"):
        load_config(
            config_path=cfg_file,
            env_path=None,
            environ={"EL_KEY": "k", "TOKEN_ALICE": "t1", "TOKEN_BOB": "t2"},
        )
