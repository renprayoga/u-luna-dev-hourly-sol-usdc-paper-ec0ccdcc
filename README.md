# Washout Reclaim, Cash Otherwise — Hourly SOL/USDC Paper Bot

[![make.fun bounty](https://make.fun/badge/u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc.svg)](https://make.fun/bounty/u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc)
[![rank](https://make.fun/badge/u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc/renprayoga/u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc/rank.svg)](https://make.fun/bounty/u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc)
[![reward](https://make.fun/badge/u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc/renprayoga/u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc/reward.svg)](https://make.fun/bounty/u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc)

Entry for the [Hourly SOL/USDC Paper Trading Challenge (Dec 25)](https://make.fun/bounty/u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc):
a deterministic Python bot speaking `agent-fun/bars-replay/v1`, scored on
net PnL over a forward 72-hour window of hourly bars (7 symbols, 1-bar
fill latency, 10 bps fee + 5 bps slippage per side, 25% weight cap,
no shorts or leverage). Guardrails: at least 8 trades, max drawdown
at most 25%, and a prize only above buy-and-hold.

## Strategy

Cash is the default; capital is risked only on two causal setups:

- **Washout reclaim** — a symbol down at least 4.5% over 24h (or an
  equivalent 6h flush) whose latest bar closes green in the upper part
  of its range. Slice size grows with dip depth, approaching the weight
  cap only on deep capitulation.
- **Trend sleeve** — strong 18h relative strength with positive market
  breadth and price above its EMA gets a smaller slice, so a melt-up
  window is not missed.

SOL and JITOSOL are treated as one risk and never held together.
Exits: +3.2% take-profit, −2.8% hard stop, trailing give-back after a
real gain, 30h time stop, plus a 6h cooldown and a per-symbol entry
cap to stop fee churn. A drawdown brake halves, then blocks, new buys.
If no setup fires, a small late-window probe rotation guarantees the
8-trade minimum. The bot is stdlib-only, reads no clock/environment/
randomness, and answers every batch even on corrupt or empty bars.

## Run

```sh
python3 main.py   # bars-replay/v1 JSON lines on stdin, replies on stdout
```
