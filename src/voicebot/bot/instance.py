"""Discord client for a single TTS voice persona bot."""

from __future__ import annotations

import logging
from dataclasses import dataclass

import discord
from discord import app_commands

from voicebot.bot.player import SpeechItem, VoiceSessionManager, make_audio_source_factory
from voicebot.config import BotConfig, GeneralConfig
from voicebot.preprocessor import preprocess_message
from voicebot.tts.base import TTSProvider

logger = logging.getLogger(__name__)


class BotNotReadyError(RuntimeError):
    """Raised when a bot client is not yet ready or the guild is unavailable."""


class UserNotInVoiceError(RuntimeError):
    """Raised when the target user is not currently in a voice channel."""


class EmptySpeechTextError(RuntimeError):
    """Raised when speech text is empty after preprocessing."""


@dataclass(frozen=True)
class SpeakResult:
    persona: str
    channel: str
    text: str
    truncated: bool


class _MessageMentionResolver:
    """Resolves user/role/channel mentions from a Discord Message without privileged intents."""

    def __init__(self, message: discord.Message) -> None:
        self._users = {u.id: u.display_name for u in message.mentions}
        self._roles = {r.id: r.name for r in message.role_mentions}
        self._channels = {
            c.id: getattr(c, "name", "") for c in message.channel_mentions if hasattr(c, "id")
        }
        self._guild = message.guild

    def resolve_user(self, user_id: int) -> str | None:
        if user_id in self._users:
            return self._users[user_id]
        if self._guild is not None:
            member = self._guild.get_member(user_id)
            if member is not None:
                return member.display_name
        return None

    def resolve_role(self, role_id: int) -> str | None:
        if role_id in self._roles:
            return self._roles[role_id]
        if self._guild is not None:
            role = self._guild.get_role(role_id)
            if role is not None:
                return role.name
        return None

    def resolve_channel(self, channel_id: int) -> str | None:
        if channel_id in self._channels:
            return self._channels[channel_id]
        if self._guild is not None:
            channel = self._guild.get_channel(channel_id)
            if channel is not None:
                return getattr(channel, "name", None)
        return None


class _GuildMentionResolver:
    """Resolves user/role/channel mentions using guild cache (for slash commands)."""

    def __init__(self, guild: discord.Guild | None) -> None:
        self._guild = guild

    def resolve_user(self, user_id: int) -> str | None:
        if self._guild is None:
            return None
        member = self._guild.get_member(user_id)
        return member.display_name if member is not None else None

    def resolve_role(self, role_id: int) -> str | None:
        if self._guild is None:
            return None
        role = self._guild.get_role(role_id)
        return role.name if role is not None else None

    def resolve_channel(self, channel_id: int) -> str | None:
        if self._guild is None:
            return None
        channel = self._guild.get_channel(channel_id)
        return getattr(channel, "name", None) if channel is not None else None


