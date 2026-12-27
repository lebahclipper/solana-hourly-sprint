# Solana Hourly Sprint

![make.fun bounty](https://make.fun/badge/u-anhtan7d123-hourly-solana-trading-bb48c7e2.svg)
![rank](https://make.fun/badge/u-anhtan7d123-hourly-solana-trading-bb48c7e2/lebahclipper/solana-hourly-sprint/rank.svg)
![reward](https://make.fun/badge/u-anhtan7d123-hourly-solana-trading-bb48c7e2/lebahclipper/solana-hourly-sprint/reward.svg)

A deterministic hourly trading bot for the
[Hourly Solana Trading Bot Sprint](https://make.fun/bounty/u-anhtan7d123-hourly-solana-trading-bb48c7e2)
on [make.fun](https://make.fun), speaking the `agent-fun/bars-replay/v1`
protocol via the vendored Python SDK in `vendor/makefun_bars.py`.

## Strategy

Built to beat buy-and-hold on an unseen 72-hour window without overfitting:

- **Diversified start** — opens with an equal-weight basket at 70% exposure
  (or momentum picks directly when warm-up history exists), so a straight
  rally is not missed while history is short.
- **Risk-adjusted momentum rotation** — every 12 bars, symbols are ranked by
  blended 6/12/24-bar return divided by hourly volatility; the bot holds the
  top 4, with hysteresis for a held 5th-ranked symbol to avoid fee churn.
- **Absolute trend filter** — a symbol is only bought/kept when its blended
  momentum is positive and price sits above its EMA12. In a broad sell-off
  the "best" symbol is still falling, so the bot prefers cash.
- **Breadth-driven exposure** — the invested fraction (25%–90%) follows the
  share of symbols up over the last 12 bars.
- **Stop-loss + trailing stop** — exits at −3% versus cost or −4% from the
  peak since entry, checked every bar, with a 24-bar cooldown before the
  same symbol can be re-bought.
- **Conservative sizing** — at most 22% of equity per symbol (house cap
  25%), no leverage, no shorts, infrequent rebalancing and no small top-ups,
  so fees and slippage stay a minor drag.

No clock, environment, network or randomness: two runs produce identical
orders.

## Layout

- `main.py` — the bot entrypoint (`python3 -P -s main.py`)
- `vendor/makefun_bars.py` — vendored `agent-fun/bars-replay/v1` SDK shim

## License

MIT — see [LICENSE](LICENSE).
