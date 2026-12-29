from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from conftest import BASE, TOKEN
from fake_api import FakeApi, Fault, attachment, edit_sample

from basecrate import archive, store
from basecrate.archive import PullResult, pull, safe_filename
from basecrate.client import ApiError, BasecrateError, Client

STUDIO = (BASE, "Studio projects")


@pytest.fixture
def home(tmp_path: Path) -> Path:
    return tmp_path / BASE


@pytest.fixture
def pulled(client: Client, home: Path) -> PullResult:
    return pull(client, STUDIO, home)


def query(home: Path, sql: str, *args: Any) -> list[Any]:
    connection = sqlite3.connect(home / "archive.db")
    try:
        return connection.execute(sql, args).fetchall()
    finally:
        connection.close()


def table(api: FakeApi, name: str) -> dict[str, Any]:
    return next(t for t in api.bases[BASE]["tables"] if t["name"] == name)


def counts(result: PullResult) -> dict[str, tuple[int, int, int, int]]:
    return {t.name: (t.records, t.added, t.changed, t.removed) for t in result.tables}


def test_first_pull_reads_everything(api: FakeApi, pulled: PullResult, home: Path) -> None:
    assert counts(pulled) == {"Clients": (4, 4, 0, 0), "Projects": (5, 5, 0, 0), "Tasks": (240, 240, 0, 0)}
    assert pulled.files_downloaded == 4
    assert query(home, 'SELECT "Name", "Email", "Active" FROM Clients WHERE "Name" LIKE ?', "North%") == [
        ("Northline Rail", "press@northline.example", 0)
    ]
    assert query(home, "SELECT count(*) FROM Tasks") == [(240,)]
    assert query(home, 'SELECT "Budget" FROM Projects ORDER BY "Budget" DESC LIMIT 1') == [(24000,)]


def test_linked_records_can_be_joined(pulled: PullResult, home: Path) -> None:
    rows = query(
        home,
        'SELECT c."Name", p."Name" FROM Projects p JOIN _links l ON l.record_id = p.record_id '
        "JOIN Clients c ON c.record_id = l.target_record_id ORDER BY p.record_id LIMIT 2",
    )
    assert rows == [("Harbour Trust", "Harbour signage"), ("Orchard Foods", "Orchard packaging")]


def test_linked_records_as_objects(api: FakeApi, client: Client, home: Path) -> None:
    for record in table(api, "Tasks")["records"]:
        cells = record["fields"]
        cells["fldTaskProject002"] = [{"id": target} for target in cells["fldTaskProject002"]]
    pull(client, STUDIO, home)
    assert query(home, "SELECT count(*) FROM _links WHERE table_id = 'tblTasks000000003'") == [(240,)]


def test_attachments_are_saved_with_their_hash(api: FakeApi, pulled: PullResult, home: Path) -> None:
    rows = query(home, "SELECT attachment_id, path, size, sha256 FROM _files")
    assert len(rows) == 4
    for attachment_id, path, size, digest in rows:
        data = (home / path).read_bytes()
        assert data == api.files[attachment_id]
        assert (size, digest) == (len(data), hashlib.sha256(data).hexdigest())


def test_nothing_in_the_archive_expires_or_is_secret(api: FakeApi, pulled: PullResult, home: Path) -> None:
    files = [p for p in home.rglob("*") if p.is_file()]
    assert len(files) > 8
    for path in files:
        data = path.read_bytes()
        assert TOKEN.encode() not in data
        assert api.url.encode() not in data


def test_an_unchanged_base_writes_no_records(
    api: FakeApi, client: Client, pulled: PullResult, home: Path
) -> None:
    api.requests.clear()
    again = pull(client, STUDIO, home)
    assert all(t.added == t.changed == t.removed == 0 for t in again.tables)
    assert again.files_downloaded == 0
    assert api.paths("/files/") == []
    assert query(home, "SELECT DISTINCT changed_run FROM _records") == [(1,)]


def test_a_later_pull_writes_only_changes(
    api: FakeApi, client: Client, pulled: PullResult, home: Path
) -> None:
    edit_sample(api.bases)
    api.requests.clear()
    again = pull(client, STUDIO, home)
    assert counts(again) == {"Clients": (4, 0, 1, 0), "Projects": (5, 0, 1, 0), "Tasks": (240, 1, 0, 1)}
    assert again.files_downloaded == len(api.paths("/files/")) == 1
    assert query(home, 'SELECT "City" FROM Clients LIMIT 2') == [("Porto",), (None,)]
    assert query(home, "SELECT count(*) FROM _records WHERE changed_run = 2") == [(3,)]
    assert query(home, "SELECT added, changed, removed FROM _runs ORDER BY id") == [(249, 0, 0), (1, 2, 1)]
    with store.open_database(home / "previous.db") as previous:
        assert previous.execute("SELECT count(*) FROM Tasks").fetchone() == (240,)


