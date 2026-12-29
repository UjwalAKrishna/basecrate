"""Write the browsable page. It loads its data through script tags, so it opens from disk."""

from __future__ import annotations

import json
import os
import sqlite3
from importlib.resources import files
from pathlib import Path
from typing import Any

from basecrate import __version__, store


def text_of(value: Any) -> str:
    if value is None:
        return ""
    return value if isinstance(value, str) else store.dump(value)


def _write(path: Path, text: str) -> None:
    partial = path.with_name(path.name + ".part")
    partial.write_text(text, encoding="utf-8", newline="\n")
    os.replace(partial, path)


def write_site(connection: sqlite3.Connection, directory: Path) -> None:
    data = directory / "browse" / "data"
    data.mkdir(parents=True, exist_ok=True)
    assets = files("basecrate") / "web"
    _write(directory / "index.html", (assets / "index.html").read_text("utf-8"))
    for name in ("app.js", "style.css"):
        _write(directory / "browse" / name, (assets / name).read_text("utf-8"))

    meta = store.read_meta(connection)
    tables = []
    names: dict[str, tuple[str, str]] = {}
    rows = connection.execute(
        "SELECT id, name, description, primary_field_id FROM _tables ORDER BY position"
    ).fetchall()
    for table_id, name, description, primary in rows:
        fields = connection.execute(
            "SELECT id, name, type, description, options FROM _fields WHERE table_id = ? ORDER BY position",
            (table_id,),
        ).fetchall()
        count = 0
        for record_id, cells in connection.execute(
            "SELECT id, fields FROM _records WHERE table_id = ?", (table_id,)
        ):
            count += 1
            names[record_id] = (table_id, text_of(json.loads(cells).get(primary)))
        tables.append(
            {
                "id": table_id,
                "name": name,
                "description": description,
                "primary": primary,
                "records": count,
                "fields": [
                    {
                        "id": f[0],
                        "name": f[1],
                        "type": f[2],
                        "description": f[3],
                        "options": json.loads(f[4]) if f[4] else None,
                    }
                    for f in fields
                ],
            }
        )

    current = {"schema.js"}
    for table in tables:
        table_id = table["id"]
        records = [
            [record_id, created, json.loads(cells)]
            for record_id, created, cells in connection.execute(
                "SELECT id, created_time, fields FROM _records WHERE table_id = ? ORDER BY created_time, id",
                (table_id,),
            )
        ]
        links = {
            row[0]: names[row[0]]
            for row in connection.execute(
                "SELECT DISTINCT target_record_id FROM _links WHERE table_id = ?", (table_id,)
            )
            if row[0] in names
        }
        paths = dict(
            connection.execute(
                "SELECT DISTINCT f.attachment_id, f.path FROM _files f "
                "JOIN _attachments a USING (attachment_id) WHERE a.table_id = ?",
                (table_id,),
            )
        )
        payload = {"id": table_id, "records": records, "links": links, "files": paths}
        _write(data / f"{table_id}.js", f"basecrate.table({store.dump(payload)});\n")
        current.add(f"{table_id}.js")

    schema = {
        "base": {"id": meta["base_id"], "name": meta["base_name"]},
        "pulledAt": meta["pulled_at"],
        "version": __version__,
        "tables": tables,
    }
    _write(data / "schema.js", f"basecrate.schema({store.dump(schema)});\n")
    for old in data.glob("*.js"):
        if old.name not in current:
            old.unlink()
