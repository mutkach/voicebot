"""Tests for the internal aiohttp HTTP API server and VoiceBotClient helpers."""

from __future__ import annotations

from dataclasses import dataclass
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import pytest
from aiohttp.test_utils import TestClient, TestServer

from voicebot.api import VoiceBotApiServer
from voicebot.bot.instance import (
    BotNotReadyError,
    EmptySpeechTextError,
    SpeakResult,
    UserNotInVoiceError,
    VoiceBotClient,
)
from voicebot.config import ApiConfig, BotConfig, GeneralConfig
from voicebot.tts.base import AudioResult

TEST_TOKEN = "test-secret-token-123"
TEST_OWNER_ID = 445302004403666956


@dataclass
class FakePlayer:
    is_connected: bool = False
    current_channel: SimpleNamespace | None = None
    stopped: int = 0
    left: int = 0

    async def stop(self) -> None:
        self.stopped += 1

    async def leave(self) -> None:
        self.left += 1


class FakeBotClient:
    def __init__(
        self,
        *,
        name: str,
        command: str | None = None,
        ready: bool = True,
        connected: bool = False,
        channel_name: str | None = None,
        speak_result: SpeakResult | None = None,
        speak_error: Exception | None = None,
    ) -> None:
        self.bot_config = BotConfig(
            name=name,
            token_env="DUMMY",
            command=command,
            provider="elevenlabs",
            voice_id="voice-1",
            token="discord-token",
        )
        self._ready = ready
        self.player = FakePlayer(
            is_connected=connected,
            current_channel=SimpleNamespace(name=channel_name) if channel_name else None,
        )
        self._speak_result = speak_result
        self._speak_error = speak_error
        self.speak_calls: list[tuple[int, str]] = []

    def is_ready(self) -> bool:
        return self._ready

    async def speak_for_user(self, *, user_id: int, text: str) -> SpeakResult:
        self.speak_calls.append((user_id, text))
        if self._speak_error is not None:
            raise self._speak_error
        assert self._speak_result is not None
        return self._speak_result


def _make_api_config(port: int = 8765) -> ApiConfig:
    return ApiConfig(
        enabled=True,
        host="127.0.0.1",
        port=port,
        token_env="VOICEBOT_API_TOKEN",
        owner_user_id=TEST_OWNER_ID,
        token=TEST_TOKEN,
    )


def _auth_headers(token: str = TEST_TOKEN) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def test_health_no_auth() -> None:
    bots = [
        FakeBotClient(name="alpha", ready=True),
        FakeBotClient(name="beta", ready=False),
    ]
    server = VoiceBotApiServer(config=_make_api_config(), clients=bots)  # type: ignore[arg-type]

    async with TestClient(TestServer(server.build_app())) as client:
        resp = await client.get("/health")
        assert resp.status == 200
        assert await resp.json() == {"ok": True, "bots_ready": 1, "bots_total": 2}


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/personas"),
        ("POST", "/speak"),
        ("POST", "/stop"),
        ("POST", "/leave"),
    ],
)
async def test_protected_endpoints_reject_invalid_auth(method: str, path: str) -> None:
    bots = [FakeBotClient(name="alpha")]
    server = VoiceBotApiServer(config=_make_api_config(), clients=bots)  # type: ignore[arg-type]

    async with TestClient(TestServer(server.build_app())) as client:
        for headers in ({}, {"Authorization": "Basic abc"}, {"Authorization": "Bearer wrong"}):
            resp = await client.request(method, path, headers=headers)
            assert resp.status == 401
            data = await resp.json()
            assert data["ok"] is False
            assert data["error"] == "unauthorized"


async def test_personas_endpoint() -> None:
    bots = [
        FakeBotClient(
            name="alpha",
            command="альфа",
            ready=True,
            connected=True,
            channel_name="General",
        ),
        FakeBotClient(name="beta", command="beta_v", ready=False, connected=False),
    ]
    server = VoiceBotApiServer(config=_make_api_config(), clients=bots)  # type: ignore[arg-type]

    async with TestClient(TestServer(server.build_app())) as client:
        resp = await client.get("/personas", headers=_auth_headers())
        assert resp.status == 200
        data = await resp.json()
        assert data == {
            "ok": True,
            "personas": [
                {
                    "name": "alpha",
                    "command": "альфа",
                    "ready": True,
                    "connected": True,
                    "channel": "General",
                },
                {
                    "name": "beta",
                    "command": "beta_v",
                    "ready": False,
                    "connected": False,
                    "channel": None,
                },
            ],
        }


