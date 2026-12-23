"""Friendly stock categories (Banks, Pharma, IT...) from Yahoo Finance's sector and industry text."""
from __future__ import annotations

OTHER = "Other"

# Shown in the category drop-down; "Other" is always last.
CATEGORIES = [
    "Banks", "Finance & Insurance", "Pharma", "Hospitals & Healthcare", "IT & Software", "Oil & Gas",
    "Power & Utilities", "Auto", "FMCG", "Metals & Mining", "Infrastructure & Capital Goods", "Cement",
    "Chemicals", "Telecom", "Real Estate", "Textiles & Apparel", "Travel & Leisure", "Retail", "Media",
    "Consumer Goods", OTHER,
]

# First match wins, checked against the lower-case industry. Order matters (Banks before general finance).
_INDUSTRY = [
    (("banks",), "Banks"),
    (("insurance", "credit services", "mortgage", "asset management", "capital markets", "financial"), "Finance & Insurance"),
    (("drug manufacturers", "biotechnology", "pharmaceutical", "diagnostics"), "Pharma"),
    (("medical", "health"), "Hospitals & Healthcare"),
    (("information technology", "software", "computer", "semiconductor", "electronic components",
      "communication equipment", "internet content"), "IT & Software"),
    (("oil & gas", "oil and gas", "coal"), "Oil & Gas"),
    (("utilities", "independent power"), "Power & Utilities"),
    (("auto",), "Auto"),
    (("household", "packaged foods", "beverages", "tobacco", "confectioners", "farm products", "food distribution",
      "personal products"), "FMCG"),
    (("steel", "aluminum", "copper", "metals", "gold", "silver", "mining"), "Metals & Mining"),
    (("building materials",), "Cement"),
    (("engineering", "construction", "infrastructure", "machinery", "electrical equipment", "aerospace",
      "conglomerates", "industrial distribution", "tools & accessories", "railroads", "marine shipping",
      "trucking", "airports", "integrated freight", "specialty business services"), "Infrastructure & Capital Goods"),
    (("chemicals", "fertilizer", "agricultural inputs"), "Chemicals"),
    (("telecom",), "Telecom"),
    (("real estate",), "Real Estate"),
    (("textile", "apparel", "footwear", "luxury"), "Textiles & Apparel"),
    (("travel", "lodging", "restaurants", "leisure", "resorts", "gambling", "airlines"), "Travel & Leisure"),
    (("retail", "department stores"), "Retail"),
    (("entertainment", "broadcasting", "publishing", "advertising"), "Media"),
    (("consumer electronics", "furnishings", "packaging", "paper", "education"), "Consumer Goods"),
]

_SECTOR = {
    "financial services": "Finance & Insurance",
    "healthcare": "Hospitals & Healthcare",
    "technology": "IT & Software",
    "energy": "Oil & Gas",
    "utilities": "Power & Utilities",
    "consumer defensive": "FMCG",
    "basic materials": "Metals & Mining",
    "industrials": "Infrastructure & Capital Goods",
    "communication services": "Telecom",
    "real estate": "Real Estate",
    "consumer cyclical": "Consumer Goods",
}


def category_for(sector: str | None, industry: str | None) -> str | None:
    """A friendly category, or None when Yahoo gave neither a sector nor an industry."""
    ind = (industry or "").strip().lower()
    for words, label in _INDUSTRY:
        if ind and any(w in ind for w in words):
            return label
    sec = (sector or "").strip().lower()
    if sec in _SECTOR:
        return _SECTOR[sec]
    return OTHER if ind or sec else None


def sort_key(category: str | None) -> tuple[int, str]:
    """Order for grouping: known categories A-Z, 'Other' and unknown last."""
    c = category or OTHER
    return (1, "") if c == OTHER else (0, c.lower())
