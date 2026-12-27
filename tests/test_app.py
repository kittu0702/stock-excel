"""Tests with a fake price source and a temporary SQLite database (no network)."""
import io
from datetime import date, datetime, timedelta

import openpyxl
import pytest
from fastapi.testclient import TestClient

from app import data, db, sheets, timeutil


def make_history(start: date, end: date, base: float = 100.0) -> list[dict]:
    """Weekday candles; close rises by 1 each trading day."""
    out, d, px = [], start, base
    while d <= end:
        if d.weekday() < 5:
            out.append({"date": d.isoformat(), "close": round(px, 2), "high": round(px + 2, 2), "low": round(px - 2, 2)})
            px += 1
        d += timedelta(days=1)
    return out


class FakeProvider(data.PriceProvider):
    def __init__(self):
        self.calls = 0
        self.fail = False

    def search(self, q):
        if self.fail:
            raise data.UpstreamError("down")
        return [{"symbol": "INFY.NS", "name": "Infosys Limited", "exchange": "NSE"}]

    PROFILES = {
        "INFY.NS": ("Technology", "Information Technology Services"),
        "HDFCBANK.NS": ("Financial Services", "Banks - Regional"),
        "SUNPHARMA.NS": ("Healthcare", "Drug Manufacturers - Specialty & Generic"),
        "SBIN.NS": ("Financial Services", "Banks - Regional"),  # the .BO twin has no details of its own
    }

    def profile(self, symbol):
        if self.fail:
            raise data.UpstreamError("down")
        sector, industry = self.PROFILES.get(symbol, (None, None))
        return {"sector": sector, "industry": industry}

    def history(self, symbol, start, end):
        self.calls += 1
        if self.fail:
            raise data.UpstreamError("down")
        if symbol == "NODATA.NS":
            return []
        out = [c for c in make_history(date(2025, 1, 1), date(2026, 12, 4)) if start.isoformat() <= c["date"] <= end.isoformat()]
        if symbol in ("SHORT.BO", "OTHER.BO"):  # like Yahoo's BSE feed: only recent days
            out = [c for c in out if c["date"] >= "2026-11-13"]
        if symbol == "OTHER.BO":  # a different company that shares its ticker with OTHER.NS
            out = [{**c, "close": c["close"] * 3} for c in out]
        return out


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("STOCK_EXCEL_DATA", str(tmp_path))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("CRON_SECRET", "test-secret")
    monkeypatch.setattr(timeutil, "now_ist", lambda: datetime(2026, 12, 4, 17, 0, tzinfo=timeutil.IST))  # Friday
    db.reset_engine()
    db.init_db()
    p = FakeProvider()
    data.set_provider(p)
    from app import main
    main.new_list_limit.hits.clear()
    main.heavy_limit.hits.clear()
    yield p
    data.cache.clear()
    db.reset_engine()


@pytest.fixture
def client(env):
    from app.main import app
    with TestClient(app) as c:
        yield c


@pytest.fixture
def lid(client):
    return client.post("/api/lists").json()["id"]


def xlsx(content: bytes):
    return openpyxl.load_workbook(io.BytesIO(content))


# ---------------------------------------------------------------- sheet building

def test_build_rows_values(env):
    r = sheets.build_rows([{"symbol": "X.NS", "name": "X", "targetPrice": 100.0}], date(2026, 12, 4))[0]
    hist = make_history(date(2025, 1, 1), date(2026, 12, 4))
    assert r["priceDate"] == "2026-12-04" and r["current"] == hist[-1]["close"]
    assert [p["close"] for p in r["prev"][:3]] == [hist[-2]["close"], hist[-3]["close"], hist[-4]["close"]]
    assert len(r["prev"]) == 30 and r["prev"][-1]["date"] == hist[-31]["date"]
    year = [c for c in hist if c["date"] > "2025-12-04"]
    assert r["low52"] == min(c["low"] for c in year) and r["high52"] == max(c["high"] for c in year)
    assert r["pctFromTarget"] == round((r["current"] - 100) / 100 * 100, 2)


def test_weekend_date_uses_last_trading_day(env):
    r = sheets.build_rows([{"symbol": "X.NS", "name": "X"}], date(2026, 11, 29))[0]  # Sunday
    assert r["priceDate"] == "2026-11-27"


