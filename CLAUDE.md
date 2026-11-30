# Transcript engine: instructions for Claude

Standalone system that captures what executives say on the record (earnings calls, conferences, fireside
chats, investor days, interviews, podcasts, testimony), extracts signals with exact short quotes, and feeds
them to the X consensus report and the theme engine through drop-in files. Design brief and live
**Status** section: claude.ai project "X_Big Picture", doc `claude/transcript-engine-design.md`. Read its
Status section first.

## Rules that always apply
- Separate system. Never change anything in `E:\Claude_Projects\X` or `E:\Claude_Projects\Themes`
  (code, skills, reports, schedules). Their files are read-only inputs; missing ones never stop a run.
- Ask the user first before anything that posts or types anywhere, downloads from a site not already
  approved, costs credits, needs an API key, or adds a paid transcript feed.
- Quartr is on hold: don't use or plan around it. Yahoo's transcripts are Quartr-supplied, so only their
  list is counted (`yahoo_bodies: false`) until the user decides.
- Never bypass paywalls, logins, app restrictions or bot protection; never reverse-engineer a private app API.
  Public pages are read politely (low rate, cached, private use).
- Never print or move key files (`api_key.env`); never commit `data/`, `reports/` or `inbox/` contents.
- Run `python -m pytest -q` before saying a code change works. Runs on demand only (no schedules).

## Use
See `RUNBOOK.md`. Output contract (other systems read these): `data/transcripts/<TICKER>/<date>_<slug>.json`,
`data/calendar.json`, `reports/deepdive/<date>_<slug>.json`, `reports/<date>_transcripts.pdf|json`.