def test_removed_records_and_files_are_kept(
    api: FakeApi, client: Client, pulled: PullResult, home: Path
) -> None:
    del table(api, "Projects")["records"][1]
    pull(client, STUDIO, home)
    pull(client, STUDIO, home)
    [(name, cells, run)] = query(home, "SELECT table_name, fields_by_name, removed_run FROM _removed_records")
    assert (name, run) == ("Projects", 2)
    assert json.loads(cells)["Name"] == "Orchard packaging"
    assert (home / "attachments/attOrchard0000002/label.png").is_file()
    assert query(home, "SELECT count(*) FROM _attachments WHERE attachment_id = 'attOrchard0000002'") == [
        (0,)
    ]


def test_removed_and_renamed_tables(api: FakeApi, client: Client, pulled: PullResult, home: Path) -> None:
    api.bases[BASE]["tables"].pop(0)
    table(api, "Projects")["name"] = "Jobs"
    result = pull(client, STUDIO, home)
    assert result.removed_tables == ["Clients"]
    names = {row[0] for row in query(home, "SELECT name FROM sqlite_master WHERE type = 'view'")}
    assert names == {"Jobs", "Tasks"}
    kept = query(home, "SELECT fields_by_name FROM _removed_records WHERE table_name = 'Clients'")
    assert "Harbour Trust" in {json.loads(row[0])["Name"] for row in kept}
    assert not (home / "browse/data/tblClients0000001.js").exists()
    assert query(home, "SELECT removed FROM _runs WHERE id = 2") == [(4,)]


def test_awkward_names(api: FakeApi, client: Client, home: Path) -> None:
    tables = api.bases[BASE]["tables"]
    tables[0]["name"], tables[1]["name"], tables[2]["name"] = "_records", "sqlite_x", 'It\'s "all"'
    fields = tables[0]["fields"]
    fields[0]["name"], fields[1]["name"], fields[3]["name"] = "Record_ID", 'a"b', 'A"B'
    pull(client, STUDIO, home)
    assert query(home, 'SELECT "Record_ID_2", "a""b", "A""B_2" FROM table_records LIMIT 1') == [
        ("Harbour Trust", "ops@harbour.example", 1)
    ]
    assert query(home, "SELECT count(*) FROM table_sqlite_x") == [(5,)]
    assert query(home, 'SELECT count(*) FROM "It\'s ""all"""') == [(240,)]
    pull(client, STUDIO, home)


def test_expired_links_are_renewed(api: FakeApi, client: Client, home: Path) -> None:
    listing = client.records

    def slow(base_id: str, table_id: str) -> list[dict[str, Any]]:
        records = listing(base_id, table_id)
        api.dead_links = api.links  # as if two hours had passed
        return records

    client.records = slow  # type: ignore[method-assign]
    result = pull(client, STUDIO, home)
    assert result.files_downloaded == 4
    assert result.files_missing == []
    renewed = api.paths("/tblProjects000002/rec")
    assert len(renewed) == 4


