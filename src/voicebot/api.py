"""Internal aiohttp HTTP API server for triggering TTS playback."""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
from collections.abc import Awaitable, Callable, Sequence
from typing import Any

from aiohttp import web

from voicebot.bot.instance import (
    BotNotReadyError,
    EmptySpeechTextError,
    UserNotInVoiceError,
    VoiceBotClient,
)
from voicebot.config import ApiConfig

logger = logging.getLogger(__name__)

MAX_REQUEST_BODY_BYTES = 16 * 1024

_Handler = Callable[[web.Request], Awaitable[web.StreamResponse]]


class _BadRequestError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _resolve_client(
    clients: Sequence[VoiceBotClient],
    persona: str | None,
) -> VoiceBotClient | None:
    if not clients:
        return None
    if persona is None or not persona.strip():
        return clients[0]

    key = persona.strip().lstrip("/").lower()
    for client in clients:
        if client.bot_config.name.lower() == key:
            return client
        command = client.bot_config.command
        if command is not None and command.lower() == key:
            return client
    return None


def _extract_bearer_token(header_value: str | None) -> str | None:
    if not header_value:
        return None
    parts = header_value.strip().split()
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return None
    return parts[1]


async def _read_json_object(
    request: web.Request,
    *,
    allow_empty: bool = False,
) -> dict[str, Any]:
    raw = await request.read()
    if not raw.strip():
        if allow_empty:
            return {}
        raise _BadRequestError("invalid_json", "Request body must be a JSON object")

    try:
        payload = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise _BadRequestError("invalid_json", f"Invalid JSON body: {exc}") from exc

    if not isinstance(payload, dict):
        raise _BadRequestError("invalid_json", "Request body must be a JSON object")

    return payload


def _parse_optional_persona(payload: dict[str, Any]) -> str | None:
    persona = payload.get("persona")
    if persona is None:
        return None
    if not isinstance(persona, str):
        raise _BadRequestError("invalid_json", "'persona' must be a string or null")
    return persona


def _unknown_persona_response(clients: Sequence[VoiceBotClient], persona: str) -> web.Response:
    return web.json_response(
        {
            "ok": False,
            "error": "unknown_persona",
            "message": f"Unknown persona: {persona!r}",
            "available": [c.bot_config.name for c in clients],
        },
        status=404,
    )


