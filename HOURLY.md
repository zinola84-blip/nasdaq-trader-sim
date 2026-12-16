# Hourly Claude run (Claude traders + dashboard refresh)

Runs once an hour during US market hours, from a scheduled Claude task.
Needs: ALPACA_API_KEY_ID / ALPACA_API_SECRET_KEY in the environment, and network
access to paper-api.alpaca.markets and data.alpaca.markets.

1. `git pull --rebase` in the repo.
2. For each Claude trader (`claude_news`, `claude_discretionary`):
   - `python -m sim.claude_cli context <id> > /tmp/<id>.json`
   - If `market_open` is false, skip trading.
   - Decide orders (see the trader's summary in config/traders.json). Rules:
     long only, every buy has a stop below price, at most `claude_limits`.
     `claude_news` checks news/filings for its candidates and holdings before buying.
     `claude_discretionary` chooses only from the scanner candidates in the context.
   - Write `{"orders": [...], "note": "..."}` (empty list is fine) and run
     `python -m sim.claude_cli trade <id> orders.json`. Always run it: it records the equity point.
3. Commit only `state/traders/claude_*.json` and `state/equity/claude_*.csv`, then
   `git pull --rebase && git push` (retry on conflict).
4. Dashboard: `python -m sim.export /tmp/export`, upload the four JSON files to the
   dashboard artifact, and update each `datasets/<id>` document's `source.url` and `updated`
   (tools/make_docs.py builds them from the new urls).
