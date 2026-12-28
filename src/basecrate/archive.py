"""Pull a base into an archive directory."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import sys
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import IO, Any

from basecrate import store
from basecrate.client import CHUNK, ApiError, BasecrateError, Client, DownloadError
from basecrate.site import write_site

DATABASE = "archive.db"
PREVIOUS = "previous.db"
PARTIAL = "archive.db.partial"
LOCK = ".lock"
DOWNLOADS = 4
LINK_AGE = 90 * 60  # links are documented to work for two hours
NAME_LENGTH = 100
RESERVED = re.compile(r"(con|prn|aux|nul|com[0-9]|lpt[0-9])(\..*)?", re.IGNORECASE)


@dataclass
class TableResult:
    id: str
    name: str
    records: int = 0
    added: int = 0
    changed: int = 0
    removed: int = 0


@dataclass
class Missing:
    """An attachment that is in the base but not in the archive."""

    attachment_id: str
    filename: str
    table: str
    record_id: str
    reason: str


@dataclass
class PullResult:
    base_id: str
    base_name: str
    directory: str
    tables: list[TableResult] = field(default_factory=list)
    removed_tables: list[str] = field(default_factory=list)
    files_downloaded: int = 0
    bytes_downloaded: int = 0
    files_missing: list[Missing] = field(default_factory=list)


@dataclass
class _Wanted:
    """An attachment to download, and where to ask for a new link."""

    id: str
    filename: str
    url: str
    size: int | None
    record_id: str
    field_id: str


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def safe_filename(name: str) -> str:
    """A file name that is valid on Windows, macOS and Linux and stays inside its folder."""
    clean = re.sub(r'[\x00-\x1f\x7f<>:"/\\|?*]', "_", name).strip(" .")
    clean = clean.encode("utf-8", "replace").decode("utf-8") or "file"
    if RESERVED.fullmatch(clean):
        clean = f"_{clean}"
    stem, dot, suffix = clean.rpartition(".")
    if not dot or len(suffix) > 10:
        stem, suffix = clean, ""
    ending = f".{suffix}" if suffix else ""
    # The limit on most file systems is 255 bytes, and one character can take four.
    while len((stem + ending).encode()) > NAME_LENGTH:
        stem = stem[:-1]
    return stem.rstrip(" .") + ending or "file"


@contextmanager
def _locked(directory: Path) -> Iterator[None]:
    """Let one pull at a time write to an archive. The system drops the lock if the process dies."""
    with (directory / LOCK).open("a+b") as file:
        try:
            _lock(file)
        except OSError:
            raise BasecrateError(f"Another pull is writing to {directory}.") from None
        yield


if sys.platform == "win32":
    import msvcrt

    def _lock(file: IO[bytes]) -> None:
        file.seek(0)
        msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)

else:
    import fcntl

    def _lock(file: IO[bytes]) -> None:
        fcntl.flock(file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def pull(
    client: Client,
    base: tuple[str, str],
    directory: Path,
    *,
    attachments: bool = True,
    log: Callable[[str], None] = lambda message: None,
) -> PullResult:
    """Bring the archive in `directory` up to date with a base, given as (id, name).

    The work is done on a copy of the database, which replaces the archive only when the whole
    base has been read.
    """
    base_id, base_name = base
    directory.mkdir(parents=True, exist_ok=True)
    database, partial = directory / DATABASE, directory / PARTIAL
    with _locked(directory):
        partial.unlink(missing_ok=True)
        if not database.exists() and (directory / PREVIOUS).exists():
            # The last pull was killed between the two renames below.
            os.replace(directory / PREVIOUS, database)
        try:
            if database.exists():
                store.copy_database(database, partial)
            else:
                store.create_database(partial, base_id)
            with store.open_database(partial, write=True) as connection:
                found = store.read_meta(connection)["base_id"]
                if found != base_id:
                    raise BasecrateError(f"{directory} holds the base {found}, not {base_id}.")
                connection.execute("BEGIN")
                puller = _Puller(client, connection, directory, base_id, base_name, attachments, log)
                result = puller.run()
                connection.execute("COMMIT")
            if database.exists():
                os.replace(database, directory / PREVIOUS)
            os.replace(partial, database)
        finally:
            partial.unlink(missing_ok=True)
        log("Writing index.html")
        with store.open_database(database) as connection:
            write_site(connection, directory)
    return result


class _Puller:
    def __init__(
        self,
        client: Client,
        connection: sqlite3.Connection,
        directory: Path,
        base_id: str,
        base_name: str,
        attachments: bool,
        log: Callable[[str], None],
    ) -> None:
        self.client = client
        self.db = connection
        self.directory = directory
        self.base_id = base_id
        self.attachments = attachments
        self.log = log
        self.result = PullResult(base_id, base_name, str(directory))
        self.run_id = 0

    def run(self) -> PullResult:
        started = now()
        cursor = self.db.execute("INSERT INTO _runs (started_at) VALUES (?)", (started,))
        self.run_id = int(cursor.lastrowid or 0)

        self.log(f"Reading the schema of {self.result.base_name}")
        tables = self.client.tables(self.base_id)
        old_tables = dict(self.db.execute("SELECT id, name FROM _tables"))
        old_names = store.field_names(self.db)
        old_kinds = {table_id: store.derived_fields(self.db, table_id) for table_id in old_tables}
        store.write_schema(self.db, tables)
        names = {**store.field_names(self.db), **old_names}

        for table_id in old_tables.keys() - {table["id"] for table in tables}:
            ids = [
                row[0] for row in self.db.execute("SELECT id FROM _records WHERE table_id = ?", (table_id,))
            ]
            store.remove_records(self.db, (table_id, old_tables[table_id]), ids, names, self.run_id)
            self.result.removed_tables.append(old_tables[table_id])

        for table in tables:
            self._table(table["id"], str(table.get("name", "")), names, old_kinds.get(table["id"], {}))

        done = self.result
        self.db.execute(
            "UPDATE _runs SET finished_at = ?, records = ?, added = ?, changed = ?, removed = ?, "
            "files_downloaded = ?, files_missing = ? WHERE id = ?",
            (
                now(),
                sum(t.records for t in done.tables),
                sum(t.added for t in done.tables),
                sum(t.changed for t in done.tables),
                self.db.execute(
                    "SELECT count(*) FROM _removed_records WHERE removed_run = ?", (self.run_id,)
                ).fetchone()[0],
                done.files_downloaded,
                len(done.files_missing),
                self.run_id,
            ),
        )
        store.write_meta(self.db, {"base_name": done.base_name, "pulled_at": started})
        return done

    def _table(self, table_id: str, name: str, names: dict[str, str], old_kinds: dict[str, str]) -> None:
        self.log(f"Reading {name}")
        listed_at = time.monotonic()
        # A record can appear on two pages if the table is edited while it is listed.
        records = {store.check_id(r["id"]): r for r in self.client.records(self.base_id, table_id)}
        kinds = store.derived_fields(self.db, table_id)
        known: dict[str, str] = dict(
            self.db.execute("SELECT id, fields FROM _records WHERE table_id = ?", (table_id,))
        )
        result = TableResult(table_id, name, records=len(records))
        self.result.tables.append(result)

        wanted: dict[str, _Wanted] = {}
        for record_id, record in records.items():
            cells = record.get("fields", {})
            if not isinstance(cells, dict):
                raise BasecrateError(f"The API sent record {record_id} in an unexpected shape.")
            for item in _attachments(record_id, cells, kinds):
                wanted.setdefault(item.id, item)
            clean = store.strip_expiring(cells)
            text = store.dump(clean)
            before = known.get(record_id)
            if before != text:
                result.added += before is None
                result.changed += before is not None
                store.write_record(self.db, table_id, record, text, self.run_id)
            if before != text or kinds != old_kinds:
                store.write_derived(self.db, table_id, record_id, clean, kinds)

        gone = known.keys() - records.keys()
        store.remove_records(self.db, (table_id, name), sorted(gone), names, self.run_id)
        result.removed = len(gone)

        if self.attachments:
            self._download(table_id, name, list(wanted.values()), listed_at)

    def _download(self, table_id: str, table: str, wanted: list[_Wanted], listed_at: float) -> None:
        todo = [item for item in wanted if not self._have(item)]
        if not todo:
            return
        self.log(f"Downloading {len(todo)} file{'s' * (len(todo) != 1)} from {table}")

        def fetch(item: _Wanted) -> tuple[int, str] | str:
            try:
                return self._fetch(table_id, item, time.monotonic() - listed_at > LINK_AGE)
            except (DownloadError, ApiError) as error:
                return str(error)

        with ThreadPoolExecutor(DOWNLOADS) as pool:
            try:
                for item, outcome in zip(todo, pool.map(fetch, todo), strict=True):
                    if isinstance(outcome, str):
                        self.result.files_missing.append(
                            Missing(item.id, item.filename, table, item.record_id, outcome)
                        )
                        continue
                    size, digest = outcome
                    self._register(item, size, digest)
                    self.result.files_downloaded += 1
                    self.result.bytes_downloaded += size
            except BaseException:
                pool.shutdown(cancel_futures=True)
                raise

    def _fetch(self, table_id: str, item: _Wanted, stale: bool) -> tuple[int, str]:
        target = self._target(item)
        target.parent.mkdir(parents=True, exist_ok=True)
        if not stale:
            try:
                return self.client.download(item.url, target, item.size)
            except DownloadError as error:
                if not error.refused:
                    raise
        # The link is old or was refused. Reading the record again gives a new one.
        record = self.client.record(self.base_id, table_id, item.record_id)
        cells = record.get("fields")
        fresh = _attachments(item.record_id, cells, {item.field_id: "multipleAttachments"}) if cells else []
        for candidate in fresh:
            if candidate.id == item.id:
                return self.client.download(candidate.url, target, candidate.size)
        raise DownloadError("the attachment is no longer in the record")

    def _target(self, item: _Wanted) -> Path:
        return self.directory / "attachments" / item.id / safe_filename(item.filename)

    def _register(self, item: _Wanted, size: int, digest: str) -> None:
        path = self._target(item).relative_to(self.directory).as_posix()
        self.db.execute("INSERT OR REPLACE INTO _files VALUES (?, ?, ?, ?)", (item.id, path, size, digest))

    def _have(self, item: _Wanted) -> bool:
        """Whether the file is on disk, from an earlier pull or from one that was interrupted."""
        row = self.db.execute("SELECT path, size FROM _files WHERE attachment_id = ?", (item.id,)).fetchone()
        if row:
            path, size = self.directory / row[0], row[1]
            return bool(path.is_file() and path.stat().st_size == size)
        path = self._target(item)
        if item.size is None or not path.is_file() or path.stat().st_size != item.size:
            return False
        digest = hashlib.sha256()
        with path.open("rb") as file:
            while chunk := file.read(CHUNK):
                digest.update(chunk)
        self._register(item, item.size, digest.hexdigest())
        return True


def _attachments(record_id: str, cells: dict[str, Any], kinds: dict[str, str]) -> list[_Wanted]:
    found = []
    for field_id, kind in kinds.items():
        value = cells.get(field_id)
        if kind != "multipleAttachments" or not isinstance(value, list):
            continue
        for item in value:
            if isinstance(item, dict):
                size = item.get("size")
                found.append(
                    _Wanted(
                        id=store.check_id(item.get("id")),
                        filename=str(item.get("filename", "")),
                        url=str(item.get("url", "")),
                        size=size if isinstance(size, int) else None,
                        record_id=record_id,
                        field_id=field_id,
                    )
                )
    return found


def as_json(result: PullResult) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(json.dumps(result, default=vars))
    return data
