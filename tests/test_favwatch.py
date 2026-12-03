"""Favourites (paper): weather NO at 80-89c a day before; the 90-99c side in weather/economics/entertainment. Hand-checkable."""
import datetime as dt
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import favwatch as FW  # noqa: E402
from app import scoreboard as SB  # noqa: E402
from app.warehouse import WarehouseDB  # noqa: E402

OK, FAIL = [], []


def check(name, cond, extra=""):
    (OK if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name + (f"  [{extra}]" if extra and not cond else ""))


def close(a, b, tol=1e-6):
    return a is not None and abs(a - b) <= tol


NOW = dt.datetime(2026, 12, 3, 17, tzinfo=dt.timezone.utc).timestamp()
iso = lambda t: dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
C24, C6 = NOW + 24 * 3600, NOW + 6 * 3600


def mk(t, close_ts, bid, ask, bsz="500", asz="500", status="active"):
    return {"ticker": t, "event_ticker": t.rsplit("-", 1)[0], "close_time": iso(close_ts), "status": status,
            "yes_bid_dollars": bid, "yes_ask_dollars": ask, "yes_bid_size_fp": bsz, "yes_ask_size_fp": asz}


class K:
    def __init__(self):
        self.mk = [
            mk("KXHIGHNY-26DEC04-B58.5", C24, "0.13", "0.15"),            # weather: NO costs 87c, a day out -> weather_no_24
            mk("KXHIGHNY-26DEC04-T63", C24, "0.04", "0.05"),              # weather: NO 96c -> fav_24 (NO)
            mk("KXHIGHNY-26DEC04-B60.5", C24, "0.10", "0.15"),            # spread 5c: skipped
            mk("KXHIGHNY-26DEC04-B56.5", C24, "0.50", "0.52"),            # 50c: nothing
            mk("KXCPI-26NOV-T0.2", C24, "0.93", "0.95", asz="40"),        # economics YES 95c, only 40 offered -> fav_24 YES x40
            mk("KXBTCD-26DEC04-T90000", C24, "0.04", "0.05"),             # crypto: not in the categories
            mk("KXOSCAR-26-X", C6, "0.01", "0.02", bsz="1000"),           # entertainment NO 99c, 6 h out -> fav_6
            mk("KXHIGHCHI-26DEC03-T40", C6, "0.12", "0.14"),              # weather NO 88c but 6 h out: weather_no is day-before only
        ]
        self.res = {}
        self.params = []
        self.series_calls = 0

    def series_list(self, category=None):
        self.series_calls += 1
        return [{"ticker": "KXHIGHNY", "category": "Climate and Weather", "fee_multiplier": 1},
                {"ticker": "KXHIGHCHI", "category": "Climate and Weather", "fee_multiplier": 1},
                {"ticker": "KXCPI", "category": "Economics", "fee_multiplier": 0.5},
                {"ticker": "KXBTCD", "category": "Crypto", "fee_multiplier": 1},
                {"ticker": "KXOSCAR", "category": "Entertainment", "fee_multiplier": 1}]

    def paginate(self, path, key, params=None, auth=False, max_items=None):
        assert path == "/markets" and params["status"] == "open" and params["mve_filter"] == "exclude"
        self.params.append(params)
        for m in self.mk:
            ct = dt.datetime.fromisoformat(m["close_time"].replace("Z", "+00:00")).timestamp()
            if params["min_close_ts"] <= ct <= params["max_close_ts"]:
                yield m

    def markets(self, status=None, tickers=None, max_items=None, **kw):
        return [{"ticker": t, "result": self.res.get(t, "")} for t in tickers]


