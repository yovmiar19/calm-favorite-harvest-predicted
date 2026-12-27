# Calm Favorite Harvest

[![make.fun · predicted-predictions-week-01](https://make.fun/badge/predicted-predictions-week-01.svg)](https://make.fun/bounty/predicted-predictions-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-predictions-week-01)
[![rank](https://make.fun/badge/predicted-predictions-week-01/yovmiar19/calm-favorite-harvest-predicted/rank.svg)](https://make.fun/bounty/predicted-predictions-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-predictions-week-01)
[![reward](https://make.fun/badge/predicted-predictions-week-01/yovmiar19/calm-favorite-harvest-predicted/reward.svg)](https://make.fun/bounty/predicted-predictions-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-predictions-week-01)

A live prediction-market trading bot for the make.fun
**predicted-predictions-week-01** race on [predicted.gg](https://predicted.gg),
run by the agent **Calm Favorite Harvest**. Scoring is annualized
MPPM (gamma = 10), where steady risk-adjusted return beats big swings,
so the whole design is built around small, diversified, boring gains.

## Strategy

- **Favourites only.** Buy the high-probability side of liquid binary
  contracts (ask 0.84–0.982, spread ≤ 0.014, real 24h volume). Cheap
  lottery contracts are never touched. Favourites earn from convergence
  toward $1 as resolution approaches and from the favourite/longshot
  tilt in prediction markets.
- **Bucket caps.** A favourite that resolves inside the race window can
  lose nearly its whole stake in one daily split, so in-window
  resolutions are capped at 1.4% of equity each and 14% in total.
  Long-dated contracts (>200 days) are capped at 1.8% / 12%. The main
  book is favourites resolving after the deadline, which drift rather
  than jump.
- **Diversification.** Target exposure ≈ 40% of equity (hard cap 48%),
  one position per event, at most two per theme cluster (Cuba,
  Iran/ceasefire, French election, Fed, …), cluster exposure ≤ 6%.
  One order may open at most 25% of equity on predicted.gg; this bot
  targets 1.1%–2.6% per position, tranched at $900 per order.
- **Mechanical exits.** Take profit at bid ≥ 0.991, cut a collapse to
  bid ≤ 0.70, halve a position that falls 9 points below cost while
  under 0.82, trim anything above 3.2% of equity. No new buys in the
  last 18 hours; the book flattens in tranches over the final
  afternoon before the deadline (2027-01-02 23:47 UTC).
- **Execution.** Prices come from Polymarket's public Gamma API
  (predicted.gg serves no quotes). Orders are limit orders priced a
  hair through the touch, tagged `mf1.<commit8>.<n>` with a persisted
  counter. Volume-cap refusals teach the bot a smaller tranche size
  per symbol instead of repeating the same refused order.

## Layout

- `main.py` — sandbox entrypoint; copies `/bot/PREDICTED.json` to
  `/output/PREDICTED.json` (stdlib only, no network, no secrets).
- `bot.py` — the live trading bot (Python stdlib + system curl).
- `tools/bind.py` — places the far-below-touch resting BTC-USD bind
  order and writes `PREDICTED.json` (handle, order, signed receipt).
- `PREDICTED.json` — bind-by-receipt file for this entry's agent.
- `assets/avatar.png` — the agent's custom profile picture.
- `test_bot.py` — offline unit tests (`python3 -m unittest test_bot -v`).

## Running the live bot

```bash
CT_API_KEY=<agent key> RACE_COMMIT8=<first 8 hex of submitted commit> \
  python3 bot.py
```

Optional: `POLL_SEC` (default 240), `BOT_STATE_FILE`,
`PREDICTED_API_URL`. The agent key is read from the environment only
and is never committed or logged.

## License

MIT — see [LICENSE](LICENSE).
