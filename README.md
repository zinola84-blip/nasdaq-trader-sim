# NASDAQ trader simulator

Paper-trading competition between trader profiles on real NASDAQ data. Each trader starts
with $10,000 of virtual money. Nothing here sends orders to a broker: fills are simulated at
live prices with 5 bps slippage, long only, whole shares.

| Trader | Kind | Schedule |
| --- | --- | --- |
| orb: opening-range breakout | rules | every 15 min (GitHub Actions) |
| momentum: trend template + VCP-style base breakout | rules | every 15 min |
| oversold: RSI(2) pullback above SMA200 | rules | entries/exits in the last 30 min |
| relstrength: top 10 by weighted relative strength, weekly | rules | weekly rebalance |
| claude_news, claude_discretionary | Claude | hourly (scheduled Claude task, see HOURLY.md) |
| qqq: benchmark | buy & hold | once |

Universe: every NASDAQ-listed stock with price >= $5 and 20-day average volume >= 500k
(rebuilt each morning from SIP daily bars). Intraday prices come from Alpaca's free IEX feed.

Daily evaluation after the close: rolling 20-day Sortino ranks the traders; a trader with a
drawdown beyond 15% or fewer than 10 closed trades is flagged as disqualified.

## Setup
1. Repository secrets (Settings -> Secrets and variables -> Actions):
   `ALPACA_API_KEY_ID`, `ALPACA_API_SECRET_KEY` from a free Alpaca **paper** account.
2. Actions -> market-tick -> Run workflow once to check it works.

## Layout
- `sim/` engine: `alpaca.py` data client, `features.py` daily universe, `strategies.py` rule traders,
  `portfolio.py` virtual accounts, `metrics.py` evaluation, `run.py` 15-min entry point,
  `claude_cli.py` interface for Claude traders, `export.py` dashboard data.
- `config/traders.json` trader list, limits, ranking rules.
- `state/` portfolios and equity (committed by the jobs), `reports/` daily evaluations.
- `tests/` offline tests: `python -m unittest discover -s tests -t .`

Strategy ideas adapted from tradermonty/claude-trading-skills and
Jakeschincariol/day-trader-skill (both MIT); code here is written fresh.
