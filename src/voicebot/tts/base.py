"""Base protocol and types for TTS providers."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from voicebot.config import VoiceSettingsConfig


class TTSError(RuntimeError):
    """Raised when TTS synthesis fails."""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


@dataclass(frozen=True)
class AudioResult:
    """Synthesized audio payload returned by a TTS provider."""

    data: bytes
    content_type: str


class TTSProvider(Protocol):
    """Protocol that every TTS backend (cloud or self-hosted) must implement."""

    async def synthesize(
        self,
        text: str,
        voice_id: str,
        settings: VoiceSettingsConfig,
    ) -> AudioResult:
        """Synthesize text into audio bytes."""
        ...

    async def close(self) -> None:
        """Release underlying network/client resources."""
        ...
