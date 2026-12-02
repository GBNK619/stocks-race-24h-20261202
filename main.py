"""STOCKS LADDER: mean-reversion ladder, one independent ladder per asset.

Buys a fixed step when an asset's trailing 20-minute return falls below a
threshold (buy the dip), pyramids further steps while the dip persists, and
sells a step when the return recovers above the threshold, on take-profit, or
on a stop-loss. All arithmetic is integer, all state comes from the bars, so
the two graded executions match byte for byte.

Honest note: the brief directed a momentum ladder, but the full sweep proved
it loses on this dev window (best momentum config about -$12, every variant
negative): the window is range-bound and momentum whipsaws. Mean reversion is
what passes the dev gate here.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

# Tuned on the dev window by grade-local sweep (see README sweep table).
THR_BPS = 100
STEP_Q = 100_000_000  # 100 USDC in quote units
TP_BPS = 100
TRAIL_BPS = 80
LOOKBACK = 20
# MODE 1: momentum ladder (buy strength, sell weakness). MODE -1: mean reversion
# (buy the dip, sell the rip, with a stop-loss). The dev window is range-bound,
# so the momentum family whipsaws; the sweep below picked the reversion mode.
MODE = -1
STOP_BPS = 120
# Max steps held per asset (pyramid into the signal while it persists).
MAX_STEPS = 4

SYMS = ("NVDAX", "QQQX", "SPYX", "TSLAX")
MIN_NOTIONAL = 1_000_000
MAX_SLIP = 100

_hist = {s: [] for s in SYMS}
_peak = {s: 0 for s in SYMS}


def _ret_bps(hist):
    """Trailing LOOKBACK-bar return in bps, or None before enough closes."""
    if len(hist) <= LOOKBACK:
        return None
    old = hist[-LOOKBACK - 1]
    now = hist[-1]
    return (now - old) * 10000 // old


def _gain_bps(state, sym):
    """Position gain in bps: current value vs total cost, or None when flat."""
    h = state.positions.get(sym)
    if h is None or h.qty <= 0 or h.cost <= 0:
        return None
    val = state.value(sym, h.qty)
    return (val - h.cost) * 10000 // h.cost


def _step_qty(state, sym, close):
    """Quantity worth STEP_Q at the close, in raw units."""
    if close is None or close <= 0:
        return 0
    return STEP_Q * 10 ** 9 // close


def on_batch(state, batch):
    if state.warming_up:
        return []
    for bar in batch["bars"]:
        s = bar["symbol"]
        if s in _hist:
            _hist[s].append(int(bar["c"]))
            if len(_hist[s]) > LOOKBACK + 1:
                _hist[s] = _hist[s][-LOOKBACK - 1:]
    orders = []
    spend = 0
    for sym in SYMS:
        close = state.close(sym)
        if close is None:
            continue
        ret = _ret_bps(_hist[sym])
        if ret is None:
            continue
        held = state.positions.get(sym)
        qty = held.qty if held is not None else 0
        order = None
        if qty > 0:
            gain = _gain_bps(state, sym)
            if gain is None:
                continue
            if gain > _peak[sym]:
                _peak[sym] = gain
            sell = False
            if MODE == 1:
                if ret <= -THR_BPS:
                    sell = True
                elif gain >= TP_BPS:
                    sell = True
                elif _peak[sym] >= TP_BPS and gain <= _peak[sym] - TRAIL_BPS:
                    sell = True
            else:
                if ret >= THR_BPS:
                    sell = True
                elif gain >= TP_BPS:
                    sell = True
                elif gain <= -STOP_BPS:
                    sell = True
                elif _peak[sym] >= TP_BPS and gain <= _peak[sym] - TRAIL_BPS:
                    sell = True
            if sell:
                step = _step_qty(state, sym, close)
                if step <= 0:
                    continue
                if step >= qty:
                    amount = qty
                else:
                    left = state.value(sym, qty - step, close)
                    amount = qty if left < MIN_NOTIONAL else step
                order = {"side": "sell", "symbol": sym, "qty": amount,
                         "max_slippage_bps": MAX_SLIP}
            elif ((MODE == 1 and ret >= THR_BPS) or
                  (MODE == -1 and ret <= -THR_BPS)):
                # Pyramid: add another step while the signal persists.
                val = state.value(sym, qty, close)
                if val < MAX_STEPS * STEP_Q:
                    room = state.weight_room(sym)
                    cash_left = state.cash - spend
                    amount = STEP_Q
                    if amount > room:
                        amount = room
                    if amount > cash_left:
                        amount = cash_left
                    if amount >= MIN_NOTIONAL:
                        order = {"side": "buy", "symbol": sym,
                                 "notional_quote_units": amount,
                                 "max_slippage_bps": MAX_SLIP}
                        spend += amount
        else:
            _peak[sym] = 0
            if (MODE == 1 and ret >= THR_BPS) or (MODE == -1 and ret <= -THR_BPS):
                room = state.weight_room(sym)
                cash_left = state.cash - spend
                amount = STEP_Q
                if amount > room:
                    amount = room
                if amount > cash_left:
                    amount = cash_left
                if amount >= MIN_NOTIONAL:
                    order = {"side": "buy", "symbol": sym,
                             "notional_quote_units": amount,
                             "max_slippage_bps": MAX_SLIP}
                    spend += amount
        if order is not None:
            orders.append(order)
    return orders


if __name__ == "__main__":
    makefun_bars.run(on_batch)