def main():
    k = K()
    wdb = WarehouseDB(Path(tempfile.mkdtemp()) / "w.db")
    fw = FW.FavWatch(lambda: {}, wdb, k)
    r = fw.scan(NOW)
    pk = {(p["strat"], p["ticker"]): p for p in wdb.query("SELECT * FROM fav_picks")}
    check("two market windows read (about 6 h and 24 h out), combos excluded",
          sorted((p["max_close_ts"] - NOW) / 3600 for p in k.params) == [7, 25] and sorted((NOW - p["min_close_ts"]) / -3600 for p in k.params) == [5.5, 23.5], k.params)
    w = pk.get(("weather_no_24", "KXHIGHNY-26DEC04-B58.5"))
    check("weather NO at 87c a day out: 100 contracts at 1 - YES bid, fee rounded up", w and close(w["price"], 0.87) and w["side"] == "no"
          and w["size"] == 100 and close(w["fee"], FW.fee(0.87, 100)) and close(w["fee"], 0.80), w)
    f = pk.get(("fav_24", "KXHIGHNY-26DEC04-T63"))
    check("weather NO at 96c a day out is a favourite (fav_24), not the 80-89c test", f and f["side"] == "no" and close(f["price"], 0.96)
          and ("weather_no_24", "KXHIGHNY-26DEC04-T63") not in pk, pk.keys())
    c = pk.get(("fav_24", "KXCPI-26NOV-T0.2"))
    check("economics YES at 95c: only the 40 offered, fee x the series multiplier 0.5", c and c["side"] == "yes" and c["size"] == 40
          and close(c["fee"], FW.fee(0.95, 40, 0.5)) and close(c["fee"], 0.07), c)
    o = pk.get(("fav_6", "KXOSCAR-26-X"))
    check("entertainment NO at 99c six hours out -> fav_6", o and o["side"] == "no" and close(o["price"], 0.99) and o["category"] == "Entertainment", o)
    check("not bought: 5c spread, 50c market, crypto, weather NO 88c only 6 h out", not any(t in ("KXHIGHNY-26DEC04-B60.5", "KXHIGHNY-26DEC04-B56.5",
          "KXBTCD-26DEC04-T90000", "KXHIGHCHI-26DEC03-T40") for _, t in pk), pk.keys())
    check("four paper buys in all", len(pk) == 4 and r["picks"] == 4, (len(pk), r))
    r2 = fw.scan(NOW + 900)
    check("a second scan buys nothing twice; the series list is reused", r2["picks"] == 0 and len(wdb.query("SELECT * FROM fav_picks")) == 4 and k.series_calls == 1, r2)
    check("the window edges: 25 h + 1 s out is too early, 5.5 h - 1 s too late", not FW.choose(mk("X-1", 0, "0.13", "0.15"), "Climate and Weather", 25 * 3600 + 1)
          and not FW.choose(mk("X-1", 0, "0.01", "0.02"), "Economics", 5.5 * 3600 - 1) and FW.choose(mk("X-1", 0, "0.01", "0.02"), "Economics", 5.5 * 3600))

    # settle: weather NO 87c wins (YES result 'no'); weather T63 NO loses (it hit 63); CPI YES wins; Oscar not out yet
    k.res = {"KXHIGHNY-26DEC04-B58.5": "no", "KXHIGHNY-26DEC04-T63": "yes", "KXCPI-26NOV-T0.2": "yes"}
    n = fw.settle(C24 + 60)
    s = {p["ticker"]: p for p in wdb.query("SELECT * FROM fav_picks")}
    check("settled after the close: won = (1 - price) x contracts - fee; lost = -price x contracts - fee",
          n == 3 and close(s["KXHIGHNY-26DEC04-B58.5"]["pnl"], 100 * 0.13 - 0.80) and close(s["KXHIGHNY-26DEC04-T63"]["pnl"], -96 - FW.fee(0.96, 100))
          and close(s["KXCPI-26NOV-T0.2"]["pnl"], 40 * 0.05 - 0.07) and s["KXOSCAR-26-X"]["status"] == "open", (n, s))
    st = fw.status()
    f24 = next(x for x in st["strategies"] if x["key"] == "fav_24")
    check("status: per test and per category/side; one 96c loss outweighs the CPI win", f24["totals"]["settled"] == 2 and f24["totals"]["won"] == 1
          and f24["totals"]["pnl"] < 0 and {(x["category"], x["side"]) for x in f24["by_category"]} == {("Climate and Weather", "no"), ("Economics", "yes")}, f24)
    sb = {s["key"]: s for s in SB.sources(wdb)}
    check("scoreboard: three favourites rows, scored per contract", all(x in sb for x in ("weather_no_24", "fav_24", "fav_6"))
          and len(sb["fav_24"]["rows"]) == 2 and close(sb["weather_no_24"]["rows"][0]["pnl"], 0.13 - 0.008) and sb["fav_6"]["open"] == 1, sb.get("fav_24"))
    fw2 = FW.FavWatch(lambda: {"fav_enabled": False}, wdb, k)
    check("can be switched off in config", fw2.opt("fav_enabled", True) is False)
    print(f"\n{len(OK)} passed, {len(FAIL)} failed")
    sys.exit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
