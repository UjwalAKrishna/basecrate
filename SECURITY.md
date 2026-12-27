# Security Policy

## Supported Versions

Only the latest release of basecrate receives security fixes.

## Reporting a Vulnerability

Please do not open a public issue for security problems. Report them privately using GitHub private vulnerability
reporting on this repository: open the **Security** tab, choose **Report a vulnerability**, and submit the form. You
will receive a response through that advisory thread.

Include the affected version, the steps to reproduce, and the expected and actual behaviour. Remove tokens and real data
from anything you share.

## What to protect

- **The token.** It is read from `AIRTABLE_TOKEN`, sent only to the API address, and never printed or written to the
  archive. Give it only the scopes `data.records:read` and `schema.bases:read`, and only the bases you archive.
- **The archive.** It is a full, unencrypted copy of your data. Keep it out of repositories and shared folders, and do not
  attach it to issues.
