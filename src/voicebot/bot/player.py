"""Voice connection manager, FIFO speech queue, and inactivity auto-disconnect."""

from __future__ import annotations

import asyncio
import contextlib
import io
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import discord

from voicebot.config import VoiceSettingsConfig
from voicebot.tts.base import AudioResult, TTSError, TTSProvider

logger = logging.getLogger(__name__)

AudioSourceFactory = Callable[[bytes], discord.AudioSource]
ErrorCallback = Callable[[Exception], Awaitable[None]]


_OPUS_CANDIDATE_PATHS = (
    "/opt/homebrew/lib/libopus.dylib",
    "/usr/local/lib/libopus.dylib",
    "libopus.so.0",
    "libopus.so",
)


def ensure_opus_loaded() -> None:
    """Load libopus explicitly if discord.py didn't auto-discover it (e.g. macOS Homebrew)."""
    if discord.opus.is_loaded():
        return
    for candidate in _OPUS_CANDIDATE_PATHS:
        try:
            discord.opus.load_opus(candidate)
            if discord.opus.is_loaded():
                logger.info("Loaded Opus library from %s", candidate)
                return
        except OSError:
            continue


def build_ffmpeg_options(volume: float = 0.5, audio_filter: str = "") -> str | None:
    """Build FFmpeg -af filter string combining optional dynamics processing and volume."""
    filters: list[str] = []
    if audio_filter.strip():
        filters.append(audio_filter.strip())
    if volume != 1.0:
        filters.append(f"volume={volume:.3g}")
    if not filters:
        return None
    return f"-af {','.join(filters)}"


def make_audio_source_factory(
    volume: float = 0.4,
    audio_filter: str = "",
) -> AudioSourceFactory:
    """Create an AudioSourceFactory decoding via FFmpegPCMAudio (native discord.py libopus)."""
    ffmpeg_options = build_ffmpeg_options(volume=volume, audio_filter=audio_filter)

    def _factory(data: bytes) -> discord.AudioSource:
        return discord.FFmpegPCMAudio(
            io.BytesIO(data),
            pipe=True,
            options=ffmpeg_options,
        )

    return _factory


def default_audio_source_factory(data: bytes) -> discord.AudioSource:
    """Wrap raw audio bytes in an FFmpegPCMAudio pipe source (no temp files)."""
    return discord.FFmpegPCMAudio(io.BytesIO(data), pipe=True)


@dataclass
class SpeechItem:
    text: str
    channel: Any  # discord.VoiceChannel | discord.StageChannel
    on_error: ErrorCallback | None = None


