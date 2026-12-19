"""Tests for Discord message text preprocessing."""

from voicebot.preprocessor import preprocess_message


class FakeResolver:
    def resolve_user(self, user_id: int) -> str | None:
        return {111: "Дима", 222: "Саша"}.get(user_id)

    def resolve_role(self, role_id: int) -> str | None:
        return {333: "Геймеры"}.get(role_id)

    def resolve_channel(self, channel_id: int) -> str | None:
        return {444: "флуд"}.get(channel_id)


def test_strips_bot_mention_both_formats() -> None:
    res1 = preprocess_message("<@999> привет всем!", bot_user_id=999)
    res2 = preprocess_message("<@!999> привет всем!", bot_user_id=999)
    assert res1.text == "привет всем!"
    assert res2.text == "привет всем!"
    assert not res1.truncated


def test_resolves_other_mentions() -> None:
    msg = "<@999> эй <@111> и <@!222>, зайдите в <#444> с <@&333>"
    res = preprocess_message(msg, bot_user_id=999, resolver=FakeResolver())
    assert res.text == "эй Дима и Саша, зайдите в флуд с Геймеры"


def test_replaces_urls_and_removes_custom_emojis_and_codeblocks() -> None:
    msg = (
        "<@999> глянь <:pepega:123456> <a:dance:789> "
        "https://example.com/clip?id=42 ```python\nprint(1)\n``` и `ок`"
    )
    res = preprocess_message(msg, bot_user_id=999)
    assert res.text == "глянь ссылка и ок"


def test_empty_after_stripping_mention_and_emoji() -> None:
    res = preprocess_message("<@999>   <:kek:123>  ", bot_user_id=999)
    assert res.text == ""
    assert not res.truncated


def test_truncates_cleanly_at_word_boundary() -> None:
    msg = "<@999> " + "слово " * 100
    res = preprocess_message(msg, bot_user_id=999, max_chars=40)
    assert res.truncated is True
    assert len(res.text) <= 40
    assert not res.text.endswith(" ")
    assert res.text.endswith("слово")
