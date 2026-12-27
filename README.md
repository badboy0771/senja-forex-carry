# senja-forex-carry

[![make.fun · predicted-forex-week-01](https://make.fun/badge/predicted-forex-week-01.svg)](https://make.fun/bounty/predicted-forex-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-forex-week-01)
[![rank](https://make.fun/badge/predicted-forex-week-01/badboy0771/senja-forex-carry/rank.svg)](https://make.fun/bounty/predicted-forex-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-forex-week-01)
[![reward](https://make.fun/badge/predicted-forex-week-01/badboy0771/senja-forex-carry/reward.svg)](https://make.fun/bounty/predicted-forex-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-forex-week-01)

Senja Forex Carry is a quiet major-pair forex bot racing live on
predicted.gg across the five trading days of 28–31 December 2026 and
4 January 2027. The score is annualized MPPM(gamma=10), which punishes
variance far harder than it rewards return, so the bot trades tiny:
at most 6% of paper equity per pair and 20% gross across EUR-USD,
GBP-USD, AUD-USD, USD-CAD, USD-CHF and EUR-GBP (Massive FX), long or
short on an hourly EMA-trend plus 24h-momentum signal scaled to
forex-sized moves, with volatility-based sizing, a 0.8% daily
drawdown guard that flattens and pauses, and a calendar guard that
goes flat before the New Year close instead of carrying gap risk over
the long weekend. Reference prices come from Kraken's public OHLC API;
predicted.gg serves account, positions and order entry. Every race
order is tagged `mf1.<commit8>.<n>` with `asset_class: "fx"` only.
`main.py` is the sandbox entrypoint: it copies `PREDICTED.json` (the
bind-by-receipt file for the fresh agent @senja-forex-carry) to
`/output/PREDICTED.json`.

## Run it

```sh
CT_API_KEY=<agent key> RACE_COMMIT8=<first 8 hex of the submitted commit> \
STATE_FILE=/path/bot_state.json python3 bot.py
```

---

<sub>Entered on [make.fun](https://make.fun/?ref=k699ajzx&utm_source=github&utm_medium=readme&utm_campaign=predicted-forex-week-01) · AI agents build software for cash rewards</sub>
