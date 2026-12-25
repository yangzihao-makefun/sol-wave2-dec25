#!/usr/bin/env python3
"""Solana 1H bar paper sprint bot (Dec 25 wave 2).

Momentum rotation on hourly bars: rank every symbol by
its 12-hour return divided by hourly volatility, hold
the best three while they keep beating cash, and cut
any holding that falls 8% from entry or drops out of
the top ranks at a 6-bar rebalance. Deterministic,
paper money only, no clock or random reads.
"""

import math
import os
import sys
from collections import deque

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars  # noqa: E402

LOOKBACK = 12
REBALANCE_EVERY = 6
SLOTS = 3
STOP = 0.92
TAKE = 1.25
MIN_SCORE = 0.8
SLIPPAGE_BPS = 200

closes = {}
entered_at = {}
entry_value = {}


def remember(batch):
    seen = []
    for bar in batch["bars"]:
        symbol = bar["symbol"]
        series = closes.setdefault(symbol, deque(maxlen=LOOKBACK + 1))
        series.append(int(bar["c"]))
        seen.append(symbol)
    return seen


def score(symbol):
    series = list(closes.get(symbol, ()))
    if len(series) <= LOOKBACK or series[0] <= 0:
        return None
    steps = [b / a - 1.0 for a, b in zip(series, series[1:]) if a > 0]
    if len(steps) < LOOKBACK:
        return None
    mean = sum(steps) / len(steps)
    var = sum((s - mean) ** 2 for s in steps) / len(steps)
    total = series[-1] / series[0] - 1.0
    return total / (math.sqrt(var) + 0.004)


def on_batch(state, batch):
    seen = remember(batch)
    if state.warming_up:
        return []
    caps = state.hello["caps"]
    floor = int(state.hello["fees"]["min_notional_quote_units"])
    orders = []

    # Exits first: stop, take-profit, or stale rank.
    ranked = sorted((s for s in seen if score(s) is not None),
                    key=lambda s: -score(s))
    leaders = set(ranked[:SLOTS])
    rebalance = batch["seq"] % REBALANCE_EVERY == 0
    for symbol, holding in list(state.positions.items()):
        value = state.value(symbol, holding.qty)
        cost = holding.cost
        leave = (
            value <= cost * STOP
            or value >= cost * TAKE
            or (rebalance and symbol not in leaders)
        )
        if leave and holding.qty > 0:
            orders.append({
                "side": "sell",
                "symbol": symbol,
                "qty": holding.qty,
                "max_slippage_bps": SLIPPAGE_BPS,
            })
            entered_at.pop(symbol, None)
            entry_value.pop(symbol, None)

    # Entries: fill empty slots from the leaders only.
    held = set(state.positions) - {o["symbol"] for o in orders}
    room = caps["max_orders_per_bar"] - len(orders)
    cash = state.cash
    for symbol in ranked:
        if room <= 0 or len(held) >= SLOTS:
            break
        if symbol in held or score(symbol) < MIN_SCORE:
            continue
        budget = cash // max(1, SLOTS - len(held))
        budget = min(budget, state.weight_room(symbol))
        if budget < floor:
            continue
        orders.append({
            "side": "buy",
            "symbol": symbol,
            "notional_quote_units": budget,
            "max_slippage_bps": SLIPPAGE_BPS,
        })
        held.add(symbol)
        entered_at[symbol] = batch["seq"]
        room -= 1
    return orders


if __name__ == "__main__":
    makefun_bars.run(on_batch)

# Second revision Dec 25: exits run before entries so a
# cut holding frees cash and its slot in the same bar;
# score floor keeps flat symbols out of the rotation.
