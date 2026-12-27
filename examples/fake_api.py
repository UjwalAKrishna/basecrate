"""A local stand-in for the parts of the REST API that basecrate reads.

Written from the public documentation pages listed in SPEC.md. The tests use it, and it can be run
by hand to try basecrate without an account:

    python examples/fake_api.py
    export AIRTABLE_TOKEN=demo
    basecrate pull --all --api-url http://127.0.0.1:19040

`curl -X POST http://127.0.0.1:19040/_edit` changes the sample base, so a second pull has work to do.
"""

from __future__ import annotations

import argparse
import copy
import json
import re
import struct
import sys
import threading
import time
import zlib
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlsplit

DEFAULT_PORT = 19040


@dataclass
class Fault:
    """Answer the next request whose path contains `path` with something other than the data."""

    path: str
    status: int
    body: Any = None
    headers: dict[str, str] = field(default_factory=dict)
    truncate: bool = False


class FakeApi(ThreadingHTTPServer):
    daemon_threads = True
    # On Windows this option lets two programs share a port.
    allow_reuse_address = sys.platform != "win32"

    def __init__(self, port: int = DEFAULT_PORT, token: str = "demo", bases: dict[str, Any] | None = None):
        super().__init__(("127.0.0.1", port), Handler)
        self.url = f"http://127.0.0.1:{port}"
        self.token = token
        self.bases: dict[str, Any] = sample_bases() if bases is None else bases
        self.files: dict[str, bytes] = sample_files()
        self.bases_page = 1000
        self.max_page = 100
        self.link_seconds = 2 * 60 * 60
        self.rate_limit = False
        self.faults: list[Fault] = []
        self.requests: list[tuple[str, dict[str, str]]] = []
        self.links = 0
        self.dead_links = 0  # links numbered up to this one have expired
        self.lock = threading.Lock()
        self.recent: dict[str, list[float]] = defaultdict(list)

    def start(self) -> FakeApi:
        threading.Thread(target=self.serve_forever, daemon=True).start()
        return self

    def stop(self) -> None:
        self.shutdown()
        self.server_close()

    def paths(self, containing: str = "") -> list[str]:
        return [path for path, _ in self.requests if containing in path]

    def take_fault(self, path: str) -> Fault | None:
        with self.lock:
            for fault in self.faults:
                if fault.path in path:
                    self.faults.remove(fault)
                    return fault
        return None

    def over_limit(self, base_id: str) -> bool:
        """Five requests per second per base."""
        with self.lock:
            now = time.monotonic()
            recent = [t for t in self.recent[base_id] if now - t < 1]
            self.recent[base_id] = [*recent, now]
            return len(recent) >= 5

    def link(self, attachment_id: str, suffix: str = "") -> str:
        with self.lock:
            self.links += 1
            expires = int(time.time()) + self.link_seconds
            return f"{self.url}/files/{self.links}/{expires}/{attachment_id}{suffix}"

    def with_links(self, table: dict[str, Any], record: dict[str, Any], by_id: bool) -> dict[str, Any]:
        """Leave out empty cells and give attachments fresh links, as the API does."""
        cells = {}
        for column in table["fields"]:
            value = copy.deepcopy(record["fields"].get(column["id"]))
            if value in (None, "", [], False):
                continue
            if column["type"] == "multipleAttachments":
                for item in value:
                    item["url"] = self.link(item["id"])
                    if item["type"].startswith("image/"):
                        small = {"url": self.link(item["id"], "/small"), "width": 36, "height": 36}
                        item["thumbnails"] = {"small": small}
            cells[column["id"] if by_id else column["name"]] = value
        return {"id": record["id"], "createdTime": record["createdTime"], "fields": cells}