def test_errors_per_stock(env):
    r = sheets.build_rows([{"symbol": "NODATA.NS", "name": "None"}], date(2026, 12, 4))[0]
    assert r["error"] == "No price data" and r["current"] is None
    env.fail = True
    data.cache.clear()
    r = sheets.build_rows([{"symbol": "X.NS", "name": "X"}], date(2026, 12, 4))[0]
    assert r["error"] == "Price source unavailable"


def test_missing_day_stays_aligned(env):
    """A stock missing a day in the source gets a blank in that date's column, not a shifted value."""
    rows = [
        {"sr": 1, "name": "A", "symbol": "A.NS", "target": None, "current": 10, "priceDate": "2026-12-04",
         "low52": 1, "high52": 20, "prev": [{"date": "2026-12-03", "close": 9}, {"date": "2026-12-02", "close": 8}],
         "pctFromTarget": None, "error": None},
        {"sr": 2, "name": "B", "symbol": "B.NS", "target": None, "current": 5, "priceDate": "2026-12-04",
         "low52": 1, "high52": 20, "prev": [{"date": "2026-12-02", "close": 4}], "pctFromTarget": None, "error": None},
    ]
    ws = xlsx(sheets.write_workbook(rows, date(2026, 12, 4), rebuilt=False))["Stocks"]
    assert [ws["I2"].value, ws["J2"].value] == [9, 8]  # Previous 1st / 2nd day
    assert [ws["I3"].value, ws["J3"].value] == [None, 4]
    assert ws["L3"].value is None and ws["M3"].value == 4  # Day -1 / Day -2


def test_workbook_layout(env):
    lid = db.create_list()
    reliance = db.list_stocks(lid)[0]["id"]
    db.update_prices(lid, reliance, target_price=1.0, sell_price=1.25)  # buy target far below the price
    wb = xlsx(sheets.workbook_bytes(sheets.generate(lid, date(2026, 12, 4))))
    ws = wb["Stocks"]
    head = [c.value for c in ws[1]]
    assert head[:11] == sheets.HEADERS
    assert head[3:6] == ["Target Price to Buy", "Target Price to Sell", "Profit % (Sell vs Buy)"]
    assert head[11].startswith("Day -1\n") and head[40].startswith("Day -30\n")
    assert head[41:] == ["% From Buy Target", "Symbol", "Price Date", "Category"]
    assert ws.max_row == 4
    # grouped by the list's categories, in the order they were made (the Book1 order for the three seed stocks)
    assert [ws.cell(row=r, column=45).value for r in (2, 3, 4)] == ["Oil & Gas", "IT & Software", "Hospitals & Healthcare"]
    assert ws["B2"].value == "Reliance Industries Limited" and ws["A4"].value == 3
    assert ws["B4"].value == "Apollo Hospitals Enterprise Limited"
    assert ws["I2"].value == ws["L2"].value  # previous 1st day == Day -1
    assert (ws["D2"].value, ws["E2"].value) == (1.0, 1.25) and ws["D3"].value is None
    # live formulas: the profit % and the % from buy target follow whatever is typed into the price cells
    assert ws["F2"].value.startswith("=IF(") and "(E2-D2)/D2*100" in ws["F2"].value
    assert "(C2-D2)/D2" in ws["AP2"].value and "(C4-D4)/D4" in ws["AP4"].value  # AP = % From Buy Target
    assert ws.conditional_formatting  # green / red follow the numbers too
    assert ws.freeze_panes == "C2"
    assert wb["Info"]["B1"].value == "2026-12-04"


# ---------------------------------------------------------------- personal lists

def test_new_list_is_seeded_from_book1(client, lid):
    assert [s["symbol"] for s in client.get(f"/api/lists/{lid}/stocks").json()] == ["RELIANCE.NS", "TCS.NS", "APOLLOHOSP.NS"]
    assert client.get(f"/api/lists/{lid}").json()["today"] == "2026-12-04"


def test_lists_are_private_to_their_link(client, lid):
    other = client.post("/api/lists").json()["id"]
    assert other != lid
    client.post(f"/api/lists/{lid}/stocks", json={"symbol": "INFY.NS"})
    assert len(client.get(f"/api/lists/{lid}/stocks").json()) == 4
    assert len(client.get(f"/api/lists/{other}/stocks").json()) == 3
    # a stock id from one list can't be changed through another list's link
    sid = client.get(f"/api/lists/{lid}/stocks").json()[0]["id"]
    assert client.delete(f"/api/lists/{other}/stocks/{sid}").status_code == 404
    assert client.patch(f"/api/lists/{other}/stocks/{sid}", json={"targetPrice": 5}).status_code == 404


