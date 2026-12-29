"""Command line."""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import sqlite3
import sys
import time
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

from basecrate import __version__
from basecrate.archive import PullResult, as_json, pull
from basecrate.client import API_URL, ApiError, BasecrateError, Client, read_token
from basecrate.diff import diff, resolve

BASE_ID = re.compile(r"app[A-Za-z0-9]+")
MAX_LINES = 20
MAX_VALUE = 48
CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")


class Style:
    def __init__(self, on: bool) -> None:
        self.on = on

    def __call__(self, code: str, text: str) -> str:
        return f"\x1b[{code}m{text}\x1b[0m" if self.on else text


def use_color() -> bool:
    if os.environ.get("NO_COLOR"):
        return False
    if os.environ.get("FORCE_COLOR"):
        return True
    return sys.stdout.isatty()


def clean(text: str) -> str:
    """Names come from the base. Do not let them move the cursor or break the layout."""
    return CONTROL.sub(" ", text)


def shorten(text: str, limit: int = MAX_VALUE) -> str:
    text = clean(text)
    return text if len(text) <= limit else text[: limit - 3] + "..."


def show_value(value: Any) -> str:
    if value is None:
        return "(empty)"
    if isinstance(value, list) and value and all(isinstance(v, dict) and "filename" in v for v in value):
        value = ", ".join(str(v["filename"]) for v in value)
    return shorten(value if isinstance(value, str) else json.dumps(value, ensure_ascii=False))


def show_size(size: int) -> str:
    value = float(size)
    for unit in ("B", "kB", "MB"):
        if value < 1000:
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1000
    return f"{value:.1f} GB"


def plural(count: int, word: str) -> str:
    return f"{count} {word}{'' if count == 1 else 's'}"


def table_lines(header: Sequence[str], rows: Iterable[Sequence[str]], left: int = 1) -> list[str]:
    """Align columns: the first `left` to the left, the others to the right."""
    lines = [header, *rows]
    widths = [max(len(line[i]) for line in lines) for i in range(len(header))]
    return [
        "  ".join(
            cell.ljust(width) if i < left else cell.rjust(width)
            for i, (cell, width) in enumerate(zip(line, widths, strict=True))
        ).rstrip()
        for line in lines
    ]


def progress(message: str) -> None:
    print(clean(message), file=sys.stderr, flush=True)


def seconds(text: str) -> float:
    try:
        value = float(text)
    except ValueError:
        value = -1
    if not (math.isfinite(value) and value >= 0):
        raise argparse.ArgumentTypeError("must be a number of seconds, 0 or more")
    return value


