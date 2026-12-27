"""FastAPI app: personal stock lists, daily Excel sheets by date, and the web page.

Anyone can open the site. Each visitor gets a personal list with a private link (/?list=<id>);
whoever has that link can see and change that list.
"""
from __future__ import annotations

import hmac
import logging
import os
import re
import threading
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path

from fastapi import FastAPI, Header, HTTPException, Request, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import data, db, sheets, timeutil

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
STATIC = Path(__file__).resolve().parent.parent / "static"
LIST_ID = re.compile(r"^[A-Za-z0-9_-]{8,40}$")


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init_db()
    yield


app = FastAPI(title="Stock Excel", lifespan=lifespan, docs_url=None, redoc_url=None)


class NewStock(BaseModel):
    symbol: str = Field(min_length=1, max_length=40)
    name: str | None = Field(default=None, max_length=200)
    targetPrice: float | None = Field(default=None, gt=0, lt=10_000_000)
    sellPrice: float | None = Field(default=None, gt=0, lt=10_000_000)
    category: str | None = Field(default=None, max_length=60)


class NewCategory(BaseModel):
    name: str = Field(max_length=60)


class StockUpdate(BaseModel):
    """Only the fields that are sent change. targetPrice = price to buy, sellPrice = price to sell,
    profitPct = the profit % between them (sending it sets the sell price). Category null/empty/'Other' = none."""
    targetPrice: float | None = Field(default=None, gt=0, lt=10_000_000)
    sellPrice: float | None = Field(default=None, gt=0, lt=10_000_000)
    profitPct: float | None = Field(default=None, gt=-100, lt=1_000_000)
    category: str | None = Field(default=None, max_length=60)


# ---------------------------------------------------------------- helpers

class RateLimit:
    """Small in-memory limit per client address (one server process)."""

    def __init__(self, limit: int, per_seconds: int):
        self.limit, self.per = limit, per_seconds
        self.hits: dict[str, deque] = defaultdict(deque)
        self.lock = threading.Lock()

    def check(self, key: str) -> None:
        now = time.monotonic()
        with self.lock:
            q = self.hits[key]
            while q and q[0] < now - self.per:
                q.popleft()
            if len(q) >= self.limit:
                raise HTTPException(429, "Too many requests, please try again in a few minutes")
            q.append(now)


new_list_limit = RateLimit(20, 3600)
heavy_limit = RateLimit(60, 600)  # refresh / rebuild a past date (each downloads prices)


def client_ip(request: Request) -> str:
    fwd = request.headers.get("x-forwarded-for", "")
    return fwd.split(",")[0].strip() if fwd else (request.client.host if request.client else "?")


def need_list(list_id: str) -> str:
    if not LIST_ID.match(list_id) or not db.touch_list(list_id):
        raise HTTPException(404, "This list link is not valid. Open the site without a link to start a new list.")
    return list_id


def parse_day(value: str) -> date:
    try:
        d = date.fromisoformat(value)
    except ValueError:
        raise HTTPException(400, "Date must be YYYY-MM-DD")
    if d > timeutil.today_ist():
        raise HTTPException(400, "That date is in the future")
    if d < date(2000, 1, 1):
        raise HTTPException(400, "Date is too far in the past")
    return d


# ---------------------------------------------------------------- lists & stocks

@app.post("/api/lists", status_code=201)
def create_list(request: Request):
    new_list_limit.check(client_ip(request))
    return {"id": db.create_list()}


@app.get("/api/lists/{list_id}")
def get_list(list_id: str):
    need_list(list_id)
    return {"id": list_id, "today": timeutil.today_ist().isoformat()}


@app.get("/api/search")
def search(q: str = ""):
    try:
        return data.search(q[:60])
    except data.UpstreamError as e:
        raise HTTPException(502, str(e))


@app.get("/api/lists/{list_id}/stocks")
def list_stocks(list_id: str):
    return db.list_stocks(need_list(list_id))


@app.post("/api/lists/{list_id}/stocks", status_code=201)
def add_stock(list_id: str, body: NewStock):
    need_list(list_id)
    symbol = body.symbol.strip().upper()
    if "." not in symbol:
        symbol += ".NS"
    if not re.fullmatch(r"[A-Z0-9&_-]{1,30}\.(NS|BO)", symbol):
        raise HTTPException(422, "Only NSE (.NS) and BSE (.BO) stocks are supported")
    current = db.list_stocks(list_id)
    if len(current) >= db.MAX_STOCKS:
        raise HTTPException(422, f"A list can hold up to {db.MAX_STOCKS} stocks")
    if any(s["symbol"] == symbol for s in current):
        raise HTTPException(409, f"{symbol} is already in your list")
    name = (body.name or "").strip()
    if not name:
        try:
            match = next((r for r in data.search(symbol.split(".")[0]) if r["symbol"] == symbol), None)
        except data.UpstreamError:
            match = None
        name = match["name"] if match else symbol
    # A category picked on the page wins; otherwise Yahoo's sector/industry decides.
    category = (resolve_category(list_id, body.category) or "") if body.category else sheets.find_category(symbol)
    return db.add_stock(list_id, symbol, name, body.targetPrice, category, body.sellPrice)


def resolve_category(list_id: str, value: str | None) -> str | None:
    """The list's own spelling of a category name; None for 'Other' or empty; 422 if the list has no such category."""
    value = " ".join((value or "").split())
    if not value or value.lower() == db.OTHER.lower():
        return None
    for name in db.list_category_names(list_id):
        if name.lower() == value.lower():
            return name
    raise HTTPException(422, f"There is no category called {value}")