def test_unknown_or_bad_list_link(client):
    assert client.get("/api/lists/doesNotExist123/stocks").status_code == 404
    assert client.get("/api/lists/bad!id/stocks").status_code == 404


def test_buy_sell_and_profit_percent_stay_linked(client, lid):
    s = client.post(f"/api/lists/{lid}/stocks", json={"symbol": "INFY.NS", "targetPrice": 100, "sellPrice": 120}).json()
    assert (s["targetPrice"], s["sellPrice"], s["profitPct"]) == (100, 120, 20.0)  # ((120-100)/100)*100
    url = f"/api/lists/{lid}/stocks/{s['id']}"

    # change the buy price: the % follows, the sell price stays
    r = client.patch(url, json={"targetPrice": 80}).json()
    assert (r["targetPrice"], r["sellPrice"], r["profitPct"]) == (80, 120, 50.0)
    # change the sell price: the % follows
    r = client.patch(url, json={"sellPrice": 88}).json()
    assert (r["sellPrice"], r["profitPct"]) == (88, 10.0)
    # change the %: the sell price follows (80 * 1.25 = 100)
    r = client.patch(url, json={"profitPct": 25}).json()
    assert (r["targetPrice"], r["sellPrice"], r["profitPct"]) == (80, 100.0, 25.0)
    # a loss is allowed: -10 % -> 72
    r = client.patch(url, json={"profitPct": -10}).json()
    assert (r["sellPrice"], r["profitPct"]) == (72.0, -10.0)
    # buy and % in one go use the new buy price
    r = client.patch(url, json={"targetPrice": 200, "profitPct": 5}).json()
    assert (r["targetPrice"], r["sellPrice"], r["profitPct"]) == (200, 210.0, 5.0)
    # changing the category or only the buy price doesn't disturb the others
    assert client.patch(url, json={"category": "Other"}).json()["sellPrice"] == 210.0
    # clearing the %: no sell price; no buy price: no %
    assert client.patch(url, json={"profitPct": None}).json()["sellPrice"] is None
    client.patch(url, json={"sellPrice": 50})
    assert client.patch(url, json={"targetPrice": None}).json()["profitPct"] is None
    # a % needs a buy price to work from; nonsense is refused
    assert client.patch(url, json={"profitPct": 10}).status_code == 422
    assert client.patch(url, json={"profitPct": -100}).status_code == 422
    assert client.patch(url, json={"sellPrice": 0}).status_code == 422


def test_sheet_carries_sell_price_and_profit_percent(client, lid):
    s = client.post(f"/api/lists/{lid}/stocks", json={"symbol": "INFY.NS", "targetPrice": 100, "sellPrice": 125}).json()
    row = next(r for r in client.post(f"/api/lists/{lid}/sheets/refresh").json()["rows"] if r["symbol"] == "INFY.NS")
    assert (row["target"], row["sell"], row["profitPct"]) == (100, 125, 25.0)
    client.patch(f"/api/lists/{lid}/stocks/{s['id']}", json={"profitPct": 50})  # editing makes today's sheet follow
    row = next(r for r in client.get(f"/api/lists/{lid}/sheets/2026-12-04").json()["rows"] if r["symbol"] == "INFY.NS")
    assert (row["sell"], row["profitPct"]) == (150.0, 50.0)
    ws = xlsx(client.get(f"/api/lists/{lid}/sheets/2026-12-04/download").content)["Stocks"]
    by_name = {ws.cell(row=i, column=2).value: i for i in range(2, ws.max_row + 1)}
    i = by_name["Infosys Limited"]
    assert (ws.cell(row=i, column=4).value, ws.cell(row=i, column=5).value) == (100, 150.0)


