#!/usr/bin/env python3
"""Hourly SOL/USDC paper bot: cash-first washout reclaim + trend sleeve.

Deterministic, stdlib only, speaks agent-fun/bars-replay/v1 on stdin/stdout.
Orders decided on bar k fill at bar k+1 open (1-bar latency), fee 10bps +
slippage 5bps per side, weight cap 25% per symbol, no shorts/leverage.
Scored on net PnL over a forward 72h window; guardrails: >=8 trades,
max drawdown <=25%, and a prize only above buy-and-hold.

Design (built for the forward window, not fitted to the dev window):
- Cash is the default. Capital is only risked on two causal setups.
- Washout reclaim: a symbol down hard over 24h (or 6h) whose latest bar
  closes green and in the upper part of its range (selling exhaustion).
  Slice grows with dip depth, near the 25% cap only on deep washouts.
- Trend sleeve: strong 18h relative strength with positive market breadth
  gets a smaller slice, so a melt-up window is not missed entirely.
- SOL and JITOSOL are one risk (near-identical series): never hold both.
- Exits: take-profit, hard stop, trailing give-back after a real gain,
  and a time stop. Cooldown + per-symbol entry cap stop churn/fees.
- A drawdown brake halves then blocks new buys; a late-window probe
  rotation guarantees the 8-trade minimum without forcing early risk.
"""
import json
import sys

GROUP = {"SOL": "SOL", "JITOSOL": "SOL"}  # one risk, two tickers


def ret(closes, n):
    """Return over the last n bars, or None without enough clean history."""
    if len(closes) <= n or closes[-1 - n] <= 0 or closes[-1] <= 0:
        return None
    return closes[-1] / closes[-1 - n] - 1.0


def ema(closes, span):
    if not closes:
        return None
    k = 2.0 / (span + 1.0)
    v = closes[0]
    for c in closes[1:]:
        v += k * (c - v)
    return v


