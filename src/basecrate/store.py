"""The SQLite side of an archive."""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from basecrate.client import BasecrateError

FORMAT = "1"
ID = re.compile(r"[A-Za-z0-9_-]{1,64}")

SCHEMA = """
CREATE TABLE _meta (key TEXT PRIMARY KEY, value TEXT NOT NULL) WITHOUT ROWID;
CREATE TABLE _tables (
  id TEXT PRIMARY KEY, position INTEGER NOT NULL, name TEXT NOT NULL, view_name TEXT NOT NULL,
  description TEXT, primary_field_id TEXT
);
CREATE TABLE _fields (
  id TEXT PRIMARY KEY, table_id TEXT NOT NULL, position INTEGER NOT NULL, name TEXT NOT NULL,
  column_name TEXT NOT NULL, type TEXT NOT NULL, description TEXT, options TEXT
);
CREATE TABLE _views (
  id TEXT PRIMARY KEY, table_id TEXT NOT NULL, position INTEGER NOT NULL, name TEXT NOT NULL,
  type TEXT NOT NULL
);
CREATE TABLE _records (
  id TEXT NOT NULL, table_id TEXT NOT NULL, created_time TEXT, fields TEXT NOT NULL,
  changed_run INTEGER NOT NULL, PRIMARY KEY (table_id, id)
) WITHOUT ROWID;
CREATE TABLE _links (
  table_id TEXT NOT NULL, record_id TEXT NOT NULL, field_id TEXT NOT NULL,
  position INTEGER NOT NULL, target_record_id TEXT NOT NULL,
  PRIMARY KEY (table_id, record_id, field_id, position)
) WITHOUT ROWID;
CREATE INDEX _links_target ON _links (target_record_id);
CREATE TABLE _attachments (
  table_id TEXT NOT NULL, record_id TEXT NOT NULL, field_id TEXT NOT NULL,
  position INTEGER NOT NULL, attachment_id TEXT NOT NULL, filename TEXT NOT NULL,
  type TEXT, size INTEGER, PRIMARY KEY (table_id, record_id, field_id, position)
) WITHOUT ROWID;
CREATE TABLE _files (
  attachment_id TEXT PRIMARY KEY, path TEXT NOT NULL, size INTEGER NOT NULL, sha256 TEXT NOT NULL
) WITHOUT ROWID;
CREATE TABLE _removed_records (
  id TEXT NOT NULL, table_id TEXT NOT NULL, table_name TEXT NOT NULL, created_time TEXT,
  fields_by_name TEXT NOT NULL, removed_run INTEGER NOT NULL
);
CREATE TABLE _runs (
  id INTEGER PRIMARY KEY, started_at TEXT NOT NULL, finished_at TEXT, records INTEGER,
  added INTEGER, changed INTEGER, removed INTEGER, files_downloaded INTEGER, files_missing INTEGER
);
"""


def dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def check_id(value: Any) -> str:
    """Ids become file names and JSON paths, so anything unexpected is refused."""
    if not isinstance(value, str) or not ID.fullmatch(value):
        raise BasecrateError(f"The API sent an id of an unexpected form: {value!r:.80}")
    return value


def unique_name(name: str, taken: set[str]) -> str:
    """SQLite names ignore case, base names do not."""
    clean = name.replace("\0", "").strip() or "unnamed"
    candidate, number = clean, 2
    while candidate.lower() in taken:
        candidate, number = f"{clean}_{number}", number + 1
    taken.add(candidate.lower())
    return candidate


def table_view_name(name: str, taken: set[str]) -> str:
    # Names starting with sqlite_ are reserved, and the archive's own tables start with "_".
    if name.lower().startswith("sqlite_") or name.startswith("_"):
        name = f"table{name}" if name.startswith("_") else f"table_{name}"
    return unique_name(name, taken)


@contextmanager
def open_database(path: Path, *, write: bool = False) -> Iterator[sqlite3.Connection]:
    """Open an archive database and check that it is one."""
    uri = path.resolve().as_uri() + ("?mode=rw" if write else "?mode=ro")
    try:
        connection = sqlite3.connect(uri, uri=True, isolation_level=None)
    except sqlite3.Error as error:
        raise BasecrateError(f"Cannot open {path}: {error}") from None
    try:
        try:
            found = read_meta(connection).get("format")
        except sqlite3.DatabaseError:
            raise BasecrateError(f"{path} is not a basecrate archive.") from None
        if found != FORMAT:
            raise BasecrateError(
                f"{path} has archive format {found}; this version of basecrate reads format {FORMAT}."
            )
        yield connection
    finally:
        connection.close()


def create_database(path: Path, base_id: str) -> None:
    connection = sqlite3.connect(path, isolation_level=None)
    try:
        connection.executescript(SCHEMA)
        write_meta(connection, {"format": FORMAT, "base_id": base_id})
    finally:
        connection.close()


def copy_database(source: Path, target: Path) -> None:
    with open_database(source) as old:
        new = sqlite3.connect(target)
        try:
            old.backup(new)
        finally:
            new.close()


def read_meta(connection: sqlite3.Connection) -> dict[str, str]:
    return dict(connection.execute("SELECT key, value FROM _meta"))


def write_meta(connection: sqlite3.Connection, values: dict[str, str]) -> None:
    connection.executemany("INSERT OR REPLACE INTO _meta VALUES (?, ?)", values.items())


def table_ids(connection: sqlite3.Connection) -> list[str]:
    return [row[0] for row in connection.execute("SELECT id FROM _tables ORDER BY position")]


def derived_fields(connection: sqlite3.Connection, table_id: str) -> dict[str, str]:
    """The fields of a table that also fill _links or _attachments."""
    return dict(
        connection.execute(
            "SELECT id, type FROM _fields WHERE table_id = ? "
            "AND type IN ('multipleRecordLinks', 'multipleAttachments')",
            (table_id,),
        )
    )


