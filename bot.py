"""Calm Favorite Harvest — live prediction-market bot for predicted.gg.

Strategy (built for MPPM gamma=10: steady beats swingy)
--------------------------------------------------------
Buy only the favourite side of liquid binary contracts: ask in
[0.80, 0.982], tight spread, real 24h volume. Cheap lottery contracts
are never touched. Favourites earn from two slow forces: convergence
toward $1 as resolution approaches, and the well documented
favourite/longshot tilt (longshots are systematically overpriced, so
their NO side / the favourite side is systematically a touch cheap).

Risk shape matters more than raw return at gamma=10, so:
  * total exposure target ~40% of equity, never above 48%;
  * one position targets 1.1%-2.6% of equity (cap 25% is far away);
  * at most one position per event, at most two per theme cluster
    (Cuba, Iran/ceasefire, French election, Fed, ...), cluster
    exposure capped at 6% of equity;
  * entries are tranched ($900 max per order, a few per cycle) so a
    single bad print or a volume-cap refusal cannot distort the book;
  * exits are mechanical: take profit at bid >= 0.991, cut a position
    whose bid collapses to <= 0.70, halve one that falls 9 points
    below cost while under 0.82, trim anything that grows past 3.2%;
  * no new buys in the last ~18 hours; the book is flattened in
    tranches over the final afternoon so the deadline reading is
    mostly cash.

Prices come from Polymarket's public Gamma API (bestBid/bestAsk per
market slug); predicted.gg itself serves no quotes. Orders are limit
orders priced a hair through the touch, tagged mf1.<commit8>.<n>
with a persisted, monotonically increasing counter. Python standard library plus the system curl
only. Secrets come from the environment and are never logged.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import subprocess
import sys
import time
import urllib.parse
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

API_BASE = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")
GAMMA = "https://gamma-api.polymarket.com/markets"
USER_AGENT = "calm-favorite-harvest/1.0"
RACE_END = datetime(2027, 1, 2, 23, 47, tzinfo=timezone.utc).timestamp()
NO_NEW_BUYS_AFTER = RACE_END - 18 * 3600
FLATTEN_AFTER = RACE_END - 8 * 3600

ASK_MIN, ASK_MAX = 0.84, 0.982
SPREAD_MAX = 0.014
VOL24_MIN = 12_000.0
LIQ_MIN = 15_000.0
TARGET_EXPOSURE = 0.40
MAX_EXPOSURE = 0.48
POS_MIN_FRAC, POS_MAX_FRAC = 0.011, 0.026
CLUSTER_MAX_FRAC = 0.06
# A favourite that resolves inside the race can lose almost its whole
# stake in one daily split; at gamma=10 that tail dominates. Such
# positions are capped hard, in size and in total. The main book is
# favourites resolving after the deadline, which drift instead of jump.
RESOLVING_POS_MAX_FRAC = 0.014
RESOLVING_TOTAL_MAX_FRAC = 0.14
LONGDATED_POS_MAX_FRAC = 0.018
LONGDATED_TOTAL_MAX_FRAC = 0.12
TRANCHE_USD = 900.0
MAX_BUYS_PER_CYCLE = 6
POLL_SEC = max(60, int(os.environ.get("POLL_SEC", "240")))
UNIVERSE_REFRESH_SEC = 1800

EXCLUDE_WORDS = ("BITCOIN", "CORNERS", "OVER_UNDER", "O_U", "JESUS")
CLUSTERS = [
    ("cuba", ("CUBA", "DIAZ_CANEL", "HAVANA")),
    ("iran", ("IRAN", "HOUTHI", "ISRAEL", "CEASEFIRE")),
    ("french", ("FRENCH", "MLENCHON", "MELENCHON", "BARDELLA", "LISNARD", "PHILIPPE", "VILLEPIN", "GLUCKSMANN", "BRETON")),
    ("fed", ("FED_", "FEDERAL_RESERVE", "INTEREST_RATES")),
    ("us2028", ("2028", "MCENTEE", "NEWSOM", "BUTTIGIEG", "HUNTER_BIDEN", "MIKE_JOHNSON")),
    ("epl", ("PREMIER_LEAGUE", "ASTON_VILLA", "MANCHESTER")),
    ("venezuela", ("VENEZUELA", "MADURO")),
    ("russia", ("PUTIN", "RUSSIA", "UKRAINE")),
]


def log(msg: str) -> None:
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    print(f"[{ts}] {msg}", flush=True)


def http_json(url: str, api_key: str | None = None, payload: dict | None = None,
              method: str | None = None, timeout: int = 30) -> dict | list:
    """JSON over curl: urllib repeatedly received truncated chunked
    bodies from both APIs in this environment; curl does not. The API
    key travels in a header argument, never in the URL or the log.
    POSTs are idempotent by client_order_id, so retries are safe."""
    args = ["curl", "-sS", "--max-time", str(timeout), "-A", USER_AGENT,
            "-H", "Accept: application/json",
            "-w", "\n%{http_code}"]
    if api_key:
        args += ["-H", f"Authorization: Bearer {api_key}"]
    if payload is not None:
        args += ["-H", "Content-Type: application/json",
                 "-d", json.dumps(payload)]
    if method:
        args += ["-X", method]
    args.append(url)
    last: Exception | None = None
    for attempt in range(4):
        try:
            proc = subprocess.run(args, capture_output=True, text=True,
                                  timeout=timeout + 10)
            body, _, code_text = proc.stdout.rpartition("\n")
            code = int(code_text) if code_text.strip().isdigit() else 0
            if 200 <= code < 300:
                return json.loads(body) if body.strip() else {}
            if code in (400, 403, 404, 409, 422):
                raise RuntimeError(
                    f"HTTP {code} {url.split('?')[0]}: {body[:500]}")
            last = RuntimeError(f"HTTP {code}: {body[:200]} {proc.stderr[:200]}")
        except (subprocess.TimeoutExpired, json.JSONDecodeError, OSError) as exc:
            last = exc
        time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"request failed {url.split('?')[0]}: {last}")


def contract_symbol(slug: str, side: str, token: str) -> str:
    """predicted.gg symbol for one side of a Polymarket market."""
    suffix = f"_{side}.POLYMARKET"
    name = re.sub(r"[^A-Z0-9]+", "_", slug.upper()).strip("_")
    room = 64 - len(suffix)
    if len(name) > room:
        digest = hashlib.sha256(f"{name}:{token}".encode()).hexdigest()[:8].upper()
        name = f"{name[:room - 9].rstrip('_')}_{digest}"
    return name + suffix


def cluster_of(symbol: str) -> str:
    for name, words in CLUSTERS:
        if any(w in symbol for w in words):
            return name
    return symbol.rsplit("_", 2)[0][:24].lower()


def parse_end(value: str | None) -> float:
    if not value:
        return 0.0
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


@dataclass
class Candidate:
    symbol: str
    slug: str
    question: str
    bid: float
    ask: float
    vol24: float
    liquidity: float
    ends_at: float
    event_id: str
    price_increment: float
    min_qty: float
    score: float = 0.0
    target_usd: float = 0.0

    @property
    def spread(self) -> float:
        return self.ask - self.bid

    @property
    def cluster(self) -> str:
        return cluster_of(self.symbol)


def convergence_factor(days_to_end: float) -> float:
    """Share of the remaining discount expected to close during the race."""
    if days_to_end <= 1.5:
        return 1.0
    if days_to_end <= 8:
        return 0.55
    if days_to_end <= 45:
        return 0.32
    if days_to_end <= 200:
        return 0.20
    return 0.13


def bucket_of(c: Candidate, now: float) -> str:
    """resolving = settles inside the race; long = ends far beyond it."""
    if c.ends_at and c.ends_at <= RACE_END + 12 * 3600:
        return "resolving"
    if c.ends_at and c.ends_at > now + 200 * 86400:
        return "long"
    return "main"


def score_candidate(c: Candidate, now: float) -> float:
    days = max(0.0, (c.ends_at - now) / 86400) if c.ends_at else 90.0
    # Only a fraction of the conditional gain is expected edge: the
    # rest is fair compensation for the chance the favourite fails.
    gain = 0.35 * (1.0 - c.ask) / c.ask * convergence_factor(days)
    # Spread plus taker fees: predicted.gg charges about
    # 0.05 * p * (1-p) per contract, i.e. 0.05*(1-p) of notional,
    # on entry and again on a pre-resolution exit.
    cost = 0.6 * c.spread / c.ask + 1.5 * 0.05 * (1.0 - c.ask)
    jump_var = c.ask * (1.0 - c.ask)
    if bucket_of(c, now) == "resolving":
        jump_var *= 2.5  # full binary jump lands in one daily split
    liq_factor = min(1.0, math.log10(max(c.vol24, 1.0)) / 5.5)
    return (gain - cost) / (0.02 + 1.6 * jump_var) * liq_factor


def passes_filters(c: Candidate, now: float) -> bool:
    if not (ASK_MIN <= c.ask <= ASK_MAX):
        return False
    if c.bid < 0.78 or c.spread > SPREAD_MAX:
        return False
    if c.spread > 0.35 * (1.0 - c.ask) + 0.004:
        return False
    if c.vol24 < VOL24_MIN or c.liquidity < LIQ_MIN:
        return False
    if any(w in c.symbol for w in EXCLUDE_WORDS):
        return False
    if c.ends_at and c.ends_at < now + 12 * 3600 and c.ask < 0.96:
        return False  # binary resolution too close for a non-lock
    if bucket_of(c, now) == "resolving" and c.ask < 0.90:
        return False  # in-window resolution needs a stronger favourite
    return True


@dataclass
class Bot:
    api_key: str
    commit8: str
    state_path: Path
    seq: int = 0
    universe: dict[str, Candidate] = field(default_factory=dict)
    universe_at: float = 0.0
    cooldown_until: dict[str, float] = field(default_factory=dict)
    # Learned per-symbol tranche ceiling from volume-cap refusals: the
    # venue caps an opening order near the visible book, so a refused
    # size is retried smaller instead of repeating the same refusal.
    tranche_cap_usd: dict[str, float] = field(default_factory=dict)
    pending_buy_usd: dict[str, float] = field(default_factory=dict)

    # -- state ---------------------------------------------------------
    def load_state(self) -> None:
        try:
            state = json.loads(self.state_path.read_text())
            self.seq = int(state.get("seq", 0))
        except (OSError, ValueError):
            self.seq = 0
        if self.seq < int(time.time()):
            self.seq = int(time.time())
        log(f"state loaded seq={self.seq}")

    def save_state(self) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"seq": self.seq, "commit8": self.commit8}))
        tmp.replace(self.state_path)

    def next_tag(self) -> str:
        self.seq += 1
        self.save_state()
        return f"mf1.{self.commit8}.{self.seq}"

    # -- market data ---------------------------------------------------
    def refresh_universe(self, now: float) -> None:
        instruments: dict[str, dict] = {}
        cursor = ""
        while True:
            path = "/v1/instruments?asset_class=prediction&resolution_status=open&limit=500"
            if cursor:
                path += "&cursor=" + urllib.parse.quote(cursor, safe="")
            page = http_json(API_BASE + path, self.api_key)
            for inst in page.get("items", []):
                if inst.get("tradable") and not inst.get("close_only"):
                    instruments[inst["symbol"]] = inst
            cursor = page.get("next_cursor") if page.get("has_more") else ""
            if not cursor:
                break
        found: dict[str, Candidate] = {}
        for offset in range(0, 600, 100):
            markets = http_json(
                f"{GAMMA}?active=true&closed=false&order=volume24hr"
                f"&ascending=false&limit=100&offset={offset}")
            for m in markets:
                self._absorb_market(m, instruments, found)
            if len(found) >= len(instruments) - 2:
                break
        if found:
            self.universe = found
            self.universe_at = now
            log(f"universe refreshed: {len(found)} contracts matched "
                f"of {len(instruments)} listed")

    def _absorb_market(self, m: dict, instruments: dict, found: dict) -> None:
        tokens = m.get("positionIds" if m.get("version") == "v2" else "clobTokenIds") or []
        if isinstance(tokens, str):
            tokens = json.loads(tokens)
        if not m.get("slug") or len(tokens) != 2:
            return
        best_bid, best_ask = m.get("bestBid"), m.get("bestAsk")
        if best_bid is None or best_ask is None:
            return
        for side, token in zip(("YES", "NO"), tokens):
            symbol = contract_symbol(m["slug"], side, token)
            inst = instruments.get(symbol)
            if not inst:
                continue
            if side == "YES":
                bid, ask = float(best_bid), float(best_ask)
            else:
                bid, ask = 1.0 - float(best_ask), 1.0 - float(best_bid)
            found[symbol] = Candidate(
                symbol=symbol, slug=m["slug"], question=m.get("question", ""),
                bid=bid, ask=ask, vol24=float(m.get("volume24hr") or 0),
                liquidity=float(m.get("liquidity") or 0),
                ends_at=parse_end(m.get("endDate")),
                event_id=inst.get("event_id") or m["slug"],
                price_increment=float(inst.get("price_increment") or 0.001),
                min_qty=float(inst.get("min_qty") or 5),
            )

    def refresh_prices(self) -> None:
        slugs = list(dict.fromkeys(c.slug for c in self.universe.values()))
        by_slug: dict[str, list[Candidate]] = {}
        for c in self.universe.values():
            by_slug.setdefault(c.slug, []).append(c)
        for i in range(0, len(slugs), 20):
            query = "&".join("slug=" + urllib.parse.quote(s) for s in slugs[i:i + 20])
            try:
                markets = http_json(f"{GAMMA}?{query}")
            except RuntimeError as exc:
                log(f"price refresh failed: {exc}")
                return
            for m in markets:
                if m.get("bestBid") is None or m.get("bestAsk") is None:
                    continue
                for c in by_slug.get(m.get("slug", ""), []):
                    if c.symbol.endswith("_YES.POLYMARKET"):
                        c.bid, c.ask = float(m["bestBid"]), float(m["bestAsk"])
                    else:
                        c.bid, c.ask = 1.0 - float(m["bestAsk"]), 1.0 - float(m["bestBid"])
                    c.vol24 = float(m.get("volume24hr") or c.vol24)
                    c.liquidity = float(m.get("liquidity") or c.liquidity)

    # -- orders --------------------------------------------------------
    def place(self, symbol: str, side: str, qty: float, limit_price: float,
              increment: float) -> dict | None:
        steps = max(1, round(limit_price / increment))
        price = min(0.999, max(increment, steps * increment))
        body = {
            "client_order_id": self.next_tag(),
            "symbol": symbol,
            "asset_class": "prediction",
            "side": side,
            "type": "limit",
            "qty": f"{math.floor(qty * 100) / 100:.2f}",
            "limit_price": f"{price:.3f}".rstrip("0").rstrip("."),
            "time_in_force": "gtc",
        }
        try:
            accepted = http_json(API_BASE + "/v1/orders", self.api_key, body)
        except RuntimeError as exc:
            log(f"order refused {side} {body['qty']} {symbol} "
                f"@{body['limit_price']} tag={body['client_order_id']}: {exc}")
            max_qty = re.search(r'"max_qty"\s*:\s*"?([0-9.]+)', str(exc))
            if side == "buy" and max_qty:
                cap = float(max_qty.group(1)) * price * 0.9
                if cap >= 100:
                    self.tranche_cap_usd[symbol] = cap
                    log(f"learned tranche cap {symbol}: ${cap:.0f}")
                self.cooldown_until[symbol] = time.time() + 120
            else:
                self.cooldown_until[symbol] = time.time() + 900
            return None
        order = accepted.get("order", {}) if isinstance(accepted, dict) else {}
        log(f"order {side} {body['qty']} {symbol} @{body['limit_price']} "
            f"tag={body['client_order_id']} status={order.get('status')} "
            f"filled={order.get('filled_qty')} fees={order.get('fees')}")
        return order

    def open_orders(self) -> list[dict]:
        try:
            page = http_json(API_BASE + "/v1/orders?status=open&limit=100",
                             self.api_key)
            return [o for o in page.get("items", [])
                    if not str(o.get("client_order_id", "")).startswith("mf1:")]
        except RuntimeError as exc:
            log(f"open-order check failed: {exc}")
            return []

    def cancel_stale(self, now: float, orders: list[dict]) -> None:
        for order in orders:
            accepted_at = parse_end(order.get("accepted_at"))
            if accepted_at and now - accepted_at > 900:
                try:
                    http_json(f"{API_BASE}/v1/orders/{order['id']}", self.api_key,
                              method="DELETE")
                    log(f"cancelled stale order {order['id']} {order.get('symbol')}")
                except RuntimeError as exc:
                    log(f"cancel failed {order.get('id')}: {exc}")

    # -- main cycle ----------------------------------------------------
    def cycle(self) -> None:
        now = time.time()
        if now > RACE_END + 600:
            log("race window over; exiting")
            raise SystemExit(0)
        account = http_json(API_BASE + "/v1/account", self.api_key)
        equity = float(account.get("equity") or 0)
        cash = float(account.get("cash") or 0)
        if equity <= 0:
            log("equity unavailable; skipping cycle")
            return
        pos_page = http_json(API_BASE + "/v1/positions", self.api_key)
        positions = {p["symbol"]: p for p in pos_page.get("items", [])
                     if float(p.get("qty") or 0) > 0}
        if now - self.universe_at > UNIVERSE_REFRESH_SEC or not self.universe:
            self.refresh_universe(now)
        else:
            self.refresh_prices()
        open_orders = self.open_orders()
        self.cancel_stale(now, open_orders)
        # Unfilled buy remainders are committed exposure: count them
        # toward position targets so tranches cannot stack past target
        # while a partial fill rests.
        self.pending_buy_usd = {}
        for order in open_orders:
            if order.get("side") != "buy":
                continue
            remaining = float(order.get("qty") or 0) - float(order.get("filled_qty") or 0)
            price = float(order.get("limit_price") or 0)
            if remaining > 0 and price > 0:
                sym = order["symbol"]
                self.pending_buy_usd[sym] = (
                    self.pending_buy_usd.get(sym, 0.0) + remaining * price)

        held_value = sum(float(p.get("market_value") or 0) for p in positions.values())
        log(f"equity={equity:.2f} cash={cash:.2f} held={held_value:.2f} "
            f"({held_value / equity:.1%}) positions={len(positions)} "
            f"fees_total={account.get('fees_total')}")

        flatten = now >= FLATTEN_AFTER
        self.run_exits(positions, equity, now, flatten)
        if not flatten and now < NO_NEW_BUYS_AFTER:
            self.run_entries(positions, equity, cash, now)

    def run_exits(self, positions: dict, equity: float, now: float,
                  flatten: bool) -> None:
        for symbol, pos in list(positions.items()):
            qty = float(pos["qty"])
            avg_cost = float(pos.get("avg_cost") or 0)
            cand = self.universe.get(symbol)
            bid = cand.bid if cand else float(pos.get("mark_price") or 0)
            if bid <= 0:
                continue
            increment = cand.price_increment if cand else 0.001
            sell_qty = 0.0
            why = ""
            if flatten:
                sell_qty, why = qty, "flatten"
            elif bid >= 0.991:
                sell_qty, why = qty, "take-profit"
            elif bid <= 0.70:
                sell_qty, why = qty, "stop-collapse"
            elif avg_cost and bid <= avg_cost - 0.09 and bid < 0.82:
                sell_qty, why = qty / 2, "halve-deterioration"
            elif qty * bid > 0.032 * equity:
                sell_qty, why = qty - 0.026 * equity / bid, "trim-oversize"
            if sell_qty <= 0:
                continue
            if cand and cand.ends_at and 0 < cand.ends_at - now < 6 * 3600 \
                    and bid >= 0.97 and not flatten:
                continue  # let a near-lock resolve at $1
            limit = max(0.01, bid - (0.005 if flatten else 0.002))
            log(f"exit {why}: {symbol} qty={sell_qty:.2f} bid={bid:.3f} "
                f"avg_cost={avg_cost:.3f}")
            self.place(symbol, "sell", min(sell_qty, qty), limit, increment)

    def run_entries(self, positions: dict, equity: float, cash: float,
                    now: float) -> None:
        cands = [c for c in self.universe.values() if passes_filters(c, now)]
        for c in cands:
            c.score = score_candidate(c, now)
        cands = [c for c in cands if c.score > 0]
        cands.sort(key=lambda c: c.score, reverse=True)

        held_value = {s: float(p.get("market_value") or 0)
                      for s, p in positions.items()}
        for symbol, pending in self.pending_buy_usd.items():
            held_value[symbol] = held_value.get(symbol, 0.0) + pending
        exposure = sum(held_value.values())
        cluster_value: dict[str, float] = {}
        cluster_count: dict[str, int] = {}
        held_events = set()
        for symbol, value in held_value.items():
            cl = cluster_of(symbol)
            cluster_value[cl] = cluster_value.get(cl, 0) + value
            cluster_count[cl] = cluster_count.get(cl, 0) + 1
            cand = self.universe.get(symbol)
            if cand:
                held_events.add(cand.event_id)

        # Size the shortlist: score-weighted, capped per position and
        # by a share of the contract's visible liquidity.
        shortlist: list[Candidate] = []
        seen_events = set(held_events)
        seen_clusters = dict(cluster_count)
        for c in cands:
            if c.symbol in positions:
                shortlist.append(c)
                continue
            if c.event_id in seen_events:
                continue
            if seen_clusters.get(c.cluster, 0) >= 2:
                continue
            seen_events.add(c.event_id)
            seen_clusters[c.cluster] = seen_clusters.get(c.cluster, 0) + 1
            shortlist.append(c)
            if len(shortlist) >= 18:
                break
        total_score = sum(max(c.score, 0.01) for c in shortlist) or 1.0
        bucket_cap = {"resolving": RESOLVING_POS_MAX_FRAC,
                      "long": LONGDATED_POS_MAX_FRAC,
                      "main": POS_MAX_FRAC}
        for c in shortlist:
            frac = TARGET_EXPOSURE * max(c.score, 0.01) / total_score
            frac = min(bucket_cap[bucket_of(c, now)],
                       max(POS_MIN_FRAC, frac))
            c.target_usd = min(frac * equity, max(600.0, 0.05 * c.liquidity))

        bucket_value = {"resolving": 0.0, "long": 0.0, "main": 0.0}
        for symbol, value in held_value.items():
            cand = self.universe.get(symbol)
            if cand:
                bucket_value[bucket_of(cand, now)] += value
        bucket_total_cap = {"resolving": RESOLVING_TOTAL_MAX_FRAC,
                            "long": LONGDATED_TOTAL_MAX_FRAC,
                            "main": MAX_EXPOSURE}

        buys = 0
        for c in shortlist:
            if buys >= MAX_BUYS_PER_CYCLE:
                break
            if exposure >= MAX_EXPOSURE * equity or cash < 500:
                break
            if self.cooldown_until.get(c.symbol, 0) > now:
                continue
            current = held_value.get(c.symbol, 0.0)
            room = c.target_usd - current
            if room < 250:
                continue
            if cluster_value.get(c.cluster, 0) >= CLUSTER_MAX_FRAC * equity:
                continue
            bucket = bucket_of(c, now)
            spend = min(room, TRANCHE_USD,
                        self.tranche_cap_usd.get(c.symbol, TRANCHE_USD),
                        cash * 0.25,
                        CLUSTER_MAX_FRAC * equity - cluster_value.get(c.cluster, 0),
                        bucket_total_cap[bucket] * equity - bucket_value[bucket])
            if spend < 120:
                continue
            qty = spend / c.ask
            if qty < c.min_qty:
                continue
            limit = min(0.99, c.ask + min(0.003, c.spread / 2))
            log(f"entry {c.symbol} ask={c.ask:.3f} bid={c.bid:.3f} "
                f"score={c.score:.3f} target=${c.target_usd:.0f} "
                f"held=${current:.0f} spend=${spend:.0f} | {c.question[:70]}")
            if self.place(c.symbol, "buy", qty, limit, c.price_increment):
                buys += 1
                exposure += spend
                cash -= spend
                cluster_value[c.cluster] = cluster_value.get(c.cluster, 0) + spend
                bucket_value[bucket] += spend


def main() -> int:
    api_key = os.environ.get("CT_API_KEY", "").strip()
    commit8 = os.environ.get("RACE_COMMIT8", "").strip().lower()
    if not api_key:
        print("CT_API_KEY is required", file=sys.stderr)
        return 2
    if not re.fullmatch(r"[0-9a-f]{8}", commit8):
        print("RACE_COMMIT8 must be 8 hex chars of the submitted commit",
              file=sys.stderr)
        return 2
    state_path = Path(os.environ.get(
        "BOT_STATE_FILE",
        str(Path.home() / ".calm-favorite-harvest-state.json")))
    bot = Bot(api_key=api_key, commit8=commit8, state_path=state_path)
    bot.load_state()
    log(f"Calm Favorite Harvest starting commit8={commit8} poll={POLL_SEC}s")
    while True:
        try:
            bot.cycle()
        except SystemExit:
            raise
        except Exception as exc:  # keep the race bot alive through blips
            log(f"cycle error: {exc}")
        time.sleep(POLL_SEC)


if __name__ == "__main__":
    raise SystemExit(main())
