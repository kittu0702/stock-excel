"""Storage: SQLite on your PC, Postgres online (set DATABASE_URL). One personal stock list per visitor."""
from __future__ import annotations

import json
import os
import secrets
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import (Boolean, Column, DateTime, Float, ForeignKey, Integer, MetaData, String, Table, Text,
                        UniqueConstraint, create_engine, delete, func, insert, inspect, select, text, update)
from sqlalchemy.engine import Engine

ROOT = Path(__file__).resolve().parent.parent
MAX_STOCKS = 50

# The three stocks from the original Book1.xlsx; every new list starts with them.
SEED = [
    ("RELIANCE.NS", "Reliance Industries Limited"),
    ("TCS.NS", "Tata Consultancy Services Limited"),
    ("APOLLOHOSP.NS", "Apollo Hospitals Enterprise Limited"),
]

SEED_CATEGORY = {"RELIANCE.NS": "Oil & Gas", "TCS.NS": "IT & Software", "APOLLOHOSP.NS": "Hospitals & Healthcare"}

meta = MetaData()
lists = Table(
    "lists", meta,
    Column("id", String(40), primary_key=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("last_seen", DateTime(timezone=True), nullable=False),
)
stocks = Table(
    "stocks", meta,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("list_id", String(40), ForeignKey("lists.id", ondelete="CASCADE"), nullable=False, index=True),
    Column("symbol", String(40), nullable=False),
    Column("name", String(200), nullable=False),
    Column("target_price", Float),  # "Target price to buy"
    Column("position", Integer, nullable=False),
    Column("category", String(60)),
    Column("sell_price", Float),  # "Target price to sell"; the profit % is always worked out from the two
    UniqueConstraint("list_id", "symbol"),
)
list_categories_t = Table(
    "categories", meta,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("list_id", String(40), ForeignKey("lists.id", ondelete="CASCADE"), nullable=False, index=True),
    Column("name", String(40), nullable=False),
    Column("position", Integer, nullable=False),
    UniqueConstraint("list_id", "name"),
)
snapshots = Table(
    "snapshots", meta,
    Column("list_id", String(40), ForeignKey("lists.id", ondelete="CASCADE"), primary_key=True),
    Column("day", String(10), primary_key=True),
    Column("generated_at", String(40), nullable=False),
    Column("rebuilt", Boolean, nullable=False),
    Column("payload", Text, nullable=False),
)

_engine: Engine | None = None


def data_dir() -> Path:
    d = Path(os.environ.get("STOCK_EXCEL_DATA", ROOT / "data"))
    d.mkdir(parents=True, exist_ok=True)
    return d


def load_env_file(path: Path | None = None) -> bool:
    """Load KEY=VALUE pairs from .env.local (written by `neon init`) without overriding real env vars.

    Called only by entry points (the daily job); importing the app never reads it, so tests stay on SQLite.
    """
    path = path or ROOT / ".env.local"
    if not path.exists():
        return False
    from dotenv import load_dotenv  # installed with uvicorn[standard]
    return load_dotenv(path, override=False)


def database_url() -> str:
    url = os.environ.get("DATABASE_URL", "").strip()
    if not url:
        return f"sqlite:///{(data_dir() / 'app.db').as_posix()}"
    # Neon/Render give postgres:// or postgresql:// URLs; use the psycopg 3 driver.
    for prefix in ("postgres://", "postgresql://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url[len(prefix):]
    return url


def engine() -> Engine:
    global _engine
    if _engine is None:
        url = database_url()
        kw = {"pool_pre_ping": True} if url.startswith("postgresql") else {}
        _engine = create_engine(url, **kw)
    return _engine


def reset_engine() -> None:
    """Tests: forget the engine so a new DATABASE_URL / data folder takes effect."""
    global _engine
    if _engine is not None:
        _engine.dispose()
    _engine = None


def init_db() -> None:
    meta.create_all(engine())
    # Databases made before categories existed: add the column once (existing stocks stay uncategorised).
    cols = {c["name"] for c in inspect(engine()).get_columns("stocks")}
    with engine().begin() as c:
        if "category" not in cols:
            c.execute(text("ALTER TABLE stocks ADD COLUMN category VARCHAR(60)"))
        if "sell_price" not in cols:
            c.execute(text("ALTER TABLE stocks ADD COLUMN sell_price FLOAT"))


def _now() -> datetime:
    return datetime.now(timezone.utc)


# ---------------------------------------------------------------- lists

def create_list(seed: bool = True) -> str:
    list_id = secrets.token_urlsafe(9)  # 12 characters, hard to guess
    with engine().begin() as c:
        c.execute(insert(lists).values(id=list_id, created_at=_now(), last_seen=_now()))
        if seed:
            for i, (sym, name) in enumerate(SEED, start=1):
                c.execute(insert(stocks).values(list_id=list_id, symbol=sym, name=name, position=i,
                                                category=SEED_CATEGORY.get(sym)))
                if SEED_CATEGORY.get(sym):
                    _ensure_category(c, list_id, SEED_CATEGORY[sym])
    return list_id


def touch_list(list_id: str) -> bool:
    """Mark the list as used now; False if it doesn't exist."""
    with engine().begin() as c:
        return c.execute(update(lists).where(lists.c.id == list_id).values(last_seen=_now())).rowcount > 0


def list_exists(list_id: str) -> bool:
    with engine().connect() as c:
        return c.execute(select(lists.c.id).where(lists.c.id == list_id)).first() is not None


def active_list_ids(days: int = 30) -> list[str]:
    """Lists with at least one stock that were opened in the last `days` days."""
    since = _now() - timedelta(days=days)
    q = (select(lists.c.id).where(lists.c.last_seen >= since)
         .where(lists.c.id.in_(select(stocks.c.list_id))))
    with engine().connect() as c:
        return [r[0] for r in c.execute(q)]


def prune_inactive(days: int = 180) -> int:
    """Remove saved sheets of lists nobody has opened for `days` days (keeps the list itself)."""
    old = select(lists.c.id).where(lists.c.last_seen < _now() - timedelta(days=days))
    with engine().begin() as c:
        return c.execute(delete(snapshots).where(snapshots.c.list_id.in_(old))).rowcount


# ---------------------------------------------------------------- stocks

def _out(r) -> dict:
    return {"id": r.id, "symbol": r.symbol, "name": r.name, "targetPrice": r.target_price,
            "sellPrice": r.sell_price, "profitPct": profit_pct(r.target_price, r.sell_price), "category": r.category}


def profit_pct(buy: float | None, sell: float | None) -> float | None:
    """((sell - buy) / buy) * 100, or None when either price is missing."""
    if not buy or sell is None:
        return None
    return round((sell - buy) / buy * 100, 2)


def sell_from_pct(buy: float, pct: float) -> float:
    """The sell price that gives `pct` profit on `buy`."""
    return round(buy * (1 + pct / 100), 2)


def list_stocks(list_id: str) -> list[dict]:
    q = select(stocks).where(stocks.c.list_id == list_id).order_by(stocks.c.position, stocks.c.id)
    with engine().connect() as c:
        return [_out(r) for r in c.execute(q)]


def list_stock(list_id: str, stock_id: int) -> dict | None:
    with engine().connect() as c:
        r = c.execute(select(stocks).where((stocks.c.id == stock_id) & (stocks.c.list_id == list_id))).first()
    return _out(r) if r else None


def add_stock(list_id: str, symbol: str, name: str, target: float | None, category: str | None = None,
              sell: float | None = None) -> dict:
    with engine().begin() as c:
        pos = c.execute(select(func.coalesce(func.max(stocks.c.position), 0))
                        .where(stocks.c.list_id == list_id)).scalar() + 1
        if category:
            _ensure_category(c, list_id, category)
        new_id = c.execute(insert(stocks).values(list_id=list_id, symbol=symbol, name=name, target_price=target,
                                                 sell_price=sell, position=pos, category=category)).inserted_primary_key[0]
        return _out(c.execute(select(stocks).where(stocks.c.id == new_id)).one())


def set_category(list_id: str, stock_id: int, category: str | None) -> dict | None:
    """Put a stock in a category; None means Other, stored as '' so it is a choice (NULL = not decided yet,
    which the sheet fills in from Yahoo). The category is added to the list if it isn't there yet."""
    where = (stocks.c.id == stock_id) & (stocks.c.list_id == list_id)
    with engine().begin() as c:
        if category:
            _ensure_category(c, list_id, category)
        c.execute(update(stocks).where(where).values(category=category or ""))
        r = c.execute(select(stocks).where(where)).first()
        return _out(r) if r else None


# ---------------------------------------------------------------- categories (per list)

MAX_CATEGORIES = 30
OTHER = "Other"  # stocks without a category; always exists, can't be added or deleted


def _ensure_category(c, list_id: str, name: str) -> None:
    have = {n.lower() for (n,) in c.execute(select(list_categories_t.c.name).where(list_categories_t.c.list_id == list_id))}
    if name.lower() in have or name == OTHER:
        return
    pos = c.execute(select(func.coalesce(func.max(list_categories_t.c.position), 0))
                    .where(list_categories_t.c.list_id == list_id)).scalar() + 1
    c.execute(insert(list_categories_t).values(list_id=list_id, name=name, position=pos))


def list_category_names(list_id: str) -> list[str]:
    """The list's categories in the order they were made. Names used by stocks (e.g. from before this
    feature existed) are added first, so nothing is ever missing from the buttons."""
    with engine().begin() as c:
        for (name,) in c.execute(select(stocks.c.category).where(stocks.c.list_id == list_id)
                                 .where(stocks.c.category.is_not(None)).where(stocks.c.category != "")
                                 .distinct().order_by(stocks.c.category)).all():
            _ensure_category(c, list_id, name)
        q = select(list_categories_t.c.name).where(list_categories_t.c.list_id == list_id) \
            .order_by(list_categories_t.c.position, list_categories_t.c.id)
        return [r[0] for r in c.execute(q)]


def _clean_name(name: str) -> str:
    name = " ".join(name.split())
    if not name or len(name) > 40 or "/" in name or "\\" in name:
        raise ValueError("Give the category a name of 1 to 40 characters, without / or \\")
    if name.lower() == OTHER.lower():
        raise ValueError("“Other” is the built-in group for stocks without a category, so it can't be used as a name")
    return name


def add_category(list_id: str, name: str) -> str:
    """Make a new category; ValueError (with a message for the user) if the name isn't allowed."""
    name = _clean_name(name)
    existing = list_category_names(list_id)
    if any(n.lower() == name.lower() for n in existing):
        raise ValueError(f"You already have a category called {name}")
    if len(existing) >= MAX_CATEGORIES:
        raise ValueError(f"A list can hold up to {MAX_CATEGORIES} categories")
    with engine().begin() as c:
        _ensure_category(c, list_id, name)
    return name


def rename_category(list_id: str, old: str, new: str) -> str | None:
    """Rename a category (its stocks and its place in the order stay). None if there is no such category;
    ValueError if the new name isn't allowed. Changing only capital letters is fine."""
    new = _clean_name(new)
    names = list_category_names(list_id)
    current = next((n for n in names if n.lower() == old.lower()), None)
    if current is None:
        return None
    if any(n.lower() == new.lower() and n != current for n in names):
        raise ValueError(f"You already have a category called {new}")
    with engine().begin() as c:
        c.execute(update(list_categories_t).where((list_categories_t.c.list_id == list_id)
                                                  & (list_categories_t.c.name == current)).values(name=new))
        c.execute(update(stocks).where((stocks.c.list_id == list_id) & (stocks.c.category == current))
                  .values(category=new))
    return new


def delete_category(list_id: str, name: str) -> bool:
    """Remove a category; its stocks stay in the list under Other."""
    with engine().begin() as c:
        gone = c.execute(delete(list_categories_t).where(
            (list_categories_t.c.list_id == list_id) & (func.lower(list_categories_t.c.name) == name.lower()))).rowcount
        c.execute(update(stocks).where((stocks.c.list_id == list_id) & (func.lower(stocks.c.category) == name.lower()))
                  .values(category=""))
        return gone > 0


def update_prices(list_id: str, stock_id: int, **values: float | None) -> dict | None:
    """Change target_price (buy) and/or sell_price of a stock; only the given ones change."""
    assert set(values) <= {"target_price", "sell_price"}
    where = (stocks.c.id == stock_id) & (stocks.c.list_id == list_id)
    with engine().begin() as c:
        if values:
            c.execute(update(stocks).where(where).values(**values))
        r = c.execute(select(stocks).where(where)).first()
        return _out(r) if r else None


def update_target(list_id: str, stock_id: int, target: float | None) -> dict | None:
    return update_prices(list_id, stock_id, target_price=target)


def delete_stock(list_id: str, stock_id: int) -> bool:
    with engine().begin() as c:
        return c.execute(delete(stocks).where((stocks.c.id == stock_id) & (stocks.c.list_id == list_id))).rowcount > 0


# ---------------------------------------------------------------- saved sheets

def save_snapshot(list_id: str, day: str, payload: dict) -> None:
    row = {"generated_at": payload["generatedAt"], "rebuilt": payload["rebuilt"], "payload": json.dumps(payload)}
    where = (snapshots.c.list_id == list_id) & (snapshots.c.day == day)
    with engine().begin() as c:
        if c.execute(update(snapshots).where(where).values(**row)).rowcount == 0:
            c.execute(insert(snapshots).values(list_id=list_id, day=day, **row))


def get_snapshot(list_id: str, day: str) -> dict | None:
    q = select(snapshots.c.payload).where((snapshots.c.list_id == list_id) & (snapshots.c.day == day))
    with engine().connect() as c:
        r = c.execute(q).first()
    return json.loads(r[0]) if r else None


def list_snapshots(list_id: str) -> list[dict]:
    q = (select(snapshots.c.day, snapshots.c.generated_at, snapshots.c.rebuilt, snapshots.c.payload)
         .where(snapshots.c.list_id == list_id).order_by(snapshots.c.day.desc()))
    with engine().connect() as c:
        return [{"date": r.day, "generatedAt": r.generated_at, "rebuilt": r.rebuilt,
                 "stocks": len(json.loads(r.payload)["rows"])} for r in c.execute(q)]