async def test_speak_happy_paths() -> None:
    alpha = FakeBotClient(
        name="alpha",
        command="альфа",
        speak_result=SpeakResult(
            persona="alpha",
            channel="Voice-1",
            text="привет",
            truncated=False,
        ),
    )
    beta = FakeBotClient(
        name="beta",
        command="bob_cmd",
        speak_result=SpeakResult(
            persona="beta",
            channel="Voice-2",
            text="обрезано",
            truncated=True,
        ),
    )
    server = VoiceBotApiServer(
        config=_make_api_config(),
        clients=[alpha, beta],  # type: ignore[list-item]
    )

    async with TestClient(TestServer(server.build_app())) as client:
        # Default persona (first bot)
        resp = await client.post("/speak", json={"text": "привет"}, headers=_auth_headers())
        assert resp.status == 200
        assert await resp.json() == {
            "ok": True,
            "persona": "alpha",
            "channel": "Voice-1",
            "truncated": False,
            "text": "привет",
        }
        assert alpha.speak_calls[-1] == (TEST_OWNER_ID, "привет")

        # Match by name (case-insensitive)
        resp = await client.post(
            "/speak",
            json={"persona": "BETA", "text": "очень длинно"},
            headers=_auth_headers(),
        )
        assert resp.status == 200
        assert (await resp.json())["truncated"] is True
        assert beta.speak_calls[-1] == (TEST_OWNER_ID, "очень длинно")

        # Match by command with leading slash
        resp = await client.post(
            "/speak",
            json={"persona": "/альфа", "text": "тест"},
            headers=_auth_headers(),
        )
        assert resp.status == 200
        assert (await resp.json())["persona"] == "alpha"

        # Match by command without leading slash
        resp = await client.post(
            "/speak",
            json={"persona": "bob_cmd", "text": "hi"},
            headers=_auth_headers(),
        )
        assert resp.status == 200
        assert (await resp.json())["persona"] == "beta"


async def test_speak_error_paths() -> None:
    alpha = FakeBotClient(name="alpha")
    server = VoiceBotApiServer(config=_make_api_config(), clients=[alpha])  # type: ignore[list-item]

    async with TestClient(TestServer(server.build_app())) as client:
        # Invalid JSON body
        resp = await client.post("/speak", data=b"{not json", headers=_auth_headers())
        assert resp.status == 400
        assert (await resp.json())["error"] == "invalid_json"

        # Empty body
        resp = await client.post("/speak", data=b"", headers=_auth_headers())
        assert resp.status == 400
        assert (await resp.json())["error"] == "invalid_json"

        # Missing or whitespace text
        resp = await client.post("/speak", json={"text": "   "}, headers=_auth_headers())
        assert resp.status == 400
        assert (await resp.json())["error"] == "empty_text"

        # Non-string persona
        resp = await client.post(
            "/speak",
            json={"persona": 123, "text": "hi"},
            headers=_auth_headers(),
        )
        assert resp.status == 400
        assert (await resp.json())["error"] == "invalid_json"

        # Unknown persona
        resp = await client.post(
            "/speak",
            json={"persona": "ghost", "text": "hi"},
            headers=_auth_headers(),
        )
        assert resp.status == 404
        body = await resp.json()
        assert body["error"] == "unknown_persona"
        assert body["available"] == ["alpha"]

        # Post-preprocess empty text
        alpha._speak_error = EmptySpeechTextError("empty after cleanup")
        resp = await client.post("/speak", json={"text": "https://x.y"}, headers=_auth_headers())
        assert resp.status == 400
        assert (await resp.json())["error"] == "empty_text"

        # User not in voice
        alpha._speak_error = UserNotInVoiceError("Вы не в голосовом канале")
        resp = await client.post("/speak", json={"text": "hi"}, headers=_auth_headers())
        assert resp.status == 409
        assert (await resp.json())["error"] == "not_in_voice"

        # Bot not ready
        alpha._speak_error = BotNotReadyError("Бот ещё подключается к Discord")
        resp = await client.post("/speak", json={"text": "hi"}, headers=_auth_headers())
        assert resp.status == 503
        assert (await resp.json())["error"] == "bot_not_ready"


