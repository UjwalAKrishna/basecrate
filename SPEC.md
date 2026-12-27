# basecrate: product specification

## 1. Problem and scope
The built-in CSV export covers one view of one table at a time and gives attachments as links that stop working after
about two hours. There is no way to take a whole base home and open it without the service. `basecrate` is a CLI that does
one thing: **keep a complete, openable, local copy of whole Airtable bases, and show what changed between two copies.**

It is an unofficial tool for Airtable bases. It is not affiliated with, endorsed by or sponsored by Airtable, and uses no
logo or branding of the service.

In scope for 1.0:
- Export whole bases: schema, every record, linked records, attachment files.
- SQLite database plus a folder of files.
- Incremental later runs: only changed rows are written and only new attachment files are downloaded.
- A static HTML page that opens from disk with no server and no network.
- `diff` between two archives.

Left out: writing to or restoring into a base, scheduling, cloud storage, encryption, comments, revision history,
automations, interfaces, extensions, forms, view filters and sorts, web UI for running exports, OAuth.

## 2. Stack
- Python `>=3.10`, **standard library only** (`urllib`, `sqlite3`, `json`, `argparse`, `concurrent.futures`).
- Packaging: `hatchling`, `src/` layout, console script `basecrate`.
- Dev extras: `ruff`, `mypy`, `pytest`, `build`.
- Commands: `ruff check .`, `ruff format --check .`, `mypy src` (strict), `pytest`, `python -m build`.

## 3. User flow
```
export AIRTABLE_TOKEN=pat...           # scopes: data.records:read, schema.bases:read
basecrate bases                        # what the token can see
basecrate pull appXXXX -o backup       # backup/appXXXX/{archive.db,attachments/,index.html}
basecrate pull appXXXX -o backup       # later: only what changed
basecrate diff backup/appXXXX          # what the last pull changed
```

## 4. CLI contract
| Command | Meaning |
| :-- | :-- |
| `bases [--json]` | List the bases the token can read. |
| `pull BASE... [-o DIR] [--no-attachments] [--json]` | Archive bases into `DIR/<base id>/`. Default `DIR` is `backup`. |
| `pull --all [-o DIR] ...` | Archive every base the token can read. |
| `diff ARCHIVE [NEWER] [--json]` | Compare two archives. With one argument, compare its previous state with its current one. |

`bases` and `pull` also take `--retry-wait SECONDS` (default 30) and `--api-url URL` (for a proxy or a test server;
HTTPS only, except on a loopback address).

Exit codes: `0` success, or no differences; `1` `diff` found differences, or `pull` finished with something missing
(an attachment that could not be downloaded, or one of several bases that failed); `2` usage or runtime error.

Results go to stdout, progress and errors to stderr.

### Token
- Read from the environment variable `AIRTABLE_TOKEN` only. There is no command-line option for it.
- Never printed, logged or written to the archive. It is sent only to the API origin, never to attachment hosts, and API
  redirects are not followed.

### Requests
- At most 4 requests per second (the documented limit is 5 per base). After a 429, wait 30 seconds (or `Retry-After` if longer) and retry, up to 5 times.
- 500, 502, 503, 504, timeouts and dropped connections are retried with back-off, up to 5 times.
- Records are listed 100 per page, keyed by field ID. If the listing cursor expires, the table is listed again from the start.
- Attachment files are downloaded after a table is listed. A link that is old or refused is renewed by reading its record again.

### Safety of the archive
- A pull works on a copy of the database and swaps it in only when the whole base was read. A failed pull leaves the
  archive as it was; files already downloaded are used by the next run.
- The state before the pull is kept as `previous.db`.
- Records and attachment files deleted in the base are never deleted from the archive: records move to the table
  `_removed_records`, files stay where they are.
- Two pulls cannot write the same archive at once.

## 5. Archive layout
```
backup/appXXXX/
  archive.db        previous.db
  attachments/<attachment id>/<file name>
  index.html        browse/{app.js,style.css,data/*.js}
```
`archive.db` has one SQL view per table of the base, with one column per field, and these tables: `_meta`, `_tables`,
`_fields`, `_views`, `_records` (cells as JSON keyed by field ID), `_links` (one row per linked record), `_attachments`,
`_removed_records`, `_runs`.

Attachment URLs and thumbnails are not stored, because they expire.

## 6. Public API pages used
Read on 2026-12-28. The client is built from these pages and has **not** been run against the live service.
- https://airtable.com/developers/web/api/authentication
- https://airtable.com/developers/web/api/list-bases
- https://airtable.com/developers/web/api/get-base-schema
- https://airtable.com/developers/web/api/list-records
- https://airtable.com/developers/web/api/get-record
- https://airtable.com/developers/web/api/field-model
- https://airtable.com/developers/web/api/rate-limits
- https://airtable.com/developers/web/api/errors
- https://support.airtable.com/docs/airtable-attachment-url-behavior
- https://support.airtable.com/docs/managing-api-call-limits-in-airtable

Not documented there, so handled defensively: the status code of an expired attachment link (any 4xx triggers one renewal),
the shape of formula error values (stored as received), and what distinguishes a monthly-limit 429 from a rate-limit 429.

## 7. Test plan
A local fake of the endpoints above (`examples/fake_api.py`) on fixed ports 19040-19059: paging of bases and records,
429 with and without `Retry-After`, 503, expired cursors, linked records in both documented shapes, expiring attachment links,
truncated downloads, 401/403/404, redirects. The browsable page is opened in Chromium from `file://` before release.
