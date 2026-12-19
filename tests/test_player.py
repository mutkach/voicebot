"""Tests for VoiceSessionManager FIFO queue, stop/cancel, and idle timeout."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path
from typing import Any

from voicebot.bot.player import SpeechItem, VoiceSessionManager, build_ffmpeg_options
from voicebot.config import VoiceSettingsConfig
from voicebot.tts.base import AudioResult


class FakeTTSProvider:
    def __init__(self, delay: float = 0.0) -> None:
        self.calls: list[str] = []
        self._delay = delay

    async def synthesize(
        self,
        text: str,
        voice_id: str,
        settings: VoiceSettingsConfig,
    ) -> AudioResult:
        self.calls.append(text)
        if self._delay > 0:
            await asyncio.sleep(self._delay)
        return AudioResult(data=text.encode("utf-8"), content_type="audio/mpeg")

    async def close(self) -> None:
        pass


class FakeVoiceClient:
    def __init__(self, channel: FakeVoiceChannel, play_delay: float = 0.01) -> None:
        self.channel = channel
        self._connected = True
        self._playing = False
        self._play_delay = play_delay
        self._current_after: Callable[[Exception | None], None] | None = None
        self._play_task: asyncio.Task[None] | None = None
        self.played: list[bytes] = []
        self.disconnect_calls = 0

    def is_connected(self) -> bool:
        return self._connected

    def is_playing(self) -> bool:
        return self._playing

    def play(self, source: Any, after: Callable[[Exception | None], None] | None = None) -> None:
        self._playing = True
        self._current_after = after
        self.played.append(source)

        async def _finish() -> None:
            try:
                await asyncio.sleep(self._play_delay)
                self._playing = False
                if after is not None:
                    after(None)
            except asyncio.CancelledError:
                self._playing = False
                if after is not None:
                    after(None)

        self._play_task = asyncio.create_task(_finish())

    def stop(self) -> None:
        if self._play_task is not None and not self._play_task.done():
            self._play_task.cancel()

    async def move_to(self, channel: FakeVoiceChannel) -> None:
        self.channel = channel

    async def disconnect(self, *, force: bool = False) -> None:
        self._connected = False
        self.disconnect_calls += 1


class FakeVoiceChannel:
    def __init__(self, channel_id: int, play_delay: float = 0.01) -> None:
        self.id = channel_id
        self.play_delay = play_delay
        self.vc: FakeVoiceClient | None = None

    async def connect(self, *, self_deaf: bool = False) -> FakeVoiceClient:
        self.vc = FakeVoiceClient(self, play_delay=self.play_delay)
        return self.vc


async def test_fifo_playback_order() -> None:
    tts = FakeTTSProvider()
    channel = FakeVoiceChannel(channel_id=1)
    manager = VoiceSessionManager(
        bot_name="test-bot",
        tts_provider=tts,
        voice_id="v1",
        voice_settings=VoiceSettingsConfig(),
        inactivity_timeout_sec=60.0,
        audio_source_factory=lambda data: data,  # type: ignore[arg-type,return-value]
    )

    await manager.enqueue(SpeechItem(text="первое", channel=channel))
    await manager.enqueue(SpeechItem(text="второе", channel=channel))
    await manager.enqueue(SpeechItem(text="третье", channel=channel))

    await manager._queue.join()
    assert tts.calls == ["первое", "второе", "третье"]
    assert channel.vc is not None
    assert channel.vc.played == [
        "первое".encode(),
        "второе".encode(),
        "третье".encode(),
    ]

    await manager.close()


async def test_stop_clears_queue_without_synthesizing_remaining() -> None:
    tts = FakeTTSProvider()
    channel = FakeVoiceChannel(channel_id=1, play_delay=0.2)
    manager = VoiceSessionManager(
        bot_name="test-bot",
        tts_provider=tts,
        voice_id="v1",
        voice_settings=VoiceSettingsConfig(),
        inactivity_timeout_sec=60.0,
        audio_source_factory=lambda data: data,  # type: ignore[arg-type,return-value]
    )

    await manager.enqueue(SpeechItem(text="один", channel=channel))
    await manager.enqueue(SpeechItem(text="два", channel=channel))
    await manager.enqueue(SpeechItem(text="три", channel=channel))

    # Wait until the first item starts playing
    await asyncio.sleep(0.03)
    await manager.stop()
    await manager._queue.join()

    # Only the first item should have been synthesized (no wasted ElevenLabs quota!)
    assert tts.calls == ["один"]
    await manager.close()


async def test_inactivity_timeout_disconnects() -> None:
    tts = FakeTTSProvider()
    channel = FakeVoiceChannel(channel_id=1, play_delay=0.01)
    manager = VoiceSessionManager(
        bot_name="test-bot",
        tts_provider=tts,
        voice_id="v1",
        voice_settings=VoiceSettingsConfig(),
        inactivity_timeout_sec=0.05,
        audio_source_factory=lambda data: data,  # type: ignore[arg-type,return-value]
    )

    await manager.enqueue(SpeechItem(text="привет", channel=channel))
    await manager._queue.join()
    assert manager.is_connected

    await asyncio.sleep(0.12)
    assert not manager.is_connected
    assert channel.vc is not None
    assert channel.vc.disconnect_calls == 1

    await manager.close()


async def test_debug_audio_saves_and_rotates(tmp_path: Path) -> None:
    tts = FakeTTSProvider()
    channel = FakeVoiceChannel(channel_id=1, play_delay=0.005)
    debug_dir = tmp_path / "debug_audio"
    manager = VoiceSessionManager(
        bot_name="nikita-bot",
        tts_provider=tts,
        voice_id="v1",
        voice_settings=VoiceSettingsConfig(),
        inactivity_timeout_sec=60.0,
        audio_source_factory=lambda data: data,  # type: ignore[arg-type,return-value]
        debug_audio_dir=debug_dir,
        debug_keep_last=2,
    )

    for i in range(4):
        await manager.enqueue(SpeechItem(text=f"msg-{i}", channel=channel))
    await manager._queue.join()

    saved = sorted(debug_dir.iterdir(), key=lambda p: p.name)
    assert len(saved) == 2
    assert all(p.suffix == ".mp3" for p in saved)
    assert [p.read_bytes() for p in saved] == [b"msg-2", b"msg-3"]

    await manager.close()


def test_build_ffmpeg_options() -> None:
    assert build_ffmpeg_options(volume=1.0, audio_filter="") is None
    assert build_ffmpeg_options(volume=0.45, audio_filter="") == "-af volume=0.45"
    assert (
        build_ffmpeg_options(volume=0.5, audio_filter="acompressor=ratio=3,alimiter=limit=0.5")
        == "-af acompressor=ratio=3,alimiter=limit=0.5,volume=0.5"
    )
