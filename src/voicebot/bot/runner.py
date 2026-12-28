"""Multi-bot runner managing N VoiceBotClient instances in one event loop."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import signal
from typing import TYPE_CHECKING

from voicebot.bot.instance import VoiceBotClient
from voicebot.bot.player import ensure_opus_loaded
from voicebot.config import AppConfig
from voicebot.tts.factory import TTSProviderRegistry

if TYPE_CHECKING:
    from voicebot.api import VoiceBotApiServer

logger = logging.getLogger(__name__)


class MultiBotRunner:
    """Runs all configured VoiceBotClient instances concurrently with graceful shutdown."""

    def __init__(self, config: AppConfig) -> None:
        self._config = config
        self._registry = TTSProviderRegistry(config.tts)
        self._clients: list[VoiceBotClient] = [
            VoiceBotClient(
                bot_config=bot_cfg,
                general_config=config.general,
                tts_provider=self._registry.get(bot_cfg.provider),
            )
            for bot_cfg in config.bots
        ]
        self._api_server: VoiceBotApiServer | None = None
        if config.api is not None and config.api.enabled:
            from voicebot.api import VoiceBotApiServer

            self._api_server = VoiceBotApiServer(config=config.api, clients=self._clients)
        self._shutdown_started = False

    async def run(self) -> None:
        ensure_opus_loaded()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            # Signal handlers may not be supported on some platforms (e.g. Windows)
            with contextlib.suppress(NotImplementedError):
                loop.add_signal_handler(sig, lambda: asyncio.create_task(self.shutdown()))

        logger.info("Starting %d voice bot instance(s)...", len(self._clients))
        tasks = [
            asyncio.create_task(
                client.start(client.bot_config.token),
                name=f"bot-{client.bot_config.name}",
            )
            for client in self._clients
        ]

        try:
            if self._api_server is not None:
                await self._api_server.start()
            results = await asyncio.gather(*tasks, return_exceptions=True)
            for client, result in zip(self._clients, results, strict=True):
                if isinstance(result, Exception) and not isinstance(result, asyncio.CancelledError):
                    logger.error(
                        "[%s] Bot exited with error: %s",
                        client.bot_config.name,
                        result,
                        exc_info=result,
                    )
        finally:
            await self.shutdown()

    async def shutdown(self) -> None:
        if self._shutdown_started:
            return
        self._shutdown_started = True
        logger.info("Shutting down %d voice bot instance(s)...", len(self._clients))
        if self._api_server is not None:
            with contextlib.suppress(Exception):
                await self._api_server.stop()
        await asyncio.gather(
            *(client.close() for client in self._clients),
            return_exceptions=True,
        )
        await self._registry.close_all()
        logger.info("Shutdown complete.")
