"""ElevenLabs TTS provider implementation using async httpx."""

from __future__ import annotations

import logging

import httpx

from voicebot.config import ElevenLabsConfig, VoiceSettingsConfig
from voicebot.tts.base import AudioResult, TTSError

logger = logging.getLogger(__name__)


class ElevenLabsProvider:
    """TTSProvider implementation backed by ElevenLabs REST API."""

    def __init__(
        self,
        config: ElevenLabsConfig,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._config = config
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(
            base_url=config.base_url.rstrip("/"),
            timeout=httpx.Timeout(config.timeout_sec),
        )

    async def synthesize(
        self,
        text: str,
        voice_id: str,
        settings: VoiceSettingsConfig,
    ) -> AudioResult:
        payload = {
            "text": text,
            "model_id": self._config.model_id,
            "voice_settings": {
                "stability": settings.stability,
                "similarity_boost": settings.similarity_boost,
                "style": settings.style,
                "use_speaker_boost": settings.use_speaker_boost,
                "speed": settings.speed,
            },
        }
        headers = {
            "xi-api-key": self._config.api_key,
            "Content-Type": "application/json",
            "Accept": "*/*",
        }
        params = {"output_format": self._config.output_format}

        try:
            response = await self._client.post(
                f"/v1/text-to-speech/{voice_id}",
                params=params,
                headers=headers,
                json=payload,
            )
        except httpx.TimeoutException as exc:
            raise TTSError(
                f"ElevenLabs request timed out after {self._config.timeout_sec}s"
            ) from exc
        except httpx.HTTPError as exc:
            raise TTSError(f"ElevenLabs HTTP error: {exc}") from exc

        if response.status_code != 200:
            detail = _extract_error_detail(response)
            logger.error(
                "ElevenLabs API error %s for voice_id=%s: %s",
                response.status_code,
                voice_id,
                detail,
            )
            raise TTSError(
                f"ElevenLabs returned HTTP {response.status_code}: {detail}",
                status_code=response.status_code,
            )

        data = response.content
        if not data:
            raise TTSError("ElevenLabs returned an empty audio payload")

        content_type = response.headers.get("content-type", "audio/mpeg")
        return AudioResult(data=data, content_type=content_type)

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()


def _extract_error_detail(response: httpx.Response) -> str:
    try:
        body = response.json()
        if isinstance(body, dict) and "detail" in body:
            return str(body["detail"])
    except ValueError:
        pass
    return response.text[:300] or "Unknown error"
