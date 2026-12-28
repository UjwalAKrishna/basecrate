<p>
  <img src="https://github.com/UjwalAKrishna/basecrate/raw/main/assets/logo.svg" alt="basecrate" width="400" height="64">
</p>

# basecrate

Archive whole Airtable bases to SQLite, attachment files and a page you can open offline.

[![CI](https://github.com/UjwalAKrishna/basecrate/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/UjwalAKrishna/basecrate/actions/workflows/ci.yml)
[![PyPI version](https://img.shields.io/pypi/v/basecrate)](https://pypi.org/project/basecrate/)
[![Licence: MIT](https://img.shields.io/badge/licence-MIT-blue)](https://github.com/UjwalAKrishna/basecrate/blob/main/LICENSE)

```sh
uvx basecrate pull --all
```

[![basecrate archiving a base, updating the archive and showing what changed](https://github.com/UjwalAKrishna/basecrate/raw/main/assets/demo.gif)](https://github.com/UjwalAKrishna/basecrate/blob/main/assets/demo.mp4)

> **Unofficial.** basecrate is an independent tool for Airtable bases. It is not affiliated with, endorsed by or
> sponsored by Airtable. Airtable is a trademark of its owner.
>
> **Not yet run against the live service.** The client was written from the public REST API documentation, read on
> 2026-12-28, and is tested only against a local fake of those endpoints. The real service may behave differently in ways
> the documentation does not mention. Check your first archive before you rely on it.

A CSV export covers one view of one table, and its attachment links stop working after about two hours. basecrate reads
the schema, every record, the links between records and the attachment files, and keeps them in a folder that needs no
account, server or network to open. It needs Python 3.10 or newer and nothing outside the standard library.

## Quick start

1. Create a personal access token at <https://airtable.com/create/tokens> with the scopes `data.records:read` and
   `schema.bases:read`, and add the bases you want to archive.
2. Put it in the environment and pull:

```sh
export AIRTABLE_TOKEN=pat...              # PowerShell: $env:AIRTABLE_TOKEN = "pat..."
uvx basecrate bases                       # what the token can read
uvx basecrate pull appXXXXXXXXXXXXXX      # writes backup/appXXXXXXXXXXXXXX/
```

3. Open `backup/appXXXXXXXXXXXXXX/index.html` in a browser.

Or install it with `pip install basecrate` or `pipx install basecrate`.

### Try it without an account

The repository has a small sample API that runs on your machine:

```sh
git clone https://github.com/UjwalAKrishna/basecrate
cd basecrate
python examples/fake_api.py
```

In a second terminal:

```sh
export AIRTABLE_TOKEN=demo
uvx basecrate pull --all --api-url http://127.0.0.1:19040
curl -X POST http://127.0.0.1:19040/_edit        # make some edits in the sample base
uvx basecrate pull --all --api-url http://127.0.0.1:19040
uvx basecrate diff backup/appStudio00000001
```

```text
Studio projects (appStudio00000001)
2026-12-27T20:19:10Z -> 2026-12-27T20:19:17Z

Schema
  + Clients.City (singleLineText)

Projects
  ! Harbour signage  recProject0000000
      Status: Active -> Done
      Budget: 18500 -> 21000
      Files: harbour.png, brief.txt -> harbour.png, brief.txt, invoice-2031.txt

Tasks
  + Send invoice  recTask9000000001
  - Delivery 40  recTask0000000239

1 schema change; records: 1 added, 1 removed, 1 changed
```

## Commands

| Command | Meaning |
| :-- | :-- |
| `bases [--json]` | List the bases the token can read. |
| `pull BASE... [-o DIR] [--no-attachments] [--json]` | Archive bases into `DIR/<base id>/`. `DIR` is `backup` by default. |
| `pull --all [-o DIR] ...` | Archive every base the token can read. |
| `diff ARCHIVE [NEWER] [--json]` | Compare two archives. With one, compare it before and after its last pull. |

`bases` and `pull` also take `--retry-wait SECONDS` (default 30) and `--api-url URL` (HTTPS, or HTTP to your own machine).
Results go to stdout, progress and errors to stderr. `NO_COLOR` and `FORCE_COLOR` are respected.

| Exit code | Meaning |
| :-- | :-- |
| `0` | Success, or no differences. |
| `1` | `diff` found differences, or `pull` finished with something missing: an attachment, or one of several bases. |
| `2` | Usage or runtime error. Nothing was archived. |

## What you get

```text
backup/appXXXXXXXXXXXXXX/
  index.html            open this
  archive.db            the current state, SQLite
  previous.db           the state before the last pull
  attachments/<attachment id>/<file name>
  browse/               scripts and data for index.html
```

![The browsable page, showing a record with its client, status and image](https://github.com/UjwalAKrishna/basecrate/raw/main/assets/page.png)

The page has the tables, search, sorting and a view of each record with its files and links to other records. It loads
nothing from the network.

Every table of the base is a view in `archive.db` with one column per field:

```sql
SELECT "Name", "Budget" FROM "Projects" WHERE "Status" = 'Active' ORDER BY "Budget" DESC;
```

Links between records are rows in `_links`, so tables can be joined:

```sql
SELECT p."Name" AS project, c."Name" AS client
FROM "Projects" p
JOIN _links l ON l.record_id = p.record_id
JOIN "Clients" c ON c.record_id = l.target_record_id;
```

| Table | Content |
| :-- | :-- |
| `_records` | Every record, cells as JSON keyed by field id. |
| `_links` | One row per linked record. |
| `_attachments`, `_files` | Which attachments are in which cell, and the saved file with its size and SHA-256. |
| `_tables`, `_fields`, `_views` | The schema, with field options such as select choices and formulas as JSON. |
| `_removed_records` | Records that were deleted in the base after they were archived. |
| `_runs`, `_meta` | When each pull ran and what it changed. |

Cells with more than one value, such as linked records and multiple selects, are JSON text in the views. If two names
differ only by case, the second gets `_2`. Table names that start with `_` or `sqlite_` get the prefix `table`.

## How later pulls work

- All records are listed again, because the API does not report deletions. Only rows that differ are written, and only
  attachments that are not on disk are downloaded.
- The pull works on a copy of the database, and replaces `archive.db` only when the whole base was read. If it fails, the
  archive stays as it was, and files that were already downloaded are used next time.
- Nothing deleted in the base is deleted from the archive. Records move to `_removed_records` and files stay.
- `previous.db` holds one earlier state. To keep more, copy `archive.db` somewhere with a date. `diff` accepts database
  files as well as folders.

A pull uses about one API call per 100 records, plus one per table and two per run. Attachment downloads are not API calls,
except when a link has expired. Airtable's plans can have a monthly limit: its help page lists 1,000 calls per workspace on
the Free plan and 100,000 on Team (read on 2026-12-28).

## Token and privacy

- The token is read only from `AIRTABLE_TOKEN`. It is never printed or stored, and there is no option that would put it in
  your shell history.
- It is sent only to the API address. Attachment hosts do not receive it, and API redirects are not followed.
- basecrate only sends GET requests. Two read scopes are enough.
- **The archive is a full, unencrypted copy of your data.** Store it accordingly.

## Limits

- Tested against a local fake only, as stated above. Two things the documentation leaves open are handled by
  assumption: any 4xx answer for an attachment link is treated as an expired link and renewed once, and cells with formula
  errors are stored as they arrive.
- It is an archive, not a restore tool. Nothing is written to a base.
- Not included, because the endpoints used do not return them: revision history, automations, interfaces, extensions, and
  the filters and sorts of views. Comments are not archived either.
- Attachments shown through a lookup field are listed by name; the file is saved from the table that holds it.
- The records of one table are held in memory during a pull, and the page loads a whole table at a time, so very large
  tables make a slow page. Use `archive.db` for those.
- `diff` compares tables, fields and records, not views. It works on two archives of the same base.
- Bases are read one after another, at no more than four requests per second.

## Similar tools

[airtable-export](https://pypi.org/project/airtable-export/) writes tables to JSON, YAML or SQLite.
[airtable-to-sqlite](https://pypi.org/project/airtable-to-sqlite/) saves a base to a SQLite file. If you need only the
records, they may be enough.

## Development

See [CONTRIBUTING.md](https://github.com/UjwalAKrishna/basecrate/blob/main/CONTRIBUTING.md). The documentation pages the
client was built from are listed in [SPEC.md](https://github.com/UjwalAKrishna/basecrate/blob/main/SPEC.md). To report a
vulnerability, see [SECURITY.md](https://github.com/UjwalAKrishna/basecrate/blob/main/SECURITY.md).

The website in `website/` is static and needs no build. `wrangler.toml` sets it up for Cloudflare Pages.

## Licence

[MIT](https://github.com/UjwalAKrishna/basecrate/blob/main/LICENSE)
