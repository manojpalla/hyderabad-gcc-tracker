# Hyderabad GCC Analytics Tracker

Every day at 9:00 AM IST this checks the job boards of the companies opening or expanding
Global Capability Centres (GCCs) in Hyderabad in 2026, and emails you every open
**Hyderabad analytics / data / BI role whose posting asks for 10+ years of experience**.
It runs for free on GitHub Actions.

## What the email contains
- **NEW TODAY**: qualifying roles first seen in this run.
- **ALL OPEN (10+ years)**: every qualifying role still open, with the years asked, location,
  the date it was first seen, and the apply link.
- **NEAR MATCHES**: postings asking for 8+ or 9+ years.
- Companies whose career sites can't be read automatically (check those by hand), a
  per-company count, and any fetch problems.

A role qualifies when its description asks for 10+ years, or gives a range that reaches 10
and starts at 8 or more (for example 8-12 or 9-13 years). Postings that don't state years
are left out.

## Input
The 45 companies named in the Hyderabad 2026 GCC tracker screenshot (new centres,
expansions, and the notable-developments list). They are in `config.yaml` with the job
board each one uses. 11 of them (HSBC, UBS, Zurich, BASF, HEINEKEN, L'Oreal,
ArcelorMittal, isolved, Theom, Itineris, Octave Intelligence) use career sites the bot can't
read; they are listed in every email as "check by hand".

## Setup (one time)
1. Create a Gmail App Password (needs 2-Step Verification):
   https://myaccount.google.com/apppasswords
2. In this GitHub repo: Settings > Secrets and variables > Actions > New repository secret:
   - `EMAIL_USER`: the Gmail address that sends the email
   - `EMAIL_APP_PASSWORD`: the 16-character app password
   - `EMAIL_TO`: the address that receives the email
3. Actions tab > "hyderabad-gcc-tracker" > Run workflow, to get the first email now.
   After that it runs by itself every day.

## Run locally (Windows PowerShell)
```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
$env:NO_EMAIL="1"; .\.venv\Scripts\python.exe -m tracker.gcc   # prints the report, no email
```

## Files
- `config.yaml`: companies, title keywords, years threshold (`min_years`, `near_years`).
- `tracker/gcc.py`: scanning, years-of-experience parsing, report and email.
- `tracker/fetchers.py`: readers for Workday, Greenhouse, SmartRecruiters, Workable,
  Recruitee and Schwab's career site.
- `data/gcc_seen.json`: jobs already seen (with their parsed years), committed by the
  workflow after each run so "NEW" works and repeat runs are fast.
- `data/gcc_jobs.csv`: the current list of qualifying roles.

The first run takes about 10 minutes because it reads every job description; later runs
only read new postings. The bot finds and reports jobs; it does not apply.
