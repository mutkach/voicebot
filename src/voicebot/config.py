"""Configuration models and loader for voicebot."""

from __future__ import annotations

import os
import re
import tomllib
from collections.abc import Mapping
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv
from pydantic import BaseModel, Field, field_validator, model_validator

_SLASH_COMMAND_RE = re.compile(r"^[-_\w]{1,32}$")
_RESERVED_COMMANDS = frozenset({"stop", "leave"})


class ConfigError(RuntimeError):
    """Raised when configuration or required environment variables are invalid."""


class GeneralConfig(BaseModel):
    guild_id: int = Field(..., gt=0)
    inactivity_timeout_sec: int = Field(default=600, ge=30)
    max_message_chars: int = Field(default=400, ge=20, le=2000)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    volume: float = Field(default=0.4, gt=0.0, le=2.0)
    audio_filter: str = ""
    debug_audio_dir: str | None = None
    debug_keep_last: int = Field(default=5, ge=1, le=100)


class ElevenLabsConfig(BaseModel):
    api_key_env: str = "ELEVENLABS_API_KEY"
    model_id: str = "eleven_flash_v2_5"
    output_format: str = "mp3_44100_128"
    timeout_sec: float = Field(default=15.0, gt=0)
    base_url: str = "https://api.elevenlabs.io"
    api_key: str = Field(default="", exclude=True)


class TTSConfig(BaseModel):
    default_provider: str = "elevenlabs"
    elevenlabs: ElevenLabsConfig | None = None


class VoiceSettingsConfig(BaseModel):
    stability: float = Field(default=0.5, ge=0.0, le=1.0)
    similarity_boost: float = Field(default=0.75, ge=0.0, le=1.0)
    style: float = Field(default=0.0, ge=0.0, le=1.0)
    speed: float = Field(default=1.0, ge=0.5, le=2.0)
    use_speaker_boost: bool = True


class BotConfig(BaseModel):
    name: str = Field(..., min_length=1)
    token_env: str = Field(..., min_length=1)
    command: str | None = None
    provider: str | None = None
    voice_id: str = Field(..., min_length=1)
    volume: float | None = Field(default=None, gt=0.0, le=2.0)
    voice_settings: VoiceSettingsConfig = Field(default_factory=VoiceSettingsConfig)
    token: str = Field(default="", exclude=True)

    @field_validator("command")
    @classmethod
    def validate_command(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip().lstrip("/")
        if not cleaned:
            return None
        if cleaned != cleaned.lower():
            raise ValueError(
                f"Slash command {value!r} must be lowercase (e.g. {cleaned.lower()!r})."
            )
        if not _SLASH_COMMAND_RE.match(cleaned):
            raise ValueError(
                f"Invalid slash command name {value!r}: "
                "use 1-32 lowercase letters (Latin or Cyrillic), digits, '-' or '_'."
            )
        if cleaned in _RESERVED_COMMANDS:
            raise ValueError(
                f"Slash command {cleaned!r} conflicts with built-in command /{cleaned}."
            )
        return cleaned


class ApiConfig(BaseModel):
    enabled: bool = False
    host: str = "127.0.0.1"
    port: int = Field(default=8765, ge=1, le=65535)
    token_env: str = "VOICEBOT_API_TOKEN"
    owner_user_id: int | None = Field(default=None, gt=0)
    token: str = Field(default="", exclude=True)

    @model_validator(mode="after")
    def validate_enabled_fields(self) -> ApiConfig:
        if self.enabled:
            if not self.token_env.strip():
                raise ValueError("api.token_env must be non-empty when [api] is enabled")
            if self.owner_user_id is None:
                raise ValueError("api.owner_user_id is required when [api] is enabled")
        return self


class AppConfig(BaseModel):
    general: GeneralConfig
    tts: TTSConfig
    bots: list[BotConfig] = Field(..., min_length=1)
    api: ApiConfig | None = None

    @model_validator(mode="after")
    def validate_bots_and_providers(self) -> AppConfig:
        seen_names: set[str] = set()
        for bot in self.bots:
            if bot.name in seen_names:
                raise ValueError(f"Duplicate bot name in config: {bot.name!r}")
            seen_names.add(bot.name)

            if bot.provider is None:
                bot.provider = self.tts.default_provider

            if bot.provider == "elevenlabs" and self.tts.elevenlabs is None:
                raise ValueError(
                    f"Bot {bot.name!r} uses 'elevenlabs' provider, "
                    "but [tts.elevenlabs] is not configured."
                )
        return self


def load_config(
    config_path: Path | str = "config.toml",
    env_path: Path | str | None = ".env",
    environ: Mapping[str, str] | None = None,
) -> AppConfig:
    """Load and validate TOML config and resolve secrets from environment variables."""
    if environ is None:
        if env_path is not None and Path(env_path).exists():
            load_dotenv(env_path, override=False)
        env: Mapping[str, str] = os.environ
    else:
        env = environ

    path = Path(config_path)
    if not path.exists():
        raise ConfigError(
            f"Config file not found: {path}. Copy config.example.toml to {path} and fill it in."
        )

    try:
        with path.open("rb") as f:
            raw = tomllib.load(f)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"Failed to parse TOML config {path}: {exc}") from exc

    try:
        config = AppConfig.model_validate(raw)
    except Exception as exc:
        raise ConfigError(f"Invalid configuration in {path}: {exc}") from exc

    missing_vars: list[str] = []

    if config.tts.elevenlabs is not None:
        used_by_any = any(b.provider == "elevenlabs" for b in config.bots)
        if used_by_any:
            api_key = env.get(config.tts.elevenlabs.api_key_env, "").strip()
            if not api_key:
                missing_vars.append(config.tts.elevenlabs.api_key_env)
            else:
                config.tts.elevenlabs.api_key = api_key

    for bot in config.bots:
        token = env.get(bot.token_env, "").strip()
        if not token:
            missing_vars.append(bot.token_env)
        else:
            bot.token = token

    if config.api is not None and config.api.enabled:
        api_token = env.get(config.api.token_env, "").strip()
        if not api_token:
            missing_vars.append(config.api.token_env)
        else:
            config.api.token = api_token

    if missing_vars:
        joined = ", ".join(sorted(set(missing_vars)))
        raise ConfigError(f"Missing required environment variables: {joined}")

    return config
