# Launch pack

Every text below assumes the live check in `distribution-plan.md` is done. If it is not, keep the sentence in brackets.

## One line

basecrate archives whole Airtable bases to SQLite, attachment files and a page that opens offline.

## Short description

basecrate is a small command line tool that reads a base through the public API and keeps it in a folder: a SQLite
database with one view per table, the attachment files themselves, and an HTML page that opens from disk. Later runs write
only what changed, and `diff` shows it. Python standard library only, MIT licence. Unofficial, not affiliated with Airtable.

## Show HN

**Title:** Show HN: Basecrate – Archive whole Airtable bases to SQLite and files

I wanted a copy of a base that still opens if the account does not. A CSV export covers one view of one table, and the
attachment links in it stop working after about two hours.

basecrate reads the schema, every record, the links and the attachments with a read-only token. You get a SQLite file where
each table is a view, a table of links to join on, the files with their hashes, and a static page with search and linked
records that loads nothing from the network.

Running it again lists the records, because the API does not report deletions, but writes only the rows that differ and
downloads only new files. Records deleted in the base are kept in the archive. `basecrate diff` prints what the last run
changed.

It does not restore into a base and it does not archive automations, interfaces, comments or revision history. It is
unofficial. [It has been tested only against a local fake built from the API documentation, so reports from real bases are
very welcome.]

    uvx basecrate pull --all

## Community post

**Title:** Free command line tool to keep an offline copy of whole bases, attachments included

I made an open source tool that saves whole bases to your own computer: all tables, linked records and the attachment
files. The result is a folder with a page you open in the browser and a SQLite database. You need a personal access token
with the two read scopes, and Python. It only reads, so it cannot change your base, and it cannot restore one either.
[It has not been run against many real bases yet, so please check your first archive.] It is not an Airtable product.

## Short post

Your base, in a folder you own: SQLite, the attachment files, and a page that opens offline. Run it again and see what
changed. Free, open source, unofficial.

uvx basecrate pull --all

## Assets

| File | Use |
| :-- | :-- |
| `assets/demo.mp4`, `assets/demo.gif` | Demo, 45 seconds, no sound, recorded against the sample API |
| `assets/og-preview.png` | Social card, 1280 x 640 |
| `assets/page.png` | The browsable page |
| `assets/logo.svg` | Logo |

## Likely questions

- **Does it use my API quota?** Yes: about one call per 100 records, plus one per table and two per run.
- **Is it safe to give it a token?** Use only the two read scopes. The token stays in the environment and goes only to the
  API. The code that handles it is `src/basecrate/client.py`.
- **Why not CSV?** Links, attachments and the schema do not fit in it. SQLite can export CSV when you need it.
- **Can it run on a schedule?** Yes, with cron or Task Scheduler. Exit code 1 means something is missing, 2 means the pull
  failed.