def test_api_stock_crud(client, lid):
    r = client.post(f"/api/lists/{lid}/stocks", json={"symbol": "infy", "targetPrice": 1800})
    assert r.status_code == 201
    s = r.json()
    assert s["symbol"] == "INFY.NS" and s["name"] == "Infosys Limited" and s["targetPrice"] == 1800
    assert client.post(f"/api/lists/{lid}/stocks", json={"symbol": "INFY.NS"}).status_code == 409
    assert client.post(f"/api/lists/{lid}/stocks", json={"symbol": "AAPL.US"}).status_code == 422
    assert client.post(f"/api/lists/{lid}/stocks", json={"symbol": "X.NS", "targetPrice": -5}).status_code == 422
    assert client.patch(f"/api/lists/{lid}/stocks/{s['id']}", json={"targetPrice": None}).json()["targetPrice"] is None
    assert client.delete(f"/api/lists/{lid}/stocks/{s['id']}").status_code == 204
    assert client.delete(f"/api/lists/{lid}/stocks/{s['id']}").status_code == 404


def test_stock_limit(client, lid, monkeypatch):
    monkeypatch.setattr(db, "MAX_STOCKS", 3)
    assert client.post(f"/api/lists/{lid}/stocks", json={"symbol": "INFY.NS"}).status_code == 422


def test_new_list_rate_limit(client):
    for _ in range(20):
        assert client.post("/api/lists").status_code == 201
    assert client.post("/api/lists").status_code == 429


# ---------------------------------------------------------------- sheets

def test_api_sheets_by_date(client, env, lid):
    assert client.get(f"/api/lists/{lid}/sheets").json() == {"today": "2026-12-04", "sheets": []}
    p = client.post(f"/api/lists/{lid}/sheets/refresh").json()
    assert p["date"] == "2026-12-04" and not p["rebuilt"] and len(p["rows"]) == 3

    old = client.get(f"/api/lists/{lid}/sheets/2026-10-15").json()
    assert old["rebuilt"] and old["rows"][0]["priceDate"] == "2026-10-15"
    calls = env.calls
    data.cache.clear()
    client.get(f"/api/lists/{lid}/sheets/2026-10-15")
    assert env.calls == calls  # served from the saved sheet, no new price download

    listed = client.get(f"/api/lists/{lid}/sheets").json()["sheets"]
    assert [s["date"] for s in listed] == ["2026-12-04", "2026-10-15"]

    r = client.get(f"/api/lists/{lid}/sheets/2026-10-15/download")
    assert r.status_code == 200
    assert 'filename="stocks_2026-10-15.xlsx"' in r.headers["content-disposition"]
    assert xlsx(r.content)["Info"]["B1"].value == "2026-10-15"


def test_api_sheet_date_validation(client, lid):
    assert client.get(f"/api/lists/{lid}/sheets/2026-12-05").status_code == 400  # future
    assert client.get(f"/api/lists/{lid}/sheets/not-a-date").status_code == 400
    assert client.get(f"/api/lists/{lid}/sheets/1999-01-01/download").status_code == 400


def test_page_served(client):
    r = client.get("/")
    assert r.status_code == 200 and "Stock Excel" in r.text and "Your private link" in r.text


# ---------------------------------------------------------------- daily job

def test_cron_requires_secret(client):
    assert client.post("/api/cron/daily").status_code == 403
    assert client.post("/api/cron/daily", headers={"X-Cron-Secret": "wrong"}).status_code == 403


def test_cron_generates_for_active_lists(client, lid):
    empty = client.post("/api/lists").json()["id"]
    for s in client.get(f"/api/lists/{empty}/stocks").json():
        client.delete(f"/api/lists/{empty}/stocks/{s['id']}")
    r = client.post("/api/cron/daily", headers={"X-Cron-Secret": "test-secret"})
    assert r.status_code == 200 and r.json()["lists"] == 1 and r.json()["failed"] == 0
    assert [s["date"] for s in client.get(f"/api/lists/{lid}/sheets").json()["sheets"]] == ["2026-12-04"]
    assert client.get(f"/api/lists/{empty}/sheets").json()["sheets"] == []  # no stocks, nothing saved


def test_todays_sheet_follows_changes_to_the_list(client, lid):
    today = "2026-12-04"
    client.post(f"/api/lists/{lid}/sheets/refresh")  # today's sheet is saved with the 3 starting stocks
    added = client.post(f"/api/lists/{lid}/stocks", json={"symbol": "INFY.NS", "targetPrice": 1800}).json()

    rows = client.get(f"/api/lists/{lid}/sheets/{today}").json()["rows"]
    # grouped by category in the list's order: Oil & Gas, IT (TCS, INFY), Hospitals
    assert [r["symbol"] for r in rows] == ["RELIANCE.NS", "TCS.NS", "INFY.NS", "APOLLOHOSP.NS"]
    assert rows[2]["prev"] and rows[2]["target"] == 1800 and rows[2]["category"] == "IT & Software"

    client.patch(f"/api/lists/{lid}/stocks/{added['id']}", json={"targetPrice": 1900})
    assert client.get(f"/api/lists/{lid}/sheets/{today}").json()["rows"][2]["target"] == 1900

    client.delete(f"/api/lists/{lid}/stocks/{added['id']}")
    assert len(client.get(f"/api/lists/{lid}/sheets/{today}").json()["rows"]) == 3


