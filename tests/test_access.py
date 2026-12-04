import json
import logging
import re
import sqlite3
from types import SimpleNamespace

import pytest
import requests
from telebot import types

import main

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


def test_the_webhook_is_registered_with_its_secret(monkeypatch):
    calls = []
    monkeypatch.setattr(main.bot, "remove_webhook", lambda: True)
    monkeypatch.setattr(main.bot, "set_webhook", lambda **kwargs: calls.append(kwargs) or True)

    main.register_webhook()

    assert calls == [{"url": "https://bot.example/webhook", "secret_token": main.WEBHOOK_SECRET}]


def test_the_webhook_secret_is_not_the_token():
    assert re.fullmatch(r"[A-Za-z0-9_-]{1,256}", main.WEBHOOK_SECRET)
    assert main.BOT_TOKEN not in main.WEBHOOK_SECRET
    assert main.BOT_TOKEN.split(":")[1] not in main.WEBHOOK_SECRET


def test_importing_the_bot_makes_no_network_calls(network_calls):
    # Telegram and GitHub are called from startup(), which only `python main.py` runs.
    assert network_calls == []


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


def test_logs_hide_the_bot_token():
    line = formatted(f"POST https://api.telegram.org/bot{main.BOT_TOKEN}/sendAudio failed")

    assert main.BOT_TOKEN not in line
    assert "<bot token>" in line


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
    monkeypatch.setattr(main.bot, "delete_message", lambda *args, **kwargs: True)
    return sent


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


def test_fetching_a_track_logs_no_login(monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    with sqlite3.connect(main.DATABASE_PATH) as conn:
        conn.execute(
            "INSERT OR REPLACE INTO users (user_id, server_url, username, password) VALUES (?, ?, ?, ?)",
            (ALLOWED, "http://music.internal:4533", "me", "pw"),
        )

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

    main.process_chosen_track(ALLOWED, "track-logging-test", "inline-1")

    assert edits  # the track was really fetched and sent
    assert "getSong" in caplog.text
    assert not re.search(r"[?&](t|s|p)=", caplog.text)
