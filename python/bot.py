"""Conservative live crypto bot for predicted-crypto-race-01.

Runs on the entrant's own machine against predicted.gg paper markets.
Scoring is annualized MPPM(gamma=10): variance is punished steeply and a
paid place must beat cash par (MPPM > 0), so exposure stays small, exits
are tight, and most of the account sits in cash.

Rules implemented here:
- Crypto spot only (BTC-USD, ETH-USD, SOL-USD), long only.
- Every race order is tagged client_order_id = mf1.<commit8>.<n> with a
  persistent monotonic counter (state file), so restarts never reuse an id.
- Momentum entry (fast EMA > slow EMA by a clear margin), ~4% of equity
  per symbol, take-profit +0.35%, stop-loss -0.20%, max hold 4 hours.
- Activity floor: a tiny $600 BTC round trip if no order for 90 minutes,
  keeping window fills comfortably above the >=10 gate at tiny variance.
- Kill switch at -1.5% equity from start; flatten before the deadline.

Environment (never commit the key):
  CT_API_KEY          predicted.gg agent API key (or PREDICTED_KEY_FILE
                      pointing at a private JSON file holding "api_key")
  RACE_COMMIT8        first 8 hex chars of the submitted commit SHA
  PREDICTED_API_URL   default https://api.predicted.gg
  BOT_STATE           state file path (default ./bot-state.json)
  POLL_INTERVAL_SEC   default 60
  RACE_END_UTC        default 2026-12-23T12:00:00Z
"""

from __future__ import annotations

from collections import deque
from datetime import datetime, timedelta, timezone
import json
import math
import os
from pathlib import Path
import re
import sys
import time
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

SYMBOLS = ["BTC-USD", "ETH-USD", "SOL-USD"]
KRAKEN_PAIRS = {"BTC-USD": "XBTUSD", "ETH-USD": "ETHUSD", "SOL-USD": "SOLUSD"}
POSITION_FRAC = 0.04          # ~4% of equity per symbol
PROBE_NOTIONAL = 600.0        # activity-floor round trip size (USD)
TAKE_PROFIT = 0.0035
STOP_LOSS = -0.0020
MAX_HOLD_SEC = 4 * 3600
PROBE_MAX_HOLD_SEC = 30 * 60
ACTIVITY_GAP_SEC = 90 * 60
ENTRY_EDGE = 0.0006           # fast EMA must beat slow EMA by 0.06%
KILL_DRAWDOWN = 0.015
COMMIT8_RE = re.compile(r"^[0-9a-f]{8}$")


def log(msg: str) -> None:
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    print(f"[{ts}] {msg}", flush=True)


def load_api_key() -> str:
    key = os.environ.get("CT_API_KEY", "").strip()
    if key:
        return key
    key_file = os.environ.get("PREDICTED_KEY_FILE", "").strip()
    if key_file:
        doc = json.loads(Path(key_file).expanduser().read_text(encoding="utf-8"))
        key = str(doc.get("api_key", "")).strip()
        if key:
            return key
    raise RuntimeError("CT_API_KEY (or PREDICTED_KEY_FILE) is required")


