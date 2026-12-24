"""Virtual portfolio: cash, long positions, fills with slippage, stop/target checks.

Long only, no margin, whole shares. Every trader starts with STARTING_CASH.
"""
import json
import math
import os

STARTING_CASH = 10_000.0
SLIPPAGE = 0.0005      # 5 bps against us on every fill
COMMISSION = 0.0       # Alpaca: no commission on US stocks


class Portfolio:
    slip = SLIPPAGE        # per-trader override: config "slippage"

    def __init__(self, trader_id, data=None):
        self.id = trader_id
        d = data or {}
        self.cash = float(d.get("cash", STARTING_CASH))
        self.positions = d.get("positions", {})
        self.closed = d.get("closed", [])
        self.log = d.get("log", [])          # recent decisions/notes, capped
        self.meta = d.get("meta", {})        # strategy scratch space (e.g. last rebalance)
        # idle cash parked in an index fund (owner, 2026-12-23): {sym, qty, cost, realized}
        self.park = d.get("park") or {"sym": None, "qty": 0, "cost": 0.0, "realized": 0.0}
        self.gate = None                     # the desk manager's check on every buy (sim.manager)

    # ------------------------------------------------------------ persistence
    @staticmethod
    def path(root, trader_id):
        return os.path.join(root, "state", "traders", trader_id + ".json")

    @classmethod
    def load(cls, root, trader_id):
        p = cls.path(root, trader_id)
        if os.path.exists(p):
            with open(p) as f:
                return cls(trader_id, json.load(f))
        return cls(trader_id)

    def save(self, root):
        p = self.path(root, self.id)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        self.log = self.log[-200:]
        with open(p, "w") as f:
            json.dump({"id": self.id, "cash": round(self.cash, 4), "positions": self.positions,
                       "closed": self.closed, "log": self.log, "meta": self.meta,
                       "park": self.park},
                      f, indent=1, sort_keys=True)

    # -------------------------------------------------------------- valuation
    def park_value(self, prices):
        pk = self.park
        if not pk.get("qty"):
            return 0.0
        return pk["qty"] * (prices.get(pk["sym"]) or pk.get("last") or pk["cost"] / pk["qty"])

    def park_pnl(self, prices):
        """Gain or loss of the parked cash since parking began (realized + open)."""
        pk = self.park
        n = pk.get("qty") or pk.get("held") or 0      # "held": counted as cash during a decision
        if not n:
            return pk.get("realized", 0.0)
        px = prices.get(pk["sym"]) or pk.get("px") or pk.get("last")
        return pk.get("realized", 0.0) + n * px - pk.get("cost", 0.0)

    def unpark(self, px):
        """Count the parked shares as cash (at px, no fill yet) so a strategy can spend it."""
        pk = self.park
        if pk.get("qty") and px:
            self.cash += pk["qty"] * px
            pk["held"], pk["px"] = pk["qty"], px
            pk["qty"] = 0

    def sell_park(self, px, ts):
        """Sell every parked share at px (with slippage); used when a trader leaves the desk."""
        pk = self.park
        n = pk.get("qty") or 0
        if not n or not px:
            return 0
        fill = round(px * (1 - self.slip), 4)
        self.cash += n * fill
        pk["realized"] = pk.get("realized", 0.0) + n * fill - pk.get("cost", 0.0)
        pk.update(qty=0, cost=0.0, last=px)
        self.note(ts, "UNPARK -%d %s @ %.2f (all)" % (n, pk.get("sym"), fill))
        return n

    def repark(self, sym, px, ts, buffer=25.0):
        """Park what cash is left: trade only the difference from what was parked before."""
        pk = self.park
        old = pk.pop("held", 0)
        upx = pk.pop("px", px)
        self.cash -= old * upx                         # hold the old shares again, as they were
        pk["qty"] = old
        if not px:
            return
        if pk.get("sym") not in (None, sym) and old:
            raise ValueError("parked in %s, not %s" % (pk["sym"], sym))
        avg = pk["cost"] / old if old else 0.0
        if self.cash < 0:                              # a buy spent parked money: sell just enough
            fill = round(px * (1 - self.slip), 4)
            n = min(old, math.ceil(-self.cash / fill - 1e-9))
            self.cash += n * fill
            pk["realized"] = pk.get("realized", 0.0) + n * (fill - avg)
            pk["cost"] -= n * avg
            pk["qty"] = old - n
            self.note(ts, "UNPARK -%d %s @ %.2f" % (n, sym, fill))
        else:
            fill = round(px * (1 + self.slip), 4)
            n = int((self.cash - buffer) // fill) if self.cash > buffer else 0
            if n > 0:
                self.cash -= n * fill
                pk["cost"] += n * fill
                pk["qty"] = old + n
                self.note(ts, "PARK +%d %s @ %.2f" % (n, sym, fill))
        if not pk["qty"]:
            pk["cost"] = 0.0
        pk.update(sym=sym, last=px)

    def equity(self, prices):
        total = self.cash + self.park_value(prices)
        for sym, p in self.positions.items():
            px = prices.get(sym) or p.get("last") or p["entry"]
            total += p["qty"] * px
        return total

    def mark(self, prices):
        for sym, p in self.positions.items():
            if prices.get(sym):
                p["last"] = prices[sym]
        if self.park.get("qty") and prices.get(self.park["sym"]):
            self.park["last"] = prices[self.park["sym"]]

    # ------------------------------------------------------------------ fills
    def buy(self, sym, price, qty, ts, stop=None, target=None, reason="", **meta):
        qty = int(qty)
        if qty <= 0 or sym in self.positions:
            return None
        if self.gate:
            qty = int(self.gate(self, sym, price, qty))
            if qty <= 0:
                self.note(ts, "BLOCKED %s by the desk manager" % sym)
                return None
        fill = round(price * (1 + self.slip), 4)
        cost = fill * qty + COMMISSION
        if cost > self.cash:
            qty = int((self.cash - COMMISSION) // fill)
            if qty <= 0:
                return None
            cost = fill * qty + COMMISSION
        self.cash -= cost
        self.positions[sym] = {"qty": qty, "entry": fill, "opened": ts, "stop": stop,
                               "target": target, "last": fill, "reason": reason, "meta": meta}
        self.note(ts, "BUY %d %s @ %.2f (%s)" % (qty, sym, fill, reason))
        return fill

    def sell(self, sym, price, ts, reason=""):
        p = self.positions.pop(sym, None)
        if not p:
            return None
        fill = round(price * (1 - self.slip), 4)
        proceeds = fill * p["qty"] - COMMISSION
        self.cash += proceeds
        pnl = proceeds - p["entry"] * p["qty"]
        self.closed.append({"sym": sym, "qty": p["qty"], "entry": p["entry"], "exit": fill,
                            "opened": p["opened"], "closed": ts, "pnl": round(pnl, 2),
                            "ret": round(fill / p["entry"] - 1, 5), "reason": reason,
                            "entry_reason": p.get("reason", ""),
                            "trigger": (p.get("meta") or {}).get("trigger"),
                            "info": (p.get("meta") or {}).get("info")})
        self.note(ts, "SELL %d %s @ %.2f pnl %.2f (%s)" % (p["qty"], sym, fill, pnl, reason))
        return fill

    def sell_qty(self, sym, qty, price, ts, reason=""):
        """Sell part of a position (all of it when qty >= its size)."""
        p = self.positions.get(sym)
        if not p or qty <= 0:
            return None
        if qty >= p["qty"]:
            return self.sell(sym, price, ts, reason)
        p["qty"] -= qty
        self.positions[sym + "#part"] = dict(p, qty=qty)
        fill = self.sell(sym + "#part", price, ts, reason)
        self.closed[-1]["sym"] = sym
        return fill

    def add(self, sym, price, qty, ts, reason="", **meta):
        """Buy more of a held position (or open it): the entry becomes the average cost."""
        if sym not in self.positions:
            return self.buy(sym, price, qty, ts, None, None, reason, **meta)
        p = self.positions.pop(sym)
        fill = self.buy(sym, price, qty, ts, None, None, reason, **meta)
        if fill is None:
            self.positions[sym] = p
            return None
        new = self.positions[sym]
        n = p["qty"] + new["qty"]
        new.update(entry=round((p["entry"] * p["qty"] + new["entry"] * new["qty"]) / n, 4), qty=n,
                   opened=p["opened"], meta={**(p.get("meta") or {}), **(new.get("meta") or {})})
        return fill

    def note(self, ts, text):
        self.log.append({"t": ts, "msg": text})

    # ------------------------------------------------------- stop / target
    def check_exits(self, bars_by_sym, ts):
        """Walk bars that completed after each position opened; fill stops before targets.

        bars_by_sym: {sym: [{t,o,h,l,c}, ...]} (oldest first). Returns symbols closed.
        """
        closed = []
        for sym in list(self.positions):
            p = self.positions[sym]
            stop, target = p.get("stop"), p.get("target")
            if stop is None and target is None:
                continue
            for b in bars_by_sym.get(sym, []):
                if b["t"] <= p.get("checked_to", p["opened"]):
                    continue
                if stop is not None and b["o"] <= stop:
                    self.sell(sym, b["o"], b["t"], "stop (gap)")
                elif stop is not None and b["l"] <= stop:
                    self.sell(sym, stop, b["t"], "stop")
                elif target is not None and b["o"] >= target:
                    self.sell(sym, b["o"], b["t"], "target (gap)")
                elif target is not None and b["h"] >= target:
                    self.sell(sym, target, b["t"], "target")
                else:
                    p["checked_to"] = b["t"]
                    continue
                closed.append(sym)
                break
        return closed


def shares_for_risk(equity, cash, entry, stop, risk_pct, max_pos_pct):
    """Shares so that (entry - stop) * shares ~= equity * risk_pct, capped by position size and cash."""
    if not entry or entry <= 0:
        return 0
    by_cap = equity * max_pos_pct / entry
    if stop is not None and stop < entry:
        by_risk = equity * risk_pct / (entry - stop)
        n = min(by_risk, by_cap)
    else:
        n = by_cap
    n = min(n, cash / (entry * (1 + SLIPPAGE)))
    return int(max(n, 0))