class Handler(BaseHTTPRequestHandler):
    server: FakeApi
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:
        pass

    def reply(self, status: int, body: Any, headers: dict[str, str] | None = None, cut: bool = False) -> None:
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if cut:
            self.wfile.write(data[: len(data) // 2])
            self.close_connection = True
        else:
            self.wfile.write(data)

    def error(self, status: int, kind: str, message: str = "") -> None:
        self.reply(status, {"error": {"type": kind, "message": message} if message else {"type": kind}})

    def do_POST(self) -> None:
        if self.path == "/_edit":
            edit_sample(self.server.bases)
            self.reply(200, {"edited": True})
        else:
            self.error(404, "NOT_FOUND")

    def do_GET(self) -> None:
        server = self.server
        server.requests.append((self.path, dict(self.headers)))
        fault = server.take_fault(self.path)
        if fault and not fault.truncate:
            self.reply(fault.status, fault.body if fault.body is not None else {}, fault.headers)
            return
        parts = urlsplit(self.path)
        query = {key: values[-1] for key, values in parse_qs(parts.query).items()}
        if match := re.fullmatch(r"/files/(\d+)/(\d+)/(\w+)(/small)?", parts.path):
            number, expires, attachment_id = int(match[1]), int(match[2]), match[3]
            if number <= server.dead_links or time.time() >= expires:
                self.error(410, "EXPIRED")
            elif attachment_id not in server.files:
                self.error(404, "NOT_FOUND")
            else:
                self.reply(200, server.files[attachment_id], cut=fault is not None)
            return
        if self.headers.get("Authorization") != f"Bearer {server.token}":
            self.error(401, "AUTHENTICATION_REQUIRED", "Authentication required")
            return
        if parts.path == "/v0/meta/bases":
            self.list_bases(query)
        elif match := re.fullmatch(r"/v0/meta/bases/(\w+)/tables", parts.path):
            if base := self.base(match[1]):
                keys = ("id", "name", "description", "primaryFieldId", "fields", "views")
                self.reply(200, {"tables": [{k: t[k] for k in keys if k in t} for t in base["tables"]]})
        elif match := re.fullmatch(r"/v0/(\w+)/(\w+)(?:/(\w+))?", parts.path):
            if base := self.base(match[1]):
                self.records(base, match[2], match[3], query)
        else:
            self.error(404, "NOT_FOUND")

    def base(self, base_id: str) -> dict[str, Any] | None:
        if self.server.rate_limit and self.server.over_limit(base_id):
            self.error(429, "RATE_LIMIT_REACHED", "Rate limit exceeded. Please try again later")
            return None
        base: dict[str, Any] | None = self.server.bases.get(base_id)
        if base is None:
            self.error(403, "INVALID_PERMISSIONS_OR_MODEL_NOT_FOUND", "Invalid permissions, or not found.")
        return base

    def list_bases(self, query: dict[str, str]) -> None:
        start = int(query.get("offset", "itr0")[3:])
        page = self.server.bases_page
        bases = [
            {"id": base_id, "name": base["name"], "permissionLevel": "create"}
            for base_id, base in self.server.bases.items()
        ]
        body: dict[str, Any] = {"bases": bases[start : start + page]}
        if start + page < len(bases):
            body["offset"] = f"itr{start + page}"
        self.reply(200, body)

    def records(
        self, base: dict[str, Any], table_id: str, record_id: str | None, query: dict[str, str]
    ) -> None:
        table = next((t for t in base["tables"] if table_id in (t["id"], t["name"])), None)
        if table is None:
            self.error(403, "INVALID_PERMISSIONS_OR_MODEL_NOT_FOUND", "Invalid permissions, or not found.")
            return
        by_id = query.get("returnFieldsByFieldId") == "true"
        records = table["records"]
        if record_id:
            record = next((r for r in records if r["id"] == record_id), None)
            if record is None:
                self.reply(404, {"error": "NOT_FOUND"})
            else:
                self.reply(200, self.server.with_links(table, record, by_id))
            return
        size = int(query.get("pageSize", "100"))
        if not 1 <= size <= 100:
            self.error(422, "INVALID_REQUEST_UNKNOWN", "pageSize must be 100 or less")
            return
        size = min(size, self.server.max_page)
        start = int(query["offset"].rpartition("/")[2]) if "offset" in query else 0
        page = records[start : start + size]
        body: dict[str, Any] = {"records": [self.server.with_links(table, r, by_id) for r in page]}
        if start + size < len(records):
            body["offset"] = f"itrFake/{start + size}"
        self.reply(200, body)


# -- sample data -------------------------------------------------------------------------------


def png(width: int, height: int, color: Callable[[int, int], tuple[int, int, int]]) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    rows = b"".join(b"\0" + b"".join(bytes(color(x, y)) for x in range(width)) for y in range(height))
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(rows))
        + chunk(b"IEND", b"")
    )


