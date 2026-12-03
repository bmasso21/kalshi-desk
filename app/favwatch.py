"""Favourites, paper test: buy the side the market already favours, a set time before the close, and hold it.

Where this comes from: the 'sides' study by category (3 Dec 2026, 258,055 settled markets, real two-sided quotes with a
spread of 3c or less, hours counted back from the end of the event, taker fee included):
  * weather NO at 80-89c, 24 h before the close: 2,022 buys over 1,694 events, +1.7c a contract, t 2.44, positive in
    both halves (t 1.1 and 2.2) - the only large result that held in both halves;
  * the side priced 90-99c ("favourites"): Entertainment YES +2.0c (66 buys, 24 h) and +1.8c (39, 6 h), Economics YES
    +3.2c (39, 24 h), Economics NO +1.7c (136, 6 h), Entertainment NO +1.0c (248, 24 h), weather YES +0.6c (1,088, 6 h),
    weather NO +0.1c (11,544, 24 h). Small samples with no losses: one 95c loss wipes out about 30 wins, so only a
    forward test says whether the rare loss eats the small gains.
Long shots (YES at 1-9c) lost money in every category, which is the other face of the same pattern.

Every 15 minutes: Kalshi's open markets closing 5.5-7 h and 23.5-25 h from now are read (two calls plus pages), each
market's category comes from its series. A market is bought ONCE per strategy, on paper, at the real ask, when:
  weather_no_24  Climate and Weather, NO ask 80-89c, 23.5-25 h before the close
  fav_24         Climate and Weather / Economics / Entertainment, either side's ask 90-99c, 23.5-25 h before the close
  fav_6          the same, 5.5-7 h before the close
and the YES spread is 3c or less (as in the backtest). Up to 100 contracts (what the ask offers, if less); taker fee x
the series' fee multiplier, rounded up to the cent on the order. Held to Kalshi's result, scored per contract.
The close used is the market's own close; in these categories the markets of one event close together.
Read-only public data. Places no orders."""
from __future__ import annotations

import datetime as dt
import math
import threading
import time

from .sports import ensure_schema

TAKER = 0.07
SIZE = 100
EVERY = 900
MAX_SPREAD = 0.03
SERIES_EVERY = 12 * 3600
CATS3 = ("Climate and Weather", "Economics", "Entertainment")
STRATS = {
    "weather_no_24": {"name": "Weather: NO at 80-89c, a day before", "hours": 24, "cats": ("Climate and Weather",), "sides": ("no",), "lo": 0.80, "hi": 0.89},
    "fav_24": {"name": "Favourites 90-99c, a day before", "hours": 24, "cats": CATS3, "sides": ("yes", "no"), "lo": 0.90, "hi": 0.99},
    "fav_6": {"name": "Favourites 90-99c, 6 hours before", "hours": 6, "cats": CATS3, "sides": ("yes", "no"), "lo": 0.90, "hi": 0.99},
}
WIN_BEFORE, WIN_AFTER = 1800, 3600          # a market qualifies from (hours + 1) h to (hours - 0.5) h before its close

SCHEMA = """
CREATE TABLE IF NOT EXISTS fav_picks (id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, strat TEXT, ticker TEXT, event TEXT, series TEXT,
    category TEXT, side TEXT, price REAL, yes_bid REAL, yes_ask REAL, size REAL, offered REAL, fee REAL, close_ts REAL,
    status TEXT DEFAULT 'open', result TEXT, pnl REAL, settled_ts REAL, UNIQUE(strat, ticker));
"""