def base_id(text: str) -> str:
    if not BASE_ID.fullmatch(text):
        raise argparse.ArgumentTypeError(f"{text!r} is not a base id (they start with 'app')")
    return text


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="basecrate",
        description="Archive whole Airtable bases to SQLite, attachment files and an offline page.",
        epilog="The token is read from AIRTABLE_TOKEN. Unofficial, not affiliated with Airtable.",
    )
    parser.add_argument("--version", action="version", version=f"basecrate {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)

    api = argparse.ArgumentParser(add_help=False)
    api.add_argument("--json", action="store_true", help="print the result as JSON")
    api.add_argument(
        "--retry-wait",
        type=seconds,
        default=30.0,
        metavar="SECONDS",
        help="wait after a rate limit response (default: 30)",
    )
    api.add_argument("--api-url", default=API_URL, metavar="URL", help=f"API address (default: {API_URL})")

    commands.add_parser("bases", parents=[api], help="list the bases the token can read")

    pull_parser = commands.add_parser("pull", parents=[api], help="archive bases, or update their archives")
    pull_parser.add_argument("bases", nargs="*", type=base_id, metavar="BASE", help="base id, app...")
    pull_parser.add_argument("--all", action="store_true", help="every base the token can read")
    pull_parser.add_argument(
        "-o", "--output", type=Path, default=Path("backup"), metavar="DIR", help="default: backup"
    )
    pull_parser.add_argument("--no-attachments", action="store_true", help="do not download files")

    diff_parser = commands.add_parser("diff", help="compare two archives")
    diff_parser.add_argument("older", type=Path, metavar="ARCHIVE")
    diff_parser.add_argument(
        "newer", type=Path, nargs="?", metavar="NEWER", help="default: ARCHIVE before and after its last pull"
    )
    diff_parser.add_argument("--json", action="store_true", help="print the result as JSON")
    return parser


def run_bases(args: argparse.Namespace) -> int:
    client = Client(read_token(), args.api_url, args.retry_wait, progress)
    bases = client.bases()
    if args.json:
        keys = ("id", "name", "permissionLevel")
        print_json({"version": 1, "bases": [{key: base.get(key) for key in keys} for base in bases]})
    elif not bases:
        print("The token can read no bases. Add bases to it where it was created.")
    else:
        rows = [(b["id"], shorten(str(b.get("name", ""))), str(b.get("permissionLevel", ""))) for b in bases]
        print("\n".join(table_lines(("BASE", "NAME", "PERMISSION"), rows, left=3)))
    return 0


def run_pull(args: argparse.Namespace, style: Style) -> int:
    if bool(args.bases) == args.all:
        raise BasecrateError("Name one or more bases, or use --all.")
    client = Client(read_token(), args.api_url, args.retry_wait, progress)
    names = {base["id"]: str(base.get("name", base["id"])) for base in client.bases()}
    wanted = list(names) if args.all else list(dict.fromkeys(args.bases))
    results: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    missing = 0
    for wanted_id in wanted:
        started, calls = time.monotonic(), client.calls
        try:
            if not BASE_ID.fullmatch(wanted_id):
                raise BasecrateError(f"The API sent a base id of an unexpected form: {wanted_id!r:.80}")
            result = pull(
                client,
                (wanted_id, names.get(wanted_id, wanted_id)),
                args.output / wanted_id,
                attachments=not args.no_attachments,
                log=progress,
            )
        except (BasecrateError, OSError, sqlite3.Error) as error:
            if len(wanted) == 1 or (isinstance(error, ApiError) and error.status == 401):
                raise
            errors.append({"base_id": wanted_id, "error": str(error)})
            progress(f"error: {wanted_id}: {error}")
            continue
        missing += len(result.files_missing)
        results.append(as_json(result))
        if not args.json:
            print_pull(result, client.calls - calls, time.monotonic() - started, style)
    if args.json:
        print_json({"version": 1, "bases": results, "errors": errors})
    if errors and not results:
        return 2
    return 1 if errors or missing else 0


def print_pull(result: PullResult, calls: int, elapsed: float, style: Style) -> None:
    print(style("1", f"{clean(result.base_name)} ({result.base_id})"))
    rows = [
        (shorten(t.name), str(t.records), str(t.added), str(t.changed), str(t.removed)) for t in result.tables
    ]
    header, *lines = table_lines(("TABLE", "RECORDS", "ADDED", "CHANGED", "REMOVED"), rows)
    print("  " + style("2", header))
    for line in lines:
        print("  " + line)
    for name in result.removed_tables:
        print(f"  Table {clean(name)} is no longer in the base. Its records are kept in _removed_records.")
    print(
        f"  {plural(result.files_downloaded, 'file')} downloaded ({show_size(result.bytes_downloaded)}), "
        f"{plural(calls, 'API call')}, {elapsed:.1f} s"
    )
    for item in result.files_missing[:MAX_LINES]:
        line = (
            f"missing: {clean(item.filename)} ({clean(item.table)}, {item.record_id}): {clean(item.reason)}"
        )
        print("  " + style("31", line))
    if len(result.files_missing) > MAX_LINES:
        print(f"  ... and {len(result.files_missing) - MAX_LINES} more missing files")
    if result.files_missing:
        print("  Run the same command again to retry the missing files.")
    print(f"  Open {style('36', str(Path(result.directory) / 'index.html'))}")


SCHEMA_TEXT = {
    "table-added": "+ table {table}",
    "table-removed": "- table {table}",
    "table-renamed": "! table {old} renamed to {new}",
    "field-added": "+ {table}.{field} ({new})",
    "field-removed": "- {table}.{field} ({old})",
    "field-renamed": "! {table}.{old} renamed to {new}",
    "field-type-changed": "! {table}.{field} type {old} -> {new}",
    "field-options-changed": "! {table}.{field} options changed",
}
COLORS = {"+": "32", "-": "31", "!": "33"}


def run_diff(args: argparse.Namespace, style: Style) -> int:
    result = diff(*resolve(args.older, args.newer))
    different = any(result["summary"].values())
    if args.json:
        print_json(result)
        return int(different)

    def show(line: str) -> None:
        print("  " + style(COLORS[line[0]], line))

    print(style("1", f"{clean(result['base']['name'])} ({result['base']['id']})"))
    print(f"{result['older']['pulled_at']} -> {result['newer']['pulled_at']}")
    if result["schema"]:
        print("\nSchema")
    for change in result["schema"]:
        parts = {key: clean(str(change[key])) for key in ("table", "field")}
        old, new = clean(str(change["from"])), clean(str(change["to"]))
        show(SCHEMA_TEXT[change["change"]].format(**parts, old=old, new=new))
    for table in result["records"]:
        print(f"\n{clean(table['table'])}")
        for sign, key in (("+", "added"), ("-", "removed"), ("!", "changed")):
            for record in table[key][:MAX_LINES]:
                show(f"{sign} {shorten(record['name']) or '(no name)'}  {record['id']}")
                for change in record.get("fields", ()):
                    old, new = show_value(change["from"]), show_value(change["to"])
                    print(f"      {clean(change['field'])}: {old} -> {new}")
            if len(table[key]) > MAX_LINES:
                print(f"    ... and {len(table[key]) - MAX_LINES} more {key} (use --json for all)")
    summary = result["summary"]
    if different:
        print(
            f"\n{plural(summary['schema'], 'schema change')}; records: {summary['added']} added, "
            f"{summary['removed']} removed, {summary['changed']} changed"
        )
    else:
        print("No differences")
    return int(different)


def print_json(value: Any) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2))


def main(argv: Sequence[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):  # base names can hold any character
            stream.reconfigure(encoding="utf-8", errors="replace")
    args = build_parser().parse_args(argv)
    style = Style(use_color())
    try:
        if args.command == "bases":
            return run_bases(args)
        if args.command == "pull":
            return run_pull(args, style)
        return run_diff(args, style)
    except (BasecrateError, OSError, sqlite3.Error) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("Interrupted. The archive is unchanged.", file=sys.stderr)
        return 130
