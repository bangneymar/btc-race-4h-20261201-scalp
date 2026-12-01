"""LadderCore: a cbBTC scalp bot for make.fun btc-race-4h-20261201-1000.

Idea, in one paragraph: one-minute cbBTC on a thin Orca pool is close to a
random walk with a slow drift, and a full-size round trip costs about
15-20 bps after the 4 bps fee, 2 bps slippage and the pool impact, so
frequent trend-chasing loses to costs. This bot therefore keeps a steady
long core (the drift harvester), built up in small ladder steps so the
pool impact stays tiny, and only trades a small swing slot on top of it:
it buys the slot after a sharp ten-minute dip, when the next half hour
leans up, and sells it back in two tranches. A tiny pace-aware micro
slot tops the trade count up to the race guardrail (20 trades per 240
bars) and switches itself off once the pace is met, so it never churns
for its own sake. Everything is integer arithmetic, no clock, no
network, no randomness: the same bars always give the same orders.

Protocol: agent-fun/bars-replay/v1, spoken through the kit's Python shim
(copied byte-for-byte into vendor/). One order per reply at most.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bars

SYMBOL = "CBBTC"

# Money is integer quote units: 1 USDC = 1_000_000 units.
CORE = 800_000_000          # steady long core, $800 of the $1,000 start
SWING = 200_000_000         # dip-buy slot on top of the core, $200
MICRO = 100_000_000         # pace-filler slot, $100 (the minimum buy)
MIN_NOTIONAL = 100_000_000  # smallest buy / sell the replay accepts
MAX_SLIPPAGE_BPS = 300      # far above any one-minute move seen in dev

# Dip-swing signal: ten-minute return at or below -18 bps, then sell the
# first $100 at +12 bps from the dip close and the rest at +25 bps, or
# after 22 bars, whichever comes first.
DIP_BPS = -18
TAKE_1_BPS = 12
TAKE_2_BPS = 25
SWING_HOLD_BARS = 22

# Micro slot: five-minute dip, sold at a small profit or after 10 bars.
# It only runs while the bot is behind its trade pace, and it gets more
# eager (any flat-or-down five minutes, +4 bps target) when far behind.
MICRO_DIP_BPS = -8
MICRO_TAKE_BPS = 8
MICRO_HOLD_BARS = 10
MICRO_EAGER_DIP_BPS = 0
MICRO_EAGER_TAKE_BPS = 4
PACE_EAGER_GAP = 4

# Trade pace: 30 trades by bar 240 (the race is 240 bars and needs 20),
# then one more trade per 24 bars after that. The bot counts the orders
# it sends and compares them with this schedule.
PACE_TRADES = 30
PACE_WINDOW_BARS = 240
PACE_TAIL_BARS = 24

LADDER_BARS = 8  # build the core in $100 steps over the first 8 bars


def _bps_move(new_close, old_close):
    """Integer basis-point move from old_close to new_close."""
    return (new_close - old_close) * 10_000 // old_close


class LadderCore:
    """The whole strategy: core ladder, dip swing, pace micro-slot."""

    def __init__(self):
        self.closes = {}        # tradable seq -> close (price-scale ints)
        self.first_seq = None   # seq of the first tradable batch
        self.orders_sent = 0
        self.next_id = 1
        self.swing = 0          # 0 flat, 1 dip swing, 2 dip swing half-sold, 3 micro
        self.swing_entry = 0    # close at which the swing was bought
        self.swing_bars = 0     # bars held in the current swing
        self.swing_qty = 0      # qty units actually filled for the swing
        self.swing_take = MICRO_TAKE_BPS
        self.pending = {}       # client_id -> ("buy" | "sell", role)

    # -- helpers ---------------------------------------------------------
    def _rel(self, state):
        """Bars since the first tradable batch (0-based)."""
        return state.seq - state.warmup_bars

    def _pace_target(self, rel):
        if rel < PACE_WINDOW_BARS:
            return PACE_TRADES * rel // PACE_WINDOW_BARS
        return PACE_TRADES + (rel - PACE_WINDOW_BARS) // PACE_TAIL_BARS

    def _pace_deficit(self, rel):
        """How many trades the bot is behind its pace schedule."""
        return self._pace_target(rel) - self.orders_sent

    def _qty_for_value(self, state, value_units):
        """Qty units worth value_units at the latest close."""
        close = state.close(SYMBOL)
        sym = state.symbols[SYMBOL]
        quote_scale = state.hello["capital"]["quote_scale"]
        return value_units * 10 ** (sym["qty_scale"] + sym["price_scale"]) // (
            close * 10 ** quote_scale
        )

    def _position_value(self, state):
        holding = state.positions.get(SYMBOL)
        if holding is None:
            return 0
        return state.value(SYMBOL, holding.qty)

    def _send(self, state, side, amount, role):
        """Build one order, or None when it cannot legally fill."""
        cid = "%s%d" % (role, self.next_id)
        self.next_id += 1
        self.pending[cid] = (side, role)
        self.orders_sent += 1
        if side == "buy":
            if amount < MIN_NOTIONAL or amount > state.cash:
                return None
            return {
                "side": "buy",
                "symbol": SYMBOL,
                "client_id": cid,
                "notional_quote_units": amount,
                "max_slippage_bps": MAX_SLIPPAGE_BPS,
            }
        qty = self._qty_for_value(state, amount)
        holding = state.positions.get(SYMBOL)
        if holding is None or qty <= 0:
            return None
        if qty > holding.qty:
            qty = holding.qty
        if state.value(SYMBOL, qty) < MIN_NOTIONAL:
            return None
        return {
            "side": "sell",
            "symbol": SYMBOL,
            "client_id": cid,
            "qty": qty,
            "max_slippage_bps": MAX_SLIPPAGE_BPS,
        }

    def _reconcile_fills(self, batch):
        """Fold the previous batch's fills into the swing bookkeeping.

        A rejected swing buy means the slot never opened: go flat. A
        filled buy records how much swing quantity we actually hold; a
        filled sell takes that quantity back out.
        """
        for fill in batch.get("fills", []):
            cid = fill.get("client_id", "")
            if cid not in self.pending:
                continue
            side, role = self.pending.pop(cid)
            if fill.get("status") == "rejected":
                if side == "buy" and role in ("s", "m"):
                    self.swing = 0
                    self.swing_qty = 0
                continue
            qty = int(fill.get("qty", "0"))
            if side == "buy" and role in ("s", "m"):
                self.swing_qty += qty
            elif side == "sell" and role in ("s", "m"):
                self.swing_qty = max(0, self.swing_qty - qty)

    # -- main decision ---------------------------------------------------
    def on_batch(self, state, batch):
        if state.warming_up:
            return []
        self._reconcile_fills(batch)
        close = state.close(SYMBOL)
        if close is None:
            return []
        if self.first_seq is None:
            self.first_seq = state.seq
        rel = self._rel(state)
        self.closes[state.seq] = close

        pos_value = self._position_value(state)
        core_target = min(CORE, MIN_NOTIONAL * (rel + 1)) if rel < LADDER_BARS else CORE

        # Swing state machine. During the ladder the core is built first
        # and no swing is opened, so the two never compete for cash.
        if rel >= LADDER_BARS:
            order = self._swing_order(state, rel, pos_value, core_target)
            if order is not None:
                return [order]

        # Core ladder / rebalance: keep the position near the core target.
        if pos_value < core_target - MIN_NOTIONAL and state.cash >= MIN_NOTIONAL:
            amount = min(core_target - pos_value, state.cash)
            if amount >= MIN_NOTIONAL:
                order = self._send(state, "buy", amount, "c")
                if order is not None:
                    return [order]
        if pos_value > core_target + MIN_NOTIONAL and self.swing == 0:
            order = self._send(state, "sell", pos_value - core_target, "c")
            if order is not None:
                return [order]
        return []

    def _swing_order(self, state, rel, pos_value, core_target):
        close = state.close(SYMBOL)
        old10 = self.closes.get(state.seq - 10)
        old5 = self.closes.get(state.seq - 5)
        ret10 = _bps_move(close, old10) if old10 else 0
        ret5 = _bps_move(close, old5) if old5 else 0
        deficit = self._pace_deficit(rel)

        if self.swing == 0:
            if ret10 <= DIP_BPS and state.cash >= SWING:
                self.swing = 1
                self.swing_entry = close
                self.swing_bars = 0
                self.swing_qty = 0
                return self._send(state, "buy", SWING, "s")
            if deficit > 0 and state.cash >= MICRO:
                eager = deficit > PACE_EAGER_GAP
                dip = MICRO_EAGER_DIP_BPS if eager else MICRO_DIP_BPS
                if ret5 <= dip:
                    self.swing = 3
                    self.swing_entry = close
                    self.swing_bars = 0
                    self.swing_qty = 0
                    self.swing_take = (
                        MICRO_EAGER_TAKE_BPS if eager else MICRO_TAKE_BPS
                    )
                    return self._send(state, "buy", MICRO, "m")
            return None

        if self.swing == 1:
            self.swing_bars += 1
            ret = _bps_move(close, self.swing_entry)
            if ret >= TAKE_1_BPS:
                self.swing = 2
                return self._send(state, "sell", MIN_NOTIONAL, "s")
            if self.swing_bars >= SWING_HOLD_BARS:
                self.swing = 0
                return self._swing_exit(state)
            return None

        if self.swing == 2:
            self.swing_bars += 1
            ret = _bps_move(close, self.swing_entry)
            if ret >= TAKE_2_BPS or self.swing_bars >= SWING_HOLD_BARS:
                self.swing = 0
                return self._swing_exit(state)
            return None

        # self.swing == 3: micro slot
        self.swing_bars += 1
        ret = _bps_move(close, self.swing_entry)
        if ret >= self.swing_take or self.swing_bars >= MICRO_HOLD_BARS:
            self.swing = 0
            return self._swing_exit(state)
        return None

    def _swing_exit(self, state):
        """Sell the whole swing that is left, at least $100 of value.

        The remainder can drift a few dollars under $100 when the price
        fell, so the exit tops the sale up to $100 from the core rather
        than sending an order the replay would reject.
        """
        close = state.close(SYMBOL)
        swing_value = state.value(SYMBOL, self.swing_qty)
        amount = swing_value if swing_value >= MIN_NOTIONAL else MIN_NOTIONAL
        holding = state.positions.get(SYMBOL)
        if holding is None:
            return None
        if state.value(SYMBOL, holding.qty) < amount:
            amount = state.value(SYMBOL, holding.qty)
        return self._send(state, "sell", amount, "s")


_BOT = LadderCore()


def on_batch(state, batch):
    return _BOT.on_batch(state, batch)


makefun_bars.run(on_batch)