async def test_stop_and_leave_endpoints() -> None:
    alpha = FakeBotClient(name="alpha", command="a")
    beta = FakeBotClient(name="beta", command="b")
    server = VoiceBotApiServer(
        config=_make_api_config(),
        clients=[alpha, beta],  # type: ignore[list-item]
    )

    async with TestClient(TestServer(server.build_app())) as client:
        # Stop all (empty body)
        resp = await client.post("/stop", data=b"", headers=_auth_headers())
        assert resp.status == 200
        assert await resp.json() == {"ok": True, "stopped": ["alpha", "beta"]}
        assert (alpha.player.stopped, beta.player.stopped) == (1, 1)

        # Stop specific persona
        resp = await client.post("/stop", json={"persona": "b"}, headers=_auth_headers())
        assert resp.status == 200
        assert await resp.json() == {"ok": True, "stopped": ["beta"]}
        assert (alpha.player.stopped, beta.player.stopped) == (1, 2)

        # Stop unknown persona
        resp = await client.post("/stop", json={"persona": "nope"}, headers=_auth_headers())
        assert resp.status == 404

        # Leave all (empty body)
        resp = await client.post("/leave", data=b"", headers=_auth_headers())
        assert resp.status == 200
        assert await resp.json() == {"ok": True, "left": ["alpha", "beta"]}
        assert (alpha.player.left, beta.player.left) == (1, 1)

        # Leave specific persona
        resp = await client.post("/leave", json={"persona": "alpha"}, headers=_auth_headers())
        assert resp.status == 200
        assert await resp.json() == {"ok": True, "left": ["alpha"]}
        assert (alpha.player.left, beta.player.left) == (2, 1)

        # Leave unknown persona
        resp = await client.post("/leave", json={"persona": "nope"}, headers=_auth_headers())
        assert resp.status == 404


async def test_voice_bot_client_voice_channel_fallback_and_speak() -> None:
    fake_tts = MagicMock()
    fake_tts.synthesize = AsyncMock(
        return_value=AudioResult(data=b"audio", content_type="audio/mpeg")
    )
    bot = VoiceBotClient(
        bot_config=BotConfig(
            name="nikita",
            token_env="DUMMY",
            provider="elevenlabs",
            voice_id="voice-1",
            token="tok",
        ),
        general_config=GeneralConfig(guild_id=111, max_message_chars=400),
        tts_provider=fake_tts,
    )
    fallback_channel = SimpleNamespace(id=555, name="Lobby")
    fake_guild = MagicMock()
    fake_guild.get_member.return_value = None
    fake_guild._voice_state_for.return_value = SimpleNamespace(channel=fallback_channel)

    bot.get_guild = MagicMock(return_value=fake_guild)  # type: ignore[method-assign]
    bot.is_ready = MagicMock(return_value=True)  # type: ignore[method-assign]
    bot.player.enqueue = AsyncMock()  # type: ignore[method-assign]

    assert bot.get_user_voice_channel(TEST_OWNER_ID) is fallback_channel
    fake_guild._voice_state_for.assert_called_once_with(TEST_OWNER_ID)

    result = await bot.speak_for_user(user_id=TEST_OWNER_ID, text="  Привет, мир!  ")
    assert result == SpeakResult(
        persona="nikita",
        channel="Lobby",
        text="Привет, мир!",
        truncated=False,
    )
    bot.player.enqueue.assert_awaited_once()
    enqueued_item = bot.player.enqueue.call_args.args[0]
    assert enqueued_item.channel is fallback_channel
    assert enqueued_item.text == "Привет, мир!"


async def test_api_server_start_stop_ephemeral_port() -> None:
    cfg = _make_api_config().model_copy(update={"port": 0})
    server = VoiceBotApiServer(
        config=cfg,
        clients=[FakeBotClient(name="alpha")],  # type: ignore[list-item]
    )
    await server.start()
    try:
        assert server._runner is not None
        site = next(iter(server._runner.sites))
        assert site._server is not None
        port = site._server.sockets[0].getsockname()[1]

        async with (
            aiohttp.ClientSession() as session,
            session.get(f"http://127.0.0.1:{port}/health") as resp,
        ):
            assert resp.status == 200
            assert await resp.json() == {"ok": True, "bots_ready": 1, "bots_total": 1}
    finally:
        await server.stop()
        # Idempotent second stop
        await server.stop()
