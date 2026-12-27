"""Builds the daily sheet (layout of the original Book1.xlsx). Each list's sheet is saved per date in the
database; the .xlsx file is built from the saved data when someone downloads it."""
from __future__ import annotations

import io
import logging
from datetime import date, datetime, timedelta

from openpyxl import Workbook
from openpyxl.formatting.rule import FormulaRule
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from . import categories, data, db, timeutil

log = logging.getLogger(__name__)

PREV_DAYS = 30
LOOKBACK_DAYS = 400  # enough calendar days for the 52-week range


# ---------------------------------------------------------------- rows

def find_category(symbol: str) -> str | None:
    """Automatic category from Yahoo's sector/industry; '' when Yahoo has nothing (that is Other, decided);
    None if it can't be looked up right now (try again later)."""
    try:
        p = data.profile(symbol)
    except data.UpstreamError as e:
        log.warning("%s", e)
        return None
    cat = categories.category_for(p.get("sector"), p.get("industry"))
    return "" if cat in (None, categories.OTHER) else cat


def fill_categories(list_id: str) -> list[dict]:
    """The list's stocks, with a category worked out and saved for any that has none yet."""
    stocks = db.list_stocks(list_id)
    for s in stocks:
        if s.get("category") is None:  # '' means the user (or Yahoo) put it in Other: leave it
            cat = find_category(s["symbol"])
            if cat is not None:
                db.set_category(list_id, s["id"], cat or None)
                s["category"] = cat
    return stocks


def category_rank(order: list[str] | None, stocks: list[dict]):
    """Sort key putting stocks in the list's category order, with 'Other' (no category) last."""
    names = order if order is not None else sorted({s["category"] for s in stocks if s.get("category")}, key=str.lower)
    idx = {n.lower(): i for i, n in enumerate(names)}
    return lambda s: idx.get((s.get("category") or "").lower(), len(idx))


def build_rows(stocks: list[dict], asof: date, order: list[str] | None = None) -> list[dict]:
    """One row per stock, grouped by category (in the list's category order), with prices as of `asof`
    (last trading day on or before it)."""
    rows = []
    stocks = sorted(stocks, key=category_rank(order, stocks))  # stable: keeps list order inside a category
    for i, s in enumerate(stocks, start=1):
        row = {
            "sr": i, "name": s["name"], "symbol": s["symbol"], "target": s.get("targetPrice"),  # target = price to buy
            "sell": s.get("sellPrice"), "profitPct": db.profit_pct(s.get("targetPrice"), s.get("sellPrice")),
            "category": s.get("category") or categories.OTHER,
            "current": None, "priceDate": None, "low52": None, "high52": None,
            "prev": [], "pctFromTarget": None, "error": None, "note": None,
        }
        try:
            hist = data.history(s["symbol"], asof - timedelta(days=LOOKBACK_DAYS), asof)
        except data.UpstreamError as e:
            log.warning("%s", e)
            row["error"] = "Price source unavailable"
            rows.append(row)
            continue
        hist = [c for c in hist if c["date"] <= asof.isoformat()]
        if not hist:
            row["error"] = "No price data"
            rows.append(row)
            continue
        cur = hist[-1]
        year_ago = (date.fromisoformat(cur["date"]) - timedelta(days=365)).isoformat()
        window = [c for c in hist if c["date"] > year_ago]
        row["current"] = cur["close"]
        row["priceDate"] = cur["date"]
        row["low52"] = min(c["low"] for c in window)
        row["high52"] = max(c["high"] for c in window)
        row["prev"] = [{"date": c["date"], "close": c["close"]} for c in reversed(hist[:-1])][:PREV_DAYS]
        if any(c.get("nse") for c in window):
            row["note"] = "BSE history is incomplete at the source, so missing days use NSE prices"
        elif len(row["prev"]) < PREV_DAYS:
            row["note"] = f"The source has only {len(row['prev'])} earlier trading days for this stock"
        if row["target"]:
            row["pctFromTarget"] = round((row["current"] - row["target"]) / row["target"] * 100, 2)
        rows.append(row)
    return rows


