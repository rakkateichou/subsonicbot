import json
import logging
import re
import sqlite3
import threading
import uuid
from types import SimpleNamespace

import pytest
import requests
from conftest import NETWORK_CALLS
from telebot import apihelper, types
from telebot.apihelper import ApiTelegramException

import main

# Read now: later tests try the network on purpose (and are refused).
NETWORK_CALLS_AT_IMPORT = list(NETWORK_CALLS)

ALLOWED = 42
STRANGER = 99
SECRET_HEADER = "X-Telegram-Bot-Api-Secret-Token"


def user(user_id):
    return {"id": user_id, "is_bot": False, "first_name": "Someone"}


def message_update(user_id, text="/start"):
    return {
        "update_id": 1,
        "message": {
            "message_id": 5,
            "date": 0,
            "chat": {"id": user_id, "type": "private"},
            "from": user(user_id),
            "text": text,
        },
    }


def inline_query_update(user_id):
    return {
        "update_id": 2,
        "inline_query": {"id": "q1", "from": user(user_id), "query": "", "offset": ""},
    }


def chosen_result_update(user_id):
    return {
        "update_id": 3,
        "chosen_inline_result": {
            "result_id": "np_track",
            "from": user(user_id),
            "query": "",
            "inline_message_id": "inline-1",
        },
    }


def callback_query_update(user_id):
    return {
        "update_id": 4,
        "callback_query": {
            "id": "c1",
            "from": user(user_id),
            "chat_instance": "ci",
            "data": "dl_track",
        },
    }


UPDATES = [message_update, inline_query_update, chosen_result_update, callback_query_update]


@pytest.fixture
def processed(monkeypatch):
    """Updates the webhook hands to the bot's handlers."""
    seen = []
    monkeypatch.setattr(main.bot, "process_new_updates", seen.extend)
    return seen


@pytest.fixture
def client():
    return main.app.test_client()


def post(client, payload, secret=main.WEBHOOK_SECRET, path=main.WEBHOOK_PATH):
    headers = {} if secret is None else {SECRET_HEADER: secret}
    return client.post(
        path, data=json.dumps(payload), content_type="application/json", headers=headers
    )


@pytest.mark.parametrize("make_update", UPDATES)
def test_updates_from_an_allowed_user_are_handled(client, processed, make_update):
    response = post(client, make_update(ALLOWED))

    assert response.status_code == 200
    assert len(processed) == 1


@pytest.mark.parametrize("make_update", UPDATES)
def test_updates_from_anyone_else_are_ignored(client, processed, make_update):
    response = post(client, make_update(STRANGER))

    assert response.status_code == 200  # acknowledged, so Telegram does not resend it
    assert processed == []


def test_without_allowed_users_nobody_is_served(client, processed, monkeypatch):
    monkeypatch.setattr(main, "ALLOWED_USER_IDS", frozenset())

    assert post(client, message_update(ALLOWED)).status_code == 200
    assert processed == []


def test_an_update_without_a_sender_is_ignored(client, processed):
    channel_post = {
        "update_id": 6,
        "channel_post": {"message_id": 1, "date": 0, "chat": {"id": -100, "type": "channel"}, "text": "hi"},
    }

    assert post(client, channel_post).status_code == 200
    assert processed == []


@pytest.mark.parametrize("secret", [None, "", "wrong", main.BOT_TOKEN, "ünïcode"])
def test_the_webhook_needs_telegrams_secret(client, processed, secret):
    assert post(client, message_update(ALLOWED), secret=secret).status_code == 403
    assert processed == []


def test_the_bot_token_is_not_a_route(client, processed):
    response = post(client, message_update(ALLOWED), path=f"/{main.BOT_TOKEN}")

    assert response.status_code == 404
    assert processed == []


def test_there_is_no_open_stream_proxy(client):
    assert client.get(f"/stream/some-track.mp3?uid={ALLOWED}").status_code == 404


def test_allowed_user_ids_are_read_from_a_list():
    assert main.parse_user_ids(" 42, 7,,not-a-number ,") == frozenset({42, 7})
    assert main.parse_user_ids(None) == frozenset()


@pytest.fixture
def sleeps(monkeypatch):
    waited = []
    monkeypatch.setattr(main, "_sleep", waited.append)
    return waited


