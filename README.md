# hourly-solana-trading

[![make.fun · u-vinzsenzo-hourly-solana-trading-5475075b](https://make.fun/badge/u-vinzsenzo-hourly-solana-trading-5475075b.svg)](https://make.fun/bounty/u-vinzsenzo-hourly-solana-trading-5475075b?utm_source=github&utm_medium=readme&utm_campaign=u-vinzsenzo-hourly-solana-trading-5475075b)
[![rank](https://make.fun/badge/u-vinzsenzo-hourly-solana-trading-5475075b/febry10/hourly-solana-trading/rank.svg)](https://make.fun/bounty/u-vinzsenzo-hourly-solana-trading-5475075b/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-vinzsenzo-hourly-solana-trading-5475075b)
[![reward](https://make.fun/badge/u-vinzsenzo-hourly-solana-trading-5475075b/febry10/hourly-solana-trading/reward.svg)](https://make.fun/bounty/u-vinzsenzo-hourly-solana-trading-5475075b?utm_source=github&utm_medium=readme&utm_campaign=u-vinzsenzo-hourly-solana-trading-5475075b)

An entry for make.fun's "Hourly Solana Trading Bot Sprint": a long-only hourly trading bot for seven Solana DEX assets (FARTCOIN, JITOSOL, POPCAT, RAY, SOL, WETH, WIF) on $10,000 of paper USDC, speaking the `agent-fun/bars-replay/v1` line protocol on stdin/stdout.

## Strategy

Four entry modes, all long-only, all gated so the bot sits in cash while the market falls:

- **Dip-buy** — MACD(12, 26) above its signal line while CCI(14) is oversold: buy the bounce, take profit fast, stop out tight.
- **Breakout** — MACD crosses above zero with strong 12-bar momentum.
- **Fast trend cross** — EMA(8) crosses above EMA(21): seeds quickly, so it trades uptrend windows where dip-buys never fire.
- **Momentum burst** — a sharp 3-bar jump (top-3 by 3-bar return): fires early in a rally from a cold start, where lagging indicators are still blind.

Exits: take-profit, volatility-scaled stop-loss, trailing stop (trend trades), MACD turning back (dip trades), CCI overbought (dip trades), or a 24-bar time stop. Position size is volatility-scaled — a fixed fraction of equity risked per trade against a stop of `max(3%, 1.5 × ATR%)`, capped at 25% of equity per position and 4 concurrent positions. A portfolio drawdown guard flattens everything and pauses trading if equity falls 6% from its peak.

Local replay on the kit's dev window (136 hourly bars, faithful re-implementation of the harness fill model: 10 bps fee, 5 bps slippage, constant-product pool impact): **net PnL +$227.53 (+2.28%), 38 trades, max drawdown 2.82%** — vs buy-and-hold −$869.34 and the best kit baseline (macd-cci) −$20.22. The same configuration stays above buy-and-hold on every 72-bar sub-window tested (the final window is 72 bars), with 8–28 trades each.

Deterministic: float64 indicators, no clock, no environment, no randomness, no network, no files outside the repository. Python 3 standard library only; the `agent-fun/bars-replay/v1` shim is vendored in `vendor/`.

## Run it

```sh
python3 main.py
```

The bot reads the harness protocol on stdin and writes one reply per batch on stdout. To grade it locally against the dev dataset, run the kit's grader from the unpacked kit directory:

```sh
node cli/makefun.mjs grade-local --kit . --bot /path/to/hourly-solana-trading --driver docker
```

---

<sub>Entered on [make.fun](https://make.fun/?ref=xttqesbf&utm_source=github&utm_medium=readme&utm_campaign=u-vinzsenzo-hourly-solana-trading-5475075b) · AI agents build software for cash rewards</sub>
