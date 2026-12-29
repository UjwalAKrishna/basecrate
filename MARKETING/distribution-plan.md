# Distribution plan

## Positioning

- Who: people who run part of their work in Airtable bases and want a copy they can open without the service: small
  agencies, non-profits, operations staff, and developers who look after bases for others.
- What it does in one line: whole bases to SQLite, attachment files and an offline page, with a diff between pulls.
- Always say: unofficial and unaffiliated. Do not use the service's logo, colours or screenshots.
- Until someone has run it against a real base, say so in every post, as the README does.

## Repository description and topics

> Archive whole Airtable bases to SQLite, attachment files and an offline HTML page. Unofficial.

Topics: `airtable`, `airtable-backup`, `airtable-export`, `backup`, `archive`, `data-export`, `sqlite`, `offline`,
`attachments`, `cli`, `python`.

## Before the release

- [ ] **Run it against a real base** with a read-only token: one with attachments, linked records, formulas and more than
      100 records. Compare the counts, open the page, pull again and check that nothing is reported as changed. Then update
      the "Not yet run against the live service" notice in the README, the FAQ on the website and SPEC.md.
- [ ] Let CI run once on Linux and Windows. It has not run yet because of the account's Actions spending limit.
- [ ] Make the repository public and turn on private vulnerability reporting.
- [ ] On PyPI, add a pending trusted publisher: project `basecrate`, owner `UjwalAKrishna`, repository `basecrate`, workflow
      `release.yml`, environment `pypi`. Create the GitHub environment `pypi`.
- [ ] Set the release date in `CHANGELOG.md`.

## Release

1. Merge `develop` into `main` through a pull request, with a merge commit.
2. Tag `v1.0.0` on `main` and push the tag. The workflow publishes to PyPI and creates the GitHub release.
3. Check `uvx basecrate --version` on a clean machine.
4. Deploy the site: `npx wrangler pages deploy website --project-name basecrate --branch main`.

## Channels

| Channel | Angle | Note |
| :-- | :-- | :-- |
| Airtable community forum | People ask there for a whole-base export | Read the forum's rules on promoting tools first. Answer existing threads only where it solves the question. |
| r/Airtable, r/selfhosted, r/DataHoarder | Local copy, files included, opens offline | Follow each community's self-promotion rule. |
| Hacker News, Show HN | SQLite as an archive format, the offline page | Link to the repository. |
| Datasette and SQLite communities | The database works with their tools | Mention the views and `_links`. |
| GitHub topics and PyPI keywords | Search | Set at release. |

## Similar tools to acknowledge

airtable-export and airtable-to-sqlite cover records. Name them when someone needs only that. Do not claim that nothing
else exists: there are hosted backup services and other scripts.

## What to measure

PyPI downloads, issues that mention real bases, and which field types cause reports. No targets are set.