def sample_files() -> dict[str, bytes]:
    return {
        "attHarbour0000001": png(320, 200, lambda x, y: (20 + y // 2, 90 + y // 2, 140 + x // 4)),
        "attOrchard0000002": png(320, 200, lambda x, y: (190 - y // 3, 120 + x // 5, 60)),
        "attBrief000000003": b"Harbour signage\n\nTwelve signs, two languages, install before May.\n" * 40,
        "attContract000004": b"Contract, Orchard Foods\n\nMonthly retainer, three months notice.\n" * 60,
        "attInvoice0000005": b"Invoice 2031\n\nHarbour Trust, first stage.\n" * 30,
    }


def attachment(attachment_id: str, filename: str, kind: str) -> dict[str, Any]:
    item = {
        "id": attachment_id,
        "filename": filename,
        "type": kind,
        "size": len(sample_files()[attachment_id]),
    }
    return {**item, "width": 320, "height": 200} if kind.startswith("image/") else item


def select(name: str, *choices: str) -> dict[str, Any]:
    return {
        "choices": [{"id": f"sel{name}{i}", "name": c, "color": "blueLight2"} for i, c in enumerate(choices)]
    }


def sample_bases() -> dict[str, Any]:
    clients = [("Harbour Trust", "ops@harbour.example"), ("Orchard Foods", "hello@orchard.example")]
    clients += [("Northline Rail", "press@northline.example"), ("Café Lumière", "bonjour@lumiere.example")]
    projects: list[tuple[str, int, str, float, list[dict[str, Any]]]] = [
        (
            "Harbour signage",
            0,
            "Active",
            18500,
            [
                attachment("attHarbour0000001", "harbour.png", "image/png"),
                attachment("attBrief000000003", "brief.txt", "text/plain"),
            ],
        ),
        (
            "Orchard packaging",
            1,
            "Active",
            9200.5,
            [attachment("attOrchard0000002", "label.png", "image/png")],
        ),
        (
            "Orchard retainer",
            1,
            "On hold",
            3000,
            [attachment("attContract000004", "contract.txt", "text/plain")],
        ),
        ("Timetable redesign", 2, "Done", 24000, []),
        ("Menu boards", 3, "Active", 1450, []),
    ]
    steps = ("Research", "Sketches", "Review", "Artwork", "Proof", "Delivery")

    def record(prefix: str, number: int, fields: dict[str, Any]) -> dict[str, Any]:
        day = 1 + number % 28
        return {
            "id": f"rec{prefix}{number:0{14 - len(prefix)}d}",
            "createdTime": f"2026-0{1 + number % 9}-{day:02d}T09:{number % 60:02d}:00.000Z",
            "fields": fields,
        }

    def client_id(index: int) -> str:
        return f"recClient{index:08d}"

    def project_id(index: int) -> str:
        return f"recProject{index:07d}"

    base = {
        "name": "Studio projects",
        "tables": [
            {
                "id": "tblClients0000001",
                "name": "Clients",
                "primaryFieldId": "fldClientName0001",
                "fields": [
                    {"id": "fldClientName0001", "name": "Name", "type": "singleLineText"},
                    {"id": "fldClientMail0002", "name": "Email", "type": "email"},
                    {
                        "id": "fldClientProj0003",
                        "name": "Projects",
                        "type": "multipleRecordLinks",
                        "options": {
                            "linkedTableId": "tblProjects000002",
                            "inverseLinkFieldId": "fldProjClient0002",
                            "isReversed": False,
                            "prefersSingleRecordLink": False,
                        },
                    },
                    {"id": "fldClientActv0004", "name": "Active", "type": "checkbox"},
                ],
                "views": [{"id": "viwClients0000001", "name": "Grid view", "type": "grid"}],
                "records": [
                    record(
                        "Client",
                        i,
                        {
                            "fldClientName0001": name,
                            "fldClientMail0002": email,
                            "fldClientProj0003": [
                                project_id(p) for p, row in enumerate(projects) if row[1] == i
                            ],
                            "fldClientActv0004": i != 2,
                        },
                    )
                    for i, (name, email) in enumerate(clients)
                ],
            },
            {
                "id": "tblProjects000002",
                "name": "Projects",
                "description": "One row per job.",
                "primaryFieldId": "fldProjName000001",
                "fields": [
                    {"id": "fldProjName000001", "name": "Name", "type": "singleLineText"},
                    {
                        "id": "fldProjClient0002",
                        "name": "Client",
                        "type": "multipleRecordLinks",
                        "options": {
                            "linkedTableId": "tblClients0000001",
                            "inverseLinkFieldId": "fldClientProj0003",
                            "isReversed": False,
                            "prefersSingleRecordLink": True,
                        },
                    },
                    {
                        "id": "fldProjStatus0003",
                        "name": "Status",
                        "type": "singleSelect",
                        "options": select("Status", "Active", "On hold", "Done"),
                    },
                    {
                        "id": "fldProjBudget0004",
                        "name": "Budget",
                        "type": "currency",
                        "options": {"precision": 2, "symbol": "€"},
                    },
                    {
                        "id": "fldProjFiles00005",
                        "name": "Files",
                        "type": "multipleAttachments",
                        "options": {"isReversed": False},
                    },
                ],
                "views": [
                    {"id": "viwProjects000001", "name": "All", "type": "grid"},
                    {"id": "viwProjects000002", "name": "Board", "type": "kanban"},
                ],
                "records": [
                    record(
                        "Project",
                        i,
                        {
                            "fldProjName000001": name,
                            "fldProjClient0002": [client_id(client)],
                            "fldProjStatus0003": status,
                            "fldProjBudget0004": budget,
                            "fldProjFiles00005": attachments,
                        },
                    )
                    for i, (name, client, status, budget, attachments) in enumerate(projects)
                ],
            },
            {
                "id": "tblTasks000000003",
                "name": "Tasks",
                "primaryFieldId": "fldTaskName000001",
                "fields": [
                    {"id": "fldTaskName000001", "name": "Task", "type": "singleLineText"},
                    {
                        "id": "fldTaskProject002",
                        "name": "Project",
                        "type": "multipleRecordLinks",
                        "options": {
                            "linkedTableId": "tblProjects000002",
                            "isReversed": False,
                            "prefersSingleRecordLink": True,
                        },
                    },
                    {"id": "fldTaskDue0000003", "name": "Due", "type": "date"},
                    {"id": "fldTaskDone000004", "name": "Done", "type": "checkbox"},
                ],
                "views": [{"id": "viwTasks000000001", "name": "Grid view", "type": "grid"}],
                "records": [
                    record(
                        "Task",
                        i,
                        {
                            "fldTaskName000001": f"{steps[i % len(steps)]} {i // len(steps) + 1}",
                            "fldTaskProject002": [project_id(i % len(projects))],
                            "fldTaskDue0000003": f"2026-{1 + i % 12:02d}-{1 + i % 28:02d}",
                            "fldTaskDone000004": i % 3 == 0,
                        },
                    )
                    for i in range(240)
                ],
            },
        ],
    }
    return {"appStudio00000001": base}


def edit_sample(bases: dict[str, Any]) -> None:
    """What a week of work might change."""
    clients, projects, tasks = bases["appStudio00000001"]["tables"][:3]
    projects["records"][0]["fields"]["fldProjStatus0003"] = "Done"
    projects["records"][0]["fields"]["fldProjBudget0004"] = 21000
    projects["records"][0]["fields"]["fldProjFiles00005"].append(
        attachment("attInvoice0000005", "invoice-2031.txt", "text/plain")
    )
    clients["fields"].append({"id": "fldClientCity0005", "name": "City", "type": "singleLineText"})
    clients["records"][0]["fields"]["fldClientCity0005"] = "Porto"
    del tasks["records"][-1]
    tasks["records"].append(
        {
            "id": "recTask9000000001",
            "createdTime": "2026-12-20T08:00:00.000Z",
            "fields": {
                "fldTaskName000001": "Send invoice",
                "fldTaskProject002": ["recProject0000000"],
                "fldTaskDue0000003": "2026-12-31",
            },
        }
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Serve a sample base on this machine.")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    args = parser.parse_args()
    server = FakeApi(args.port)
    print(f"Sample API on {server.url}, token: {server.token}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
