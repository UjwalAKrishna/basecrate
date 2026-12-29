from __future__ import annotations

import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "examples"))

from fake_api import FakeApi

from basecrate import client as client_module
from basecrate.client import Client

PORT = 19041
TOKEN = "patSecret.0123456789abcdef"
BASE = "appStudio00000001"


@pytest.fixture
def api() -> Iterator[FakeApi]:
    server = FakeApi(PORT, TOKEN).start()
    yield server
    server.stop()


@pytest.fixture
def waits() -> list[float]:
    """The waits the client asked for, which the tests do not sit through."""
    return []


@pytest.fixture
def client(api: FakeApi, waits: list[float], monkeypatch: pytest.MonkeyPatch) -> Client:
    monkeypatch.setattr(client_module, "MIN_INTERVAL", 0)
    return Client(TOKEN, api.url, sleep=waits.append)
