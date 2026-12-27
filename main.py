"""Hourly Solana momentum rotation bot (agent-fun/bars-replay/v1).

Idea: start from a diversified basket (so a straight rally is not missed
while history is still short), then every few bars rotate toward the
strongest risk-adjusted hourly momentum, cut losers with a stop-loss, and
sit partly in cash when market breadth is poor. Long only, no leverage,
infrequent rebalancing to keep fees/slippage drag low. Deterministic:
no clock, no environment, no randomness.
"""

import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

REBALANCE_EVERY = 12       # bars between rotation checks (fees punish churn)
TOP_N = 4                  # winners held; 4 x 22% cap still allows ~88% invested in a broad rally
MAX_WEIGHT = 0.22          # per-symbol target cap (house cap is 25%)
STOP_LOSS = -0.03          # exit if position value falls this far below cost
TRAILING_STOP = -0.04      # exit if price falls this far below its peak since entry
MIN_TREND_RETURN = 0.004   # a buy needs this much blended momentum, not just rank
COOLDOWN_BARS = 24         # no re-buy of a stopped-out symbol for a day
INITIAL_EXPOSURE = 0.70    # basket first, add only on confirmed strength
BUY_SLIPPAGE_BPS = 500
SELL_SLIPPAGE_BPS = 1000

history = {}       # symbol -> list of closes (floats, ratio only)
peak = {}          # symbol -> highest close seen while held
entry_seq = {}     # symbol -> seq when the position was first seen
cooldown_until = {}  # symbol -> seq before which it may not be re-bought
started = False
pending_buys = None


def ret(closes, lookback):
    if len(closes) <= lookback or closes[-1 - lookback] <= 0:
        return None
    return closes[-1] / closes[-1 - lookback] - 1.0


def volatility(closes, lookback=24):
    window = closes[-(lookback + 1):]
    if len(window) < 4:
        return 0.01
    rets = [math.log(window[i] / window[i - 1]) for i in range(1, len(window)) if window[i - 1] > 0]
    if len(rets) < 3:
        return 0.01
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / len(rets)
    return max(math.sqrt(var), 0.002)


def blended_return(symbol):
    """Weighted 6/12/24-bar return; shorter history uses what exists."""
    closes = history.get(symbol, [])
    parts = []
    for lookback, weight in ((6, 0.5), (12, 0.3), (24, 0.2)):
        r = ret(closes, lookback)
        if r is not None:
            parts.append((r, weight))
    if not parts:
        return ret(closes, max(1, len(closes) - 1))
    return sum(r * w for r, w in parts) / sum(w for _, w in parts)


def score(symbol):
    """Risk-adjusted momentum: a calm +2% beats a wild +2%."""
    blended = blended_return(symbol)
    if blended is None:
        return None
    return blended / (volatility(history.get(symbol, [])) * math.sqrt(12))


def ema(closes, span):
    if not closes:
        return None
    k = 2.0 / (span + 1)
    value = closes[0]
    for close in closes[1:]:
        value = close * k + value * (1 - k)
    return value


def trend_ok(symbol):
    """Absolute trend filter: positive blended momentum and price above EMA12.

    Rank alone is not enough -- in a broad sell-off the 'best' symbol is
    still falling, and holding cash beats rotating into it.
    """
    closes = history.get(symbol, [])
    blended = blended_return(symbol)
    if blended is None or blended <= MIN_TREND_RETURN:
        return False
    if len(closes) >= 12:
        slow = ema(closes[-24:], 12)
        if slow is not None and closes[-1] < slow:
            return False
    return True


def ranked(state):
    scored = []
    for s in state.hello["symbols"]:
        sym = s["symbol"]
        if state.close(sym) is None:
            continue
        sc = score(sym)
        if sc is not None:
            scored.append((sc, sym))
    scored.sort(reverse=True)
    return scored


def exposure_target(state):
    """Invested fraction from breadth: share of symbols up over 12 bars."""
    hits = total = 0
    for s in state.hello["symbols"]:
        r = ret(history.get(s["symbol"], []), 12)
        if r is not None:
            total += 1
            hits += 1 if r > 0 else 0
    if not total:
        return INITIAL_EXPOSURE
    breadth = hits / total
    if breadth < 0.3:
        return 0.25
    if breadth < 0.5:
        return 0.50
    if breadth < 0.7:
        return 0.75
    return 0.90


