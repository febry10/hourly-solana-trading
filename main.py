"""Hourly Solana Trading Bot Sprint — make.fun entry.

Strategy: long-only, hourly bars, seven Solana DEX assets (FARTCOIN,
JITOSOL, POPCAT, RAY, SOL, WETH, WIF), $10,000 paper USDC.

Two entry modes, both gated by a trend filter so the bot sits in cash
while the market falls (the dev window is a broad downtrend; buy-and-hold
loses ~8.7% there):

  A) Dip-buy: MACD(12, 26) above its signal line (short-term trend turning
     up) while CCI(14) is oversold — buy the bounce, take profit fast,
     stop out tight.
  B) Breakout: MACD crosses above zero with strong 12-bar momentum — ride
     the trend with a trailing stop.
  C) Fast trend cross: EMA(8) crosses above EMA(21) — seeds quickly, so
     it trades uptrend windows where dip-buys never fire (a 72-bar final
     window leaves only ~40 bars after the slow indicators seed).
  D) Momentum burst: a sharp 3-bar jump (top-3 by 3-bar return) — fires
     early in a rally from a cold start, where lagging indicators are
     still blind.

Exits: take-profit, stop-loss, trailing stop (breakout trades), MACD
turning back below its signal, CCI overbought (dip trades), or a time
stop. Position size is volatility-scaled: risk a fixed fraction of equity
per trade against a stop distance of max(STOP_MIN, ATR_MULT x ATR%).
A portfolio drawdown guard flattens everything and pauses trading if
equity falls too far from its peak.

Deterministic: float64 indicators, no clock, no environment, no random
numbers, no network, no files outside the repository. Speaks
agent-fun/bars-replay/v1 through the vendored SDK shim.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars  # noqa: E402

# ---------------------------------------------------------------- parameters
PARAMS = {
    # Indicator spans (bars).
    "fast_span": 12,
    "slow_span": 26,
    "signal_span": 9,
    "cci_span": 14,
    "atr_span": 14,
    "mom_span": 12,          # momentum lookback for breakout entries
    "mom24_span": 24,        # cross-sectional rank lookback
    # Seeding: True = EMAs/ATR seed on the first close (tradable from bar 2,
    # noisier early); False = classic mean-of-first-span seeding (26-bar
    # dead zone for MACD, 21 for the cross, 14 for ATR).
    "seed_fast": True,
    # Ranking: True = a symbol needs the full 24-bar history before it can
    # be ranked/entered; False = rank on the longest lookback available.
    "rank_strict": False,
    # Minimum bars of history before a symbol can be ranked/entered at all
    # (0 = as soon as 2 closes exist; 24 with rank_strict = full span).
    "rank_min_bars": 0,
    # Entry A (dip-buy).
    "cci_entry": -60.0,      # enter when CCI(14) <= this
    "cci_exit": 120.0,       # exit a dip trade when CCI >= this
    # Entry B (breakout).
    "mom_min": 0.02,         # 12-bar return needed for a breakout entry
    "use_breakout": True,
    # Entry C (fast EMA trend cross): EMA(8) over EMA(21). Seeds at 21 bars,
    # so it can trade in uptrend windows where dip-buys never fire.
    "use_trend_cross": True,
    "cross_fast": 8,
    "cross_slow": 21,
    "cross_mom_min": 0.0,    # 12-bar return needed to confirm a cross entry
    # Minimum EMA gap (fraction of close) for a cross to count — filters
    # the seeding-artifact cross on the first bars after a fresh start.
    "cross_gap_min": 0.0,
    # Entry D (momentum burst): a sharp 3-bar jump, ranked top-N by that
    # jump. Fires early in a rally from a cold start, where lagging
    # indicators are still blind (the w24 up-window has no dip signals).
    "use_burst": True,
    "burst_span": 3,
    "burst_min": 0.02,       # 3-bar return needed
    "burst_top": 3,          # only the top-N symbols by 3-bar return
    "burst_cooldown": 6,     # bars before re-entering a symbol after a burst exit
    # Exits.
    "tp_dip": 0.03,          # take-profit for dip trades
    "tp_trend": 0.06,        # take-profit for breakout / cross trades
    "stop_min": 0.03,        # minimum stop distance (fraction of entry)
    "stop_atr_mult": 1.5,    # stop distance = max(stop_min, this x ATR%)
    "trail_pct": 0.025,      # trailing stop for breakout trades
    "time_stop": 24,         # max bars to hold a position
    # Risk / sizing.
    "risk_frac": 0.012,      # equity risked per trade
    "max_positions": 4,      # concurrent positions cap
    "rank_top": 4,           # only enter symbols ranked top-N by 24-bar return
    "reentry_cooldown": 3,   # bars to wait before re-entering a sold symbol
    # Portfolio guard.
    "dd_guard": 0.06,        # flatten + pause if equity DD from peak exceeds this
    "dd_pause": 12,          # bars to pause after the guard fires
    # Order.
    "max_slippage_bps": 100,
}


P = PARAMS


# ---------------------------------------------------------------- indicators
def _mean(xs):
    return sum(xs) / len(xs)


def _ema_update(last, x, span):
    return (x - last) * (2.0 / (span + 1.0)) + last


class Series:
    """Per-symbol indicator state, updated bar by bar."""

    def __init__(self):
        self.closes = []        # float closes, oldest first
        self.highs = []
        self.lows = []
        self.typical = []       # (h + l + c) / 3
        self.warm = []          # (unused) kept for clarity; EMAs seed on the first close
        self.fast = None        # EMA(fast_span) of closes
        self.slow = None        # EMA(slow_span) of closes
        self.macds = []         # (unused) kept for clarity; signal seeds on the first MACD
        self.signal = None      # EMA(signal_span) of MACD
        self.atr = None         # ATR(atr_span), seeded as mean of first span TRs
        self.trs = []
        self.prev_close = None
        self.macd = None
        self.macd_prev = None   # MACD value on the previous bar
        self.cci = None
        # Fast trend-cross EMAs (Entry C).
        self.x_warm = []        # closes until the slow cross EMA seeds
        self.x_fast = None
        self.x_slow = None
        self.x_gap_prev = None  # fast - slow on the previous bar
        self.x_gap = None       # fast - slow on this bar

    def push(self, bar):
        c = float(bar["c"])
        h = float(bar["h"])
        l = float(bar["l"])
        self.closes.append(c)
        self.highs.append(h)
        self.lows.append(l)
        self.typical.append((h + l + c) / 3.0)
        # ATR true range. Seeded on the first bar's range so the bot can
        # trade from the first bars of a short (72-bar) final window.
        if self.prev_close is None:
            tr = h - l
        else:
            tr = max(h - l, abs(h - self.prev_close), abs(l - self.prev_close))
        self.prev_close = c
        if P["seed_fast"]:
            if self.atr is None:
                self.atr = tr
            else:
                self.atr = _ema_update(self.atr, tr, P["atr_span"])
        else:
            if self.atr is None:
                self.trs.append(tr)
                if len(self.trs) == P["atr_span"]:
                    self.atr = _mean(self.trs)
            else:
                self.atr = _ema_update(self.atr, tr, P["atr_span"])
        # MACD EMAs.
        if P["seed_fast"]:
            if self.slow is None or self.fast is None:
                self.fast = c
                self.slow = c
            else:
                self.fast = _ema_update(self.fast, c, P["fast_span"])
                self.slow = _ema_update(self.slow, c, P["slow_span"])
        else:
            if self.slow is None or self.fast is None:
                self.warm.append(c)
                if len(self.warm) == P["slow_span"]:
                    self.slow = _mean(self.warm)
                    self.fast = _mean(self.warm[P["slow_span"] - P["fast_span"]:])
            else:
                self.fast = _ema_update(self.fast, c, P["fast_span"])
                self.slow = _ema_update(self.slow, c, P["slow_span"])
        # MACD + signal.
        self.macd_prev = self.macd
        if self.slow is not None and self.fast is not None:
            self.macd = self.fast - self.slow
            if P["seed_fast"]:
                if self.signal is None:
                    self.signal = self.macd
                else:
                    self.signal = _ema_update(self.signal, self.macd, P["signal_span"])
            else:
                if self.signal is None:
                    self.macds.append(self.macd)
                    if len(self.macds) == P["signal_span"]:
                        self.signal = _mean(self.macds)
                else:
                    self.signal = _ema_update(self.signal, self.macd, P["signal_span"])
        # CCI(14).
        n = P["cci_span"]
        if len(self.typical) >= n:
            window = self.typical[-n:]
            mean = _mean(window)
            mad = _mean([abs(x - mean) for x in window])
            self.cci = 0.0 if mad == 0.0 else (self.typical[-1] - mean) / (0.015 * mad)
        # Fast trend-cross EMAs.
        self.x_gap_prev = self.x_gap
        if P["seed_fast"]:
            if self.x_slow is None:
                self.x_fast = c
                self.x_slow = c
                self.x_gap = 0.0
            else:
                self.x_fast = _ema_update(self.x_fast, c, P["cross_fast"])
                self.x_slow = _ema_update(self.x_slow, c, P["cross_slow"])
                self.x_gap = self.x_fast - self.x_slow
        else:
            if self.x_slow is None:
                self.x_warm.append(c)
                if len(self.x_warm) == P["cross_slow"]:
                    self.x_slow = _mean(self.x_warm)
                    self.x_fast = _mean(self.x_warm[P["cross_slow"] - P["cross_fast"]:])
                    self.x_gap = self.x_fast - self.x_slow
            else:
                self.x_fast = _ema_update(self.x_fast, c, P["cross_fast"])
                self.x_slow = _ema_update(self.x_slow, c, P["cross_slow"])
                self.x_gap = self.x_fast - self.x_slow

    def cross_ready(self):
        return self.x_gap is not None

    def cross_up(self):
        """EMA(fast) crossed above EMA(slow) on this bar, with a gap wide
        enough to rule out the seeding-artifact cross of the first bars."""
        if self.x_gap is None or self.x_gap_prev is None or not self.closes:
            return False
        return (self.x_gap > 0.0 and self.x_gap_prev <= 0.0
                and self.x_gap > P["cross_gap_min"] * self.closes[-1])

    def cross_down(self):
        if self.x_gap is None or self.x_gap_prev is None:
            return False
        return self.x_gap < 0.0 and self.x_gap_prev >= 0.0

    def ready(self):
        return self.signal is not None and self.cci is not None and self.atr is not None

    def atr_pct(self):
        if not self.closes or self.atr is None:
            return 0.0
        return self.atr / self.closes[-1] if self.closes[-1] else 0.0

    def ret(self, span):
        # Return over the longest lookback available (so a fresh 72-bar
        # window can rank symbols after a few bars instead of 25), unless
        # rank_strict asks for the full span.
        if len(self.closes) < 2:
            return None
        if P["rank_strict"] and len(self.closes) <= span:
            return None
        if len(self.closes) <= P["rank_min_bars"]:
            return None
        look = min(span, len(self.closes) - 1)
        then = self.closes[-1 - look]
        if then == 0:
            return None
        return self.closes[-1] / then - 1.0

    def ret_any(self, span):
        """Return over the longest lookback available, ignoring the rank
        gating (for burst entries, which must fire on a few bars)."""
        if len(self.closes) < 2:
            return None
        look = min(span, len(self.closes) - 1)
        then = self.closes[-1 - look]
        if then == 0:
            return None
        return self.closes[-1] / then - 1.0

    def macd_crossed_up(self):
        """MACD crossed from <= 0 to > 0 on this bar."""
        if self.macd is None or self.macd_prev is None:
            return False
        return self.macd > 0.0 and self.macd_prev <= 0.0


# ---------------------------------------------------------------- bot state
series = {}


def _get(symbol):
    s = series.get(symbol)
    if s is None:
        s = Series()
        series[symbol] = s
    return s


# symbol -> {"kind": "dip"|"trend", "opened_seq": int, "peak": float, "cost": int}
trades = {}
# symbol -> seq until which re-entry is blocked
cooldown_until = {}
# peak equity (quote units) and pause state for the drawdown guard
peak_equity = None
paused_until = -1


def on_batch(state, batch):
    global peak_equity, paused_until
    orders = []
    try:
        return _decide(state, batch)
    except Exception:
        # Never crash the run: a bad bar or a numeric edge case costs us
        # this batch's orders, not the entry.
        return []


def _decide(state, batch):
    global peak_equity, paused_until
    seq = batch["seq"]
    # Fold this batch's bars into the indicators.
    fresh = set()
    for bar in batch["bars"]:
        try:
            _get(bar["symbol"]).push(bar)
            fresh.add(bar["symbol"])
        except (KeyError, TypeError, ValueError):
            continue
    if state.warming_up:
        return []

    # Drawdown guard: track the equity peak; flatten + pause past the guard.
    equity = state.equity
    if peak_equity is None or equity > peak_equity:
        peak_equity = equity
    guard_hit = peak_equity > 0 and (peak_equity - equity) / peak_equity > P["dd_guard"]
    if guard_hit:
        paused_until = seq + P["dd_pause"]
        sells = []
        for symbol, held in list(state.positions.items()):
            if held.qty > 0:
                sells.append({"side": "sell", "symbol": symbol, "qty": held.qty,
                              "max_slippage_bps": P["max_slippage_bps"]})
                trades.pop(symbol, None)
                cooldown_until[symbol] = seq + P["reentry_cooldown"]
        return sells[: state.hello["caps"]["max_orders_per_bar"]]

    # Forget positions the market closed (flatten / fills) and record new ones.
    for symbol in list(trades):
        if symbol not in state.positions:
            trades.pop(symbol, None)
    for symbol, held in state.positions.items():
        if symbol not in trades:
            trades[symbol] = {"kind": "dip", "opened_seq": seq, "peak": state.close(symbol) or 0.0,
                               "cost": held.cost}
    # Update each open trade's peak close (trailing stop reference).
    for symbol, t in trades.items():
        close = state.close(symbol)
        if close is not None and close > t["peak"]:
            t["peak"] = close

    sells = []
    buys = []
    caps = state.hello["caps"]
    max_orders = caps["max_orders_per_bar"]

    # --- exits ------------------------------------------------------------
    for symbol, held in list(state.positions.items()):
        if symbol not in fresh:
            continue
        s = series.get(symbol)
        if s is None or not (s.ready() or s.cross_ready()):
            continue
        close = state.close(symbol)
        if close is None or held.cost <= 0:
            continue
        value = state.value(symbol, held.qty)
        ret = value / held.cost - 1.0
        t = trades.get(symbol)
        if t is None:
            continue
        stop_dist = max(P["stop_min"], P["stop_atr_mult"] * s.atr_pct())
        tp = P["tp_trend"] if t["kind"] == "trend" else P["tp_dip"]
        exit_now = False
        if ret >= tp:
            exit_now = True
        elif ret <= -stop_dist:
            exit_now = True
        elif t["kind"] == "dip" and s.macd is not None and s.signal is not None and s.macd < s.signal:
            exit_now = True
        elif t["kind"] == "dip" and s.cci is not None and s.cci >= P["cci_exit"]:
            exit_now = True
        elif t["kind"] == "trend" and t["peak"] > 0 and close < t["peak"] * (1.0 - P["trail_pct"]):
            exit_now = True
        elif t["kind"] == "trend" and s.cross_down():
            exit_now = True
        elif seq - t["opened_seq"] >= P["time_stop"]:
            exit_now = True
        if exit_now:
            sells.append({"side": "sell", "symbol": symbol, "qty": held.qty,
                          "max_slippage_bps": P["max_slippage_bps"]})
            burst_trade = trades.get(symbol, {}).get("burst", False)
            trades.pop(symbol, None)
            cooldown_until[symbol] = seq + (P["burst_cooldown"] if burst_trade
                                            else P["reentry_cooldown"])

    # --- entries ----------------------------------------------------------
    if seq < paused_until:
        return (sells + buys)[:max_orders]
    sold_this_reply = {o["symbol"] for o in sells}
    open_count = len(state.positions) - len(sold_this_reply)
    if open_count < P["max_positions"]:
        # Cross-sectional rank by 24-bar return, best first.
        ranked = []
        for sym in state.hello["symbols"]:
            symbol = sym["symbol"]
            s = series.get(symbol)
            if s is None or symbol not in fresh:
                continue
            if not (s.ready() or (P["use_trend_cross"] and s.cross_ready())):
                continue
            r24 = s.ret(P["mom24_span"])
            if r24 is not None:
                ranked.append((r24, symbol))
        ranked.sort(key=lambda x: (-x[0], x[1]))
        top = {symbol for _, symbol in ranked[: P["rank_top"]]}
        for _, symbol in ranked:
            if symbol not in top:
                continue
            if symbol in state.positions or symbol in sold_this_reply:
                continue
            if seq < cooldown_until.get(symbol, -1):
                continue
            s = series[symbol]
            kind = None
            if s.ready() and s.macd is not None and s.signal is not None and s.cci is not None:
                if s.macd > s.signal and s.cci <= P["cci_entry"]:
                    kind = "dip"
                elif P["use_breakout"] and s.macd_crossed_up():
                    r12 = s.ret(P["mom_span"])
                    if r12 is not None and r12 >= P["mom_min"]:
                        kind = "trend"
            if kind is None and P["use_trend_cross"] and s.cross_up():
                r12 = s.ret(P["mom_span"])
                if r12 is not None and r12 >= P["cross_mom_min"]:
                    kind = "trend"
            if kind is None:
                continue
            size = _size_buy(state, symbol, s, equity, buys)
            if size is None:
                continue
            buys.append({"side": "buy", "symbol": symbol, "notional_quote_units": size,
                         "max_slippage_bps": P["max_slippage_bps"]})
            open_count += 1
            if open_count >= P["max_positions"]:
                break
            if len(sells) + len(buys) >= max_orders:
                break

    # --- burst entries (Entry D) ------------------------------------------
    # Ranked by the short-burst return alone, so they fire from a cold
    # start while the 24-bar rank is still blind.
    if P["use_burst"] and seq >= paused_until and open_count < P["max_positions"]:
        burst_ranked = []
        for sym in state.hello["symbols"]:
            symbol = sym["symbol"]
            s = series.get(symbol)
            if s is None or symbol not in fresh:
                continue
            r3 = s.ret_any(P["burst_span"])
            if r3 is not None:
                burst_ranked.append((r3, symbol))
        burst_ranked.sort(key=lambda x: (-x[0], x[1]))
        for r3, symbol in burst_ranked[: P["burst_top"]]:
            if r3 < P["burst_min"]:
                break
            if symbol in state.positions or symbol in sold_this_reply:
                continue
            if seq < cooldown_until.get(symbol, -1):
                continue
            s = series[symbol]
            size = _size_buy(state, symbol, s, equity, buys)
            if size is None:
                continue
            buys.append({"side": "buy", "symbol": symbol, "notional_quote_units": size,
                         "max_slippage_bps": P["max_slippage_bps"]})
            trades[symbol] = {"kind": "trend", "opened_seq": seq,
                              "peak": state.close(symbol) or 0.0, "cost": 0,
                              "burst": True}
            open_count += 1
            if open_count >= P["max_positions"]:
                break
            if len(sells) + len(buys) >= max_orders:
                break

    return (sells + buys)[:max_orders]


def _size_buy(state, symbol, s, equity, buys):
    """Volatility-scaled buy size in quote units, or None to skip."""
    stop_dist = max(P["stop_min"], P["stop_atr_mult"] * s.atr_pct())
    risk_units = int(P["risk_frac"] * equity)
    size = int(risk_units / stop_dist) if stop_dist > 0 else 0
    room = state.weight_room(symbol)
    if size > room:
        size = room
    cash_left = state.cash - sum(o["notional_quote_units"] for o in buys)
    if size > cash_left:
        size = cash_left
    min_notional = int(state.hello["fees"]["min_notional_quote_units"])
    if size < min_notional or size <= 0:
        return None
    return size


makefun_bars.run(on_batch)