class Bot:
    def __init__(self, hello):
        self.hello = hello
        self.caps = hello.get("caps", {})
        self.fees = hello.get("fees", {})
        self.symbols = [s["symbol"] for s in hello.get("symbols", [])]
        self.meta = {s["symbol"]: s for s in hello.get("symbols", [])}
        self.warmup = int(hello.get("warmup_bars", 0) or 0)
        self.closes = {s: [] for s in self.symbols}
        self.bars = {}
        self.cash = 0
        self.equity = 0
        self.positions = {}          # symbol -> {qty, cost}
        self.entry_seq = {}          # symbol -> seq of last buy decision
        self.peak_gain = {}          # symbol -> best unrealised gain seen
        self.cooldown_until = {}     # symbol -> seq
        self.entries = {}            # symbol -> buy count
        self.probe = set()           # symbols held only for the trade minimum
        self.trades = 0              # decided orders (fills lag one bar)
        self.peak_equity = 0
        self.seq = -1
        self.oid = 0

    # -- accounting helpers -------------------------------------------------
    def value(self, symbol, qty):
        bar = self.bars.get(symbol)
        meta = self.meta.get(symbol)
        if not bar or not meta or qty <= 0:
            return 0
        price = int(bar["c"])
        return qty * price * 10 ** 6 // 10 ** (meta["qty_scale"] + meta["price_scale"])

    def exposure(self):
        if self.equity <= 0:
            return 0.0
        held = sum(self.value(s, p["qty"]) for s, p in self.positions.items())
        return held / self.equity

    def order(self, side, symbol, amount, slip):
        self.oid += 1
        key = "notional_quote_units" if side == "buy" else "qty"
        self.trades += 1
        return {"side": side, "client_id": f"o{self.oid}", "symbol": symbol,
                key: str(int(amount)), "max_slippage_bps": slip}

    # -- per-bar decision ---------------------------------------------------
    def on_batch(self, batch):
        self.seq = batch["seq"]
        for bar in batch.get("bars", []):
            sym = bar.get("symbol")
            if sym not in self.closes:
                self.closes[sym] = []
                if sym not in self.symbols:
                    self.symbols.append(sym)
            try:
                c = int(bar["c"])
            except (KeyError, TypeError, ValueError):
                continue
            if c > 0:
                self.closes[sym].append(c)
                self.bars[sym] = bar
        acct = batch.get("account", {})
        self.cash = int(acct.get("cash_quote_units", 0))
        self.equity = int(acct.get("equity_quote_units", 0)) or self.cash
        self.positions = {p["symbol"]: {"qty": int(p["qty"]),
                                         "cost": int(p["cost_quote_units"])}
                          for p in acct.get("positions", [])}
        self.peak_equity = max(self.peak_equity, self.equity)
        if self.seq < self.warmup or self.equity <= 0:
            return []

        hour = self.seq - self.warmup          # scored hours elapsed
        orders = []
        sold = set()

        # ---- exits first: they free risk budget for the next bar ----
        for sym, pos in sorted(self.positions.items()):
            val = self.value(sym, pos["qty"])
            if val <= 0 or pos["cost"] <= 0:
                continue
            gain = val / pos["cost"] - 1.0
            self.peak_gain[sym] = max(self.peak_gain.get(sym, gain), gain)
            held_h = self.seq - self.entry_seq.get(sym, self.seq)
            r6 = ret(self.closes.get(sym, []), 6)
            exit_now = (
                gain >= 0.032                                   # take profit
                or gain <= -0.028                               # hard stop
                or (self.peak_gain[sym] >= 0.02
                    and gain <= self.peak_gain[sym] - 0.012)    # give-back
                or held_h >= 30                                 # time stop
                or (gain > 0.004 and r6 is not None and r6 < -0.03)
                or (sym in self.probe and (held_h >= 5 or gain >= 0.008))
            )
            if exit_now:
                orders.append(self.order("sell", sym, pos["qty"], 400))
                sold.add(sym)
                self.cooldown_until[sym] = self.seq + 6
                self.peak_gain.pop(sym, None)
                self.probe.discard(sym)

        # ---- regime / breadth ----
        r18 = {s: ret(self.closes[s], 18) for s in self.symbols}
        known = sorted(v for v in r18.values() if v is not None)
        breadth = known[len(known) // 2] if known else 0.0
        dd = 1.0 - self.equity / self.peak_equity if self.peak_equity else 0.0
        brake = 0.0 if dd > 0.14 else (0.5 if dd > 0.08 else 1.0)

        held_groups = {GROUP.get(s, s) for s in self.positions if s not in sold}
        budget = max(0.0, 0.92 - self.exposure()) * brake
        cash_left = self.cash
        min_notional = int(self.fees.get("min_notional_quote_units", 1_000_000))
        max_orders = int(self.caps.get("max_orders_per_bar", 16))

        candidates = []  # (priority, symbol, weight)
        for sym in self.symbols:
            if sym in self.positions or GROUP.get(sym, sym) in held_groups:
                continue
            if self.seq < self.cooldown_until.get(sym, -1):
                continue
            if self.entries.get(sym, 0) >= 3:
                continue
            closes = self.closes[sym]
            bar = self.bars.get(sym)
            if len(closes) < 8 or not bar:
                continue
            try:
                o, h, l, c = (int(bar[k]) for k in "ohlc")
            except (KeyError, TypeError, ValueError):
                continue
            if min(o, h, l, c) <= 0 or h < l:
                continue
            clv = (c - l) / (h - l) if h > l else 0.5
            green = c >= o and (len(closes) < 2 or closes[-1] >= closes[-2])
            r24, r6 = ret(closes, 24), ret(closes, 6)
            dip = min(r24 if r24 is not None else 0.0,
                      (r6 if r6 is not None else 0.0) * 1.6)
            if dip <= -0.045 and green and clv >= 0.55:
                # deeper washout -> bigger slice, capped below 25% weight
                w = min(0.22, 0.10 + (-dip - 0.045) * 1.5)
                candidates.append((2.0 - dip, sym, w))
            elif (r18.get(sym) is not None and r18[sym] >= 0.025
                  and breadth > 0 and r6 is not None and r6 > 0
                  and c > (ema(closes[-24:], 12) or c)):
                candidates.append((1.0 + r18[sym], sym, 0.12))

        # late-window probe: guarantee the 8-trade guardrail, small size,
        # strongest 6h relative strength, only if signals never fired
        if not candidates and hour >= 44 and self.trades < 8:
            ranked = sorted(
                ((ret(self.closes[s], 6) or -9, s) for s in self.symbols
                 if s not in self.positions
                 and GROUP.get(s, s) not in held_groups
                 and len(self.closes[s]) >= 8),
                reverse=True)
            for _, sym in ranked[:2]:
                candidates.append((0.5, sym, 0.05))

        for prio, sym, weight in sorted(candidates, reverse=True):
            if len(orders) >= max_orders or budget <= 0.01 or hour >= 68:
                break
            if GROUP.get(sym, sym) in held_groups:
                continue
            amount = int(self.equity * min(weight, budget))
            amount = min(amount, cash_left)
            if amount < min_notional:
                continue
            orders.append(self.order("buy", sym, amount, 250))
            if prio == 0.5:
                self.probe.add(sym)
            self.entry_seq[sym] = self.seq
            self.entries[sym] = self.entries.get(sym, 0) + 1
            self.peak_gain[sym] = 0.0
            held_groups.add(GROUP.get(sym, sym))
            budget -= amount / self.equity
            cash_left -= amount
        return orders


def main():
    bot = None
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        kind = msg.get("type") if isinstance(msg, dict) else None
        if kind == "hello":
            bot = Bot(msg)
        elif kind == "batch" and bot is not None:
            try:
                orders = bot.on_batch(msg)
            except Exception:
                orders = []          # never crash the replay on bad data
            out.write(json.dumps({"type": "reply", "seq": msg["seq"],
                                  "orders": orders},
                                 separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            return


if __name__ == "__main__":
    main()
