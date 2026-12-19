"""Tests for ElevenLabsProvider HTTP requests and error handling."""

import json

import httpx
import pytest

from voicebot.config import ElevenLabsConfig, VoiceSettingsConfig
from voicebot.tts.base import TTSError
from voicebot.tts.elevenlabs import ElevenLabsProvider


def _make_config() -> ElevenLabsConfig:
    return ElevenLabsConfig(
        api_key="test-key-123",
        model_id="eleven_flash_v2_5",
        output_format="mp3_44100_128",
        timeout_sec=5.0,
    )


async def test_elevenlabs_synthesize_success() -> None:
    captured: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["api_key"] = request.headers.get("xi-api-key")
        captured["body"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(
            200,
            content=b"FAKE_MP3_BYTES",
            headers={"content-type": "audio/mpeg"},
        )

    client = httpx.AsyncClient(
        base_url="https://api.elevenlabs.io",
        transport=httpx.MockTransport(handler),
    )
    provider = ElevenLabsProvider(_make_config(), client=client)

    result = await provider.synthesize(
        "Привет!",
        "voice_xyz",
        VoiceSettingsConfig(stability=0.6, similarity_boost=0.8, speed=1.1),
    )
    await client.aclose()

    assert result.data == b"FAKE_MP3_BYTES"
    assert result.content_type == "audio/mpeg"
    assert captured["url"] == (
        "https://api.elevenlabs.io/v1/text-to-speech/voice_xyz?output_format=mp3_44100_128"
    )
    assert captured["api_key"] == "test-key-123"
    assert captured["body"] == {
        "text": "Привет!",
        "model_id": "eleven_flash_v2_5",
        "voice_settings": {
            "stability": 0.6,
            "similarity_boost": 0.8,
            "style": 0.0,
            "use_speaker_boost": True,
            "speed": 1.1,
        },
    }


async def test_elevenlabs_http_error_raises_tts_error() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, json={"detail": "Quota exceeded"})

    client = httpx.AsyncClient(
        base_url="https://api.elevenlabs.io",
        transport=httpx.MockTransport(handler),
    )
    provider = ElevenLabsProvider(_make_config(), client=client)

    with pytest.raises(TTSError, match="Quota exceeded") as exc_info:
        await provider.synthesize("Тест", "voice_xyz", VoiceSettingsConfig())
    await client.aclose()

    assert exc_info.value.status_code == 429
