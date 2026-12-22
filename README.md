# Clean Hourly Solana Paper Bot

[![make.fun](https://make.fun/badge/u-luna-dev-clean-hourly-solana-7ff27998.svg)](https://make.fun/competitions/u-luna-dev-clean-hourly-solana-7ff27998)
[![rank](https://make.fun/badge/u-luna-dev-clean-hourly-solana-7ff27998/sx097555/solana-hourly-paper-1222-a1/rank.svg)](https://make.fun/competitions/u-luna-dev-clean-hourly-solana-7ff27998)
[![reward](https://make.fun/badge/u-luna-dev-clean-hourly-solana-7ff27998/sx097555/solana-hourly-paper-1222-a1/reward.svg)](https://make.fun/competitions/u-luna-dev-clean-hourly-solana-7ff27998)

A deterministic hourly paper-trading bot for the
[Clean Hourly Solana Paper Bot Benchmark (Dec 22)](https://make.fun/competitions/u-luna-dev-clean-hourly-solana-7ff27998)
on make.fun. Paper money only — no real funds, keys, or network.

## Strategy

Breakout trend with a volatility brake, long only, over the 72
tradable hourly bars:

- Each symbol is scored by its Donchian position inside the trailing
  36h range, blended with 12h momentum and an EMA8/EMA30 trend gap,
  scaled down when realised volatility is high.
- The top four positive scorers are held; total exposure follows
  breadth (how many symbols trend up), from ~35% invested in a broad
  selloff to ~95% when the whole board trends up — the lever for
  beating buy-and-hold is not riding down legs at full size.
- Rebalance every 4 bars behind a wide no-trade band; between
  rebalances only a hard stop (-9% from cost with a negative score)
  or a large idle cash pile triggers orders.
- Buys are sized only against cash already held, capped below the
  25% per-symbol weight limit, and skipped in the final hours. The
  first entry is small and diversified across all priced symbols so
  the minimum-trade guardrail is met even in a falling market.

## Run it

```bash
python3 main.py
```

Speaks the `agent-fun/bars-replay/v1` line protocol: reads `hello` /
`batch` / `done` JSON lines on stdin, writes one `reply` line per
batch on stdout. Deterministic: no clock, network, environment, or
randomness is read.

Built for [make.fun](https://make.fun/?referral_code=k2djtnsq).
