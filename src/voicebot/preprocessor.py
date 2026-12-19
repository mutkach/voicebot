"""Text preprocessing for Discord messages before TTS synthesis."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Protocol


class MentionResolver(Protocol):
    """Resolves Discord snowflake IDs into human-readable names."""

    def resolve_user(self, user_id: int) -> str | None: ...
    def resolve_role(self, role_id: int) -> str | None: ...
    def resolve_channel(self, channel_id: int) -> str | None: ...


@dataclass(frozen=True)
class PreprocessResult:
    text: str
    truncated: bool = False


_CODE_BLOCK_RE = re.compile(r"```.*?```", flags=re.DOTALL)
_INLINE_CODE_RE = re.compile(r"`([^`]+)`")
_CUSTOM_EMOJI_RE = re.compile(r"<a?:\w+:\d+>")
_USER_MENTION_RE = re.compile(r"<@!?(\d+)>")
_ROLE_MENTION_RE = re.compile(r"<@&(\d+)>")
_CHANNEL_MENTION_RE = re.compile(r"<#(\d+)>")
_URL_RE = re.compile(r"https?://\S+")
_MARKDOWN_DECOR_RE = re.compile(r"(\|\||\*\*|__|~~)")
_WHITESPACE_RE = re.compile(r"\s+")


def _truncate_cleanly(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    cut = text[:max_chars]
    last_space = cut.rfind(" ")
    if last_space >= max_chars // 2:
        return cut[:last_space].rstrip(" ,;:-")
    return cut.rstrip()


def preprocess_message(
    content: str,
    bot_user_id: int,
    max_chars: int = 400,
    resolver: MentionResolver | None = None,
    url_replacement: str = "ссылка",
) -> PreprocessResult:
    """Clean Discord markup from a message and enforce max_chars limit."""
    # 1. Strip mentions of the bot itself
    text = re.sub(rf"<@!?{bot_user_id}>", " ", content)

    # 2. Remove multiline code blocks; unwrap inline code
    text = _CODE_BLOCK_RE.sub(" ", text)
    text = _INLINE_CODE_RE.sub(r"\1", text)

    # 3. Resolve remaining mentions (users, roles, channels)
    def _replace_user(match: re.Match[str]) -> str:
        if resolver is None:
            return ""
        name = resolver.resolve_user(int(match.group(1)))
        return name or ""

    def _replace_role(match: re.Match[str]) -> str:
        if resolver is None:
            return ""
        name = resolver.resolve_role(int(match.group(1)))
        return name or ""

    def _replace_channel(match: re.Match[str]) -> str:
        if resolver is None:
            return ""
        name = resolver.resolve_channel(int(match.group(1)))
        return name or ""

    text = _USER_MENTION_RE.sub(_replace_user, text)
    text = _ROLE_MENTION_RE.sub(_replace_role, text)
    text = _CHANNEL_MENTION_RE.sub(_replace_channel, text)

    # 4. Remove custom Discord emojis and replace URLs
    text = _CUSTOM_EMOJI_RE.sub(" ", text)
    text = _URL_RE.sub(f" {url_replacement} ", text)

    # 5. Strip basic markdown formatting tokens and normalize whitespace
    text = _MARKDOWN_DECOR_RE.sub("", text)
    text = _WHITESPACE_RE.sub(" ", text).strip()

    if not text:
        return PreprocessResult(text="", truncated=False)

    if len(text) > max_chars:
        return PreprocessResult(text=_truncate_cleanly(text, max_chars), truncated=True)

    return PreprocessResult(text=text, truncated=False)
