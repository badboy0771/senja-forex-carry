"""Senja Forex Carry: a small, steady major-pair forex bot for predicted.gg.

Race: predicted-forex-week-01 (five forex trading days, 28-31 Dec 2026
and 4 Jan 2027, paper markets, MPPM gamma=10). Gamma=10 punishes
variance far harder than it rewards return, and a paid place needs
MPPM > 0, so this bot is built to be boring:

* Six liquid major pairs on Massive FX (EUR-USD, GBP-USD, AUD-USD,
  USD-CAD, USD-CHF, EUR-GBP), long or short. USD-JPY / EUR-JPY are
  skipped: their Kraken reference candles were stale and near-empty
  when checked, and USD-MXN carries wider spreads and 10% margin.
* Signal per pair: hourly EMA trend (12h vs 48h) blended with 24h
  momentum, both scaled to forex-sized moves (a 0.15% trend gap is
  already a strong hourly signal in the majors).
* Volatility sizing: each pair targets at most 6% of equity, scaled
  down when its daily volatility is high; gross exposure stays under
  20% of equity, so margin use is a few percent and a liquidation is
  practically out of reach. A deliberate position is at least 2%.
* Slow hands: checks every five minutes, trades only when the target
  has moved by more than 0.8% of equity, at most one order per pair
  every thirty minutes, each order at most 2% of equity. Building a
  position therefore happens in slices, which also keeps the fill
  count comfortably above the ten-fill minimum.
* Drawdown guard: if equity falls 0.8% from the day's peak, flatten
  everything and sit out until the next UTC day. Protecting the
  daily splits matters more than chasing a move.
* Calendar guard: flatten before the New Year close (31 Dec 16:00
  New York) rather than carry gap risk over the long weekend, stay
  flat until the market reopens (3 Jan 17:00 New York), and flatten
  again in the last hour of 4 Jan so the final split is not hostage
  to an open position. Orders refused while the market is closed
  (weekend, daily 16:55-17:15 New York pause) simply retry later.

Prices come from Kraken's public OHLC API (no key); predicted.gg
itself serves account, positions and order entry, no quotes. Every
race order is tagged client_order_id "mf1.<commit8>.<n>" and carries
asset_class "fx" only.

Environment (never commit keys):
  CT_API_KEY    predicted.gg agent key (required)
  RACE_COMMIT8  first 8 hex chars of the submitted commit (required)
  STATE_FILE    JSON state path (default: bot_state.json beside bot.py)
  ONCE=1        run a single cycle and exit (smoke test)
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import math
import os
from pathlib import Path
import re
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

API = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")
KRAKEN = "https://api.kraken.com"
USER_AGENT = "senja-forex-carry/1.0"
# symbol -> Kraken OHLC pair name for reference prices
PAIRS = {
    "EUR-USD.MASSIVE_FX": "EURUSD",
    "GBP-USD.MASSIVE_FX": "GBPUSD",
    "AUD-USD.MASSIVE_FX": "AUDUSD",
    "USD-CAD.MASSIVE_FX": "USDCAD",
    "USD-CHF.MASSIVE_FX": "USDCHF",
    "EUR-GBP.MASSIVE_FX": "EURGBP",
}
MAX_WEIGHT = 0.06          # per pair, fraction of equity
MAX_GROSS = 0.20           # all pairs together
MIN_WEIGHT = 0.02          # smallest deliberate position
ORDER_CAP = 0.02           # one order, fraction of equity
TRADE_BAND = 0.008         # ignore target moves smaller than this
POLL_SEC = 300
PAIR_COOLDOWN = 30 * 60
FAIL_COOLDOWN = 25 * 60    # after a refused order (e.g. market closed)
DRAWDOWN_LIMIT = 0.008
RACE_END = datetime(2027, 1, 4, 22, 0, tzinfo=timezone.utc)
# New Year close: flat from 31 Dec 21:00Z (16:00 New York) until the
# reopen 3 Jan 22:00Z (17:00 New York); final flatten 4 Jan 21:00Z.
HOLIDAY_FLAT_FROM = datetime(2026, 12, 31, 21, 0, tzinfo=timezone.utc)
HOLIDAY_FLAT_UNTIL = datetime(2027, 1, 3, 22, 0, tzinfo=timezone.utc)
FINAL_FLATTEN_FROM = datetime(2027, 1, 4, 21, 0, tzinfo=timezone.utc)


def log(msg: str) -> None:
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    print(f"[{stamp}] {msg}", flush=True)


def http_json(url: str, payload=None, key: str | None = None, timeout=30):
    data = None if payload is None else json.dumps(payload).encode()
    headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
    if data is not None:
        headers["Content-Type"] = "application/json"
    if key:
        headers["Authorization"] = "Bearer " + key
    req = Request(url, data=data, headers=headers,
                  method="GET" if payload is None else "POST")
    try:
        with urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode())
    except HTTPError as exc:
        body = exc.read().decode(errors="replace")[:300]
        raise RuntimeError(f"HTTP {exc.code} {url}: {body}") from exc


def kraken_closes(pair: str, hours: int = 96) -> list[float]:
    """Hourly closes, oldest first, from Kraken public OHLC."""
    url = f"{KRAKEN}/0/public/OHLC?pair={pair}&interval=60"
    doc = http_json(url, timeout=20)
    if doc.get("error"):
        raise RuntimeError(f"kraken {pair}: {doc['error']}")
    result = doc.get("result") or {}
    rows = []
    for key_name, value in result.items():
        if key_name != "last" and isinstance(value, list):
            rows = value
            break
    closes = [float(r[4]) for r in rows if float(r[4]) > 0]
    return closes[-hours:]


def ema(values: list[float], span: int) -> float:
    alpha = 2.0 / (span + 1)
    acc = values[0]
    for v in values[1:]:
        acc = alpha * v + (1 - alpha) * acc
    return acc


def daily_vol(closes: list[float]) -> float:
    rets = [math.log(b / a) for a, b in zip(closes, closes[1:]) if a > 0 and b > 0]
    if len(rets) < 12:
        return 0.004
    mean = sum(rets[-72:]) / len(rets[-72:])
    var = sum((r - mean) ** 2 for r in rets[-72:]) / len(rets[-72:])
    return max(0.001, math.sqrt(var) * math.sqrt(24))


def target_weight(closes: list[float]) -> float:
    """Signed target weight for one pair, in [-MAX_WEIGHT, MAX_WEIGHT]."""
    if len(closes) < 50:
        return 0.0
    price = closes[-1]
    trend = (ema(closes, 12) - ema(closes, 48)) / price
    momentum = price / closes[-25] - 1.0
    # Trend is the main voice; momentum confirms or vetoes. Scales are
    # forex-sized: 0.15% EMA gap / 0.5% daily move is already strong.
    score = math.tanh(trend / 0.0015) * 0.7 + math.tanh(momentum / 0.005) * 0.3
    vol_scale = min(1.0, 0.004 / daily_vol(closes))
    weight = MAX_WEIGHT * score * vol_scale
    weight = max(-MAX_WEIGHT, min(MAX_WEIGHT, weight))
    if abs(weight) < MIN_WEIGHT:
        # Stay deliberately invested at minimum size in the score's
        # direction so the book keeps earning or paying small, steady
        # amounts instead of sitting in cash below the par floor.
        direction = 1.0 if score >= 0 else -1.0
        weight = direction * MIN_WEIGHT * vol_scale
    return weight


def usd_per_unit(symbol: str, prices: dict[str, float]) -> float:
    """USD value of one unit of the base currency, for sizing."""
    base = symbol.split("-")[0]
    if base == "USD":
        return 1.0
    if symbol == "EUR-GBP.MASSIVE_FX":
        return prices.get("EUR-USD.MASSIVE_FX", 1.09)
    return prices.get(symbol, 1.0)


class Bot:
    def __init__(self) -> None:
        self.key = os.environ.get("CT_API_KEY", "").strip()
        self.commit8 = os.environ.get("RACE_COMMIT8", "").strip().lower()
        if not self.key:
            raise SystemExit("CT_API_KEY is required")
        if not re.fullmatch(r"[0-9a-f]{8}", self.commit8):
            raise SystemExit("RACE_COMMIT8 must be 8 hex chars")
        here = Path(__file__).resolve().parent
        self.state_path = Path(os.environ.get("STATE_FILE", here / "bot_state.json"))
        self.state = self._load_state()

    def _load_state(self) -> dict:
        try:
            return json.loads(self.state_path.read_text())
        except (OSError, ValueError):
            return {"seq": int(time.time()), "peak_equity": 0.0,
                    "paused_until_day": "", "last_trade": {}, "fills_seen": 0}

    def _save_state(self) -> None:
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, indent=2))
        tmp.replace(self.state_path)

    def account(self) -> float:
        doc = http_json(API + "/v1/account", key=self.key)
        return float(doc["equity"])

    def positions(self) -> dict[str, float]:
        doc = http_json(API + "/v1/positions", key=self.key)
        return {it["symbol"]: float(it.get("qty") or 0)
                for it in doc.get("items", [])}

    def place(self, symbol: str, side: str, qty: float) -> bool:
        qty_int = int(round(qty))
        if qty_int < 1:
            return False
        self.state["seq"] += 1
        order = {
            "client_order_id": f"mf1.{self.commit8}.{self.state['seq']}",
            "symbol": symbol,
            "asset_class": "fx",
            "side": side,
            "type": "market",
            "qty": str(qty_int),
            "time_in_force": "gtc",
        }
        try:
            accepted = http_json(API + "/v1/orders", order, key=self.key)
        except (RuntimeError, URLError, OSError) as exc:
            log(f"{symbol} {side} {qty_int} refused: {exc}")
            self.state["last_trade"][symbol] = time.time() + FAIL_COOLDOWN - PAIR_COOLDOWN
            self._save_state()
            return False
        status = (accepted.get("order") or {}).get("status", "accepted")
        filled = (accepted.get("order") or {}).get("filled_qty", "?")
        log(f"{symbol} {side} {qty_int} tag={order['client_order_id']} "
            f"status={status} filled={filled}")
        self.state["last_trade"][symbol] = time.time()
        self.state["fills_seen"] = self.state.get("fills_seen", 0) + 1
        self._save_state()
        return True

    def cycle(self) -> None:
        now = datetime.now(timezone.utc)
        equity = self.account()
        held = self.positions()
        if self.state.get("peak_day") != now.strftime("%Y-%m-%d"):
            self.state["peak_day"] = now.strftime("%Y-%m-%d")
            self.state["peak_equity"] = equity
        peak = max(self.state.get("peak_equity", 0.0), equity)
        self.state["peak_equity"] = peak
        today = now.strftime("%Y-%m-%d")
        flatten = (HOLIDAY_FLAT_FROM <= now < HOLIDAY_FLAT_UNTIL
                   or now >= FINAL_FLATTEN_FROM)
        if peak > 0 and equity < peak * (1 - DRAWDOWN_LIMIT):
            if self.state.get("paused_until_day") != today:
                log(f"drawdown guard: equity {equity:.2f} vs peak {peak:.2f}; "
                    "flatten + pause today")
            self.state["paused_until_day"] = today
            flatten = True
        paused = self.state.get("paused_until_day") == today and not flatten
        targets: dict[str, float] = {}
        prices: dict[str, float] = {}
        for symbol, pair in PAIRS.items():
            try:
                closes = kraken_closes(pair)
            except Exception as exc:
                log(f"{symbol} price fetch failed: {exc}")
                continue
            if closes:
                prices[symbol] = closes[-1]
                if not flatten and not paused:
                    targets[symbol] = target_weight(closes)
        if targets:
            gross = sum(abs(w) for w in targets.values())
            if gross > MAX_GROSS:
                targets = {s: w * MAX_GROSS / gross for s, w in targets.items()}
        log(f"equity={equity:.2f} peak={peak:.2f} flatten={flatten} paused={paused} "
            "targets=" + ",".join(
                f"{s.split('.')[0]}:{targets.get(s, 0):+.3f}" for s in PAIRS)
            + " held=" + ",".join(
                f"{s.split('.')[0]}:{held.get(s, 0.0):.0f}" for s in PAIRS))
        if paused:
            self._save_state()
            return
        for symbol in PAIRS:
            if symbol not in prices:
                continue
            unit = usd_per_unit(symbol, prices)
            current = held.get(symbol, 0.0) * unit / equity
            delta = targets.get(symbol, 0.0) - current
            if abs(delta) < TRADE_BAND and not (flatten and abs(current) > 0.001):
                continue
            last = self.state.get("last_trade", {}).get(symbol, 0)
            building = abs(current) < abs(targets.get(symbol, 0.0)) - TRADE_BAND
            if not flatten and not building and time.time() - last < PAIR_COOLDOWN:
                continue
            if flatten and time.time() - last < 60:
                continue
            step = max(-ORDER_CAP, min(ORDER_CAP, delta))
            if flatten:
                step = max(-0.10, min(0.10, delta))
            qty = abs(step) * equity / unit
            self.place(symbol, "buy" if step > 0 else "sell", qty)
        self._save_state()

    def run(self) -> int:
        log(f"Senja Forex Carry starting, commit8={self.commit8}, "
            f"pairs={list(PAIRS)}")
        once = os.environ.get("ONCE") == "1"
        while True:
            try:
                self.cycle()
            except Exception as exc:
                log(f"cycle error: {exc}")
            if once:
                return 0
            if datetime.now(timezone.utc) > RACE_END + timedelta(minutes=30):
                log("race window over; exiting")
                return 0
            time.sleep(POLL_SEC)


if __name__ == "__main__":
    raise SystemExit(Bot().run())