def test_the_webhook_is_registered_with_its_secret(monkeypatch, sleeps):
    calls = []
    monkeypatch.setattr(main.bot, "set_webhook", lambda **kwargs: calls.append(kwargs) or True)

    assert main.register_webhook() is True

    assert calls == [{"url": "https://bot.example/webhook", "secret_token": main.WEBHOOK_SECRET}]
    assert sleeps == []


def test_the_old_webhook_is_not_removed_first(monkeypatch, sleeps):
    # setWebhook replaces it; removing it first loses updates if setting then fails.
    # Recorded where telebot talks to Telegram, so no wrapper can hide another request.
    sent = []

    def make_request(token, method_name, method="get", params=None, files=None):
        sent.append((method_name, dict(params or {})))
        return True

    monkeypatch.setattr(apihelper, "_make_request", make_request)

    assert main.register_webhook() is True
    assert sent == [
        ("setWebhook", {"url": "https://bot.example/webhook", "secret_token": main.WEBHOOK_SECRET})
    ]


def test_a_failed_registration_is_retried_until_it_works(monkeypatch, sleeps):
    outcomes = [requests.exceptions.ConnectionError("no DNS yet")] * 5 + [True]

    def set_webhook(**kwargs):
        outcome = outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(main.bot, "set_webhook", set_webhook)

    assert main.register_webhook() is True

    assert sleeps == [5, 15, 60, 300, 300]


@pytest.mark.parametrize("code, retried", [(400, False), (401, False), (429, True), (502, True)])
def test_only_a_webhook_telegram_refuses_is_not_retried(monkeypatch, sleeps, code, retried):
    outcomes = [ApiTelegramException("setWebhook", None, {"error_code": code, "description": "no"}), True]

    def set_webhook(**kwargs):
        outcome = outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(main.bot, "set_webhook", set_webhook)

    assert main.register_webhook() is retried
    assert sleeps == ([5] if retried else [])


def test_startup_does_not_wait_for_the_webhook(monkeypatch):
    # Registration may retry for a long time; the server must start meanwhile.
    answer = threading.Event()
    registered = threading.Event()

    def set_webhook(**kwargs):
        answer.wait(5)
        registered.set()
        return True

    monkeypatch.setattr(main.bot, "set_webhook", set_webhook)
    monkeypatch.setattr(main, "prefetch_silent_mp3", lambda: None)
    monkeypatch.setattr(main, "load_bot_profile", lambda: None)

    main.startup()

    assert not registered.is_set()
    answer.set()
    assert registered.wait(5)


class Stop(Exception):
    pass


def test_a_failed_registration_logs_no_secret(monkeypatch, capsys):
    # The real telebot, with the network refused (conftest): setWebhook is a GET, so the
    # error names the URL with the token in its path and the secret in its query.
    def stop(delay):
        raise Stop

    monkeypatch.setattr(main, "_sleep", stop)

    with pytest.raises(Stop):
        main.register_webhook()

    out = capsys.readouterr().out
    assert "Failed to register webhook" in out
    assert "setWebhook" in out
    assert main.WEBHOOK_SECRET not in out
    assert main.BOT_TOKEN not in out
    assert main.BOT_TOKEN.split(":")[1] not in out


def test_the_webhook_secret_is_not_the_token():
    assert re.fullmatch(r"[A-Za-z0-9_-]{1,256}", main.WEBHOOK_SECRET)
    assert main.BOT_TOKEN not in main.WEBHOOK_SECRET
    assert main.BOT_TOKEN.split(":")[1] not in main.WEBHOOK_SECRET


def test_importing_the_bot_makes_no_network_calls():
    # Telegram and GitHub are called from startup(), which only `python main.py` runs.
    assert NETWORK_CALLS_AT_IMPORT == []


def formatted(message, *, exc_info=None):
    record = logging.LogRecord("subsonicbot", logging.ERROR, __file__, 1, message, None, exc_info)
    return main._log_handler.format(record)


def test_logs_hide_subsonic_logins():
    line = formatted(
        "GET https://music.example/rest/stream?id=1&u=me&t=0123456789abcdef&s=salt12&v=1.16.1"
        " and /rest/ping?p=enc:70617373&u=me"
    )

    assert "0123456789abcdef" not in line
    assert "salt12" not in line
    assert "70617373" not in line
    assert "id=1&u=me&t=***&s=***&v=1.16.1" in line


