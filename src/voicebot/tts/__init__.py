"""TTS provider abstractions and implementations."""

from voicebot.tts.base import AudioResult, TTSError, TTSProvider
from voicebot.tts.elevenlabs import ElevenLabsProvider
from voicebot.tts.factory import TTSProviderRegistry

__all__ = [
    "AudioResult",
    "ElevenLabsProvider",
    "TTSError",
    "TTSProvider",
    "TTSProviderRegistry",
]
