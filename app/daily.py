"""Daily job on your own PC (Windows Task Scheduler):  python -m app.daily

Online, Vercel Cron calls GET /api/cron/daily instead (see vercel.json). Both create today's sheet, on weekdays,
for every list opened in the last 30 days.
"""
from __future__ import annotations

import logging
import sys

from . import db, sheets, timeutil


def main() -> int:
    handlers: list[logging.Handler] = [logging.FileHandler(db.data_dir() / "daily.log", encoding="utf-8")]
    if sys.stderr is not None:  # pythonw.exe (used by the scheduled task) has no console
        handlers.append(logging.StreamHandler())
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", handlers=handlers, force=True)
    today = timeutil.today_ist()
    if today.weekday() >= 5 and "--force" not in sys.argv:
        logging.info("%s is a weekend, no sheet created", today)
        return 0
    db.init_db()
    try:
        result = sheets.generate_all(today)
    except Exception:
        logging.exception("Daily sheets for %s failed", today)
        return 1
    return 1 if result["failed"] else 0


if __name__ == "__main__":
    db.load_env_file()  # use the Neon DATABASE_URL from .env.local when present
    sys.exit(main())
