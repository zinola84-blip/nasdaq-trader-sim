# Hourly Claude run (Claude traders + dashboard refresh)

Runs once an hour during US market hours from a scheduled Claude task (fresh session each time).
Needs ALPACA_API_KEY_ID / ALPACA_API_SECRET_KEY in the cloud environment and network access to
paper-api.alpaca.markets and data.alpaca.markets. Everything is paper: no broker orders exist.

## 1. Get the repo
Attach and clone `zinola84-blip/nasdaq-trader-sim` (push access) if it is not already in the
session, then `git pull --rebase origin main`. If the Alpaca variables are missing, stop and say so.

## 1b. Run the rule traders once (fallback for GitHub's unreliable schedule)
`python -m sim.run tick` (it exits quietly when the market is closed, and writes the daily
report after the close). Then `git add state reports`, commit "tick <UTC time> (hourly)",
`git pull --rebase origin main && git push` (retry up to 3x; on a conflict in state files keep
the remote version with `git checkout --theirs` and re-run the tick).

## 2. Trade the two Claude traders
For each id in `claude_news`, `claude_discretionary`:
1. `python -m sim.claude_cli context <id> > /tmp/ctx_<id>.json` and read it.
   If `market_open` is false, skip to step 3.
2. Decide. Shared rules (also enforced by the code): long only, whole shares, every buy has a
   stop below the price, at most `limits.max_positions` holdings, `limits.max_position_pct` of
   equity per position, `limits.max_risk_pct` risk to the stop, `limits.max_buys_per_run` buys.
   Avoid buying in the last 20 minutes before `close_et`. The owner wants return and accepts risk
   (2026-12-18): act on good opportunities, penny stocks and big movers included; there is no
   market-regime gate, so do not shrink positions only because QQQ is below its 200-day average.
   - `claude_news` (news + fundamentals analyst, swing): pick from the candidates, but before
     every buy search the web for that stock's news from the last 48 hours (earnings, guidance,
     8-K, analyst moves) and buy on a clear positive catalyst for the company OR a strong
     sector/theme move it belongs to (peers rallying on the same story), and check `top_gainers`; sell a holding on bad news.
     Avoid buying the day before earnings.
   - `claude_discretionary` (judgment on the scanners): choose only among symbols in
     `candidates`, weighing setup quality, momentum and risk/reward, including `top_gainers`. No web search.
   Manage holdings: raise stops on winners (`set_stop`), cut losers whose reason is gone.
3. Write `/tmp/orders_<id>.json` = `{"orders": [...], "note": "2-4 sentences on why"}` (an empty
   list is fine). Every buy carries `trigger` (one short Hebrew line: what made you buy now) and
   `info` (3-6 Hebrew `[label, value]` pairs with the numbers behind it: the catalyst and its time,
   % move today, relative volume, distance from the high or the pivot, the setup). The owner reads
   these on the dashboard's INFO view for each purchase, so write them for a trader, not a coder and run `python -m sim.claude_cli trade <id> /tmp/orders_<id>.json`.
   Always run it, even with no orders: it records the hourly equity point.

## 3. Commit
`git add state/traders/claude_*.json state/equity/claude_*.csv` (nothing else), commit
"claude traders <UTC time>", then `git pull --rebase origin main && git push` (retry up to 3x).
Discard any other local change (`git checkout -- .`).

## 4. Refresh the dashboard (artifact slug 1cf0b081-9dd5-4976-b567-7046a7963cfb)
1. `python -m sim.export /tmp/export` (writes traders/equity/positions/trades.json).
2. `upload_asset` the four files to that slug (names traders.json, equity.json, ...).
3. Write `/tmp/urls.json` = {"traders": url, "equity": url, "positions": url, "trades": url}
   from the upload result, then `python tools/make_docs.py /tmp/docs /tmp/urls.json`.
4. `db_get` each `datasets/<id>` for its version, then `db_write_files` with op "set",
   path `datasets/<id>`, file `/tmp/docs/<id>.json` and that `ifVersion`.
5. Optionally `delete_asset` the previous file of each dataset (its old `source.url`).

## 5. Report
End with a 2-3 line summary: what each Claude trader did, and current equity of all traders
from /tmp/export/traders.json. Do not message anyone else.