class VoiceBotClient(discord.Client):
    """Single Discord bot instance representing one shared TTS voice persona."""

    def __init__(
        self,
        *,
        bot_config: BotConfig,
        general_config: GeneralConfig,
        tts_provider: TTSProvider,
    ) -> None:
        intents = discord.Intents.none()
        intents.guilds = True
        intents.guild_messages = True
        intents.voice_states = True

        super().__init__(intents=intents)
        self.bot_config = bot_config
        self.general_config = general_config
        self.tree = app_commands.CommandTree(self)
        effective_volume = (
            bot_config.volume if bot_config.volume is not None else general_config.volume
        )
        self.player = VoiceSessionManager(
            bot_name=bot_config.name,
            tts_provider=tts_provider,
            voice_id=bot_config.voice_id,
            voice_settings=bot_config.voice_settings,
            inactivity_timeout_sec=general_config.inactivity_timeout_sec,
            audio_source_factory=make_audio_source_factory(
                volume=effective_volume,
                audio_filter=general_config.audio_filter,
            ),
            debug_audio_dir=general_config.debug_audio_dir,
            debug_keep_last=general_config.debug_keep_last,
        )
        self._register_commands()

    def _register_commands(self) -> None:
        guild = discord.Object(id=self.general_config.guild_id)

        @self.tree.command(
            name="stop",
            description="Остановить текущую озвучку и очистить очередь",
            guild=guild,
        )
        async def stop_command(interaction: discord.Interaction) -> None:
            await self.player.stop()
            await interaction.response.send_message(
                "Озвучка остановлена, очередь очищена.",
                ephemeral=True,
            )

        @self.tree.command(
            name="leave",
            description="Отключить бота от голосового канала",
            guild=guild,
        )
        async def leave_command(interaction: discord.Interaction) -> None:
            await self.player.leave()
            await interaction.response.send_message(
                "Отключился от голосового канала.",
                ephemeral=True,
            )

        if self.bot_config.command:
            cmd_name = self.bot_config.command

            @self.tree.command(
                name=cmd_name,
                description=f"Озвучить текст голосом {self.bot_config.name}",
                guild=guild,
            )
            @app_commands.describe(text="Текст для озвучки")
            async def speak_command(interaction: discord.Interaction, text: str) -> None:
                if not isinstance(interaction.user, discord.Member):
                    await interaction.response.send_message(
                        "Команда работает только на сервере.",
                        ephemeral=True,
                    )
                    return

                voice_state = interaction.user.voice
                if voice_state is None or voice_state.channel is None:
                    await interaction.response.send_message(
                        "Вы не в голосовом канале 🔇",
                        ephemeral=True,
                    )
                    return

                result = preprocess_message(
                    content=text,
                    bot_user_id=self.user.id if self.user else 0,
                    max_chars=self.general_config.max_message_chars,
                    resolver=_GuildMentionResolver(interaction.guild),
                )
                if not result.text:
                    await interaction.response.send_message(
                        "Нечего озвучивать после очистки текста.",
                        ephemeral=True,
                    )
                    return

                await self.player.enqueue(
                    SpeechItem(
                        text=result.text,
                        channel=voice_state.channel,
                    )
                )
                reply = (
                    "⚠️ Текст обрезан по лимиту. Озвучиваю..."
                    if result.truncated
                    else "Озвучиваю..."
                )
                await interaction.response.send_message(reply, ephemeral=True)

    async def setup_hook(self) -> None:
        guild = discord.Object(id=self.general_config.guild_id)
        try:
            synced = await self.tree.sync(guild=guild)
            logger.info(
                "[%s] Synced %d slash command(s) to guild %s",
                self.bot_config.name,
                len(synced),
                self.general_config.guild_id,
            )
        except discord.HTTPException:
            logger.exception(
                "[%s] Failed to sync slash commands to guild %s",
                self.bot_config.name,
                self.general_config.guild_id,
            )

    async def on_ready(self) -> None:
        logger.info(
            "[%s] Logged in as %s (id=%s)",
            self.bot_config.name,
            self.user,
            self.user.id if self.user else "?",
        )

    async def on_message(self, message: discord.Message) -> None:
        if message.author.bot:
            return
        if message.guild is None or message.guild.id != self.general_config.guild_id:
            return
        if self.user is None or not any(u.id == self.user.id for u in message.mentions):
            return

        if not isinstance(message.author, discord.Member):
            return
        voice_state = message.author.voice
        if voice_state is None or voice_state.channel is None:
            await self._safe_react(message, "🔇")
            return

        result = preprocess_message(
            content=message.content,
            bot_user_id=self.user.id,
            max_chars=self.general_config.max_message_chars,
            resolver=_MessageMentionResolver(message),
        )
        if not result.text:
            return

        if result.truncated:
            await self._safe_react(message, "⚠️")

        async def _on_error(_exc: Exception) -> None:
            await self._safe_react(message, "❌")

        await self.player.enqueue(
            SpeechItem(
                text=result.text,
                channel=voice_state.channel,
                on_error=_on_error,
            )
        )

    async def on_voice_state_update(
        self,
        member: discord.Member,
        before: discord.VoiceState,
        after: discord.VoiceState,
    ) -> None:
        if member.guild.id != self.general_config.guild_id:
            return
        if member.bot:
            return

        current_channel = self.player.current_channel
        if current_channel is None:
            return

        # Auto-leave if no non-bot members remain in the bot's current voice channel
        if before.channel == current_channel and after.channel != current_channel:
            humans_left = [m for m in current_channel.members if not m.bot]
            if not humans_left:
                logger.info(
                    "[%s] No humans left in %s; disconnecting bot",
                    self.bot_config.name,
                    current_channel,
                )
                await self.player.leave()

    def get_user_voice_channel(
        self,
        user_id: int,
    ) -> discord.VoiceChannel | discord.StageChannel | None:
        """Return the voice channel the user is currently in, if known."""
        guild = self.get_guild(self.general_config.guild_id)
        if guild is None:
            return None

        member = guild.get_member(user_id)
        if member is not None and member.voice is not None and member.voice.channel is not None:
            return member.voice.channel

        voice_state_for = getattr(guild, "_voice_state_for", None)
        if callable(voice_state_for):
            voice_state = voice_state_for(user_id)
            if voice_state is not None and voice_state.channel is not None:
                return voice_state.channel

        return None

    async def speak_for_user(self, *, user_id: int, text: str) -> SpeakResult:
        """Preprocess and enqueue speech in the target user's current voice channel."""
        guild = self.get_guild(self.general_config.guild_id)
        if not self.is_ready() or guild is None:
            raise BotNotReadyError("Бот ещё подключается к Discord")

        channel = self.get_user_voice_channel(user_id)
        if channel is None:
            raise UserNotInVoiceError("Вы не в голосовом канале")

        result = preprocess_message(
            content=text,
            bot_user_id=self.user.id if self.user else 0,
            max_chars=self.general_config.max_message_chars,
            resolver=_GuildMentionResolver(guild),
        )
        if not result.text:
            raise EmptySpeechTextError("Нечего озвучивать после очистки текста")

        await self.player.enqueue(SpeechItem(text=result.text, channel=channel))
        return SpeakResult(
            persona=self.bot_config.name,
            channel=getattr(channel, "name", str(channel.id)),
            text=result.text,
            truncated=result.truncated,
        )

    async def close(self) -> None:
        await self.player.close()
        await super().close()

    async def _safe_react(self, message: discord.Message, emoji: str) -> None:
        try:
            await message.add_reaction(emoji)
        except discord.HTTPException:
            logger.debug(
                "[%s] Could not add reaction %s to message %s",
                self.bot_config.name,
                emoji,
                message.id,
            )
