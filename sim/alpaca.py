"""Minimal Alpaca client (standard library only).

Reads keys from the environment: ALPACA_API_KEY_ID and ALPACA_API_SECRET_KEY.
Only read endpoints are used: the simulator never sends orders to Alpaca.
"""
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

TRADING_URL = os.environ.get("ALPACA_TRADING_URL", "https://paper-api.alpaca.markets")
DATA_URL = os.environ.get("ALPACA_DATA_URL", "https://data.alpaca.markets")
CHUNK = 200  # symbols per multi-symbol request


class AlpacaError(RuntimeError):
    pass


class Alpaca:
    def __init__(self, key=None, secret=None):
        self.key = key or os.environ.get("ALPACA_API_KEY_ID", "")
        self.secret = secret or os.environ.get("ALPACA_API_SECRET_KEY", "")
        if not self.key or not self.secret:
            raise AlpacaError("Missing ALPACA_API_KEY_ID / ALPACA_API_SECRET_KEY")

    # ------------------------------------------------------------------ http
    def _get(self, base, path, params=None, retries=4):
        q = urllib.parse.urlencode({k: v for k, v in (params or {}).items() if v is not None})
        url = base + path + ("?" + q if q else "")
        req = urllib.request.Request(url, headers={
            "APCA-API-KEY-ID": self.key,
            "APCA-API-SECRET-KEY": self.secret,
            "Accept": "application/json",
        })
        for attempt in range(retries):
            try:
                with urllib.request.urlopen(req, timeout=30) as r:
                    return json.loads(r.read().decode())
            except urllib.error.HTTPError as e:
                if e.code == 429 or e.code >= 500:
                    time.sleep(2 ** attempt + 1)
                    continue
                raise AlpacaError("%s %s: %s" % (e.code, path, e.read()[:300]))
            except urllib.error.URLError as e:
                time.sleep(2 ** attempt)
                last = e
        raise AlpacaError("request failed after retries: %s" % path)

    # --------------------------------------------------------------- trading
    def clock(self):
        return self._get(TRADING_URL, "/v2/clock")

    def calendar(self, start, end):
        return self._get(TRADING_URL, "/v2/calendar", {"start": start, "end": end})

    def nasdaq_assets(self):
        rows = self._get(TRADING_URL, "/v2/assets",
                         {"status": "active", "asset_class": "us_equity", "exchange": "NASDAQ"})
        return [a["symbol"] for a in rows if a.get("tradable") and "." not in a["symbol"]
                and "/" not in a["symbol"]]

    # ------------------------------------------------------------------ data
    def bars(self, symbols, timeframe, start, end=None, feed="sip", adjustment="all"):
        """Multi-symbol bars, paginated. Returns {symbol: [bar, ...]} with keys t,o,h,l,c,v."""
        out = {}
        symbols = list(symbols)
        for i in range(0, len(symbols), CHUNK):
            chunk = symbols[i:i + CHUNK]
            token = None
            while True:
                doc = self._get(DATA_URL, "/v2/stocks/bars", {
                    "symbols": ",".join(chunk), "timeframe": timeframe, "start": start,
                    "end": end, "limit": 10000, "feed": feed, "adjustment": adjustment,
                    "page_token": token, "sort": "asc",
                })
                for sym, rows in (doc.get("bars") or {}).items():
                    out.setdefault(sym, []).extend(rows)
                token = doc.get("next_page_token")
                if not token:
                    break
        return out

    def snapshots(self, symbols, feed="iex"):
        """Latest trade/quote/bars per symbol. Returns {symbol: snapshot}."""
        out = {}
        symbols = list(symbols)
        for i in range(0, len(symbols), CHUNK):
            chunk = symbols[i:i + CHUNK]
            doc = self._get(DATA_URL, "/v2/stocks/snapshots",
                            {"symbols": ",".join(chunk), "feed": feed})
            out.update({k: v for k, v in doc.items() if v})
        return out


def last_price(snap):
    """Best current price from a snapshot: latest trade, else minute bar close, else daily close."""
    if not snap:
        return None
    for key, field in (("latestTrade", "p"), ("minuteBar", "c"), ("dailyBar", "c")):
        v = (snap.get(key) or {}).get(field)
        if v:
            return float(v)
    return None
