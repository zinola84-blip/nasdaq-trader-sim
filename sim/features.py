"""Daily features for the whole NASDAQ list, built once per trading day before the open.

Uses SIP daily bars (full consolidated volume; Alpaca's free plan serves SIP history
older than 15 minutes). Output: state/features.json, one compact row per liquid symbol.
"""
import datetime as dt
import json
import math
import os
import re

from .indicators import sma, pct_return

MIN_PRICE = 0.50              # penny stocks allowed (owner's choice, 2026-12-18)
MIN_AVG_VOLUME = 300_000      # shares/day, 20-day average
MIN_AVG_DOLLAR_VOLUME = 1_000_000  # $/day, 20-day average: keeps simulated fills realistic
ALWAYS = ["QQQ", "TQQQ"]   # index traders' instruments, kept whatever the filter says
# ETFs, ETNs and leveraged/inverse single-stock funds: not stocks, so stock pickers skip them
FUND_NAME = re.compile(r"\b(ETF|ETN|Fund|Daily|\d+(\.\d+)?[Xx]|Leveraged|Inverse|ProShares|Direxion|"
                       r"iShares|Invesco|GraniteShares|Tradr|Defiance|T-Rex|Roundhill|YieldMax|"
                       r"Leverage Shares)\b")


# an operating company's share class; "Daily" or "10x" inside such a name is part of the company's
# name (Daily Journal Corp., 10x Genomics), not a leveraged product
COMPANY_SHARES = re.compile(r"\b(Common Stock|Ordinary Shares|Depositary (Shares|Receipts))\b")
FUND_WORD = re.compile(r"\b(ETF|ETN|Fund|Leveraged|Inverse|Bull|Bear)\b")


def is_fund_name(name):
    name = name or ""
    if not FUND_NAME.search(name):
        return False
    if COMPANY_SHARES.search(name) and not FUND_WORD.search(name):
        return False
    return True


def build_row(bars):
    closes = [float(b["c"]) for b in bars]
    highs = [float(b["h"]) for b in bars]
    lows = [float(b["l"]) for b in bars]
    vols = [float(b["v"]) for b in bars]
    if len(closes) < 60:
        return None
    s200_now = sma(closes, 200)
    s200_prev = sma(closes[:-20], 200) if len(closes) >= 220 else None
    return {
        "date": bars[-1]["t"][:10],
        "close": closes[-1],
        "closes30": [round(c, 4) for c in closes[-30:]],
        "sma50": sma(closes, 50), "sma150": sma(closes, 150), "sma200": s200_now,
        "sma200_prev": s200_prev,
        "high52": max(highs[-252:]), "low52": min(lows[-252:]),
        "high10": max(highs[-10:]), "low10": min(lows[-10:]),
        "avgvol10": sma(vols, 10), "avgvol20": sma(vols, 20), "avgvol50": sma(vols, 50),
        "r63": pct_return(closes, 63), "r126": pct_return(closes, 126),
        "r189": pct_return(closes, 189), "r252": pct_return(closes, 252),
        "sd126": _stdev_returns(closes, 126),
        "adv20": sma([c * v for c, v in zip(closes, vols)], 20),
    }


def _stdev_returns(closes, n):
    if len(closes) <= n:
        return None
    rets = [closes[i] / closes[i - 1] - 1 for i in range(len(closes) - n, len(closes)) if closes[i - 1]]
    if len(rets) < 2:
        return None
    m = sum(rets) / len(rets)
    return math.sqrt(sum((r - m) ** 2 for r in rets) / (len(rets) - 1))


def liquid(row):
    if not row:
        return False
    vol = row["avgvol20"] or 0
    return (row["close"] >= MIN_PRICE and vol >= MIN_AVG_VOLUME
            and vol * row["close"] >= MIN_AVG_DOLLAR_VOLUME)


def build(api, root, today, save=True):
    try:
        names = api.nasdaq_assets(with_names=True)
    except TypeError:                       # a client without names: nothing is marked a fund
        names = {s: "" for s in api.nasdaq_assets()}
    symbols = sorted(set(names) | set(ALWAYS))
    start = (today - dt.timedelta(days=380)).isoformat()
    end = (today - dt.timedelta(days=1)).isoformat()
    bars = api.bars(symbols, "1Day", start, end, feed="sip")
    rows = {}
    for sym, bs in bars.items():
        row = build_row(bs)
        if sym in ALWAYS or liquid(row):
            if row:
                row["fund"] = sym in ALWAYS or is_fund_name(names.get(sym))
                rows[sym] = row
    doc = {"built_for": today.isoformat(), "listed": len(symbols), "liquid": len(rows),
           "rows": rows}
    if not save:
        return doc
    p = os.path.join(root, "state", "features.json")
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w") as f:
        json.dump(doc, f, separators=(",", ":"))
    return doc


def load(root):
    p = os.path.join(root, "state", "features.json")
    if not os.path.exists(p):
        return None
    with open(p) as f:
        return json.load(f)
