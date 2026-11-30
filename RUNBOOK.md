# Transcript engine: how a run works (on demand)

The building chat has no shell on the laptop: the user runs the commands below in a Command Prompt opened in
`E:\Claude_Projects\Transcripts`; Claude stages the results, analyses them and commits back.

## The desk (how Claude starts runs: no typing, no desktop control)
Same pattern as the X desk (127.0.0.1:8765): `runner.py` serves **http://127.0.0.1:8766** on the laptop. Claude opens
that page in your Chrome (Claude in Chrome) and starts `run.py` commands from it, then reads the log there.
Only engine commands are accepted (`doctor, fetch, report, deepdive, backfill, quartr-*, audio, preview, scorecard,
calls, pip-install`, ...), one at a time, from the desk page only (other websites cannot trigger runs).
Start it once per boot with `start_desk.bat`, or install it at logon (PowerShell, once):
```powershell
$py = (Get-Command pythonw).Source
$a = New-ScheduledTaskAction -Execute $py -Argument 'runner.py' -WorkingDirectory 'E:\Claude_Projects\Transcripts'
$t = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$s = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -StartWhenAvailable
Register-ScheduledTask -TaskName 'Transcript Engine Desk' -Action $a -Trigger $t -Settings $s -Force
Start-ScheduledTask -TaskName 'Transcript Engine Desk'
```
This only keeps the desk listening; runs still happen on demand.

## One-time setup (user)
```bat
python -m pip install -r requirements.txt
python run.py doctor
```
`doctor` must show the X and Themes folders [OK] and "SEC contact [OK]" (reused read-only from the theme
engine's `config\sources.json`; or set `sec_contact_email` in `config\settings.json`).

## Routine run ("run transcripts")
1. User: `python run.py v0 --top 10` (universe + calendar + inbox + fetch latest event per name + coverage).
   Or pick names: `python run.py fetch --tickers NVDA,MU,ASTS`. Each source prints a line; one failing
   source never stops the others. A "blocked" source is not retried with tricks.
2. Claude: stage `data\coverage\<date>.json`, `data\transcripts\**`, `data\calendar.json`,
   `data\universe.json`; check signals against the text (quotes exact, direction and confidence sensible);
   write `data\analysis\<date>.json` ({summary_points, notes{TICKER}, caveats}).
3. User or Claude (offline step): `python run.py report` -> `reports\<date>_transcripts.pdf` (+ .json).
   Claude can run this step in the chat workspace on staged copies and commit the PDF back.

## Inbox
Save any transcript (text, HTML, PDF) to `inbox\` as `TICKER_YYYY-MM-DD_title.txt` (or put `ticker:` / `date:`
lines at the top), then `python run.py inbox`. Files move to `inbox\processed\`.

## Theme deep dive ("deep dive <theme>")
1. Claude writes `config\deepdive\<slug>.json` (theme card, search terms, candidates to confirm or drop).
2. User: `python run.py deepdive <slug>` (SEC full-text search -> opens the best documents -> ranks).
   Stages can be rerun alone: `--stage search|quotes|rank`.
3. Claude: stage `data\deepdive\<slug>\*.json` + the dossier, check quotes, write
   `data\deepdive\<slug>\analysis.json` ({summary_points, verdict, notes{TICKER}}), rerun `--stage rank`.
   Output: `reports\deepdive\<date>_<slug>.pdf` + `.json`.

## Quartr (v1b)
Setup: `QUARTR_SETUP.md` (you do all sign-ins). Then `quartr-doctor`, `quartr-dry-run --ticker ASTS`, and only
after both pass `quartr-pull --tickers A,B` or `quartr-pull --deepdive <slug>` (names in the dossier without a call
transcript + dropped candidates), followed by `deepdive <slug> --stage search` and `--stage rank`.
Pace and cap: `config\quartr.json`. Screens read are dumped to `data\raw\quartr\_dumps\`.

## v2-v4
- `backfill [--tickers ..]`: previous call + results filing per name, then re-extraction (drift, metrics added/dropped).
- `audio --source <URL|file> --ticker T --event-type conference --title "..." --date YYYY-MM-DD` (Groq key in
  `api_key.env` as `GROQ_API_KEY=...`).
- `preview` (events in 14 days) / `scorecard` (events in 7 days) / `calls` (optional X calls file, handle `transcript`).