# ---------------------------------------------------------------- workbook

HEADERS = [
    "Sr. No.", "Stock Name", "Current Price", "Target Price to Buy", "Target Price to Sell", "Profit % (Sell vs Buy)",
    "52-Week Low", "52-Week High",
    "Previous 1st Day (Closing Price)", "Previous 2nd Day (Closing Price)", "Previous 3rd Day (Closing Price)",
]
# Column numbers the formulas refer to (A=1 ...): D = buy, E = sell, F = profit %, C = current price.
COL_CURRENT, COL_BUY, COL_SELL, COL_PROFIT = 3, 4, 5, 6
HEAD_FILL = PatternFill("solid", fgColor="1F4E78")
HEAD_FONT = Font(bold=True, color="FFFFFF")
SUB_FILL = PatternFill("solid", fgColor="DDEBF7")
GREEN = PatternFill("solid", bgColor="C6EFCE", fgColor="C6EFCE")
INPUT_FILL = PatternFill("solid", fgColor="FFF9DB")  # pale yellow: cells you type into
RED_FONT = Font(color="9C0006")
GREEN_FONT = Font(color="006100", bold=True)
THIN = Side(style="thin", color="BFBFBF")
BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)
NUM = "#,##0.00"


def _prev_dates(rows: list[dict]) -> list[str]:
    """Shared dates for the 30 'previous day' columns: the latest 30 trading days seen across all stocks.

    Using one calendar keeps every column on the same date; a stock with no price that day shows a blank.
    """
    seen = {p["date"] for r in rows for p in r["prev"]}
    return sorted(seen, reverse=True)[:PREV_DAYS]


def workbook_bytes(payload: dict) -> bytes:
    """The .xlsx file for a saved sheet."""
    return write_workbook(payload["rows"], date.fromisoformat(payload["date"]), payload["rebuilt"],
                          payload.get("generatedAt"))


