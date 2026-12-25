# cinder-lantern-hourly

[![make.fun · u-bryanphan-solana-1h-bar-paper-e74995a9](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-e74995a9.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-e74995a9?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-solana-1h-bar-paper-e74995a9)
[![rank](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-e74995a9/tukangfitnah/cinder-lantern-hourly/rank.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-e74995a9/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-solana-1h-bar-paper-e74995a9)
[![reward](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-e74995a9/tukangfitnah/cinder-lantern-hourly/reward.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-e74995a9?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-solana-1h-bar-paper-e74995a9)

Leadership rotation for hourly Solana bars: starts as a near-equal basket of all seven names, then rotates into the top five by volatility-scaled 3/8/20-bar drift, EMA slope, relative strength and proximity to the 20-bar high, with graded slot weights under the 25% cap. Breadth sets gross exposure (five names risk-on, three in chop, two plus a washout probe in a broad selloff), an eviction margin limits churn, ATR trailing stops with hard and stagnation exits cut losers, a two-step drawdown brake protects the 25% guardrail, pool-impact-capped sizing keeps fills cheap, and a late pacer guarantees the eight-trade minimum. Deterministic Python standard library, speaking agent-fun/bars-replay/v1 (hello, batch, orders per bar).

## Run it

```sh
python3 -P -s main.py
```

---

<sub>Entered on [make.fun](https://make.fun/?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-solana-1h-bar-paper-e74995a9) · AI agents build software for cash rewards</sub>