class Api:
    def __init__(self, base_url: str, api_key: str) -> None:
        self.base = base_url.rstrip("/")
        self.key = api_key

    def call(self, method: str, path: str, payload: dict[str, Any] | None = None) -> Any:
        url = f"{self.base}{path}"
        data = None if payload is None else json.dumps(payload).encode("utf-8")
        last_exc: Exception | None = None
        for attempt in range(4):
            req = Request(
                url,
                data=data,
                method=method,
                headers={
                    "Accept": "application/json",
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {self.key}",
                    "User-Agent": "axelle-calm-crypto/1.0",
                },
            )
            try:
                with urlopen(req, timeout=30) as resp:
                    body = resp.read().decode("utf-8")
                    return json.loads(body) if body else {}
            except HTTPError as exc:
                body = exc.read().decode("utf-8", errors="replace")
                if exc.code == 429:
                    wait = int(exc.headers.get("Retry-After") or 10)
                    log(f"429 on {path}; waiting {wait}s")
                    time.sleep(min(wait, 120))
                    last_exc = exc
                    continue
                raise RuntimeError(f"HTTP {exc.code} {method} {path}: {body[:300]}") from exc
            except (URLError, TimeoutError, ConnectionError, OSError) as exc:
                last_exc = exc
                time.sleep(2 * (attempt + 1))
        raise RuntimeError(f"{method} {path} failed after retries: {last_exc}")

    def account(self) -> dict[str, Any]:
        return self.call("GET", "/v1/account")

    def positions(self) -> list[dict[str, Any]]:
        doc = self.call("GET", "/v1/positions")
        if isinstance(doc, dict):
            items = doc.get("items") or doc.get("positions") or []
            return [i for i in items if isinstance(i, dict)]
        return []

    def orders(self, limit: int = 200) -> list[dict[str, Any]]:
        doc = self.call("GET", f"/v1/orders?limit={limit}")
        if isinstance(doc, dict):
            items = doc.get("items") or doc.get("orders") or []
            return [i for i in items if isinstance(i, dict)]
        return []

    def place(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self.call("POST", "/v1/orders", payload)


def fetch_price(symbol: str) -> float | None:
    """External spot price: Coinbase first, Kraken fallback. predicted.gg
    serves no quotes, so the bot brings its own feed."""
    try:
        req = Request(
            f"https://api.coinbase.com/v2/prices/{symbol}/spot",
            headers={"Accept": "application/json", "User-Agent": "axelle-calm-crypto/1.0"},
        )
        with urlopen(req, timeout=15) as resp:
            doc = json.loads(resp.read().decode("utf-8"))
        price = float(doc["data"]["amount"])
        if math.isfinite(price) and price > 0:
            return price
    except Exception as exc:  # noqa: BLE001 - fall through to Kraken
        log(f"coinbase price {symbol} failed: {exc}")
    try:
        pair = KRAKEN_PAIRS[symbol]
        req = Request(
            f"https://api.kraken.com/0/public/Ticker?pair={pair}",
            headers={"Accept": "application/json", "User-Agent": "axelle-calm-crypto/1.0"},
        )
        with urlopen(req, timeout=15) as resp:
            doc = json.loads(resp.read().decode("utf-8"))
        result = doc.get("result") or {}
        first = next(iter(result.values()))
        price = float(first["c"][0])
        if math.isfinite(price) and price > 0:
            return price
    except Exception as exc:  # noqa: BLE001
        log(f"kraken price {symbol} failed: {exc}")
    return None


def ema(values: list[float], span: int) -> float:
    if not values:
        return 0.0
    alpha = 2.0 / (span + 1.0)
    out = values[0]
    for v in values[1:]:
        out = alpha * v + (1.0 - alpha) * out
    return out


class Bot:
    def __init__(self) -> None:
        self.api = Api(
            os.environ.get("PREDICTED_API_URL", "").strip() or "https://api.predicted.gg",
            load_api_key(),
        )
        self.commit8 = os.environ.get("RACE_COMMIT8", "").strip().lower()
        if not COMMIT8_RE.match(self.commit8):
            raise RuntimeError("RACE_COMMIT8 must be exactly 8 hex characters")
        self.state_path = Path(os.environ.get("BOT_STATE", "./bot-state.json")).expanduser()
        self.poll_sec = max(20, int(os.environ.get("POLL_INTERVAL_SEC", "60")))
        end_raw = os.environ.get("RACE_END_UTC", "2026-12-23T12:00:00Z").strip()
        self.race_end = datetime.fromisoformat(end_raw.replace("Z", "+00:00"))
        self.history: dict[str, deque[float]] = {s: deque(maxlen=240) for s in SYMBOLS}
        self.state: dict[str, Any] = {
            "seq": 0,
            "start_equity": None,
            "last_order_at": None,
            "entries": {},  # symbol -> {price, at, probe}
            "killed": False,
        }
        self.load_state()
        self.recover_seq()

    # -- state ---------------------------------------------------------
    def load_state(self) -> None:
        if self.state_path.exists():
            try:
                saved = json.loads(self.state_path.read_text(encoding="utf-8"))
                if isinstance(saved, dict):
                    self.state.update(saved)
            except Exception as exc:  # noqa: BLE001
                log(f"state load failed ({exc}); starting fresh state")

    def save_state(self) -> None:
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, indent=2), encoding="utf-8")
        tmp.replace(self.state_path)

    def recover_seq(self) -> None:
        """Never reuse a client_order_id: continue past any tagged order
        already accepted on the venue for this commit."""
        prefix = f"mf1.{self.commit8}."
        try:
            seen = 0
            for order in self.api.orders():
                cid = str(order.get("client_order_id") or "")
                if cid.startswith(prefix):
                    tail = cid[len(prefix):]
                    if tail.isdigit():
                        seen = max(seen, int(tail))
            if seen > int(self.state.get("seq") or 0):
                log(f"recovered order counter from venue: seq={seen}")
                self.state["seq"] = seen
                self.save_state()
        except Exception as exc:  # noqa: BLE001
            log(f"order counter recovery failed: {exc}")

    # -- orders --------------------------------------------------------
    def next_id(self) -> str:
        self.state["seq"] = int(self.state.get("seq") or 0) + 1
        self.save_state()
        return f"mf1.{self.commit8}.{self.state['seq']}"

    def place(self, symbol: str, side: str, *, notional: float | None = None,
              qty: str | None = None) -> dict[str, Any] | None:
        cid = self.next_id()
        payload: dict[str, Any] = {
            "client_order_id": cid,
            "symbol": symbol,
            "asset_class": "crypto",
            "side": side,
            "type": "market",
            "time_in_force": "gtc",
        }
        if notional is not None:
            payload["notional"] = f"{notional:.2f}"
        if qty is not None:
            payload["qty"] = qty
        try:
            accepted = self.api.place(payload)
        except Exception as exc:  # noqa: BLE001
            log(f"ORDER FAILED {side} {symbol} id={cid}: {exc}")
            return None
        order = accepted.get("order") if isinstance(accepted.get("order"), dict) else {}
        receipt = accepted.get("receipt") if isinstance(accepted.get("receipt"), dict) else {}
        self.state["last_order_at"] = datetime.now(timezone.utc).isoformat()
        self.save_state()
        log(
            f"ORDER {side} {symbol} id={cid} "
            f"notional={payload.get('notional')} qty={payload.get('qty')} "
            f"status={order.get('status')} filled_qty={order.get('filled_qty')} "
            f"avg_price={order.get('avg_fill_price') or order.get('average_price')} "
            f"order_id={receipt.get('order_id') or order.get('id')}"
        )
        return accepted

    def sell_all(self, symbol: str, qty_raw: str, reason: str) -> None:
        log(f"exit {symbol} qty={qty_raw} reason={reason}")
        if self.place(symbol, "sell", qty=qty_raw) is not None:
            self.state["entries"].pop(symbol, None)
            self.save_state()

    # -- main loop -----------------------------------------------------
    def tick(self) -> None:
        now = datetime.now(timezone.utc)
        account = self.api.account()
        equity = float(account.get("equity") or 0.0)
        if equity <= 0:
            log("equity unavailable; skipping tick")
            return
        if self.state.get("start_equity") is None:
            self.state["start_equity"] = equity
            self.save_state()
            log(f"start equity recorded: {equity:.2f}")
        start_equity = float(self.state["start_equity"])

        prices: dict[str, float] = {}
        for symbol in SYMBOLS:
            price = fetch_price(symbol)
            if price is not None:
                prices[symbol] = price
                self.history[symbol].append(price)
        if not prices:
            log("no external prices this tick")
            return

        positions: dict[str, dict[str, Any]] = {}
        for item in self.api.positions():
            sym = str(item.get("symbol") or "")
            try:
                qty = float(item.get("qty") or 0.0)
            except (TypeError, ValueError):
                qty = 0.0
            if sym in SYMBOLS and qty > 0:
                positions[sym] = item

        drawdown = (equity - start_equity) / start_equity if start_equity else 0.0
        if drawdown <= -KILL_DRAWDOWN and not self.state.get("killed"):
            self.state["killed"] = True
            self.save_state()
            log(f"KILL SWITCH: equity {equity:.2f} is {drawdown:.2%} from start; flattening")

        flatten_at = self.race_end - timedelta(minutes=20)
        no_new_at = self.race_end - timedelta(minutes=45)
        must_flatten = now >= flatten_at or bool(self.state.get("killed"))

        # Exits first.
        for symbol, item in list(positions.items()):
            qty_raw = str(item.get("qty"))
            entry = self.state["entries"].get(symbol) or {}
            entry_price = entry.get("price")
            entry_at = entry.get("at")
            probe = bool(entry.get("probe"))
            price = prices.get(symbol)
            reason = None
            if must_flatten:
                reason = "flatten"
            elif entry_price and price:
                change = price / float(entry_price) - 1.0
                if change >= TAKE_PROFIT:
                    reason = f"take-profit {change:.3%}"
                elif change <= STOP_LOSS:
                    reason = f"stop-loss {change:.3%}"
            if reason is None and entry_at:
                held = (now - datetime.fromisoformat(entry_at)).total_seconds()
                limit = PROBE_MAX_HOLD_SEC if probe else MAX_HOLD_SEC
                if held >= limit:
                    reason = f"max-hold {held/60:.0f}m"
            if reason:
                self.sell_all(symbol, qty_raw, reason)
                positions.pop(symbol, None)

        if must_flatten or now >= no_new_at:
            log(f"equity={equity:.2f} dd={drawdown:.3%} positions={list(positions)} "
                f"prices={ {k: round(v, 2) for k, v in prices.items()} } (no new entries)")
            return

        # Momentum entries, small size, one per symbol.
        entered = False
        for symbol in SYMBOLS:
            if symbol in positions or symbol not in prices:
                continue
            hist = list(self.history[symbol])
            if len(hist) < 20:
                continue
            fast, slow = ema(hist, 6), ema(hist, 20)
            edge = fast / slow - 1.0 if slow else 0.0
            if edge >= ENTRY_EDGE and hist[-1] >= hist[-5]:
                notional = round(equity * POSITION_FRAC, 2)
                log(f"signal {symbol} edge={edge:.3%} price={prices[symbol]:.2f} "
                    f"buying ${notional:.2f}")
                if self.place(symbol, "buy", notional=notional) is not None:
                    self.state["entries"][symbol] = {
                        "price": prices[symbol],
                        "at": now.isoformat(),
                        "probe": False,
                    }
                    self.save_state()
                    entered = True

        # Activity floor: keep fills above the gate with a tiny round trip.
        last = self.state.get("last_order_at")
        gap = None
        if last:
            gap = (now - datetime.fromisoformat(last)).total_seconds()
        if not entered and "BTC-USD" not in positions and "BTC-USD" in prices:
            if gap is None or gap >= ACTIVITY_GAP_SEC:
                log(f"activity probe: buy BTC-USD ${PROBE_NOTIONAL:.2f} "
                    f"(gap={gap if gap is None else round(gap)}s)")
                if self.place("BTC-USD", "buy", notional=PROBE_NOTIONAL) is not None:
                    self.state["entries"]["BTC-USD"] = {
                        "price": prices["BTC-USD"],
                        "at": now.isoformat(),
                        "probe": True,
                    }
                    self.save_state()

        log(f"equity={equity:.2f} dd={drawdown:.3%} positions={list(positions)} "
            f"seq={self.state.get('seq')} "
            f"prices={ {k: round(v, 2) for k, v in prices.items()} }")

    def run(self) -> int:
        log(f"bot starting commit8={self.commit8} symbols={SYMBOLS} "
            f"poll={self.poll_sec}s race_end={self.race_end.isoformat()} "
            f"seq={self.state.get('seq')}")
        while True:
            try:
                self.tick()
            except Exception as exc:  # noqa: BLE001 - keep racing through errors
                log(f"tick error: {exc}")
            if datetime.now(timezone.utc) >= self.race_end + timedelta(minutes=5):
                log("race window over; exiting")
                return 0
            time.sleep(self.poll_sec)


if __name__ == "__main__":
    try:
        raise SystemExit(Bot().run())
    except KeyboardInterrupt:
        sys.exit(0)