def test_category_mapping():
    from app.categories import category_for
    assert category_for("Financial Services", "Banks - Regional") == "Banks"
    assert category_for("Financial Services", "Insurance - Life") == "Finance & Insurance"
    assert category_for("Healthcare", "Drug Manufacturers - Specialty & Generic") == "Pharma"
    assert category_for("Healthcare", "Medical Care Facilities") == "Hospitals & Healthcare"
    assert category_for("Technology", "Information Technology Services") == "IT & Software"
    assert category_for("Basic Materials", "Steel") == "Metals & Mining"
    assert category_for("Consumer Defensive", "Tobacco") == "FMCG"
    assert category_for("Technology", "Something New") == "IT & Software"  # unknown industry falls back to the sector
    assert category_for("Mystery", "Unheard Of") == "Other"
    assert category_for(None, None) is None


def test_new_stock_gets_category_and_user_can_change_it(client, lid):
    s = client.post(f"/api/lists/{lid}/stocks", json={"symbol": "HDFCBANK.NS"}).json()
    assert s["category"] == "Banks"
    # the list's categories: the seed stocks' ones, then Banks (made when HDFC was added)
    assert client.get(f"/api/lists/{lid}/categories").json() == ["Oil & Gas", "IT & Software", "Hospitals & Healthcare", "Banks"]
    client.post(f"/api/lists/{lid}/categories", json={"name": "Pharma"})
    r = client.patch(f"/api/lists/{lid}/stocks/{s['id']}", json={"category": "pharma"}).json()  # any capitalisation
    assert r["category"] == "Pharma" and r["targetPrice"] is None  # category change leaves the target alone
    r = client.patch(f"/api/lists/{lid}/stocks/{s['id']}", json={"targetPrice": 5}).json()
    assert r["category"] == "Pharma" and r["targetPrice"] == 5  # and a target change leaves the category
    assert client.patch(f"/api/lists/{lid}/stocks/{s['id']}", json={"category": "Nonsense"}).status_code == 422
    rows = client.get(f"/api/lists/{lid}/sheets/2026-12-04").json()["rows"]
    # sheet follows the list's category order (Banks is now empty and has no rows)
    assert [r["category"] for r in rows] == ["Oil & Gas", "IT & Software", "Hospitals & Healthcare", "Pharma"]
    assert next(r for r in rows if r["symbol"] == "HDFCBANK.NS")["category"] == "Pharma"


def test_add_and_delete_categories(client, lid):
    base = f"/api/lists/{lid}/categories"
    assert client.post(base, json={"name": "  My   long-term picks "}).json() == {"name": "My long-term picks"}
    assert client.post(base, json={"name": "my LONG-term picks"}).status_code == 422  # same name, other capitals
    assert client.post(base, json={"name": "other"}).status_code == 422  # Other always exists
    assert client.post(base, json={"name": "a/b"}).status_code == 422
    assert client.post(base, json={"name": "   "}).status_code == 422
    other = client.post("/api/lists").json()["id"]  # categories belong to one list
    assert "My long-term picks" not in client.get(f"/api/lists/{other}/categories").json()

    # put a stock in it, then delete the category: the stock stays, under Other
    tcs = next(s for s in client.get(f"/api/lists/{lid}/stocks").json() if s["symbol"] == "TCS.NS")
    client.patch(f"/api/lists/{lid}/stocks/{tcs['id']}", json={"category": "My long-term picks"})
    assert client.delete(f"{base}/My%20long-term%20picks").status_code == 204
    assert client.delete(f"{base}/My%20long-term%20picks").status_code == 404
    stocks = client.get(f"/api/lists/{lid}/stocks").json()
    assert next(s for s in stocks if s["symbol"] == "TCS.NS")["category"] in ("", None)
    rows = client.post(f"/api/lists/{lid}/sheets/refresh").json()["rows"]
    assert next(r for r in rows if r["symbol"] == "TCS.NS")["category"] == "Other"
    # and it stays there: Yahoo doesn't put it back into IT on the next sheet
    rows = client.post(f"/api/lists/{lid}/sheets/refresh").json()["rows"]
    assert next(r for r in rows if r["symbol"] == "TCS.NS")["category"] == "Other"
    assert "IT & Software" not in [r["category"] for r in rows]