@app.get("/api/lists/{list_id}/categories")
def list_categories(list_id: str):
    return db.list_category_names(need_list(list_id))


@app.post("/api/lists/{list_id}/categories", status_code=201)
def add_category(list_id: str, body: NewCategory):
    try:
        return {"name": db.add_category(need_list(list_id), body.name)}
    except ValueError as e:
        raise HTTPException(422, str(e))


@app.patch("/api/lists/{list_id}/categories/{name}")
def rename_category(list_id: str, name: str, body: NewCategory):
    """Rename a category; its stocks go with it."""
    try:
        new = db.rename_category(need_list(list_id), name, body.name)
    except ValueError as e:
        raise HTTPException(422, str(e))
    if new is None:
        raise HTTPException(404, "Category not found")
    return {"name": new}


@app.delete("/api/lists/{list_id}/categories/{name}", status_code=204)
def delete_category(list_id: str, name: str):
    """Deletes the category only; its stocks stay in the list, under Other."""
    if not db.delete_category(need_list(list_id), name):
        raise HTTPException(404, "Category not found")


@app.patch("/api/lists/{list_id}/stocks/{stock_id}")
def update_stock(list_id: str, stock_id: int, body: StockUpdate):
    list_id = need_list(list_id)
    fields = body.model_fields_set
    # Every database trip costs time, so the stock is only read first when its current values are needed.
    s = None
    if "category" in fields or ("profitPct" in fields and body.profitPct is not None and "targetPrice" not in fields):
        s = db.list_stock(list_id, stock_id)
        if s is None:
            raise HTTPException(404, "Stock not found")
    if "category" in fields:
        s = db.set_category(list_id, stock_id, resolve_category(list_id, body.category))
    prices: dict[str, float | None] = {}
    if "targetPrice" in fields:
        prices["target_price"] = body.targetPrice
    if "sellPrice" in fields:
        prices["sell_price"] = body.sellPrice
    if "profitPct" in fields:  # the profit % is the one to follow: it decides the sell price
        if body.profitPct is None:
            prices["sell_price"] = None
        else:
            buy = prices["target_price"] if "target_price" in prices else s["targetPrice"]
            if not buy:
                raise HTTPException(422, "Set the target price to buy first, then the profit % can work out the sell price")
            sell = db.sell_from_pct(buy, body.profitPct)
            if sell <= 0:
                raise HTTPException(422, "That profit % gives a sell price of zero or less")
            prices["sell_price"] = sell
    if prices:
        s = db.update_prices(list_id, stock_id, **prices)
    elif s is None:
        s = db.list_stock(list_id, stock_id)
    if s is None:
        raise HTTPException(404, "Stock not found")
    return s


@app.delete("/api/lists/{list_id}/stocks/{stock_id}", status_code=204)
def delete_stock(list_id: str, stock_id: int):
    if not db.delete_stock(need_list(list_id), stock_id):
        raise HTTPException(404, "Stock not found")


# ---------------------------------------------------------------- sheets

@app.get("/api/lists/{list_id}/sheets")
def list_sheets(list_id: str):
    return {"today": timeutil.today_ist().isoformat(), "sheets": sheets.list_saved(need_list(list_id))}


@app.post("/api/lists/{list_id}/sheets/refresh")
def refresh_today(list_id: str, request: Request):
    need_list(list_id)
    heavy_limit.check(client_ip(request))
    return sheets.generate(list_id, timeutil.today_ist())


@app.get("/api/lists/{list_id}/sheets/{day}")
def get_sheet(list_id: str, day: str, request: Request):
    need_list(list_id)
    d = parse_day(day)
    if db.get_snapshot(list_id, d.isoformat()) is None:
        heavy_limit.check(client_ip(request))
    return sheets.get(list_id, d)


@app.get("/api/lists/{list_id}/sheets/{day}/download")
def download_sheet(list_id: str, day: str, request: Request, category: str | None = None):
    """The Excel file; with ?category=Name only that category's stocks (?category=Other for uncategorised)."""
    payload = get_sheet(list_id, day, request)
    suffix = ""
    if category:
        wanted = resolve_category(list_id, category) or db.OTHER
        payload = sheets.only_category(payload, wanted)
        suffix = "_" + re.sub(r"[^A-Za-z0-9]+", "-", wanted).strip("-")
    return Response(
        sheets.workbook_bytes(payload),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="stocks_{payload["date"]}{suffix}.xlsx"'},
    )


# ---------------------------------------------------------------- daily job
# Runs inside the request (serverless hosts such as Vercel stop work once the response is sent).
# Vercel Cron calls GET with "Authorization: Bearer <CRON_SECRET>"; other schedulers may POST with X-Cron-Secret.

def _run_daily(given: str) -> dict:
    secret = os.environ.get("CRON_SECRET", "")
    if not secret or not hmac.compare_digest(given.encode(), secret.encode()):
        raise HTTPException(403, "Forbidden")
    today = timeutil.today_ist()
    if today.weekday() >= 5:
        return {"date": today.isoformat(), "skipped": "weekend"}
    return sheets.generate_all(today)


@app.get("/api/cron/daily")
def cron_daily_vercel(authorization: str = Header(default="")):
    return _run_daily(authorization.removeprefix("Bearer "))


@app.post("/api/cron/daily")
def cron_daily(x_cron_secret: str = Header(default="")):
    return _run_daily(x_cron_secret)


@app.get("/healthz")
def health():
    return {"ok": True}


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})


app.mount("/", StaticFiles(directory=STATIC), name="static")
