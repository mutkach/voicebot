# Discord Voice TTS Multi-Bot (`voicebot`)

Мульти-бот сервис для Discord на Python 3.12: запускает в одном процессе по отдельному боту на каждого участника сервера. Когда участник не может говорить в микрофон, он упоминает (`@mention`) своего бота в любом текстовом канале или в Text-in-Voice чате — бот заходит в его войс-канал и озвучивает сообщение персональным голосом через **ElevenLabs (`eleven_flash_v2_5`)**.

Поддерживает **DAVE E2EE** (`discord.py[voice]>=2.7.0` + `davey`), FIFO-очередь реплик, авто-выход за владельцем или по таймауту неактивности, умную очистку текста и slash-команды `/stop`, `/leave`.

---

## 1. Настройка в Discord Developer Portal

Создайте по одному приложению на каждого активного участника на [discord.com/developers/applications](https://discord.com/developers/applications):

1. **New Application** → задайте имя и аватар (они будут отображаться в войсе и оверлее).
2. Перейдите в раздел **Bot**:
   - Нажмите **Reset Token** и сохраните токен (положим в `.env`).
   - Privileged Intents включать **не обязательно** (боты реагируют только на `@mention`).
3. Перейдите в **OAuth2 → URL Generator**:
   - Scopes: `bot`, `applications.commands`
   - Bot Permissions: `View Channels`, `Read Message History`, `Add Reactions`, `Connect`, `Speak`
4. Откройте сгенерированную ссылку и пригласите каждого бота на ваш сервер.
5. Включите в клиенте Discord **Settings → Advanced → Developer Mode** и скопируйте:
   - ID сервера (`guild_id`)
   - ID каждого участника (`owner_user_id`)

---

## 2. Конфигурация

```bash
cp .env.example .env
cp config.example.toml config.toml
```

Заполните `.env` (API-ключ ElevenLabs и токены ботов) и `config.toml` (`guild_id`, `owner_user_id`, `voice_id` из ElevenLabs).

---

## 3. Локальный запуск (`uv`)

Убедитесь, что в системе установлены `ffmpeg` и `opus`:
```bash
# macOS (Homebrew)
brew install ffmpeg opus
```

Установите зависимости и проверьте окружение (включая `davey` для DAVE E2EE):
```bash
uv sync
uv run python -m discord --version
```

Запустите ботов:
```bash
uv run python main.py
```

---

## 4. Деплой через Docker

```bash
docker compose up -d --build
docker compose logs -f
```

---

## 5. Использование в Discord

- `@MyBot привет, я на звонке, пишу текстом` — бот зайдёт в ваш войс-канал и озвучит фразу.
- Если вы не в войс-канале — бот поставит реакцию `🔇`.
- Если сообщение длиннее `max_message_chars` (по умолчанию 400 символов) — бот обрежет его и поставит `⚠️`.
- `/stop` — прервать текущую фразу и очистить очередь (без траты квоты на отменённые сообщения).
- `/leave` — отключить бота от войс-канала.
- Когда вы выходите из войс-канала (или после `inactivity_timeout_sec` тишины), бот отключается автоматически.

---

## 6. Подключение своего self-hosted TTS в будущем

Реализуйте протокол `TTSProvider` (`synthesize` + `close`) из `src/voicebot/tts/base.py` и зарегистрируйте имя провайдера в `src/voicebot/tts/factory.py`. После этого можно переключать `provider = "..."` в `config.toml` как глобально, так и для каждого бота отдельно.