def test_rename_category(client, lid):
    base = f"/api/lists/{lid}/categories"
    client.post(base, json={"name": "Picks"})
    tcs = next(s for s in client.get(f"/api/lists/{lid}/stocks").json() if s["symbol"] == "TCS.NS")
    client.patch(f"/api/lists/{lid}/stocks/{tcs['id']}", json={"category": "Picks"})
    client.post(f"/api/lists/{lid}/sheets/refresh")

    assert client.patch(f"{base}/picks", json={"name": "  Long  term "}).json() == {"name": "Long term"}
    assert client.get(base).json()[-1] == "Long term" and "Picks" not in client.get(base).json()  # same place in order
    assert next(s for s in client.get(f"/api/lists/{lid}/stocks").json() if s["symbol"] == "TCS.NS")["category"] == "Long term"
    # today's sheet shows the new name straight away
    rows = client.get(f"/api/lists/{lid}/sheets/2026-12-04").json()["rows"]
    assert next(r for r in rows if r["symbol"] == "TCS.NS")["category"] == "Long term"
    # only capitals changed
    assert client.patch(f"{base}/Long%20term", json={"name": "LONG TERM"}).json() == {"name": "LONG TERM"}
    # not allowed: a name another category has, Other, a missing category
    assert client.patch(f"{base}/LONG%20TERM", json={"name": "oil & gas"}).status_code == 422
    assert client.patch(f"{base}/LONG%20TERM", json={"name": "Other"}).status_code == 422
    assert client.patch(f"{base}/Nope", json={"name": "X"}).status_code == 404


def test_add_stock_straight_into_a_category(client, lid):
    client.post(f"/api/lists/{lid}/categories", json={"name": "Watchlist"})
    s = client.post(f"/api/lists/{lid}/stocks", json={"symbol": "INFY.NS", "category": "watchlist"}).json()
    assert s["category"] == "Watchlist"  # not IT & Software, which Yahoo would have picked
    assert client.post(f"/api/lists/{lid}/stocks", json={"symbol": "SBIN.NS", "category": "Nope"}).status_code == 422
    o = client.post(f"/api/lists/{lid}/stocks", json={"symbol": "HDFCBANK.NS", "category": "Other"}).json()
    assert o["category"] == ""  # a choice, so the sheet doesn't move it to Banks
    rows = client.post(f"/api/lists/{lid}/sheets/refresh").json()["rows"]
    assert next(r for r in rows if r["symbol"] == "HDFCBANK.NS")["category"] == "Other"
    assert rows[-1]["category"] == "Other"  # Other comes last


def test_excel_download_for_one_category(client, lid):
    client.post(f"/api/lists/{lid}/stocks", json={"symbol": "INFY.NS"})  # IT & Software, next to TCS
    day = "2026-12-04"
    all_rows = xlsx(client.get(f"/api/lists/{lid}/sheets/{day}/download").content)["Stocks"]
    assert all_rows.max_row == 5
    r = client.get(f"/api/lists/{lid}/sheets/{day}/download?category=it%20%26%20software")
    assert r.status_code == 200 and "IT-Software" in r.headers["content-disposition"]
    ws = xlsx(r.content)["Stocks"]
    assert ws.max_row == 3  # header + TCS + INFY
    assert [ws.cell(row=i, column=1).value for i in (2, 3)] == [1, 2]  # renumbered
    assert {ws.cell(row=i, column=45).value for i in (2, 3)} == {"IT & Software"}
    assert client.get(f"/api/lists/{lid}/sheets/{day}/download?category=Nope").status_code == 422
    empty = xlsx(client.get(f"/api/lists/{lid}/sheets/{day}/download?category=Other").content)["Stocks"]
    assert empty.max_row == 1  # nothing uncategorised: just the header


