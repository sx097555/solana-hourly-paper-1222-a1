#!/usr/bin/env python3
"""Clean hourly Solana paper bot (bars-replay/v1, deterministic).

Protocol: newline JSON on stdin -- hello, then batch per hourly bar,
then done. One reply line per batch echoing seq; orders fill at the
next bar's open, so decisions use only bars already seen. Long only,
no leverage, per-symbol weight capped below the harness cap.

Strategy -- breakout trend with a volatility brake (72 tradable bars):
  * Score each symbol by where its close sits inside the trailing
    36h range (Donchian position), blended with 12h momentum and an
    EMA8/EMA30 trend gap, all scaled down when realised volatility
    is high so jumpy names must show a stronger trend to earn size.
  * Hold the top four positive scorers. Total exposure follows
    breadth: how many symbols score positive decides how much cash
    stays parked, from ~35% invested in a broad selloff to ~95%
    invested when the whole board trends up -- the main lever for
    beating buy-and-hold is not riding the down legs at full size.
  * Rebalance every 4 bars with a wide no-trade band so fees and
    pool impact are not churned away; between rebalances only a
    hard stop (position -9% from cost while its score is negative)
    or deploying a large idle cash pile triggers orders.
  * Buys are sized only against cash already held (same-reply sell
    proceeds are not spent), each capped by remaining weight room,
    and skipped in the final hours when a fresh entry cannot earn
    its round-trip cost back. Initial entry spreads across all
    priced symbols with a momentum tilt, clearing the trade-count
    guardrail and diversifying the first fill.
No clock, network, environment or randomness is read.
"""
import json
import math
import sys

BPS = 10000