def write_workbook(rows: list[dict], asof: date, rebuilt: bool, generated_at: str | None = None) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "Stocks"
    dates = _prev_dates(rows)

    headers = list(HEADERS)
    for n in range(1, PREV_DAYS + 1):
        d = dates[n - 1] if n - 1 < len(dates) else None
        label = datetime.fromisoformat(d).strftime("%d-%b-%Y") if d else "—"
        headers.append(f"Day -{n}\n{label}")
    headers += ["% From Buy Target", "Symbol", "Price Date", "Category"]

    ws.append(headers)
    for col, _ in enumerate(headers, start=1):
        c = ws.cell(row=1, column=col)
        c.fill, c.font, c.border = HEAD_FILL, HEAD_FONT, BORDER
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    ws.row_dimensions[1].height = 45

    first_prev_col = len(HEADERS) + 1
    for r in rows:
        prev_by_date = {p["date"]: p["close"] for p in r["prev"]}
        prev_cols = [prev_by_date.get(d) for d in dates] + [None] * (PREV_DAYS - len(dates))
        rr = ws.max_row + 1  # the row this stock goes in; the formulas below point at it
        cur, buy, sell = (f"{get_column_letter(c)}{rr}" for c in (COL_CURRENT, COL_BUY, COL_SELL))
        # Profit % and % From Buy Target are formulas, so editing a price in Excel updates them at once.
        profit = f'=IF(AND(ISNUMBER({buy}),ISNUMBER({sell}),{buy}<>0),ROUND(({sell}-{buy})/{buy}*100,2),"")'
        from_buy = f'=IF(AND(ISNUMBER({cur}),ISNUMBER({buy}),{buy}<>0),({cur}-{buy})/{buy},"")'
        values = [
            r["sr"], r["name"], r["current"], r["target"], r.get("sell"), profit, r["low52"], r["high52"],
            *prev_cols[:3], *prev_cols,
            from_buy, r["symbol"], r["priceDate"] or r["error"], r.get("category") or categories.OTHER,
        ]
        ws.append(values)
        for col in range(1, len(values) + 1):
            c = ws.cell(row=rr, column=col)
            c.border = BORDER
            if 3 <= col < len(values) - 3:
                c.number_format = NUM
        ws.cell(row=rr, column=COL_PROFIT).number_format = '+0.00"%";-0.00"%";0.00"%"'
        ws.cell(row=rr, column=len(values) - 3).number_format = "+0.00%;-0.00%;0.00%"
        for col in (COL_BUY, COL_SELL):  # the cells meant to be typed into
            ws.cell(row=rr, column=col).fill = INPUT_FILL
        if r["error"]:
            ws.cell(row=rr, column=len(values) - 1).font = RED_FONT

    # Colours follow the numbers, so they stay right after an edit: green once the current price has reached
    # the buy target, red text while below it.
    last = ws.max_row
    cur0, buy0, from_buy_col = f"${get_column_letter(COL_CURRENT)}2", f"${get_column_letter(COL_BUY)}2", len(headers) - 3
    if last >= 2:
        reached = f"AND(ISNUMBER({cur0}),ISNUMBER({buy0}),{buy0}<>0,{cur0}>={buy0})"
        ws.conditional_formatting.add(f"{get_column_letter(COL_CURRENT)}2:{get_column_letter(COL_CURRENT)}{last}",
                                      FormulaRule(formula=[reached], fill=GREEN))
        pct_range = f"{get_column_letter(from_buy_col)}2:{get_column_letter(from_buy_col)}{last}"
        ws.conditional_formatting.add(pct_range, FormulaRule(formula=[reached], font=GREEN_FONT))
        ws.conditional_formatting.add(pct_range, FormulaRule(
            formula=[f"AND(ISNUMBER({cur0}),ISNUMBER({buy0}),{buy0}<>0,{cur0}<{buy0})"], font=RED_FONT))

    widths = {1: 8, 2: 38, 3: 14, 4: 16, 5: 16, 6: 16, 7: 14, 8: 14, 9: 17, 10: 17, 11: 17}
    for col in range(1, len(headers) + 1):
        ws.column_dimensions[get_column_letter(col)].width = widths.get(col, 13)
    ws.column_dimensions[get_column_letter(len(headers) - 2)].width = 16
    ws.column_dimensions[get_column_letter(len(headers) - 1)].width = 14
    ws.column_dimensions[get_column_letter(len(headers))].width = 26
    for col in range(first_prev_col, first_prev_col + PREV_DAYS):
        ws.cell(row=1, column=col).fill = PatternFill("solid", fgColor="2E75B6")
    ws.freeze_panes = "C2"
    ws.auto_filter.ref = ws.dimensions

    info = wb.create_sheet("Info")
    made = datetime.fromisoformat(generated_at) if generated_at else timeutil.now_ist()
    price_dates = sorted({r["priceDate"] for r in rows if r["priceDate"]})
    for k, v in [
        ("Sheet date", asof.isoformat()),
        ("Prices as of (last trading day)", price_dates[-1] if price_dates else "—"),
        ("Generated at (IST)", made.astimezone(timeutil.IST).strftime("%Y-%m-%d %H:%M")),
        ("How created", "Rebuilt later from historical prices" if rebuilt else "Daily update"),
        ("Stocks", len(rows)),
        ("Current Price", "Closing price on the sheet date (live price if created during market hours)"),
        ("Day -1 … Day -30", "Closing prices of the 30 trading days before the price date "
                              "(Previous 1st/2nd/3rd Day = Day -1/-2/-3). Blank = no price from the source that day"),
        ("Target Price to Buy / Sell", "The two pale-yellow columns are yours to edit. Type a new price in Excel and the "
                                      "percentages recalculate"),
        ("Profit % (Sell vs Buy)", "((Sell − Buy) ÷ Buy) × 100, a formula. To go the other way (set a profit % and get "
                                   "the sell price) use the app's page: a sheet can't follow both directions"),
        ("% From Buy Target", "(Current − Buy target) ÷ Buy target, a formula. Green = current price has reached the "
                              "buy target, red = still below it"),
        ("Category", "Stocks are grouped by category (banks, pharma, IT…) taken from Yahoo Finance's sector/industry"),
        ("Source", "Yahoo Finance (may be delayed). For information only — not investment advice."),
    ]:
        info.append([k, v])
        info.cell(row=info.max_row, column=1).font = Font(bold=True)
    for r in rows:
        if r.get("note"):  # sheets saved before notes existed have no "note" key
            info.append([f"Note: {r['symbol']}", r["note"]])
            info.cell(row=info.max_row, column=1).font = Font(bold=True)
    info.column_dimensions["A"].width = 32
    info.column_dimensions["B"].width = 80

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ---------------------------------------------------------------- storage

