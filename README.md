# subsonicbot

A Telegram inline bot that shares what you are playing on a Subsonic/Navidrome
server, like the Spotify "now playing" bots. Type `@<bot>` in any chat to get your
now-playing and recent tracks, or `@<bot> <search>` to search the library; the chosen
track is sent as audio.

## Configuration

| Variable           | Required | Purpose                                                                 |
| ------------------ | -------- | ----------------------------------------------------------------------- |
| `BOT_TOKEN`        | yes      | Bot token from BotFather                                                |
| `ALLOWED_USER_IDS` | yes      | Telegram user ids the bot serves, comma-separated; unset serves nobody  |
| `WEBHOOK_URL`      | yes      | Public HTTPS origin of the bot; the webhook is registered at startup    |
| `WEBHOOK_SECRET`   | no       | Secret Telegram sends with each update (default: derived from the token)|
| `DATABASE_PATH`    | no       | SQLite file for logins and the audio cache (image: `/app/data/users.db`)|
| `BOT_DEBUG`        | no       | `true` for verbose logs                                                 |
| `PORT`             | no       | HTTP port, default 8080                                                 |

Updates from anyone not in `ALLOWED_USER_IDS` are ignored. Telegram posts updates to
`<WEBHOOK_URL>/webhook` with the secret in the `X-Telegram-Bot-Api-Secret-Token`
header; requests without it are refused. Your Telegram user id is the `id` in any
update you send, or ask a bot such as @userinfobot.

A reverse proxy in front of the bot only needs to pass `POST /webhook` and
`GET /_.mp3` (the placeholder audio Telegram shows while a track is fetched).

Logs leave out Subsonic login parameters (`t`, `s`, `p`) and bot tokens.

## Development

```sh
uv sync
uv run pytest
```