def test_logs_hide_logins_in_tracebacks():
    try:
        raise requests.exceptions.ConnectionError(
            "Max retries exceeded with url: /rest/ping?u=me&t=deadbeefdeadbeef&s=pepper"
        )
    except requests.exceptions.ConnectionError:
        line = formatted("login check failed", exc_info=__import__("sys").exc_info())

    assert "ConnectionError" in line
    assert "deadbeefdeadbeef" not in line
    assert "pepper" not in line


def test_logs_hide_bot_tokens():
    other_token = "987654321:BBanother-bots-token-in-a-url_0123456"
    line = formatted(
        f"POST https://api.telegram.org/bot{main.BOT_TOKEN}/sendAudio failed;"
        f" GET https://api.telegram.org/bot{other_token}/getMe"
    )

    assert main.BOT_TOKEN not in line
    assert main.BOT_TOKEN.split(":")[1] not in line
    assert other_token not in line
    assert "/bot<bot token>/getMe" in line


def test_logs_hide_the_webhook_secret():
    line = formatted(
        "GET https://api.telegram.org/bot0/setWebhook?url=https%3A%2F%2Fbot.example%2Fwebhook"
        f"&secret_token={main.WEBHOOK_SECRET} failed; and secret_token=someone-elses"
        f" and the bare value {main.WEBHOOK_SECRET}"
    )

    assert main.WEBHOOK_SECRET not in line
    assert "someone-elses" not in line
    assert "&secret_token=***" in line


@pytest.mark.parametrize("password", ["hunter2", "p@ss", "it's-mine", 'say"hi', "a,b;c"])
def test_logs_hide_passwords_in_server_urls(password):
    line = formatted(f"Testing http://me:{password}@music.example:4533/rest and https://tok@host/x")

    assert password not in line
    assert "tok@" not in line
    assert "http://***@music.example:4533/rest" in line


def test_logs_hide_url_encoded_logins():
    once = "%3Fu%3Dme%26t%3D0123456789abcdef%26s%3Dsalt12%26v%3D1.16.1"
    twice = "%253Fu%253Dme%2526t%253Dfedcba9876543210%2526s%253Dpepper"
    line = formatted(f"302 to https://sso.example/?rd=https%3A%2F%2Fmusic%2Frest%2Fping{once} then {twice}")

    for secret in ("0123456789abcdef", "salt12", "fedcba9876543210", "pepper"):
        assert secret not in line
    assert "%26t%3D***%26s%3D***%26v%3D1.16.1" in line


def test_everything_the_bot_logs_is_redacted(capsys):
    assert main._log_handler in logging.getLogger().handlers

    logging.getLogger("subsonicbot").error("GET http://me:pw@host/rest/ping?u=me&t=abcdef&s=xyz")
    logging.getLogger("werkzeug").error(f"POST /{main.BOT_TOKEN} HTTP/1.1 404")

    out = capsys.readouterr().out
    assert "/rest/ping?u=me&t=***&s=***" in out
    assert "pw@" not in out
    assert main.BOT_TOKEN not in out


def test_the_webhook_does_not_log_what_users_send(client, processed, caplog):
    caplog.set_level(logging.DEBUG)

    post(client, message_update(ALLOWED, text="my-navidrome-password"))

    assert processed
    assert "my-navidrome-password" not in caplog.text
    assert main.WEBHOOK_SECRET not in caplog.text


@pytest.fixture
def chat(monkeypatch):
    """What the bot sends; Telegram is never called."""
    sent = []

    def send_message(chat_id, text, **kwargs):
        sent.append(text)
        return SimpleNamespace(message_id=len(sent))

    monkeypatch.setattr(main.bot, "send_message", send_message)
    monkeypatch.setattr(main.bot, "reply_to", lambda message, text, **kwargs: send_message(message.chat.id, text))
    monkeypatch.setattr(main.bot, "delete_message", lambda *args, **kwargs: True)
    return sent


@pytest.fixture
def next_steps(monkeypatch):
    """The handlers the bot waits to hand the next message to."""
    steps = []
    monkeypatch.setattr(main.bot, "register_next_step_handler", lambda message, step, *args: steps.append(step))
    return steps


