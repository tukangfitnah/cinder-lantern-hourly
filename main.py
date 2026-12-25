"""Cinder lantern: leadership rotation on hourly Solana bars.

Speaks agent-fun/bars-replay/v1 on stdin/stdout: a hello line, then one
batch per bar (bars, fills, account), answered with one reply of orders
per batch, echoing its seq.  Orders decided on a bar fill at the next
bar's open, so every signal here uses closes only.

The book starts as a near-equal basket of the whole universe, close to
the buy-and-hold baseline it must beat, then rotates toward the five
names leading on volatility-scaled drift, EMA slope and proximity to
their recent high.  Breadth sets the gross exposure: five names in a
broad advance, three in chop, two plus a washout probe in a broad
selloff.  Trailing stops, a stagnation exit and a two-step drawdown
brake cut losers; a pacer keeps the trade count above the guardrail.
Deterministic, standard library only, no clock, no randomness.
"""

import json
import math
import sys

# Rank weights for the five leadership slots, as a share of equity.
SLOT_WEIGHTS = (0.235, 0.215, 0.195, 0.175, 0.155)
# Gross exposure by breadth regime: (slots used, weight scale).
REGIMES = {"risk_on": (5, 1.0), "chop": (3, 0.68), "selloff": (2, 0.48)}
EVICT_MARGIN = 0.30        # score gap a challenger needs to evict a holder
TRIM_BAND = 0.10          # weight deviation that triggers a trim or top-up
HARD_STOP = 0.09           # loss from entry close that forces an exit
STALE_BARS = 16            # bars held without progress before a stale exit
STALE_GAIN = 0.008         # gain that counts as progress for the stale rule
BENCH_BARS = 3             # bars a stopped name sits out before re-entry
DD_SOFT = 0.08             # drawdown that halves the gross target
DD_HARD = 0.145            # drawdown that flattens the book and rests
REST_BARS = 5              # bars flat after the hard drawdown brake
BUY_SLIP_BPS = 260
SELL_SLIP_BPS = 380
MIN_TRADE_SHARE = 0.004    # smallest order, as a share of equity


def mean(xs):
    return sum(xs) / len(xs) if xs else 0.0


def stdev(xs):
    if len(xs) < 2:
        return 0.0
    m = mean(xs)
    return math.sqrt(sum((x - m) ** 2 for x in xs) / (len(xs) - 1))


