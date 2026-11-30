# Transcript engine

Captures on-record executive remarks, extracts signals (guidance, supply/demand, theme statements, wording
drift, evasions, analyst focus) with exact short quotes, links them to the X consensus calls/theses and the
theme engine's themes, and runs theme deep dives (obvious vs hidden beneficiaries, at-risk names).

Python 3.11+, standard library (+ `pypdf`, `reportlab`). Free sources: SEC EDGAR, Motley Fool transcript
archive, company IR pages, user drop-ins. Data and reports stay local (git-ignored). See `RUNBOOK.md`.