def test_login_refuses_a_url_with_a_login_in_it(chat, next_steps, caplog, monkeypatch):
    caplog.set_level(logging.DEBUG)
    deleted = []
    monkeypatch.setattr(main.bot, "delete_message", lambda chat_id, message_id: deleted.append(message_id))
    message = types.Message.de_json(message_update(ALLOWED, text="http://me:p@ss@music.example:4533")["message"])

    main.process_url(message)

    assert next_steps == []
    assert "without a username or password" in chat[-1]
    assert deleted == [message.message_id]  # it holds a password
    assert "p@ss" not in caplog.text and "ss@music" not in caplog.text


def test_login_goes_on_to_the_username_after_a_plain_url(chat, next_steps):
    message = types.Message.de_json(message_update(ALLOWED, text="https://music.example:4533/")["message"])

    main.process_url(message)

    assert next_steps == [main.process_username]


def test_account_shows_no_login_saved_in_the_url(chat):
    with sqlite3.connect(main.DATABASE_PATH) as conn:
        conn.execute(
            "INSERT OR REPLACE INTO users (user_id, server_url, username, password) VALUES (?, ?, ?, ?)",
            (ALLOWED, "http://me:old-secret@music.example:4533", "me", "pw"),
        )
    try:
        main.account_cmd(types.Message.de_json(message_update(ALLOWED, text="/account")["message"]))
    finally:
        with sqlite3.connect(main.DATABASE_PATH) as conn:
            conn.execute("DELETE FROM users WHERE user_id = ?", (ALLOWED,))

    assert "http://music.example:4533" in chat[-1]
    assert "old-secret" not in chat[-1]


def test_a_failed_login_check_does_not_show_the_login(monkeypatch, chat):
    def unreachable(url, **kwargs):
        # requests puts the request URL, login included, into the error.
        raise requests.exceptions.ConnectionError(f"Max retries exceeded with url: {url}")

    monkeypatch.setattr(main.requests, "get", unreachable)
    message = types.Message.de_json(message_update(ALLOWED, text="secret-pass")["message"])

    main.process_password(message, "http://music.internal:4533", "me")

    testing, result = chat
    assert "Testing connection" in testing
    assert "Could not reach the server (ConnectionError)" in result
    assert "t=" not in result and "s=" not in result
    assert "music.internal" not in result


@pytest.fixture
def logged_in():
    """The allowed user's saved login; removed again, with what the test cached."""
    with sqlite3.connect(main.DATABASE_PATH) as conn:
        conn.execute(
            "INSERT OR REPLACE INTO users (user_id, server_url, username, password) VALUES (?, ?, ?, ?)",
            (ALLOWED, "http://music.internal:4533", "me", "pw"),
        )
    yield
    with sqlite3.connect(main.DATABASE_PATH) as conn:
        conn.execute("DELETE FROM users WHERE user_id = ?", (ALLOWED,))
        conn.execute("DELETE FROM file_cache")


def test_fetching_a_track_logs_no_login(monkeypatch, caplog, logged_in):
    caplog.set_level(logging.DEBUG)

    def subsonic(url, **kwargs):
        if "/getSong" in url:
            song = {"title": "Song", "artist": "Artist", "duration": 3, "coverArt": "cover-1"}
            return SimpleNamespace(status_code=200, json=lambda: {"subsonic-response": {"song": song}})
        return SimpleNamespace(status_code=200, content=b"\xff\xd8 not really an image", text="")

    monkeypatch.setattr(main.requests, "get", subsonic)
    monkeypatch.setattr(
        main.bot,
        "send_audio",
        lambda **kwargs: SimpleNamespace(message_id=9, audio=SimpleNamespace(file_id="file-1")),
    )
    monkeypatch.setattr(main.bot, "delete_message", lambda **kwargs: True)
    edits = []
    monkeypatch.setattr(main.bot, "edit_message_media", lambda **kwargs: edits.append(kwargs) or True)

    main.process_chosen_track(ALLOWED, f"track-{uuid.uuid4().hex}", "inline-1")

    assert edits  # the track was really fetched and sent
    assert "getSong" in caplog.text
    assert not re.search(r"[?&](t|s|p)=", caplog.text)