def write_schema(connection: sqlite3.Connection, tables: list[dict[str, Any]]) -> None:
    """Replace the schema rows and rebuild one SQL view per table."""
    for (name,) in connection.execute("SELECT view_name FROM _tables").fetchall():
        connection.execute(f"DROP VIEW IF EXISTS {quote(name)}")
    for name in ("_tables", "_fields", "_views"):
        connection.execute(f"DELETE FROM {name}")

    view_names: set[str] = set()
    for position, table in enumerate(tables):
        table_id = check_id(table["id"])
        view_name = table_view_name(str(table.get("name", "")), view_names)
        connection.execute(
            "INSERT INTO _tables VALUES (?, ?, ?, ?, ?, ?)",
            (
                table_id,
                position,
                str(table.get("name", "")),
                view_name,
                table.get("description"),
                table.get("primaryFieldId"),
            ),
        )
        columns = ["id AS record_id", "created_time"]
        taken = {"record_id", "created_time"}
        for order, column in enumerate(table.get("fields", [])):
            field_id = check_id(column["id"])
            kind = str(column.get("type", "unknown"))
            column_name = unique_name(str(column.get("name", "")), taken)
            options = column.get("options")
            connection.execute(
                "INSERT INTO _fields VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    field_id,
                    table_id,
                    order,
                    str(column.get("name", "")),
                    column_name,
                    kind,
                    column.get("description"),
                    None if options is None else dump(options),
                ),
            )
            value = f"json_extract(fields, '$.\"{field_id}\"')"
            if kind == "checkbox":  # an unchecked box is left out of the API response
                value = f"coalesce({value}, 0)"
            columns.append(f"{value} AS {quote(column_name)}")
        for order, view in enumerate(table.get("views", [])):
            connection.execute(
                "INSERT INTO _views VALUES (?, ?, ?, ?, ?)",
                (check_id(view["id"]), table_id, order, str(view.get("name", "")), str(view.get("type", ""))),
            )
        connection.execute(
            f"CREATE VIEW {quote(view_name)} AS SELECT {', '.join(columns)} "
            f"FROM _records WHERE table_id = '{table_id}'"
        )


def linked_ids(value: Any) -> list[str]:
    """Linked cells are documented as a list of ids or a list of objects with an id."""
    if not isinstance(value, list):
        return []
    ids = [item.get("id") if isinstance(item, dict) else item for item in value]
    return [item for item in ids if isinstance(item, str)]


def is_attachment(value: Any) -> bool:
    return isinstance(value, dict) and "url" in value and "filename" in value and "id" in value


def strip_expiring(value: Any) -> Any:
    """Drop the URLs of attachments. They stop working, and differ on every request."""
    if isinstance(value, list):
        return [strip_expiring(item) for item in value]
    if isinstance(value, dict):
        hidden = ("url", "thumbnails") if is_attachment(value) else ()
        return {key: strip_expiring(item) for key, item in value.items() if key not in hidden}
    return value


def write_record(
    connection: sqlite3.Connection, table_id: str, record: dict[str, Any], fields: str, run: int
) -> None:
    connection.execute(
        "INSERT OR REPLACE INTO _records VALUES (?, ?, ?, ?, ?)",
        (record["id"], table_id, record.get("createdTime"), fields, run),
    )


def write_derived(
    connection: sqlite3.Connection,
    table_id: str,
    record_id: str,
    fields: dict[str, Any],
    kinds: dict[str, str],
) -> None:
    """Refill the _links and _attachments rows of one record."""
    for table in ("_links", "_attachments"):
        connection.execute(f"DELETE FROM {table} WHERE table_id = ? AND record_id = ?", (table_id, record_id))
    for field_id, kind in kinds.items():
        value = fields.get(field_id)
        if kind == "multipleRecordLinks":
            connection.executemany(
                "INSERT INTO _links VALUES (?, ?, ?, ?, ?)",
                ((table_id, record_id, field_id, i, target) for i, target in enumerate(linked_ids(value))),
            )
        elif isinstance(value, list):
            connection.executemany(
                "INSERT INTO _attachments VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    (
                        table_id,
                        record_id,
                        field_id,
                        i,
                        check_id(item.get("id")),
                        str(item.get("filename", "")),
                        item.get("type"),
                        item.get("size"),
                    )
                    for i, item in enumerate(value)
                    if isinstance(item, dict)
                ),
            )


def field_names(connection: sqlite3.Connection) -> dict[str, str]:
    return dict(connection.execute("SELECT id, name FROM _fields"))


def remove_records(
    connection: sqlite3.Connection,
    table: tuple[str, str],
    record_ids: Iterable[str],
    names: dict[str, str],
    run: int,
) -> None:
    """Move records out of the live tables. `table` is (id, name), `names` maps field ids to names."""
    table_id, table_name = table
    for record_id in record_ids:
        key = (table_id, record_id)
        created, fields = connection.execute(
            "SELECT created_time, fields FROM _records WHERE table_id = ? AND id = ?", key
        ).fetchone()
        named = {names.get(k, k): v for k, v in json.loads(fields).items()}
        connection.execute(
            "INSERT INTO _removed_records VALUES (?, ?, ?, ?, ?, ?)",
            (record_id, table_id, table_name, created, dump(named), run),
        )
        connection.execute("DELETE FROM _records WHERE table_id = ? AND id = ?", key)
        connection.execute("DELETE FROM _links WHERE table_id = ? AND record_id = ?", key)
        connection.execute("DELETE FROM _attachments WHERE table_id = ? AND record_id = ?", key)