def test_old_links_are_renewed_without_trying_them(
    api: FakeApi, client: Client, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(archive, "LINK_AGE", -1)
    assert pull(client, STUDIO, home).files_downloaded == 4
    assert len(api.paths("/files/")) == 4
    assert len(api.paths("/tblProjects000002/rec")) == 4


def test_a_missing_file_is_reported_and_retried(api: FakeApi, client: Client, home: Path) -> None:
    lost = api.files.pop("attBrief000000003")
    result = pull(client, STUDIO, home)
    assert result.files_downloaded == 3
    [missing] = result.files_missing
    assert (missing.filename, missing.table, missing.reason) == ("brief.txt", "Projects", "HTTP 404")
    api.files["attBrief000000003"] = lost
    again = pull(client, STUDIO, home)
    assert (again.files_downloaded, again.files_missing) == (1, [])


def test_a_deleted_local_file_is_downloaded_again(client: Client, pulled: PullResult, home: Path) -> None:
    (home / "attachments/attBrief000000003/brief.txt").unlink()
    assert pull(client, STUDIO, home).files_downloaded == 1


def test_no_attachments_can_be_completed_later(api: FakeApi, client: Client, home: Path) -> None:
    result = pull(client, STUDIO, home, attachments=False)
    assert (result.files_downloaded, result.files_missing) == (0, [])
    assert api.paths("/files/") == []
    assert query(home, "SELECT count(*) FROM _attachments") == [(4,)]
    assert pull(client, STUDIO, home).files_downloaded == 4


def test_a_failed_pull_leaves_the_archive_alone(
    api: FakeApi, client: Client, pulled: PullResult, home: Path
) -> None:
    before = (home / "archive.db").read_bytes()
    edit_sample(api.bases)
    api.faults = [Fault("/tblTasks000000003", 403)]
    with pytest.raises(ApiError):
        pull(client, STUDIO, home)
    assert (home / "archive.db").read_bytes() == before
    assert not (home / "previous.db").exists()
    assert not (home / "archive.db.partial").exists()
    # The new file was already fetched, so the next pull uses it.
    api.requests.clear()
    pull(client, STUDIO, home)
    assert api.paths("/files/") == []
    assert (home / "attachments/attInvoice0000005/invoice-2031.txt").is_file()
    assert query(home, "SELECT count(*) FROM _files") == [(5,)]


def test_a_swap_that_was_cut_short_is_repaired(client: Client, pulled: PullResult, home: Path) -> None:
    (home / "archive.db").rename(home / "previous.db")
    again = pull(client, STUDIO, home)
    assert counts(again)["Tasks"] == (240, 0, 0, 0)
    assert query(home, "SELECT count(*) FROM _runs") == [(2,)]


def test_two_pulls_cannot_share_an_archive(client: Client, home: Path) -> None:
    home.mkdir()
    with archive._locked(home), pytest.raises(BasecrateError, match="Another pull"):
        pull(client, STUDIO, home)
    pull(client, STUDIO, home)


def test_an_archive_belongs_to_one_base(client: Client, pulled: PullResult, home: Path) -> None:
    with pytest.raises(BasecrateError, match="holds the base"):
        pull(client, ("appOther", "Other"), home)


def test_a_foreign_database_is_not_overwritten(client: Client, home: Path) -> None:
    home.mkdir()
    (home / "archive.db").write_text("something else, long enough to be read as a header" * 20)
    with pytest.raises(BasecrateError, match="not a basecrate archive"):
        pull(client, STUDIO, home)
    assert (home / "archive.db").read_text().startswith("something else")


def test_hostile_ids_and_names_stay_inside_the_archive(api: FakeApi, client: Client, home: Path) -> None:
    files = table(api, "Projects")["records"][0]["fields"]["fldProjFiles00005"]
    files[1]["filename"] = "..\\../../evil.txt"
    pull(client, STUDIO, home)
    [(path,)] = query(home, "SELECT path FROM _files WHERE attachment_id = 'attBrief000000003'")
    assert (home / path).resolve().is_relative_to((home / "attachments").resolve())
    files[1]["id"] = "../../../evil"
    with pytest.raises(BasecrateError, match="unexpected form"):
        pull(client, STUDIO, home)


def test_attachments_inside_lookups_keep_no_links(api: FakeApi, client: Client, home: Path) -> None:
    clients = table(api, "Clients")
    clients["fields"].append({"id": "fldLookup00000001", "name": "Files", "type": "multipleLookupValues"})
    item = {**attachment("attHarbour0000001", "harbour.png", "image/png"), "url": f"{api.url}/files/1/2/x"}
    clients["records"][0]["fields"]["fldLookup00000001"] = [item]
    pull(client, STUDIO, home)
    [(cells,)] = query(home, 'SELECT "Files" FROM Clients LIMIT 1')
    assert "harbour.png" in cells
    assert "url" not in cells


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("report.pdf", "report.pdf"),
        ("../../etc/passwd", "_.._etc_passwd"),
        ("CON", "_CON"),
        ("nul.txt", "_nul.txt"),
        ("a:b?.txt. ", "a_b_.txt"),
        ("", "file"),
        ("...", "file"),
    ],
)
def test_safe_filename(name: str, expected: str) -> None:
    assert safe_filename(name) == expected


def test_long_file_names_are_cut_by_bytes_and_keep_their_ending() -> None:
    name = safe_filename("é" * 300 + ".pdf")
    assert name.endswith("é.pdf")
    assert len(name.encode()) <= 100