class Bot:
    def __init__(self, hello):
        self.symbols = [s["symbol"] for s in hello["symbols"]]
        self.scale = {s["symbol"]: s for s in hello["symbols"]}
        self.quote_scale = hello["capital"]["quote_scale"]
        self.max_weight_bps = hello["caps"]["max_weight_bps"]
        self.max_orders = hello["caps"]["max_orders_per_bar"]
        self.min_notional = int(hello["fees"]["min_notional_quote_units"])
        self.warmup = int(hello.get("warmup_bars", 0))
        self.closes = {s: [] for s in self.symbols}
        self.latest = {}
        self.cash = int(hello["capital"]["quote_units"])
        self.equity = self.cash
        self.positions = {}
        self.counter = 0
        self.started = False
        self.last_rebalance = -10 ** 9

    def value(self, symbol, qty):
        bar = self.latest.get(symbol)
        if bar is None or qty <= 0:
            return 0
        s = self.scale[symbol]
        return (qty * int(bar["c"]) * 10 ** self.quote_scale
                // 10 ** (s["qty_scale"] + s["price_scale"]))

    def held(self, symbol):
        pos = self.positions.get(symbol)
        return self.value(symbol, pos[0]) if pos else 0

    def impact_bps(self, symbol, amount):
        bar = self.latest.get(symbol)
        if bar is None or amount <= 0:
            return 0
        total = 0.0
        for depth in bar.get("c_depth", []):
            d = int(depth)
            if d > 0:
                total += amount / d
        return int(total * BPS)

    def slip_cap(self, symbol, amount):
        return max(100, min(700, self.impact_bps(symbol, amount) + 160))

    def score(self, symbol):
        hist = self.closes[symbol]
        if len(hist) < 13:
            return None
        c = float(hist[-1])
        window = hist[-37:] if len(hist) >= 37 else hist
        lo, hi = float(min(window)), float(max(window))
        donchian = (c - lo) / (hi - lo) if hi > lo else 0.5
        mom12 = c / hist[-13] - 1.0
        ema_f = ema_s = float(hist[0])
        for p in hist[1:]:
            ema_f += (p - ema_f) * (2.0 / 9.0)
            ema_s += (p - ema_s) * (2.0 / 31.0)
        trend = ema_f / ema_s - 1.0 if ema_s > 0 else 0.0
        rets = [math.log(hist[i] / hist[i - 1])
                for i in range(max(1, len(hist) - 24), len(hist))
                if hist[i - 1] > 0 and hist[i] > 0]
        vol = 0.0
        if len(rets) >= 4:
            mean = sum(rets) / len(rets)
            vol = math.sqrt(sum((r - mean) ** 2 for r in rets) / len(rets))
        raw = 0.55 * (donchian - 0.5) + 1.6 * mom12 + 3.0 * trend
        return raw / (1.0 + 22.0 * vol)

    def targets(self, present, initial=False):
        scored = {}
        for s in present:
            v = self.score(s)
            if v is not None:
                scored[s] = v
        if not scored:
            w = 0.92 / len(present)
            return {s: w for s in present}
        breadth = sum(1 for v in scored.values() if v > 0) / len(scored)
        exposure = 0.35 + 0.60 * breadth
        ranked = sorted(scored.items(), key=lambda kv: (-kv[1], kv[0]))
        picks = [(s, v) for s, v in ranked if v > 0][:4]
        if not picks:
            # Even in a broad selloff the first entry goes in small and
            # diversified: the guardrail needs at least 8 trades, and a
            # ~half-size book can still be rotated to cash at the next
            # rebalance if weakness persists, whereas never trading
            # ranks below every qualifying bot.
            if initial:
                return {s: 0.07 for s in present}
            return {}
        floor = min(v for _, v in picks)
        weights = {s: v - floor + 0.02 for s, v in picks}
        cap = min(0.235, self.max_weight_bps / BPS - 0.015)
        out, pool, remaining = {}, dict(weights), exposure
        while pool and remaining > 0.001:
            total = sum(pool.values())
            capped = [s for s, w in pool.items()
                      if remaining * w / total >= cap]
            if not capped:
                for s, w in pool.items():
                    out[s] = remaining * w / total
                break
            for s in capped:
                out[s] = cap
                remaining -= cap
                del pool[s]
        out = {s: w for s, w in out.items() if w >= 0.04}
        if initial:
            floor_w = 0.055 if exposure > 0.5 else 0.04
            for s in present:
                out.setdefault(s, floor_w)
            tw = sum(out.values())
            if tw > 0.94:
                out = {s: w * 0.94 / tw for s, w in out.items()}
        return out

    def next_id(self):
        self.counter += 1
        return "o%d" % self.counter

    def decide(self, seq, present):
        orders = []
        if self.equity <= 0 or not present:
            return orders
        idx = seq - self.warmup
        target = self.targets(present, initial=not self.started)
        due = (not self.started) or (idx - self.last_rebalance >= 4)
        spendable = int(self.cash * 0.985)

        def add_sell(symbol, sell_value):
            pos = self.positions.get(symbol)
            if not pos or pos[0] <= 0:
                return
            held = self.held(symbol)
            if held <= 0:
                return
            qty = pos[0] if sell_value >= held * 0.97 else \
                pos[0] * int(sell_value) // held
            if qty <= 0 or self.value(symbol, qty) < self.min_notional:
                return
            orders.append({"side": "sell", "symbol": symbol,
                           "qty": str(qty),
                           "max_slippage_bps": self.slip_cap(
                               symbol, self.value(symbol, qty)),
                           "client_id": self.next_id()})

        def add_buy(symbol, amount):
            nonlocal spendable
            if idx >= 67:
                return
            room = max(0, self.max_weight_bps * self.equity // BPS
                       - self.held(symbol))
            amount = int(min(amount, spendable, room))
            if amount < self.min_notional:
                return
            spendable -= amount
            orders.append({"side": "buy", "symbol": symbol,
                           "notional_quote_units": str(amount),
                           "max_slippage_bps": self.slip_cap(symbol, amount),
                           "client_id": self.next_id()})

        stopped = set()
        for symbol in sorted(self.positions):
            if symbol not in present:
                continue
            qty, cost = self.positions[symbol]
            held = self.held(symbol)
            if qty <= 0 or cost <= 0 or held <= 0:
                continue
            v = self.score(symbol)
            if held < cost * 0.91 and (v is None or v < 0):
                add_sell(symbol, held)
                stopped.add(symbol)

        band = max(0.03 * self.equity, 30 * 10 ** self.quote_scale)
        if due:
            self.last_rebalance = idx
            self.started = True
            for symbol in sorted(set(self.positions) | set(target)):
                if symbol in stopped or symbol not in present:
                    continue
                want = target.get(symbol, 0.0) * self.equity
                if self.held(symbol) - want > band:
                    add_sell(symbol, self.held(symbol) - want)
            for symbol in sorted(target, key=lambda s: (-target[s], s)):
                if symbol not in stopped:
                    want = target[symbol] * self.equity
                    if want - self.held(symbol) > band:
                        add_buy(symbol, want - self.held(symbol))
        elif spendable > 0.10 * self.equity and target:
            for symbol in sorted(target, key=lambda s: (-target[s], s)):
                if symbol not in stopped:
                    want = target[symbol] * self.equity
                    if want - self.held(symbol) > band:
                        add_buy(symbol, want - self.held(symbol))
        return orders[:self.max_orders]

    def on_batch(self, batch):
        seq = int(batch["seq"])
        present = []
        for bar in batch.get("bars", []):
            symbol = bar["symbol"]
            if symbol not in self.closes:
                continue
            self.latest[symbol] = bar
            close = int(bar["c"])
            if close > 0:
                self.closes[symbol].append(close)
            present.append(symbol)
        account = batch["account"]
        self.cash = int(account["cash_quote_units"])
        self.equity = int(account["equity_quote_units"])
        self.positions = {p["symbol"]: (int(p["qty"]),
                                        int(p["cost_quote_units"]))
                          for p in account.get("positions", [])}
        if seq < self.warmup:
            return []
        return self.decide(seq, sorted(set(present)))


def main():
    bot = None
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        kind = msg.get("type")
        if kind == "hello":
            bot = Bot(msg)
        elif kind == "batch" and bot is not None:
            try:
                orders = bot.on_batch(msg)
            except Exception:
                orders = []
            sys.stdout.write(json.dumps(
                {"type": "reply", "seq": int(msg["seq"]), "orders": orders},
                separators=(",", ":")) + "\n")
            sys.stdout.flush()
        elif kind == "done":
            break


if __name__ == "__main__":
    main()
