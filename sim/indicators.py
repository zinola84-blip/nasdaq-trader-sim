"""Plain-Python indicators over lists of floats (oldest first)."""
import math


def sma(xs, n):
    if len(xs) < n or n <= 0:
        return None
    return sum(xs[-n:]) / n


def rsi(closes, n=2):
    """Wilder RSI of the whole series; returns the last value."""
    if len(closes) < n + 1:
        return None
    gains, losses = [], []
    for i in range(1, len(closes)):
        d = closes[i] - closes[i - 1]
        gains.append(max(d, 0.0))
        losses.append(max(-d, 0.0))
    ag = sum(gains[:n]) / n
    al = sum(losses[:n]) / n
    for i in range(n, len(gains)):
        ag = (ag * (n - 1) + gains[i]) / n
        al = (al * (n - 1) + losses[i]) / n
    if al == 0:
        return 100.0
    return 100.0 - 100.0 / (1.0 + ag / al)


def pct_return(closes, n):
    if len(closes) <= n or not closes[-n - 1]:
        return None
    return closes[-1] / closes[-n - 1] - 1.0


def max_drawdown(equity):
    peak, mdd = -math.inf, 0.0
    for v in equity:
        peak = max(peak, v)
        if peak > 0:
            mdd = min(mdd, v / peak - 1.0)
    return mdd


def sharpe(returns, periods=252):
    if len(returns) < 2:
        return None
    m = sum(returns) / len(returns)
    var = sum((r - m) ** 2 for r in returns) / (len(returns) - 1)
    sd = math.sqrt(var)
    return None if sd == 0 else m / sd * math.sqrt(periods)


def sortino(returns, periods=252):
    if len(returns) < 2:
        return None
    m = sum(returns) / len(returns)
    downside = [min(r, 0.0) ** 2 for r in returns]
    dd = math.sqrt(sum(downside) / len(returns))
    if dd == 0:
        return None if m <= 0 else 99.0
    return m / dd * math.sqrt(periods)