def test_stocks_without_category_get_one_when_the_sheet_is_made(client, lid, env):
    env.fail = True  # Yahoo's company details are down while the stock is added
    s = client.post(f"/api/lists/{lid}/stocks", json={"symbol": "SUNPHARMA.NS", "name": "Sun Pharma"}).json()
    assert s["category"] is None
    env.fail = False
    rows = client.post(f"/api/lists/{lid}/sheets/refresh").json()["rows"]
    assert next(r for r in rows if r["symbol"] == "SUNPHARMA.NS")["category"] == "Pharma"
    assert client.get(f"/api/lists/{lid}/stocks").json()[-1]["category"] == "Pharma"  # saved for next time


def test_bse_stock_takes_category_from_its_nse_twin(client, lid):
    s = client.post(f"/api/lists/{lid}/stocks", json={"symbol": "SBIN.BO", "name": "SBI"}).json()
    assert s["category"] == "Banks"


def test_saved_past_sheet_is_not_rewritten(client, lid):
    past = client.get(f"/api/lists/{lid}/sheets/2026-11-02").json()
    client.post(f"/api/lists/{lid}/stocks", json={"symbol": "INFY.NS"})
    assert client.get(f"/api/lists/{lid}/sheets/2026-11-02").json() == past


def test_incomplete_bse_history_is_filled_from_nse(env):
    bse, other = sheets.build_rows(
        [{"name": "Short", "symbol": "SHORT.BO"}, {"name": "Other", "symbol": "OTHER.BO"}], date(2026, 12, 4))
    nse = sheets.build_rows([{"name": "Short", "symbol": "SHORT.NS"}], date(2026, 12, 4))[0]
    assert len(bse["prev"]) == 30
    assert (bse["prev"], bse["low52"], bse["high52"]) == (nse["prev"], nse["low52"], nse["high52"])
    assert "NSE" in bse["note"]
    # prices disagree, so it is not the same company: nothing is borrowed, and the sheet says why days are missing
    assert len(other["prev"]) == 15 and "15" in other["note"]
    assert nse["note"] is None


def test_cron_get_with_bearer_for_vercel(client, lid):
    assert client.get("/api/cron/daily").status_code == 403
    assert client.get("/api/cron/daily", headers={"Authorization": "Bearer wrong"}).status_code == 403
    r = client.get("/api/cron/daily", headers={"Authorization": "Bearer test-secret"})
    assert r.status_code == 200 and r.json()["lists"] == 1
    assert [s["date"] for s in client.get(f"/api/lists/{lid}/sheets").json()["sheets"]] == ["2026-12-04"]


def test_cron_skips_weekend(client, monkeypatch):
    monkeypatch.setattr(timeutil, "now_ist", lambda: datetime(2026, 12, 5, 16, 15, tzinfo=timeutil.IST))
    assert client.post("/api/cron/daily", headers={"X-Cron-Secret": "test-secret"}).json()["skipped"] == "weekend"


def test_inactive_lists_skipped_and_pruned(env):
    from sqlalchemy import update
    active, idle = db.create_list(), db.create_list()
    sheets.generate(idle, date(2026, 12, 3))
    with db.engine().begin() as c:
        c.execute(update(db.lists).where(db.lists.c.id == idle)
                  .values(last_seen=datetime.now(timeutil.IST) - timedelta(days=200)))
    assert db.active_list_ids() == [active]
    result = sheets.generate_all(date(2026, 12, 4))
    assert result["lists"] == 1 and result["pruned"] == 1
    assert db.list_snapshots(idle) == []


def test_local_daily_job(env, monkeypatch):
    from app import daily
    lid = db.create_list()
    monkeypatch.setattr("sys.argv", ["daily"])
    assert daily.main() == 0
    assert [s["date"] for s in db.list_snapshots(lid)] == ["2026-12-04"]


def test_postgres_url_uses_psycopg(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgres://u:p@host/db?sslmode=require")
    assert db.database_url() == "postgresql+psycopg://u:p@host/db?sslmode=require"
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@host/db")
    assert db.database_url().startswith("postgresql+psycopg://")


def test_price_edit_of_unknown_stock_is_404(client):
    lid = client.post("/api/lists").json()["id"]
    assert client.patch(f"/api/lists/{lid}/stocks/999999", json={"targetPrice": 10}).status_code == 404
    assert client.patch(f"/api/lists/{lid}/stocks/999999", json={"profitPct": 5}).status_code == 404
    assert client.patch(f"/api/lists/{lid}/stocks/999999", json={}).status_code == 404
