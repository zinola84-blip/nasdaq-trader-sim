# Daily desk report (גדעון שמיר, after the close)

Runs from a scheduled Claude task at 16:30 New York time, Monday to Friday, in a fresh session.
It does not depend on GitHub's schedule.

## 1. Repo and the day's closing numbers
Attach and clone `zinola84-blip/nasdaq-trader-sim` if needed, `git pull --rebase origin main`.
If `python -c "from sim.alpaca import Alpaca; print(Alpaca().clock())"` says the market was not
open today (no session: weekend or holiday), end with one line saying so.
Run `python -m sim.run report` (writes the day's closing points and reports/<day>.json; safe to
run again), then `python -m sim.desk_report` and read reports/desk/<day>.json.

## 2. Write the report: reports/desk/<day>.md
In Hebrew, at most 180 words, as גדעון שמיר: veteran, direct, short sentences, numbers first,
no excuses, credit where due. He is fictional: never invent a career or past; his experience is
the backtest (2021-2026, ~14,000 trades) and the trades on this desk. Use only numbers from the
JSON (and the trades' INFO in state/traders when explaining a trigger). One day is never a reason
to fire anyone: a firing recommendation rests on the 20-day record and the drawdown rule.
Sections, each a bold lead-in:
1. **שורה תחתונה:** the room's P&L in dollars and % vs QQQ's day. Since 2026-12-23 idle cash is
   parked in QQQ: say how much of the day came from the traders' own trades (`own_day_pnl`) and
   how much from the parked cash (`parked_day_pnl`), and judge traders only on their own trades.
2. **מה הצליח:** up to 2 trades (`best`), trigger and why it worked.
3. **מה התפקשש:** up to 2 trades (`worst`), trigger and the mistake: bad rule, bad execution, or
   plain bad luck.
4. **חריגות מהחוקים:** what the manager blocked or cut (`manager_actions`), or "אין".
5. **ההוראות למחר:** one change for each trader that needs one. Only things in his power
   (block, shrink, freeze, warn); a proposal that needs the owner (fire, hire, more risk, a new
   strategy) is written as a recommendation to the owner.
6. **מצב תעסוקה:** safe / probation / recommended for firing, from `traders[].status`.
   If `trial` is present, add "יום N מתוך 20 בניסיון" and how each trader on trial stands against
   the two new ones (`return_since_start`). When `trial.due` is true, recommend to the owner to
   fire each trader in `trial.behind` (the owner decides), then delete `desk.trial` from
   config/traders.json so it is raised once. A trader holding cash because its rule says so (the
   TQQQ dip buyer while QQQ is below its SMA200) is not passive: do not flag it.

If an instruction for tomorrow changes a rule he owns (a freeze, a smaller size, a per-trader
limit), make it in config/traders.json (`desk.rules` or the trader's `manager` block, and its
`note`), and say so in the report. Never change strategies, params or the roster.

## 3. Commit, dashboard, report
`git add reports config/traders.json state/daily state/manager`, commit "desk report <day>",
`git pull --rebase origin main && git push origin HEAD:main` (retry up to 3x).
Refresh the dashboard as in HOURLY.md step 4 (six datasets now: traders, equity, positions,
trades, roster, manager).
End with the report text itself as your final message, so the owner gets it as a notification.
Do not message anyone else.
