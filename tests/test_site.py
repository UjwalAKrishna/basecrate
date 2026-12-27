from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
from conftest import BASE
from fake_api import FakeApi

from basecrate.archive import pull
from basecrate.client import Client


def load(path: Path) -> Any:
    match = re.fullmatch(r"basecrate\.\w+\((.*)\);\n", path.read_text("utf-8"), re.DOTALL)
    assert match
    return json.loads(match[1])


@pytest.fixture
def home(client: Client, tmp_path: Path) -> Path:
    pull(client, (BASE, "Studio projects"), tmp_path)
    return tmp_path


def test_schema_file(home: Path) -> None:
    schema = load(home / "browse/data/schema.js")
    assert schema["base"] == {"id": BASE, "name": "Studio projects"}
    assert [(t["name"], t["records"]) for t in schema["tables"]] == [
        ("Clients", 4),
        ("Projects", 5),
        ("Tasks", 240),
    ]


def test_table_file_resolves_links_and_files(home: Path) -> None:
    data = load(home / "browse/data/tblProjects000002.js")
    assert data["links"]["recClient00000000"] == ["tblClients0000001", "Harbour Trust"]
    assert len(data["files"]) == 4
    for path in data["files"].values():
        assert (home / path).is_file()


def test_page_loads_nothing_from_the_network(home: Path, api: FakeApi) -> None:
    page = (home / "index.html").read_text("utf-8")
    assert "Content-Security-Policy" in page
    for path in [home / "index.html", *(home / "browse").rglob("*.*")]:
        text = path.read_text("utf-8")
        assert not re.search(r"""(src|href|url\()\s*=?\s*["']?https?://""", text), path
        assert "innerHTML" not in text
