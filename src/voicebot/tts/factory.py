"""Registry / factory for instantiating and sharing TTS providers."""

from __future__ import annotations

from voicebot.config import TTSConfig
from voicebot.tts.base import TTSError, TTSProvider
from voicebot.tts.elevenlabs import ElevenLabsProvider


class TTSProviderRegistry:
    """Creates and caches TTSProvider instances shared across bot instances."""

    def __init__(self, tts_config: TTSConfig) -> None:
        self._config = tts_config
        self._providers: dict[str, TTSProvider] = {}

    def get(self, provider_name: str | None = None) -> TTSProvider:
        name = provider_name or self._config.default_provider
        if name in self._providers:
            return self._providers[name]

        if name == "elevenlabs":
            if self._config.elevenlabs is None:
                raise TTSError("ElevenLabs provider requested, but [tts.elevenlabs] is missing.")
            provider: TTSProvider = ElevenLabsProvider(self._config.elevenlabs)
        else:
            raise TTSError(f"Unsupported TTS provider: {name!r}")

        self._providers[name] = provider
        return provider

    async def close_all(self) -> None:
        for provider in self._providers.values():
            await provider.close()
        self._providers.clear()
