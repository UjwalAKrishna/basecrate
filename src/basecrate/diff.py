"""Compare two archives of the same base."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from basecrate import store
from basecrate.archive import DATABASE, PREVIOUS
from basecrate.client import BasecrateError
from basecrate.site import text_of

TableRow = tuple[str, str | None]
FieldRow = tuple[str, str, str, str | None]


def resolve(older: Path, newer: Path | None) -> tuple[Path, Path]:
    """An archive is a directory made by `pull`, or a database file from one."""
    if newer is None:
        if not older.is_dir():
            raise BasecrateError("Give two archives, or one archive directory.")
        if not (older / DATABASE).is_file():
            raise BasecrateError(f"{older} is not an archive: it has no {DATABASE}.")
        if not (older / PREVIOUS).is_file():
            raise BasecrateError(f"{older} has been pulled only once, so there is nothing to compare yet.")
        return older / PREVIOUS, older / DATABASE
    paths = []
    for path in (older, newer):
        file = path / DATABASE if path.is_dir() else path
        if not file.is_file():
            raise BasecrateError(f"{path} is not an archive.")
        paths.append(file)
    return paths[0], paths[1]


def diff(older: Path, newer: Path) -> dict[str, Any]:
    with store.open_database(older) as old, store.open_database(newer) as new:
        old_meta, new_meta = store.read_meta(old), store.read_meta(new)
        if old_meta["base_id"] != new_meta["base_id"]:
            raise BasecrateError(
                f"These are archives of different bases: {old_meta['base_id']} and {new_meta['base_id']}."
            )
        old_tables, new_tables = _tables(old), _tables(new)
        schema: list[dict[str, Any]] = []
        records: list[dict[str, Any]] = []
        for table_id, (name, _) in new_tables.items():
            if table_id not in old_tables:
                schema.append(_change("table-added", name))
                continue
            before = old_tables[table_id][0]
            if before != name:
                schema.append(_change("table-renamed", name, old=before, new=name))
            schema += _field_changes(name, _fields(old, table_id), _fields(new, table_id))
            entry = _record_changes(old, new, table_id, new_tables[table_id])
            if entry["added"] or entry["removed"] or entry["changed"]:
                records.append(entry)
        schema += [
            _change("table-removed", name) for t, (name, _) in old_tables.items() if t not in new_tables
        ]
    return {
        "version": 1,
        "base": {"id": new_meta["base_id"], "name": new_meta["base_name"]},
        "older": {"path": str(older), "pulled_at": old_meta["pulled_at"]},
        "newer": {"path": str(newer), "pulled_at": new_meta["pulled_at"]},
        "schema": schema,
        "records": records,
        "summary": {
            "schema": len(schema),
            "added": sum(len(t["added"]) for t in records),
            "removed": sum(len(t["removed"]) for t in records),
            "changed": sum(len(t["changed"]) for t in records),
        },
    }


def _tables(connection: sqlite3.Connection) -> dict[str, TableRow]:
    rows = connection.execute("SELECT id, name, primary_field_id FROM _tables ORDER BY position")
    return {row[0]: (row[1], row[2]) for row in rows}


def _fields(connection: sqlite3.Connection, table_id: str) -> dict[str, FieldRow]:
    rows = connection.execute(
        "SELECT id, name, type, options FROM _fields WHERE table_id = ? ORDER BY position", (table_id,)
    )
    return {row[0]: row for row in rows}


def _change(
    kind: str, table: str, field: str | None = None, old: str | None = None, new: str | None = None
) -> dict[str, Any]:
    return {"change": kind, "table": table, "field": field, "from": old, "to": new}


def _field_changes(table: str, old: dict[str, FieldRow], new: dict[str, FieldRow]) -> list[dict[str, Any]]:
    changes = []
    for field_id, (_, name, kind, options) in new.items():
        if field_id not in old:
            changes.append(_change("field-added", table, name, new=kind))
            continue
        _, old_name, old_kind, old_options = old[field_id]
        if old_name != name:
            changes.append(_change("field-renamed", table, name, old_name, name))
        if old_kind != kind:
            changes.append(_change("field-type-changed", table, name, old_kind, kind))
        elif old_options != options:
            changes.append(_change("field-options-changed", table, name, old_options, options))
    for field_id, (_, name, kind, _) in old.items():
        if field_id not in new:
            changes.append(_change("field-removed", table, name, old=kind))
    return changes


def _records(connection: sqlite3.Connection, table_id: str) -> dict[str, str]:
    return dict(connection.execute("SELECT id, fields FROM _records WHERE table_id = ?", (table_id,)))


def _record_changes(
    old: sqlite3.Connection, new: sqlite3.Connection, table_id: str, table: TableRow
) -> dict[str, Any]:
    name, primary = table
    before, after = _records(old, table_id), _records(new, table_id)
    # Adding or removing a field is one schema change, not a change to every record.
    old_fields, new_fields = _fields(old, table_id), _fields(new, table_id)
    shared = [field_id for field_id in new_fields if field_id in old_fields]

    def label(record_id: str, cells: str) -> dict[str, Any]:
        return {"id": record_id, "name": text_of(json.loads(cells).get(primary))}

    changed = []
    for record_id, cells in after.items():
        if record_id not in before or before[record_id] == cells:
            continue
        was, is_now = json.loads(before[record_id]), json.loads(cells)
        fields = [
            {
                "field_id": field_id,
                "field": new_fields[field_id][1],
                "from": was.get(field_id),
                "to": is_now.get(field_id),
            }
            for field_id in shared
            if was.get(field_id) != is_now.get(field_id)
        ]
        if fields:
            changed.append({**label(record_id, cells), "fields": fields})
    return {
        "table_id": table_id,
        "table": name,
        "added": [label(i, cells) for i, cells in after.items() if i not in before],
        "removed": [label(i, cells) for i, cells in before.items() if i not in after],
        "changed": changed,
    }
