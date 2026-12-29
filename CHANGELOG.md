# Changelog

All notable changes to this project are documented here. The format follows Keep a Changelog and the project uses
Semantic Versioning.

## [1.0.0] - 2026-12-29

Initial release.

### Added

- `bases` lists the bases a token can read.
- `pull` archives whole bases to SQLite and files: schema, records, linked records and attachments. Later pulls write only
  what changed.
- A browsable page in each archive that opens from disk.
- `diff` shows schema, record and field changes between two archives, or since the last pull.
