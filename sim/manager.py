"""The desk manager (גדעון שמיר): house rules applied to every buy, before the fill.

He may block a buy, shrink it, or freeze a trader's new buys on his own (config/traders.json
-> desk.rules, and each trader's "manager" block). Firing, hiring, raising risk or changing a
strategy is the owner's call only. Every block or cut is logged to state/manager/<day>.jsonl
for the daily report.
"""
import datetime as dt
import json
import os

from . import metrics

INDEX_STRATEGIES = {"dipbuy", "trend", "benchmark", "vacant", "core_rotation"}   # QQQ/TQQQ traders: no stock-picker rules


def log_path(root, day):
    return os.path.join(root, "state", "manager", day + ".jsonl")


def read_log(root, day):
    p = log_path(root, day)
    if not os.path.exists(p):
        return []
    with open(p) as f:
        return [json.loads(l) for l in f if l.strip()]


class Manager:
    def __init__(self, root, cfg, portfolios, rows, prices, now, ts):
        """portfolios: {trader_id: Portfolio} for every trader on the desk (holdings count)."""
        self.root, self.cfg, self.pfs = root, cfg, portfolios
        self.rows, self.prices, self.now, self.ts = rows, prices, now, ts
        self.rules = cfg.get("desk", {}).get("rules", {})
        self.traders = {t["id"]: t for t in cfg["traders"]}
        self.start = float(cfg["starting_cash"])
        self.day = now.date().isoformat()
        self.buys = {}
        self.halts_path = os.path.join(root, "state", "manager", "halts.json")
        try:
            with open(self.halts_path) as f:
                h = json.load(f)
        except (OSError, ValueError):
            h = {}
        self.halts = h if h.get("day") == self.day else {"day": self.day, "traders": {}}

    def _halt(self, tid, day_ret):
        """Record a daily-loss breach: no new buys for the rest of the session, even if it recovers."""
        if tid in self.halts["traders"]:
            return
        self.halts["traders"][tid] = {"t": self.ts, "day_ret": round(day_ret, 5)}
        os.makedirs(os.path.dirname(self.halts_path), exist_ok=True)
        with open(self.halts_path, "w") as f:
            json.dump(self.halts, f, ensure_ascii=False, indent=1)
        self._log(tid, "", "halt", "הפסד יומי", "%.1f%% היום: אין קניות חדשות עד מחר" % (day_ret * 100))

    def check_halts(self):
        """Each tick: halt any trader whose own day loss crossed the line, buy attempt or not."""
        lim = self.rules.get("day_loss_freeze", 0.03)
        for tid, pf in self.pfs.items():
            t = self.traders.get(tid)
            if not t or (t.get("strategy") or t.get("kind")) in INDEX_STRATEGIES:
                continue
            own = pf.equity(self.prices) - pf.park_pnl(self.prices)
            day_ret, _ = self.standing(tid, own)
            if day_ret <= -lim:
                self._halt(tid, day_ret)

    # ------------------------------------------------------------ helpers
    def _log(self, tid, sym, action, rule, detail=""):
        p = log_path(self.root, self.day)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "a") as f:
            f.write(json.dumps({"t": self.ts, "trader": tid, "sym": sym, "action": action,
                                "rule": rule, "detail": detail}, ensure_ascii=False) + "\n")

    def standing(self, tid, equity):
        """Day P&L and drawdown from the peak close of the trader's OWN trading (parked cash out)."""
        series = metrics.read_daily_own(self.root, tid)
        before = [e for d, e in series if d < self.day]
        day_start = before[-1] if before else self.start
        peak = max([self.start] + before + [equity])
        return equity / day_start - 1, equity / peak - 1

    def size_factor(self, tid, dd):
        """1, 0.5 or 0 from the drawdown rules (new hires are measured against their backtest)."""
        t, r = self.traders.get(tid, {}), self.rules
        bt = (t.get("manager") or {}).get("bt_max_dd")
        if bt:
            half, freeze = bt * r.get("new_half_of_bt", 2 / 3), bt
        else:
            half, freeze = r.get("dd_half", 0.10), r.get("dd_freeze", 0.15)
        if -dd >= freeze:
            return 0.0, "ירידה של %.1f%% מהשיא (סף הקפאה %.0f%%)" % (-dd * 100, freeze * 100)
        if -dd >= half:
            return 0.5, "ירידה של %.1f%% מהשיא: חצי גודל" % (-dd * 100)
        return 1.0, ""

    # --------------------------------------------------------------- gate
    def gate(self, pf, sym, price, qty):
        """Called by Portfolio.buy. Returns the allowed quantity (0 = blocked)."""
        tid, r = pf.id, self.rules
        t = self.traders.get(tid, {})
        m = t.get("manager") or {}
        strat = t.get("strategy") or t.get("kind")
        index = strat in INDEX_STRATEGIES
        row = self.rows.get(sym) or {}
        equity = pf.equity(self.prices)
        own = equity - pf.park_pnl(self.prices)

        if m.get("freeze"):
            self._log(tid, sym, "block", "הקפאת קניות", m.get("note", ""))
            return 0
        day_ret, dd = self.standing(tid, own)
        f, why = self.size_factor(tid, dd)
        if m.get("no_dd_rule"):                 # tested without a cut or freeze (the manager's own account)
            f, why = 1.0, ""
        if f == 0:
            self._log(tid, sym, "block", "ירידה מהשיא", why)
            return 0
        if not index:
            if day_ret <= -r.get("day_loss_freeze", 0.03):
                self._halt(tid, day_ret)
            if tid in self.halts["traders"]:
                h = self.halts["traders"][tid]
                self._log(tid, sym, "block", "הפסד יומי", "נעצר היום ב-%s (%.1f%%); עכשיו %.1f%%: אין קניות חדשות עד מחר"
                          % (str(h["t"])[11:16], h["day_ret"] * 100, day_ret * 100))
                return 0
            prev = row.get("close")
            if prev and price / prev - 1 >= r.get("max_gain_today", 0.15):
                self._log(tid, sym, "block", "זינוק שכבר קרה", "%+.1f%% היום" % ((price / prev - 1) * 100))
                return 0
            others = [o for o, p in self.pfs.items() if o != tid and sym in p.positions]
            if len(others) >= r.get("max_traders_per_stock", 2):
                self._log(tid, sym, "block", "יותר מדי סוחרים באותה מניה", ", ".join(others))
                return 0
            if (m.get("no_funds") or r.get("no_funds_for_pickers", True)) and row.get("fund"):
                self._log(tid, sym, "block", "תעודת סל", "סוחר מניות לא קונה תעודות סל")
                return 0
            adv = row.get("adv20") or (row.get("avgvol20") or 0) * (row.get("close") or 0)
            if m.get("min_dollar_vol") and adv < m["min_dollar_vol"]:
                self._log(tid, sym, "block", "מחזור נמוך", "$%.0fM ליום, נדרש $%.0fM" % (adv / 1e6, m["min_dollar_vol"] / 1e6))
                return 0
            c = row.get("closes30") or []
            if m.get("skip_jumps") and any(c[i - 1] and abs(c[i] / c[i - 1] - 1) > 0.5 for i in range(1, len(c))):
                self._log(tid, sym, "block", "קפיצת מחיר חשודה", "שינוי של מעל 50% ביום אחד בחודש האחרון")
                return 0
            if m.get("max_buys_per_run"):
                n = self.buys.get(tid, 0)
                if n >= m["max_buys_per_run"]:
                    self._log(tid, sym, "block", "מכסת קניות", "עד %d קנייה בריצה" % m["max_buys_per_run"])
                    return 0
        caps = []
        if m.get("max_pos_pct"):
            caps.append((m["max_pos_pct"], "עד %.0f%% לפוזיציה" % (m["max_pos_pct"] * 100)))
        until = m.get("max_pos_pct_until_wins")
        if until and sum(1 for c in pf.closed if c["pnl"] > 0) < until[1]:
            caps.append((until[0], "עד %.0f%% לפוזיציה עד %d עסקאות מרוויחות" % (until[0] * 100, until[1])))
        if not index and price < r.get("penny_price", 5):
            caps.append((r.get("penny_max_pct", 0.05), "מניה מתחת ל-$%g: עד %.0f%%" % (r.get("penny_price", 5), r.get("penny_max_pct", 0.05) * 100)))
        new = int(qty * f)
        notes = [why] if f < 1 else []
        for pct, note in caps:
            cap = int(equity * pct // price)
            if new > cap:
                new = cap
                notes.append(note)
        if new < qty:
            self._log(tid, sym, "shrink" if new > 0 else "block", "הקטנת גודל", "%d במקום %d מניות: %s" % (new, qty, "; ".join(notes)))
        if new > 0:
            self.buys[tid] = self.buys.get(tid, 0) + 1
        return new


# ---------------------------------------------------------------- the manager's own sell orders
# The owner (2026-12-24): "גדעון המנהל הוא מחליט, אני לא הולך להתערב בכל קניה ומכירה".
# Gideon may close any position on his own; he reports it afterwards with his reason.
ORDERS = os.path.join("state", "manager", "orders.json")


def _orders(root):
    p = os.path.join(root, ORDERS)
    if not os.path.exists(p):
        return []
    with open(p) as f:
        return json.load(f)


def _save_orders(root, orders):
    p = os.path.join(root, ORDERS)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w") as f:
        json.dump(orders, f, ensure_ascii=False, indent=1)


def queue_sell(root, trader, sym, reason, qty=None, at=None):
    """Queue a sale of a trader's position; the next market tick carries it out at the live price."""
    orders = [o for o in _orders(root) if not (o["trader"] == trader and o["sym"] == sym)]
    orders.append({"trader": trader, "sym": sym, "qty": qty, "reason": reason,
                   "queued": at or dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")})
    _save_orders(root, orders)
    return orders[-1]


def order_symbols(root):
    return {o["sym"] for o in _orders(root)}


def execute_orders(root, portfolios, prices, ts, day):
    """Sell what the manager ordered. Returns the portfolios that changed. An order whose
    position is gone is dropped; one without a price waits for the next tick."""
    left, changed = [], {}
    for o in _orders(root):
        pf = portfolios.get(o["trader"])
        if not pf or o["sym"] not in pf.positions:
            continue
        px = prices.get(o["sym"])
        if not px:
            left.append(o)
            continue
        pos = pf.positions[o["sym"]]
        n = int(o.get("qty") or pos["qty"])
        why = "מכירה בהוראת המנהל: " + (o.get("reason") or "")
        if n >= pos["qty"]:
            pf.sell(o["sym"], px, ts, why)
        else:                                          # partial: split off and sell that part
            pos["qty"] -= n
            pf.positions[o["sym"] + "#m"] = dict(pos, qty=n)
            pf.sell(o["sym"] + "#m", px, ts, why)
            if pf.closed:
                pf.closed[-1]["sym"] = o["sym"]
        line = {"t": ts, "trader": o["trader"], "sym": o["sym"], "action": "sell", "rule": "הוראת המנהל",
                "detail": "%d מניות ב-%.2f: %s" % (n, px, o.get("reason") or "")}
        p = log_path(root, day)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "a") as f:
            f.write(json.dumps(line, ensure_ascii=False) + "\n")
        changed[o["trader"]] = pf
    _save_orders(root, left)
    return changed


def main(argv):
    """python -m sim.manager sell <trader_id> <SYM> --reason "..." [--qty N]"""
    import sys
    if len(argv) >= 3 and argv[0] == "sell":
        from . import run
        reason = argv[argv.index("--reason") + 1] if "--reason" in argv else ""
        qty = int(argv[argv.index("--qty") + 1]) if "--qty" in argv else None
        cfg = run.load_cfg(run.ROOT)
        if not any(t["id"] == argv[1] for t in cfg["traders"]):
            raise SystemExit("no trader %s" % argv[1])
        print(json.dumps(queue_sell(run.ROOT, argv[1], argv[2].upper(), reason, qty), ensure_ascii=False))
        return
    print(main.__doc__, file=sys.stderr)


def attach(root, cfg, portfolios, rows, prices, now, ts, extra=None):
    """Give every portfolio in `portfolios` the manager's gate. `extra` adds holdings to count."""
    allp = dict(extra or {})
    allp.update(portfolios)
    mgr = Manager(root, cfg, allp, rows, prices, now, ts)
    for pf in portfolios.values():
        pf.gate = mgr.gate
    mgr.check_halts()
    return mgr


if __name__ == "__main__":
    import sys
    main(sys.argv[1:])