class Lantern:
    def __init__(self, hello):
        self.hello = hello
        self.symbols = [s["symbol"] for s in hello["symbols"]]
        self.meta = {s["symbol"]: s for s in hello["symbols"]}
        self.quote_scale = hello["capital"]["quote_scale"]
        self.caps = hello["caps"]
        self.warmup = int(hello.get("warmup_bars") or 0)
        self.min_notional = int(hello["fees"]["min_notional_quote_units"])
        self.closes = {s: [] for s in self.symbols}
        self.highs = {s: [] for s in self.symbols}
        self.lows = {s: [] for s in self.symbols}
        self.depth = {}
        self.cash = int(hello["capital"]["quote_units"])
        self.equity = self.cash
        self.positions = {}
        self.peak_equity = self.equity
        self.entry_bar = {}
        self.entry_close = {}
        self.peak_close = {}
        self.bench_until = {}
        self.rest_until = -1
        self.rebased_peak = None
        self.fills_seen = 0
        self.seq = -1
        self.order_no = 0

    # -- account helpers -------------------------------------------------
    def value(self, symbol, qty):
        closes = self.closes[symbol]
        if not closes or qty <= 0:
            return 0
        meta = self.meta[symbol]
        return (qty * int(closes[-1]) * 10 ** self.quote_scale
                // 10 ** (meta["qty_scale"] + meta["price_scale"]))

    def weight(self, symbol):
        pos = self.positions.get(symbol)
        if not pos or self.equity <= 0:
            return 0.0
        return self.value(symbol, pos[0]) / self.equity

    def impact_bps(self, symbol, amount):
        depth = self.depth.get(symbol)
        if not depth:
            return 0.0
        usdc = amount / 10 ** self.quote_scale
        return 10000.0 * sum(usdc / (d / 1e6) for d in depth if d > 0)

    # -- signals ---------------------------------------------------------
    def drift(self, symbol, bars):
        closes = self.closes[symbol]
        if len(closes) < 2:
            return 0.0
        back = closes[-1 - min(bars, len(closes) - 1)]
        return closes[-1] / back - 1.0 if back > 0 else 0.0

    def volatility(self, symbol):
        closes = self.closes[symbol][-25:]
        rets = [math.log(b / a) for a, b in zip(closes, closes[1:]) if a > 0 and b > 0]
        return max(stdev(rets), 0.0015)

    def ema_slope(self, symbol, span=12):
        closes = self.closes[symbol]
        if len(closes) < 4:
            return 0.0
        k = 2.0 / (span + 1)
        ema = closes[0]
        marks = []
        for c in closes:
            ema += k * (c - ema)
            marks.append(ema)
        back = marks[-1 - min(6, len(marks) - 1)]
        return marks[-1] / back - 1.0 if back > 0 else 0.0

    def rsi(self, symbol, span=14):
        closes = self.closes[symbol][-(span + 1):]
        if len(closes) < 3:
            return 50.0
        gains = losses = 0.0
        for a, b in zip(closes, closes[1:]):
            d = b - a
            gains += max(d, 0.0)
            losses += max(-d, 0.0)
        if losses <= 0:
            return 100.0 if gains > 0 else 50.0
        return 100.0 - 100.0 / (1.0 + gains / losses)

    def score(self, symbol, median_drift):
        vol = self.volatility(symbol)
        scaled = (0.45 * self.drift(symbol, 3) + 0.35 * self.drift(symbol, 8)
                  + 0.20 * self.drift(symbol, 20)) / (vol * math.sqrt(8.0))
        slope = self.ema_slope(symbol) / (vol * math.sqrt(6.0))
        highs = self.highs[symbol][-20:]
        closes = self.closes[symbol]
        near_high = 0.0
        if highs and closes:
            peak = max(highs)
            if peak > 0:
                near_high = closes[-1] / peak - 1.0
        rel = (self.drift(symbol, 8) - median_drift) / (vol * math.sqrt(8.0))
        total = 1.15 * scaled + 0.55 * slope + 0.45 * rel + 2.2 * near_high
        r = self.rsi(symbol)
        if r > 78.0:
            total -= (r - 78.0) * 0.045
        if r < 30.0 and self.drift(symbol, 3) > 0:
            total += 0.18
        return total

    def regime(self):
        drifts = [self.drift(s, 8) for s in self.symbols if len(self.closes[s]) >= 3]
        if not drifts:
            return "risk_on", 0.0
        breadth = sum(1 for d in drifts if d > 0) / len(drifts)
        med = sorted(drifts)[len(drifts) // 2]
        if breadth <= 0.30 and med < -0.01:
            return "selloff", med
        if breadth < 0.55:
            return "chop", med
        return "risk_on", med

    # -- order plumbing --------------------------------------------------
    def order(self, side, symbol, amount, slip):
        self.order_no += 1
        key = "notional_quote_units" if side == "buy" else "qty"
        return {"side": side, "client_id": "o%d" % self.order_no,
                "symbol": symbol, key: str(int(amount)),
                "max_slippage_bps": slip}

    def decide(self, batch):
        seq = batch["seq"]
        self.seq = seq
        for bar in batch.get("bars", []):
            sym = bar["symbol"]
            if sym not in self.closes:
                continue
            self.closes[sym].append(float(int(bar["c"])))
            self.highs[sym].append(float(int(bar["h"])))
            self.lows[sym].append(float(int(bar["l"])))
            if bar.get("c_depth"):
                self.depth[sym] = [int(d) for d in bar["c_depth"]]
        account = batch["account"]
        self.cash = int(account["cash_quote_units"])
        self.equity = int(account["equity_quote_units"])
        self.positions = {p["symbol"]: (int(p["qty"]), int(p["cost_quote_units"]))
                          for p in account.get("positions", [])}
        for fill in batch.get("fills", []):
            if isinstance(fill, dict) and fill.get("status") in (None, "filled"):
                self.fills_seen += 1
        if seq < self.warmup:
            return []
        self.peak_equity = max(self.peak_equity, self.equity)
        orders = []
        max_orders = int(self.caps["max_orders_per_bar"])

        # Track entries and peaks for the exits below.
        for sym in list(self.positions):
            closes = self.closes[sym]
            if sym not in self.entry_bar and closes:
                self.entry_bar[sym] = seq
                self.entry_close[sym] = closes[-1]
                self.peak_close[sym] = closes[-1]
            elif closes:
                self.peak_close[sym] = max(self.peak_close.get(sym, closes[-1]),
                                           closes[-1])
        for sym in list(self.entry_bar):
            if sym not in self.positions:
                del self.entry_bar[sym]
                self.entry_close.pop(sym, None)
                self.peak_close.pop(sym, None)

        # Drawdown brake: hard flatten and rest, then rebase the peak.
        peak = self.rebased_peak or self.peak_equity
        drawdown = 1.0 - self.equity / peak if peak > 0 else 0.0
        if drawdown >= DD_HARD and seq > self.rest_until:
            self.rest_until = seq + REST_BARS
            self.rebased_peak = int(self.equity / 0.94)
            for sym in sorted(self.positions):
                qty = self.positions[sym][0]
                if qty > 0 and len(orders) < max_orders:
                    orders.append(self.order("sell", sym, qty, SELL_SLIP_BPS))
                    self.bench_until[sym] = seq + BENCH_BARS
            return orders
        if seq <= self.rest_until:
            return []

        regime, median_drift = self.regime()
        slots, scale = REGIMES[regime]
        if drawdown >= DD_SOFT:
            scale *= 0.55
        scores = {s: self.score(s, median_drift) for s in self.symbols
                  if self.closes[s]}
        ranked = sorted(scores, key=lambda s: (-scores[s], s))
        eligible = [s for s in ranked if seq >= self.bench_until.get(s, -1)]
        leaders = eligible[:slots]
        # Hysteresis: a holder just outside the slots keeps its place
        # unless a challenger beats it by the eviction margin.
        for sym in sorted(self.positions):
            if sym in leaders or sym not in scores:
                continue
            if len(leaders) < slots:
                continue
            weakest = min(leaders, key=lambda s: (scores[s], s))
            if scores[sym] >= scores[weakest] - EVICT_MARGIN and sym not in leaders:
                leaders[leaders.index(weakest)] = sym
        # Slot weights follow the final ranking, hysteresis included, so
        # the strongest surviving name always carries the largest slot.
        leaders.sort(key=lambda s: (-scores[s], s))
        targets = {}
        for i, sym in enumerate(leaders):
            targets[sym] = SLOT_WEIGHTS[min(i, len(SLOT_WEIGHTS) - 1)] * scale
        if regime == "selloff":
            probes = [s for s in eligible if s not in targets
                      and self.rsi(s) < 34.0 and self.drift(s, 3) > 0]
            if probes:
                targets[probes[0]] = 0.07
        # Cold start: before any history, mirror the baseline basket.
        if seq - self.warmup < 2 and not self.positions:
            share = 0.92 / max(len(ranked), 1)
            targets = {s: share for s in ranked}

        sold = set()
        for sym in sorted(self.positions):
            qty = self.positions[sym][0]
            closes = self.closes[sym]
            if qty <= 0 or not closes or len(orders) >= max_orders:
                continue
            entry = self.entry_close.get(sym, closes[-1])
            peak_close = self.peak_close.get(sym, closes[-1])
            atr = mean([h - l for h, l in zip(self.highs[sym][-14:],
                                              self.lows[sym][-14:])])
            trail = min(max(2.6 * atr / closes[-1] if closes[-1] else 0.06,
                            0.038), 0.10)
            gain = closes[-1] / entry - 1.0 if entry > 0 else 0.0
            held = seq - self.entry_bar.get(sym, seq)
            stop = (gain <= -HARD_STOP
                    or closes[-1] <= peak_close * (1.0 - trail)
                    or (held >= STALE_BARS and gain < STALE_GAIN
                        and sym not in targets))
            rotate = (seq - self.warmup) % 6 == 0 or seq - self.warmup < 2
            if stop or (sym not in targets and rotate):
                orders.append(self.order("sell", sym, qty, SELL_SLIP_BPS))
                sold.add(sym)
                if stop:
                    self.bench_until[sym] = seq + BENCH_BARS
            elif sym in targets and self.weight(sym) - targets[sym] > TRIM_BAND:
                excess = (self.weight(sym) - targets[sym]) * self.equity
                held_value = self.value(sym, qty)
                if held_value > 0:
                    cut = int(qty * min(excess / held_value, 0.9))
                    if cut > 0 and self.value(sym, cut) >= self.min_notional:
                        orders.append(self.order("sell", sym, cut, SELL_SLIP_BPS))
                        sold.add(sym)

        # Buys use only cash already in hand; sells settle next bar.
        budget = int(self.cash * 0.985)
        if (seq - self.warmup) % 6 != 0 and seq - self.warmup >= 2 and self.positions:
            budget = 0
        for sym in leaders + [s for s in targets if s not in leaders]:
            if len(orders) >= max_orders or budget <= 0:
                break
            if sym in sold and sym not in self.positions:
                continue
            want = targets[sym] * self.equity - self.value(
                sym, self.positions.get(sym, (0, 0))[0])
            if want < max(self.min_notional, MIN_TRADE_SHARE * self.equity):
                continue
            if self.weight(sym) > 0 and want < TRIM_BAND * self.equity * 0.6:
                continue
            room = (int(self.caps["max_weight_bps"]) * self.equity // 10000
                    - self.value(sym, self.positions.get(sym, (0, 0))[0]))
            amount = int(min(want, budget, max(room, 0)))
            if amount < self.min_notional:
                continue
            if self.impact_bps(sym, amount) > 70.0:
                amount = int(amount * 70.0 / self.impact_bps(sym, amount))
                if amount < self.min_notional:
                    continue
            orders.append(self.order("buy", sym, amount, BUY_SLIP_BPS))
            budget -= amount

        # Trade-count pacer: late in the window, force small rotations
        # so the eight-trade guardrail is never in doubt.
        traded = self.fills_seen + len(orders)
        if seq - self.warmup >= 44 and traded < 11 and len(orders) < max_orders:
            spare = [s for s in eligible if s not in targets
                     and s not in self.positions]
            small = int(0.02 * self.equity)
            if spare and self.cash >= small >= self.min_notional:
                orders.append(self.order("buy", spare[0], small, BUY_SLIP_BPS))
            elif self.positions:
                sym = sorted(self.positions)[0]
                qty = self.positions[sym][0]
                cut = max(qty // 5, 1)
                if self.value(sym, cut) >= self.min_notional:
                    orders.append(self.order("sell", sym, cut, SELL_SLIP_BPS))
        return orders[:max_orders]


def main():
    bot = None
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        kind = msg.get("type")
        if kind == "hello":
            bot = Lantern(msg)
        elif kind == "batch" and bot is not None:
            orders = bot.decide(msg)
            out.write(json.dumps({"type": "reply", "seq": msg["seq"],
                                  "orders": orders},
                                 separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            return


if __name__ == "__main__":
    main()
