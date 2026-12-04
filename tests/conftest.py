import atexit
import os
import shutil
import socket
import sys
import tempfile
from pathlib import Path

# The tests never reach the network; anything that tries is recorded and refused.
NETWORK_CALLS = []


def _refuse(kind):
    def refuse(*args, **kwargs):
        NETWORK_CALLS.append((kind, args[1] if kind == "connect" else args[0]))
        raise OSError("the tests make no network calls")

    return refuse


socket.getaddrinfo = _refuse("getaddrinfo")
socket.socket.connect = _refuse("connect")


# main.py reads its settings when imported, so they are set before any test imports it.
_DATA_DIR = tempfile.mkdtemp(prefix="subsonicbot-tests-")
atexit.register(shutil.rmtree, _DATA_DIR, ignore_errors=True)
os.environ.update(
    {
        "BOT_TOKEN": "123456789:AAtest-token-that-only-the-tests-use_x",
        "WEBHOOK_URL": "https://bot.example",
        "ALLOWED_USER_IDS": "42",
        "DATABASE_PATH": str(Path(_DATA_DIR) / "users.db"),
        "BOT_DEBUG": "true",
    }
)
os.environ.pop("WEBHOOK_SECRET", None)

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
