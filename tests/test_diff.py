from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest
from conftest import BASE
from fake_api import FakeApi, edit_sample

from basecrate.archive import pull
from basecrate.client import BasecrateError, Client
from basecrate.diff import diff, resolve

STUDIO = (BASE, "Studio projects")


def compare(client: Client, api: FakeApi, tmp_path: Path, edit: Any) -> dict[str, Any]:
    pull(client, STUDIO, tmp_path / "old")
    edit(api.bases[BASE]["tables"])
    pull(client, STUDIO, tmp_path / "new")
    return diff(*resolve(tmp_path / "old", tmp_path / "new"))


def test_diff_after_the_sample_edit(api: FakeApi, client: Client, tmp_path: Path) -> None:
    result = compare(client, api, tmp_path, lambda _: edit_sample(api.bases))
    assert result["schema"] == [
        {"change": "field-added", "table": "Clients", "field": "City", "from": None, "to": "singleLineText"}
    ]
    projects, tasks = result["records"]  # Clients has only the new field, which is a schema change
    [changed] = projects["changed"]
    assert changed["name"] == "Harbour signage"
    assert [(f["field"], f["from"]) for f in changed["fields"][:2]] == [
        ("Status", "Active"),
        ("Budget", 18500),
    ]
    assert changed["fields"][2]["field"] == "Files"
    assert [r["name"] for r in tasks["added"]] == ["Send invoice"]
    assert [r["name"] for r in tasks["removed"]] == ["Delivery 40"]
    assert result["summary"] == {"schema": 1, "added": 1, "removed": 1, "changed": 1}


def test_schema_changes(api: FakeApi, client: Client, tmp_path: Path) -> None:
    def edit(tables: list[dict[str, Any]]) -> None:
        clients, projects, tasks = tables
        clients["name"] = "Customers"
        del clients["fields"][1]
        projects["fields"][0]["name"] = "Title"
        projects["fields"][2]["options"]["choices"].pop()
        projects["fields"][3]["type"] = "number"
        extra = copy.deepcopy(tasks)
        extra.update(id="tblExtra000000004", name="Extra", fields=[], views=[], records=[])
        tables[2] = extra

    result = compare(client, api, tmp_path, edit)
    found = [(c["change"], c["table"], c["field"], c["from"], c["to"]) for c in result["schema"]]
    options = [c for c in found if c[0] == "field-options-changed"]
    assert [c[:3] for c in options] == [("field-options-changed", "Projects", "Status")]
    assert [c for c in found if c not in options] == [
        ("table-renamed", "Customers", None, "Clients", "Customers"),
        ("field-removed", "Customers", "Email", "email", None),
        ("field-renamed", "Projects", "Title", "Name", "Title"),
        ("field-type-changed", "Projects", "Budget", "currency", "number"),
        ("table-added", "Extra", None, None, None),
        ("table-removed", "Tasks", None, None, None),
    ]
    assert result["records"] == []


def test_one_archive_is_compared_with_its_previous_state(
    api: FakeApi, client: Client, tmp_path: Path
) -> None:
    pull(client, STUDIO, tmp_path)
    with pytest.raises(BasecrateError, match="only once"):
        resolve(tmp_path, None)
    edit_sample(api.bases)
    pull(client, STUDIO, tmp_path)
    assert diff(*resolve(tmp_path, None))["summary"]["added"] == 1
    assert diff(*resolve(tmp_path / "previous.db", tmp_path))["summary"]["added"] == 1
    pull(client, STUDIO, tmp_path)
    assert not any(diff(*resolve(tmp_path, None))["summary"].values())


def test_different_bases_are_not_compared(api: FakeApi, client: Client, tmp_path: Path) -> None:
    api.bases["appOther"] = copy.deepcopy(api.bases[BASE])
    pull(client, STUDIO, tmp_path / "a")
    pull(client, ("appOther", "Other"), tmp_path / "b")
    with pytest.raises(BasecrateError, match="different bases"):
        diff(*resolve(tmp_path / "a", tmp_path / "b"))


def test_paths_that_are_not_archives(tmp_path: Path) -> None:
    for older, newer in ((tmp_path, None), (tmp_path / "x", None), (tmp_path, tmp_path)):
        with pytest.raises(BasecrateError):
            resolve(older, newer)