def generate(list_id: str, asof: date, rebuilt: bool = False) -> dict:
    """Build the sheet for one list and date, save it, and return it."""
    stocks = fill_categories(list_id)
    rows = build_rows(stocks, asof, db.list_category_names(list_id))
    payload = {
        "date": asof.isoformat(),
        "generatedAt": timeutil.now_ist().isoformat(timespec="seconds"),
        "rebuilt": rebuilt,
        "prevDates": _prev_dates(rows),
        "rows": rows,
    }
    db.save_snapshot(list_id, asof.isoformat(), payload)
    return payload


def get(list_id: str, asof: date) -> dict:
    """Saved sheet for a date; a past date that was never saved is rebuilt from price history.

    Today's sheet is rebuilt when the list has changed since it was saved. Past sheets are kept as they were.
    """
    saved = db.get_snapshot(list_id, asof.isoformat())
    if saved is not None and asof == timeutil.today_ist():
        fill_categories(list_id)  # stocks added before categories existed get theirs now
    if saved is not None and not is_stale(list_id, asof, saved):
        return saved
    return generate(list_id, asof, rebuilt=asof < timeutil.today_ist())


def is_stale(list_id: str, asof: date, saved: dict) -> bool:
    if asof != timeutil.today_ist():
        return False
    stocks = db.list_stocks(list_id)
    ordered = sorted(stocks, key=category_rank(db.list_category_names(list_id), stocks))
    now = [(s["symbol"], s.get("targetPrice"), s.get("sellPrice"), s.get("category") or categories.OTHER)
           for s in ordered]
    return now != [(r["symbol"], r["target"], r.get("sell"), r.get("category") or categories.OTHER)
                   for r in saved["rows"]]


def only_category(payload: dict, category: str) -> dict:
    """A copy of a saved sheet with just one category's stocks (renumbered), for a per-category download."""
    rows = [{**r, "sr": i} for i, r in enumerate(
        (r for r in payload["rows"] if (r.get("category") or categories.OTHER) == category), start=1)]
    return {**payload, "rows": rows, "prevDates": _prev_dates(rows)}


def list_saved(list_id: str) -> list[dict]:
    return db.list_snapshots(list_id)


def generate_all(asof: date) -> dict:
    """Daily job: today's sheet for every list opened in the last 30 days. Prices are cached, so a stock
    shared by many lists is downloaded once."""
    done, failed = 0, 0
    for list_id in db.active_list_ids():
        try:
            generate(list_id, asof)
            done += 1
        except Exception:
            log.exception("daily sheet failed for a list")
            failed += 1
    pruned = db.prune_inactive()
    log.info("daily %s: %d lists saved, %d failed, %d old sheets pruned", asof, done, failed, pruned)
    return {"date": asof.isoformat(), "lists": done, "failed": failed, "pruned": pruned}