class VoiceSessionManager:
    """Manages a single bot's voice connection, FIFO speech queue, and idle timer."""

    def __init__(
        self,
        *,
        bot_name: str,
        tts_provider: TTSProvider,
        voice_id: str,
        voice_settings: VoiceSettingsConfig,
        inactivity_timeout_sec: float = 600.0,
        audio_source_factory: AudioSourceFactory = default_audio_source_factory,
        debug_audio_dir: Path | str | None = None,
        debug_keep_last: int = 5,
    ) -> None:
        self._bot_name = bot_name
        self._tts = tts_provider
        self._voice_id = voice_id
        self._voice_settings = voice_settings
        self._inactivity_timeout_sec = inactivity_timeout_sec
        self._audio_source_factory = audio_source_factory
        self._debug_audio_dir = Path(debug_audio_dir) if debug_audio_dir else None
        self._debug_keep_last = debug_keep_last

        self._queue: asyncio.Queue[SpeechItem] = asyncio.Queue()
        self._voice_client: Any = None
        self._worker_task: asyncio.Task[None] | None = None
        self._idle_task: asyncio.Task[None] | None = None
        self._connect_lock = asyncio.Lock()
        self._generation = 0

    @property
    def is_connected(self) -> bool:
        return self._voice_client is not None and self._voice_client.is_connected()

    @property
    def current_channel(self) -> Any:
        if not self.is_connected:
            return None
        return getattr(self._voice_client, "channel", None)

    async def enqueue(self, item: SpeechItem) -> None:
        """Add a speech item to the FIFO queue and ensure the playback worker is running."""
        self._cancel_idle_timer()
        self._ensure_worker()
        await self._queue.put(item)

    async def stop(self) -> None:
        """Stop current speech playback and clear all queued messages."""
        self._generation += 1
        self._drain_queue()
        if self._voice_client is not None and self._voice_client.is_playing():
            self._voice_client.stop()
        if self.is_connected:
            self._schedule_idle_timer()

    async def leave(self) -> None:
        """Stop playback, clear queue, and disconnect from the voice channel."""
        self._generation += 1
        self._drain_queue()
        self._cancel_idle_timer()
        async with self._connect_lock:
            vc = self._voice_client
            self._voice_client = None
            if vc is not None:
                try:
                    if vc.is_playing():
                        vc.stop()
                    if vc.is_connected():
                        await vc.disconnect(force=False)
                except Exception:
                    logger.exception("[%s] Error while disconnecting from voice", self._bot_name)

    async def move_if_connected(self, channel: Any) -> None:
        """Follow the owner to a new voice channel if the bot is already connected."""
        async with self._connect_lock:
            if not self.is_connected:
                return
            current_channel = getattr(self._voice_client, "channel", None)
            if current_channel is not None and current_channel.id == channel.id:
                return
            try:
                await self._voice_client.move_to(channel)
                logger.info("[%s] Moved to voice channel %s", self._bot_name, channel)
            except Exception:
                logger.exception("[%s] Failed to move to voice channel %s", self._bot_name, channel)

    async def close(self) -> None:
        """Shut down worker, idle timer, and voice connection."""
        await self.leave()
        if self._worker_task is not None and not self._worker_task.done():
            self._worker_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._worker_task
            self._worker_task = None

    def _ensure_worker(self) -> None:
        if self._worker_task is None or self._worker_task.done():
            self._worker_task = asyncio.create_task(
                self._worker_loop(),
                name=f"voice-worker-{self._bot_name}",
            )

    def _drain_queue(self) -> None:
        while not self._queue.empty():
            try:
                self._queue.get_nowait()
                self._queue.task_done()
            except asyncio.QueueEmpty:
                break

    def _cancel_idle_timer(self) -> None:
        if self._idle_task is not None and not self._idle_task.done():
            self._idle_task.cancel()
        self._idle_task = None

    def _schedule_idle_timer(self) -> None:
        self._cancel_idle_timer()
        if self._inactivity_timeout_sec <= 0:
            return
        self._idle_task = asyncio.create_task(
            self._idle_disconnect(),
            name=f"voice-idle-{self._bot_name}",
        )

    async def _idle_disconnect(self) -> None:
        try:
            await asyncio.sleep(self._inactivity_timeout_sec)
            if self._queue.empty() and self.is_connected:
                logger.info(
                    "[%s] Disconnecting after %.0fs of inactivity",
                    self._bot_name,
                    self._inactivity_timeout_sec,
                )
                await self.leave()
        except asyncio.CancelledError:
            return

    async def _ensure_connected(self, channel: Any) -> Any:
        async with self._connect_lock:
            if self._voice_client is not None and self._voice_client.is_connected():
                current_channel = getattr(self._voice_client, "channel", None)
                if current_channel is None or current_channel.id != channel.id:
                    await self._voice_client.move_to(channel)
                return self._voice_client

            logger.info("[%s] Connecting to voice channel %s", self._bot_name, channel)
            self._voice_client = await channel.connect(self_deaf=True)
            return self._voice_client

    async def _worker_loop(self) -> None:
        while True:
            item = await self._queue.get()
            generation = self._generation
            try:
                await self._process_item(item, generation)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.exception("[%s] Failed to process speech item", self._bot_name)
                if item.on_error is not None:
                    try:
                        await item.on_error(exc)
                    except Exception:
                        logger.debug("[%s] Error callback failed", self._bot_name, exc_info=True)
            finally:
                self._queue.task_done()

            if self._queue.empty() and self.is_connected:
                self._schedule_idle_timer()

    async def _process_item(self, item: SpeechItem, generation: int) -> None:
        if generation != self._generation:
            return

        vc = await self._ensure_connected(item.channel)
        if generation != self._generation:
            return

        t0 = time.monotonic()
        try:
            audio = await self._tts.synthesize(item.text, self._voice_id, self._voice_settings)
        except TTSError:
            raise
        synth_elapsed = time.monotonic() - t0
        logger.info(
            "[%s] Synthesized %d bytes (%s) in %.2fs",
            self._bot_name,
            len(audio.data),
            audio.content_type,
            synth_elapsed,
        )

        if self._debug_audio_dir is not None:
            self._save_debug_audio(audio)

        if generation != self._generation or not vc.is_connected():
            return

        await self._wait_for_dave_ready(vc)
        if generation != self._generation or not vc.is_connected():
            return

        dave_ver, can_encrypt = _get_dave_status(vc)
        logger.info(
            "[%s] Starting playback (dave_protocol_version=%s, can_encrypt=%s)",
            self._bot_name,
            dave_ver,
            can_encrypt,
        )

        play_t0 = time.monotonic()
        source = self._audio_source_factory(audio.data)
        await self._play_source(vc, source)
        logger.info(
            "[%s] Playback finished in %.2fs",
            self._bot_name,
            time.monotonic() - play_t0,
        )

    def _save_debug_audio(self, audio: AudioResult) -> None:
        if self._debug_audio_dir is None:
            return
        try:
            self._debug_audio_dir.mkdir(parents=True, exist_ok=True)
            ext = _extension_for_content_type(audio.content_type)
            ts = datetime.now(UTC).strftime("%Y%m%d_%H%M%S_%f")
            safe_name = "".join(c if c.isalnum() or c in "-_" else "_" for c in self._bot_name)
            path = self._debug_audio_dir / f"{ts}_{safe_name}.{ext}"
            path.write_bytes(audio.data)
            logger.info("[%s] Saved debug audio to %s", self._bot_name, path)

            files = sorted(
                (p for p in self._debug_audio_dir.iterdir() if p.is_file()),
                key=lambda p: p.name,
            )
            excess = len(files) - self._debug_keep_last
            for old_file in files[: max(0, excess)]:
                old_file.unlink(missing_ok=True)
        except OSError:
            logger.exception("[%s] Failed to save debug audio", self._bot_name)

    async def _wait_for_dave_ready(self, vc: Any, timeout: float = 2.0) -> None:
        """Wait briefly for DAVE E2EE MLS handshake to finish after connecting."""
        dave_ver, can_encrypt = _get_dave_status(vc)
        if dave_ver is None or dave_ver == 0 or can_encrypt:
            return
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            await asyncio.sleep(0.05)
            dave_ver, can_encrypt = _get_dave_status(vc)
            if can_encrypt or dave_ver == 0:
                return
        logger.warning(
            "[%s] DAVE E2EE still not ready after %.1fs (dave_v=%s, can_encrypt=%s)",
            self._bot_name,
            timeout,
            dave_ver,
            can_encrypt,
        )

    async def _play_source(self, vc: Any, source: discord.AudioSource) -> None:
        loop = asyncio.get_running_loop()
        finished = asyncio.Event()
        playback_error: list[Exception] = []

        def _after(error: Exception | None) -> None:
            if error is not None:
                playback_error.append(error)
            loop.call_soon_threadsafe(finished.set)

        vc.play(source, after=_after)
        await finished.wait()

        if playback_error:
            raise playback_error[0]


def _get_dave_status(vc: Any) -> tuple[int | None, bool | None]:
    conn = getattr(vc, "_connection", None)
    if conn is None:
        return None, None
    return getattr(conn, "dave_protocol_version", None), getattr(conn, "can_encrypt", None)


def _extension_for_content_type(content_type: str) -> str:
    ct = content_type.lower().split(";")[0].strip()
    return {
        "audio/mpeg": "mp3",
        "audio/mp3": "mp3",
        "audio/ogg": "ogg",
        "audio/opus": "opus",
        "audio/wav": "wav",
        "audio/x-wav": "wav",
        "audio/pcm": "pcm",
    }.get(ct, "bin")