def fnum(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _ts(s):
    try:
        return dt.datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp() if s else None
    except ValueError:
        return None


def fee(price: float, n: float, mult: float = 1.0) -> float:
    """Taker fee on one order: 7% x multiplier x contracts x P x (1-P), rounded UP to the cent."""
    return math.ceil(round(TAKER * mult * n * price * (1 - price) * 100, 6)) / 100


def choose(m: dict, cat: str, hours_left: float) -> list[tuple[str, str, float, float | None]]:
    """[(strategy, side, ask, contracts offered)] that this market qualifies for right now."""
    yb, ya = fnum(m.get("yes_bid_dollars")), fnum(m.get("yes_ask_dollars"))
    if yb is None or ya is None or not (0 < yb < ya < 1) or ya - yb > MAX_SPREAD + 1e-9:
        return []
    asks = {"yes": (round(ya, 4), fnum(m.get("yes_ask_size_fp"))), "no": (round(1 - yb, 4), fnum(m.get("yes_bid_size_fp")))}
    out = []
    for k, s in STRATS.items():
        if cat not in s["cats"] or not (s["hours"] * 3600 - WIN_BEFORE <= hours_left <= s["hours"] * 3600 + WIN_AFTER):
            continue
        for side in s["sides"]:
            p, sz = asks[side]
            if s["lo"] - 1e-9 <= p <= s["hi"] + 1e-9:
                out.append((k, side, p, sz))
    return out


class FavWatch:
    def __init__(self, cfg_getter, wdb, kalshi_client):
        self._cfg = cfg_getter
        self.db = wdb
        self.k = kalshi_client                 # public production market data only
        ensure_schema(wdb, SCHEMA)
        self._stop = threading.Event()
        self._series: dict = {}                # series ticker -> (category, fee multiplier)
        self._series_ts = 0.0
        self.state = {"running": False, "last": None, "error": None, "note": ""}

    def opt(self, k, default):
        v = (self._cfg() or {}).get(k)
        return default if v in (None, "") else v

    def series_info(self, now: float) -> dict:
        if not self._series or now - self._series_ts > SERIES_EVERY:
            info = {}
            for s in self.k.series_list():
                mult = fnum(s.get("fee_multiplier"))
                info[s.get("ticker")] = (s.get("category") or "", mult if mult is not None else 1.0)
            if info:
                self._series, self._series_ts = info, now
        return self._series

    def window(self, now: float, hours: float) -> list[dict]:
        return list(self.k.paginate("/markets", "markets", {"status": "open", "mve_filter": "exclude", "limit": 1000,
                                                             "min_close_ts": int(now + hours * 3600 - WIN_BEFORE),
                                                             "max_close_ts": int(now + hours * 3600 + WIN_AFTER)}, max_items=30000))

    def scan(self, now: float | None = None) -> dict:
        now = now or time.time()
        info = self.series_info(now)
        seen = picks = 0
        for hours in sorted({s["hours"] for s in STRATS.values()}):
            for m in self.window(now, hours):
                ct = _ts(m.get("close_time"))
                ser = (m.get("event_ticker") or m.get("ticker") or "").split("-")[0]
                cat, mult = info.get(ser, ("", 1.0))
                if not ct or cat not in CATS3 or (m.get("status") or "active") not in ("active", "open"):
                    continue
                seen += 1
                for strat, side, p, sz in choose(m, cat, ct - now):
                    size = SIZE if sz is None or sz >= SIZE else float(int(sz))
                    if size < 1:
                        continue
                    yb, ya = fnum(m.get("yes_bid_dollars")), fnum(m.get("yes_ask_dollars"))
                    cur = self.db.execute("INSERT OR IGNORE INTO fav_picks(ts, strat, ticker, event, series, category, side, price, yes_bid, yes_ask, size, offered, fee, close_ts) "
                                          "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                          (now, strat, m["ticker"], m.get("event_ticker"), ser, cat, side, p, yb, ya, size, sz, fee(p, size, mult), ct))
                    picks += 1 if cur is not None and cur.rowcount and cur.rowcount > 0 else 0
        n = self.settle(now)
        self.state.update(last=now, error=None, note=f"{seen} markets in the windows, {picks} new paper buy(s), {n} settled")
        return {"seen": seen, "picks": picks, "settled": n}

    def settle(self, now: float) -> int:
        rows = self.db.query("SELECT id, ticker, side, price, size, fee FROM fav_picks WHERE status='open' AND close_ts < ?", (now,))
        if not rows:
            return 0
        tick = sorted({r["ticker"] for r in rows})
        res = {}
        for i in range(0, len(tick), 100):
            for m in self.k.markets(status=None, tickers=tick[i:i + 100], max_items=200):
                res[m.get("ticker")] = (m.get("result") or "").lower()
        n = 0
        for r in rows:
            x = res.get(r["ticker"])
            if x in ("yes", "no"):
                pnl = r["size"] * ((1.0 if x == r["side"] else 0.0) - r["price"]) - r["fee"]
                self.db.execute("UPDATE fav_picks SET status='settled', result=?, pnl=?, settled_ts=? WHERE id=?", (x, round(pnl, 6), now, r["id"]))
                n += 1
        return n

    def loop(self):
        self._stop.wait(600)
        while not self._stop.is_set():
            if self.opt("fav_enabled", True):
                try:
                    self.state["running"] = True
                    self.scan()
                except Exception as e:
                    self.state["error"] = str(e)[:300]
                finally:
                    self.state["running"] = False
            self._stop.wait(EVERY)

    def start(self):
        threading.Thread(target=self.loop, daemon=True, name="favwatch").start()

    def stop(self):
        self._stop.set()

    def status(self) -> dict:
        rows = self.db.query("SELECT * FROM fav_picks")

        def tot(rs):
            st = [r for r in rs if r["status"] == "settled"]
            cost = sum(r["price"] * r["size"] + r["fee"] for r in st)
            pnl = sum(r["pnl"] for r in st)
            return {"settled": len(st), "won": sum(1 for r in st if r["pnl"] > 0), "lost": sum(1 for r in st if r["pnl"] <= 0),
                    "pnl": round(pnl, 2), "return_pct": round(100 * pnl / cost, 2) if cost else None,
                    "open": sum(1 for r in rs if r["status"] == "open"),
                    "avg_price_c": round(100 * sum(r["price"] for r in rs) / len(rs), 1) if rs else None}
        strats = []
        for k, s in STRATS.items():
            rs = [r for r in rows if r["strat"] == k]
            cats = sorted({(r["category"], r["side"]) for r in rs})
            strats.append({"key": k, "name": s["name"], "rule": {"hours": s["hours"], "categories": list(s["cats"]), "sides": list(s["sides"]),
                                                                    "price_c": [int(round(s["lo"] * 100)), int(round(s["hi"] * 100))]},
                           "totals": tot(rs),
                           "by_category": [{"category": c, "side": sd, **tot([r for r in rs if r["category"] == c and r["side"] == sd])} for c, sd in cats]})
        return {"state": self.state, "strategies": strats,
                "picks": self.db.query("SELECT * FROM fav_picks ORDER BY ts DESC LIMIT 150")}
