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

Live at **https://stock-excel-rho.vercel.app** (Vercel Hobby, no card needed).

| Part | Service | What it does |
|---|---|---|
| Website + API | Vercel (FastAPI, `app/main.py`, `vercel.json`) | Serverless; each request may run up to 300 s |
| Database | Neon free Postgres | Lists and saved sheets (`DATABASE_URL`) |
| Daily update | Vercel Cron (`vercel.json`, 10:45 UTC = 4:15 PM IST, Mon–Fri) | Calls `GET /api/cron/daily` with `CRON_SECRET` |

Setup / redeploy (from this folder):
1. `neon init` links the Neon project and writes `DATABASE_URL` to `.env.local` (never committed).
2. `vercel link`, then add `DATABASE_URL` (pooled) and `CRON_SECRET` with `vercel env add <NAME> production`.
3. `vercel deploy --prod`. The Vercel project is not connected to GitHub, so a push does not redeploy by itself.

`render.yaml` and `Dockerfile` remain for hosts that run containers; `.github/workflows/daily.yml` is a manual
backup for the daily job.

Limits: list links are the only protection (keep yours private); at most 50 stocks per list; saved sheets of lists
unused for 180 days are removed. Prices come from Yahoo Finance and may be delayed or blocked from cloud servers.
For information only — not investment advice.
