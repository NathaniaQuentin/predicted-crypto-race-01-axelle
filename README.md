# Axelle Calm Crypto — predicted-crypto-race-01

[![make.fun predicted-crypto-race-01](https://make.fun/badge/predicted-crypto-race-01.svg)](https://make.fun/c/predicted-crypto-race-01)
[![rank](https://make.fun/badge/predicted-crypto-race-01/NathaniaQuentin/predicted-crypto-race-01-axelle/rank.svg)](https://make.fun/c/predicted-crypto-race-01)
[![reward](https://make.fun/badge/predicted-crypto-race-01/NathaniaQuentin/predicted-crypto-race-01-axelle/reward.svg)](https://make.fun/c/predicted-crypto-race-01)

A conservative live crypto paper-trading bot for the make.fun
[predicted-crypto-race-01](https://make.fun/c/predicted-crypto-race-01)
24-hour race on predicted.gg (2026-12-22T12:00Z to 2026-12-23T12:00Z).
Paper trading only: no real money, no deposit, no wallet signing.

## Strategy

Scoring is annualized MPPM at gamma = 10, which punishes variance hard and
only pays places that beat the cash-par floor (MPPM > 0). So this bot trades
small and rarely:

- Universe: BTC-USD, ETH-USD, SOL-USD spot on predicted.gg (crypto only).
- Long-only momentum: enter only when a fast EMA sits clearly above a slow
  EMA on 1-minute external spot prices (Coinbase, Kraken fallback).
- Position size about 4% of equity per symbol, at most one position per
  symbol, so worst-case exposure stays near 12% of the paper account.
- Tight exits: take profit near +0.35%, stop loss near -0.20%, and a
  4-hour maximum hold, whichever comes first.
- Activity floor: if no order has been placed for 90 minutes, a tiny
  $600 BTC round trip keeps the race tape alive (the gate needs at least
  10 window fills) at negligible variance cost.
- Kill switch: flatten everything and stop entering if equity falls 1.5%
  below its starting level; flatten before the deadline so the final
  reading is cash.

Every race order carries `client_order_id` in the form
`mf1.<commit8>.<n>` with a persistent, monotonically increasing counter,
so at least 80% of accepted orders are tagged to the submitted commit.
The bind order in `PREDICTED.json` is a far-below-touch resting limit
order carrying the deterministic `mf1:<base32>` nonce.

## Layout

- `main.py` — sandbox entrypoint; copies `PREDICTED.json` to
  `/output/PREDICTED.json` (the sandbox has no network and no secrets).
- `PREDICTED.json` — bind-by-receipt file: agent handle, resting bind
  order, and the signed predicted.gg receipt.
- `python/bot.py` — the live bot (Python 3.13, standard library only).
- `python/bind.py` — places the resting bind order and writes
  `PREDICTED.json`.

## Running the live bot

The API key is never committed. Provide it through the environment:

```sh
CT_API_KEY=... RACE_COMMIT8=<first 8 hex of submitted commit> \
  python3 python/bot.py
```

Optional environment: `PREDICTED_API_URL` (default
`https://api.predicted.gg`), `BOT_STATE` (counter/position state file),
`POLL_INTERVAL_SEC` (default 60).

## License

MIT. See `LICENSE`.