class VoiceBotApiServer:
    """Lightweight internal HTTP API bound to loopback for external triggers."""

    def __init__(
        self,
        *,
        config: ApiConfig,
        clients: Sequence[VoiceBotClient],
    ) -> None:
        self._config = config
        self._clients = list(clients)
        self._runner: web.AppRunner | None = None

    def build_app(self) -> web.Application:
        expected_token = self._config.token

        @web.middleware
        async def auth_middleware(request: web.Request, handler: _Handler) -> web.StreamResponse:
            if request.path == "/health" and request.method == "GET":
                return await handler(request)

            provided = _extract_bearer_token(request.headers.get("Authorization"))
            if provided is None or not hmac.compare_digest(
                provided.encode("utf-8"),
                expected_token.encode("utf-8"),
            ):
                return web.json_response(
                    {
                        "ok": False,
                        "error": "unauthorized",
                        "message": "Invalid or missing bearer token",
                    },
                    status=401,
                )

            return await handler(request)

        app = web.Application(
            middlewares=[auth_middleware],
            client_max_size=MAX_REQUEST_BODY_BYTES,
        )
        app.router.add_get("/health", self._handle_health)
        app.router.add_get("/personas", self._handle_personas)
        app.router.add_post("/speak", self._handle_speak)
        app.router.add_post("/stop", self._handle_stop)
        app.router.add_post("/leave", self._handle_leave)
        return app

    async def start(self) -> None:
        runner = web.AppRunner(self.build_app(), access_log=None)
        await runner.setup()
        try:
            site = web.TCPSite(runner, self._config.host, self._config.port)
            await site.start()
        except Exception:
            await runner.cleanup()
            raise
        self._runner = runner
        logger.info("HTTP API listening on http://%s:%d", self._config.host, self._config.port)

    async def stop(self) -> None:
        runner = self._runner
        self._runner = None
        if runner is not None:
            await runner.cleanup()

    async def _handle_health(self, _request: web.Request) -> web.Response:
        return web.json_response(
            {
                "ok": True,
                "bots_ready": sum(1 for c in self._clients if c.is_ready()),
                "bots_total": len(self._clients),
            }
        )

    async def _handle_personas(self, _request: web.Request) -> web.Response:
        personas = [
            {
                "name": client.bot_config.name,
                "command": client.bot_config.command,
                "ready": bool(client.is_ready()),
                "connected": bool(client.player.is_connected),
                "channel": getattr(client.player.current_channel, "name", None),
            }
            for client in self._clients
        ]
        return web.json_response({"ok": True, "personas": personas})

    async def _handle_speak(self, request: web.Request) -> web.Response:
        try:
            payload = await _read_json_object(request, allow_empty=False)
            persona = _parse_optional_persona(payload)
        except _BadRequestError as exc:
            return web.json_response(
                {"ok": False, "error": exc.code, "message": exc.message},
                status=400,
            )

        text = payload.get("text")
        if not isinstance(text, str) or not text.strip():
            return web.json_response(
                {
                    "ok": False,
                    "error": "empty_text",
                    "message": "'text' must be a non-empty string",
                },
                status=400,
            )

        client = _resolve_client(self._clients, persona)
        if client is None:
            return _unknown_persona_response(self._clients, persona or "")

        assert self._config.owner_user_id is not None
        try:
            result = await client.speak_for_user(
                user_id=self._config.owner_user_id,
                text=text,
            )
        except BotNotReadyError as exc:
            return web.json_response(
                {"ok": False, "error": "bot_not_ready", "message": str(exc)},
                status=503,
            )
        except UserNotInVoiceError as exc:
            return web.json_response(
                {"ok": False, "error": "not_in_voice", "message": str(exc)},
                status=409,
            )
        except EmptySpeechTextError as exc:
            return web.json_response(
                {"ok": False, "error": "empty_text", "message": str(exc)},
                status=400,
            )

        return web.json_response(
            {
                "ok": True,
                "persona": result.persona,
                "channel": result.channel,
                "truncated": result.truncated,
                "text": result.text,
            }
        )

    async def _handle_stop(self, request: web.Request) -> web.Response:
        try:
            payload = await _read_json_object(request, allow_empty=True)
            persona = _parse_optional_persona(payload)
        except _BadRequestError as exc:
            return web.json_response(
                {"ok": False, "error": exc.code, "message": exc.message},
                status=400,
            )

        if persona is not None and persona.strip():
            client = _resolve_client(self._clients, persona)
            if client is None:
                return _unknown_persona_response(self._clients, persona)
            await client.player.stop()
            return web.json_response({"ok": True, "stopped": [client.bot_config.name]})

        await asyncio.gather(*(client.player.stop() for client in self._clients))
        return web.json_response(
            {"ok": True, "stopped": [client.bot_config.name for client in self._clients]}
        )

    async def _handle_leave(self, request: web.Request) -> web.Response:
        try:
            payload = await _read_json_object(request, allow_empty=True)
            persona = _parse_optional_persona(payload)
        except _BadRequestError as exc:
            return web.json_response(
                {"ok": False, "error": exc.code, "message": exc.message},
                status=400,
            )

        if persona is not None and persona.strip():
            client = _resolve_client(self._clients, persona)
            if client is None:
                return _unknown_persona_response(self._clients, persona)
            await client.player.leave()
            return web.json_response({"ok": True, "left": [client.bot_config.name]})

        await asyncio.gather(*(client.player.leave() for client in self._clients))
        return web.json_response(
            {"ok": True, "left": [client.bot_config.name for client in self._clients]}
        )
