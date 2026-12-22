"""Virtual portfolio: cash, long positions, fills with slippage, stop/target checks.

Long only, no margin, whole shares. Every trader starts with STARTING_CASH.
"""
import json
import os

STARTING_CASH = 10_000.0
SLIPPAGE = 0.0005      # 5 bps against us on every fill
COMMISSION = 0.0       # Alpaca: no commission on US stocks


class Portfolio:
    def __init__(self, trader_id, data=None):
        self.id = trader_id
        d = data or {}
        self.cash = float(d.get("cash", STARTING_CASH))
        self.positions = d.get("positions", {})
        self.closed = d.get("closed", [])
        self.log = d.get("log", [])          # recent decisions/notes, capped
        self.meta = d.get("meta", {})        # strategy scratch space (e.g. last rebalance)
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
                       "closed": self.closed, "log": self.log, "meta": self.meta},
                      f, indent=1, sort_keys=True)

    # -------------------------------------------------------------- valuation
    def equity(self, prices):
        total = self.cash
        for sym, p in self.positions.items():
            px = prices.get(sym) or p.get("last") or p["entry"]
            total += p["qty"] * px
        return total

    def mark(self, prices):
        for sym, p in self.positions.items():
            if prices.get(sym):
                p["last"] = prices[sym]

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
        fill = round(price * (1 + SLIPPAGE), 4)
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
        fill = round(price * (1 - SLIPPAGE), 4)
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