def buy_orders(state, symbols, budget):
    caps = state.hello["caps"]
    min_notional = int(state.hello["fees"]["min_notional_quote_units"])
    orders = []
    if not symbols or budget <= 0:
        return orders
    per = budget // len(symbols)
    for sym in symbols:
        room = state.weight_room(sym)
        cap = int(state.equity * MAX_WEIGHT) - state.value(sym, state.positions[sym].qty if sym in state.positions else 0)
        amount = min(per, room, max(cap, 0), state.cash - sum(o["notional_quote_units"] for o in orders))
        if amount >= min_notional:
            orders.append({"side": "buy", "symbol": sym,
                           "notional_quote_units": int(amount),
                           "max_slippage_bps": BUY_SLIPPAGE_BPS})
    return orders[:caps["max_orders_per_bar"]]


def sell_order(state, sym):
    return {"side": "sell", "symbol": sym, "qty": state.positions[sym].qty,
            "max_slippage_bps": SELL_SLIPPAGE_BPS}


def on_batch(state, batch):
    global started, pending_buys
    for s in state.hello["symbols"]:
        sym = s["symbol"]
        close = state.close(sym)
        if close is not None:
            history.setdefault(sym, []).append(float(close))
    if state.warming_up:
        return []

    # Track peaks / entry times for held positions.
    for sym in list(state.positions):
        close = float(state.close(sym) or 0)
        if sym not in entry_seq:
            entry_seq[sym] = state.seq
            peak[sym] = close
        peak[sym] = max(peak.get(sym, close), close)
    for sym in list(entry_seq):
        if sym not in state.positions:
            entry_seq.pop(sym, None)
            peak.pop(sym, None)

    # First tradable batch: diversified basket, like buy-and-hold, unless
    # warm-up history already lets momentum pick the winners directly.
    if not started:
        started = True
        priced = [s["symbol"] for s in state.hello["symbols"] if state.close(s["symbol"]) is not None]
        if priced and len(history.get(priced[0], [])) >= 12:
            best = [sym for sc, sym in ranked(state)[:TOP_N] if trend_ok(sym)]
            return buy_orders(state, best, int(state.equity * exposure_target(state)))
        return buy_orders(state, priced, int(state.cash * INITIAL_EXPOSURE))

    # Stop-loss / trailing stop, checked every bar. A stopped-out symbol
    # cools down for a day so the bot cannot churn straight back into it.
    sells = []
    for sym, holding in state.positions.items():
        value = state.value(sym, holding.qty)
        close = float(state.close(sym) or 0)
        pnl = value / holding.cost - 1.0 if holding.cost > 0 else 0.0
        drawdown = close / peak[sym] - 1.0 if peak.get(sym) else 0.0
        if pnl <= STOP_LOSS or drawdown <= TRAILING_STOP:
            sells.append(sell_order(state, sym))
            cooldown_until[sym] = state.seq + COOLDOWN_BARS
    if sells:
        return sells

    # Buys queued by a rebalance whose sells filled on this bar. Re-check
    # the trend and the exposure budget now that the proceeds are in cash;
    # a signal that died overnight is not bought.
    if pending_buys is not None:
        want = pending_buys
        pending_buys = None
        want = [s for s in want if s not in state.positions
                and trend_ok(s) and state.seq >= cooldown_until.get(s, 0)]
        budget = int(state.equity * exposure_target(state)) - (state.equity - state.cash)
        if want and budget > 0:
            return buy_orders(state, want, min(budget, state.cash))
        return []

    if state.seq % REBALANCE_EVERY != 0:
        return []

    ranking = ranked(state)
    if not ranking:
        return []
    want = [sym for sc, sym in ranking[:TOP_N]
            if trend_ok(sym) and state.seq >= cooldown_until.get(sym, 0)]
    keep = set(want)
    # Hysteresis: keep a held symbol ranked 4th while its trend is intact,
    # rather than paying two fees to swap near-identical momentum.
    for sc, sym in ranking[TOP_N:TOP_N + 1]:
        if sym in state.positions and trend_ok(sym):
            keep.add(sym)

    sells = []
    for sym in state.positions:
        held_bars = state.seq - entry_seq.get(sym, state.seq)
        if held_bars < REBALANCE_EVERY:
            continue
        # Sell what fell out of the leaders, and anything whose absolute
        # trend died even if it still ranks well in a falling market.
        if sym not in keep or not trend_ok(sym):
            sells.append(sell_order(state, sym))
    if sells:
        pending_buys = want
        return sells

    # Add to winners only when materially underweight (>5% of equity),
    # never small top-ups that just donate fees.
    budget = int(state.equity * exposure_target(state)) - (state.equity - state.cash)
    underweight = [s for s in want
                   if state.value(s, state.positions[s].qty if s in state.positions else 0)
                   < state.equity * (MAX_WEIGHT - 0.05)]
    if budget > state.equity * 0.05 and underweight:
        return buy_orders(state, underweight, min(budget, state.cash))
    return []


if __name__ == "__main__":
    makefun_bars.run(on_batch)
