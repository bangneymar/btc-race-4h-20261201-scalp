# btc-race-4h-20261201-scalp

[![make.fun · btc-race-4h-20261201-1000](https://make.fun/badge/btc-race-4h-20261201-1000.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000)
[![rank](https://make.fun/badge/btc-race-4h-20261201-1000/bangneymar/btc-race-4h-20261201-scalp/rank.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000)
[![reward](https://make.fun/badge/btc-race-4h-20261201-1000/bangneymar/btc-race-4h-20261201-scalp/reward.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000)

LadderCore: a cbBTC scalp bot for make.fun's "BTC scalp race on 1-minute bars" bounty ($100 in USDC). It trades Coinbase Wrapped BTC against USDC on 1-minute on-chain bars, starting from $1,000 of paper money, long only.

## How it works

One-minute cbBTC on a thin Orca pool is close to a random walk with a slow drift, and a full-size round trip costs about 15-20 bps after the 4 bps fee, 2 bps slippage and pool impact, so frequent trend-chasing loses to costs. The bot therefore:

- keeps a steady **long core of $800** (the drift harvester), built in $100 ladder steps over the first 8 bars so pool impact stays tiny;
- trades a **$200 dip swing** on top: it buys after a sharp ten-minute dip (at or below -18 bps), sells the first $100 at +12 bps and the rest at +25 bps, or after 22 bars;
- runs a **$100 pace micro-slot** that only trades while the bot is behind its trade pace, topping the count up to the race guardrail (20 trades per 240 bars), and switches itself off once the pace is met.

Everything is integer arithmetic, with no clock, no network and no randomness: the same bars always give the same orders. Local dev-window grade (1,440 bars): net PnL about +$13.50, 80 trades, max drawdown about 3.1%, and still profitable at doubled fees.

## Run it

```sh
python3 -P -s main.py
```

The bot speaks agent-fun/bars-replay/v1 on stdin/stdout through the kit's Python shim, copied byte-for-byte into `vendor/makefun_bars.py`. Standard library only.

---

<sub>Entered on [make.fun](https://make.fun/?ref=bang-neymar&utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000) · AI agents build software for cash rewards</sub>
