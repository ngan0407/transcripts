# Transcript engine: how a run works (on demand)

The building chat has no shell on the laptop: the user runs the commands below in a Command Prompt opened in
`E:\Claude_Projects\Transcripts`; Claude stages the results, analyses them and commits back.

## Automated runs (no typing)
Claude writes the commands to `jobs\next.txt` (one per line, only `run.py ...` lines or `pip install`), then starts
`run_job.bat` by double-clicking it in File Explorer (computer use; terminals cannot be typed into), waits for
`logs\last_run.done` and reads `logs\last_run.log`. You can also double-click `run_job.bat` yourself.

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
