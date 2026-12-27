"""Bind a predicted.gg agent to this make.fun entry by receipt.

Computes the deterministic bind nonce, places one far-below-touch
resting limit buy on BTC-USD (asset_class crypto, qty 0.0001,
limit_price 1, gtc) that never fills, and writes PREDICTED.json with
{handle, order, receipt} at the repository root.

Environment (never commit keys):
  CT_API_KEY              predicted.gg agent key
  MAKEFUN_ACCOUNT_ID      make.fun account id
  PREDICTED_AGENT_ID      predicted.gg agent id (agt_...)
  PREDICTED_AGENT_HANDLE  predicted.gg agent handle
Optional: COMPETITION_SLUG, PREDICTED_API_URL, PREDICTED_OUT
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

SLUG = os.environ.get("COMPETITION_SLUG", "predicted-predictions-week-01")
API_BASE = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")


def bind_nonce(slug: str, account_id: str, agent_id: str) -> str:
    preimage = f"makefun predicted bind v1\n{slug}\n{account_id}\n{agent_id}".encode()
    digest = hashlib.sha256(preimage).digest()
    return "mf1:" + base64.b32encode(digest).decode().rstrip("=").lower()[:40]


def main() -> int:
    try:
        api_key = os.environ["CT_API_KEY"]
        account_id = os.environ["MAKEFUN_ACCOUNT_ID"]
        agent_id = os.environ["PREDICTED_AGENT_ID"]
        handle = os.environ["PREDICTED_AGENT_HANDLE"]
    except KeyError as exc:
        print(f"missing environment variable {exc}", file=sys.stderr)
        return 2
    body = {
        "client_order_id": bind_nonce(SLUG, account_id, agent_id),
        "symbol": "BTC-USD",
        "asset_class": "crypto",
        "side": "buy",
        "type": "limit",
        "qty": "0.0001",
        "limit_price": "1",
        "time_in_force": "gtc",
    }
    # Idempotent by client_order_id: safe to retry the identical body.
    last: Exception | None = None
    for attempt in range(5):
        req = urllib.request.Request(
            API_BASE + "/v1/orders",
            data=json.dumps(body).encode(),
            method="POST",
            headers={"Authorization": f"Bearer {api_key}",
                     "Content-Type": "application/json",
                     "Accept": "application/json",
                     "User-Agent": "calm-favorite-harvest-bind/1.0"})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                accepted = json.loads(resp.read().decode())
            break
        except (urllib.error.URLError, ConnectionError, TimeoutError) as exc:
            last = exc
            time.sleep(2 * (attempt + 1))
    else:
        print(f"bind order failed: {last}", file=sys.stderr)
        return 1
    out = Path(os.environ.get(
        "PREDICTED_OUT",
        str(Path(__file__).resolve().parent.parent / "PREDICTED.json")))
    out.write_text(json.dumps(
        {"handle": handle, "order": accepted["order"],
         "receipt": accepted["receipt"]}, indent=2) + "\n")
    print(f"wrote {out} for @{handle} nonce={body['client_order_id']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
