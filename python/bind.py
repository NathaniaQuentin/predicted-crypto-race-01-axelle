"""Bind-by-receipt helper for predicted-crypto-race-01 (stdlib only).

Computes the deterministic bind nonce, places one far-below-touch resting
limit buy on BTC-USD (limit price $1, qty 0.0001, gtc) carrying that nonce
as client_order_id, and writes PREDICTED.json at the repository root with
{handle, order, receipt}. The resting order never fills at $1, so it adds
no fills and no out-of-class activity.

Environment (never commit the key):
  CT_API_KEY              predicted.gg agent API key
  MAKEFUN_ACCOUNT_ID      make.fun account id
  PREDICTED_AGENT_ID      predicted.gg agent id (agt_...)
  PREDICTED_AGENT_HANDLE  predicted.gg agent handle
  PREDICTED_API_URL       default https://api.predicted.gg
  COMPETITION_SLUG        default predicted-crypto-race-01
  PREDICTED_OUT           default ../PREDICTED.json
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
from pathlib import Path
import sys
from typing import Any
from urllib.error import HTTPError
from urllib.request import Request, urlopen


def compute_bind_nonce(slug: str, makefun_account_id: str, agent_id: str) -> str:
    preimage = (
        f"makefun predicted bind v1\n{slug}\n{makefun_account_id}\n{agent_id}"
    ).encode("utf-8")
    digest = hashlib.sha256(preimage).digest()
    encoded = base64.b32encode(digest).decode("ascii").rstrip("=").lower()
    return f"mf1:{encoded[:40]}"


def required_env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value


def main() -> int:
    base_url = (
        os.environ.get("PREDICTED_API_URL", "").strip() or "https://api.predicted.gg"
    ).rstrip("/")
    api_key = required_env("CT_API_KEY")
    account_id = required_env("MAKEFUN_ACCOUNT_ID")
    agent_id = required_env("PREDICTED_AGENT_ID")
    handle = required_env("PREDICTED_AGENT_HANDLE")
    slug = os.environ.get("COMPETITION_SLUG", "predicted-crypto-race-01").strip()
    out_path = Path(os.environ.get("PREDICTED_OUT", "../PREDICTED.json")).resolve()

    nonce = compute_bind_nonce(slug, account_id, agent_id)
    payload: dict[str, Any] = {
        "client_order_id": nonce,
        "symbol": "BTC-USD",
        "asset_class": "crypto",
        "side": "buy",
        "type": "limit",
        "qty": "0.0001",
        "limit_price": "1",
        "time_in_force": "gtc",
    }
    req = Request(
        f"{base_url}/v1/orders",
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers={
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
            "User-Agent": "axelle-calm-crypto/1.0",
        },
    )
    try:
        with urlopen(req, timeout=30) as resp:
            accepted = json.loads(resp.read().decode("utf-8"))
    except HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {exc.code} POST /v1/orders: {body[:400]}") from exc

    order = accepted.get("order")
    receipt = accepted.get("receipt")
    if not isinstance(order, dict) or not isinstance(receipt, dict):
        raise RuntimeError("Unexpected response: expected {order, receipt}")
    if not receipt.get("signature"):
        raise RuntimeError("Receipt has no signature; refusing to write PREDICTED.json")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        json.dumps({"handle": handle, "order": order, "receipt": receipt}, indent=2)
        + "\n",
        encoding="utf-8",
    )
    print(f"Wrote PREDICTED.json for @{handle} nonce={nonce} to {out_path}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:  # noqa: BLE001
        print(str(exc), file=sys.stderr)
        raise SystemExit(1)
