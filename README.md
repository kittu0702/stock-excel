# Stock Excel

A website where anyone can keep a list of NSE/BSE stocks and get it as an Excel sheet (layout of the original
`Book1.xlsx`) for every trading day, and download the sheet for any date.

- **No sign-up.** Each visitor gets a personal list with a private link (`/?list=…`). Bookmark it to come back
  from any device; anyone you share it with can see and change that list.
- **Daily update** at 4:15 PM IST, Monday–Friday, for every list opened in the last 30 days.
- **Any date**: a day that was never saved is rebuilt from price history (using the list's current stocks).

## Excel columns

| Columns | Content |
|---|---|
| A–I | Sr. No., Stock Name, Current Price, Target Price, 52-Week Low, 52-Week High, Previous 1st/2nd/3rd Day closing price |
| J–AM | Day -1 … Day -30: closing prices of the last 30 trading days (dates in the header) |
| AN–AP | % From Target (green = target reached), Symbol, Price Date |

The **Info** sheet says when and how the file was made. A blank price means the source had no price that day.

## Run on your PC

```powershell
powershell -ExecutionPolicy Bypass -File .\run.ps1
```
Opens http://127.0.0.1:8010 and stores data in `data\app.db` (SQLite). `install-task.ps1` registers a Windows
task that runs the daily update locally at 4:15 PM.

Tests: `.venv\Scripts\python -m pytest`

## Online (free)

| Part | Service | What it does |
|---|---|---|
| Website + API | Render free web service (`render.yaml`) | Sleeps after 15 min idle; first visit then takes ~1 min |
| Database | Neon free Postgres | Lists and saved sheets (`DATABASE_URL`) |
| Daily update | GitHub Actions (`.github/workflows/daily.yml`) | Wakes the site and calls `POST /api/cron/daily` |

Setup:
1. **Neon**: create a project, copy the connection string (`postgresql://…?sslmode=require`).
2. **Render**: New → Blueprint → pick this repository. Paste the Neon string as `DATABASE_URL`. Deploy.
3. **GitHub** → Settings → Secrets and variables → Actions → add `APP_URL` (your Render address, e.g.
   `https://stock-excel.onrender.com`) and `CRON_SECRET` (copy it from Render → Environment).
4. Actions → Daily sheets → Run workflow, to check it once.

Limits: list links are the only protection (keep yours private); at most 50 stocks per list; saved sheets of lists
unused for 180 days are removed. Prices come from Yahoo Finance and may be delayed or blocked from cloud servers.
For information only — not investment advice.
