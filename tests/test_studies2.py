"""Backtests of 3 Dec 2026: TSA nowcast, CPI vs the Cleveland Fed nowcast, mention base rates, sportsbook consensus.
Hand-checkable synthetic data; no network."""
import datetime as dt
import json
import sqlite3
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import studies as ST  # noqa: E402
from app import studies2 as S2  # noqa: E402
from app.warehouse import WarehouseDB  # noqa: E402

OK, FAIL = [], []


def check(name, cond, extra=""):
    (OK if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name + (f"  [{extra}]" if extra and not cond else ""))


def close(a, b, tol=1e-6):
    return a is not None and abs(a - b) <= tol


def ts(d, h=0):
    return dt.datetime(d.year, d.month, d.day, h, tzinfo=dt.timezone.utc).timestamp()


def fresh():
    tmp = Path(tempfile.mkdtemp())
    wdb = WarehouseDB(tmp / "w.db")
    conn = sqlite3.connect(str(tmp / "w.db"))
    conn.row_factory = sqlite3.Row
    return wdb, conn


def mk(wdb, ticker, ev, ser, cat, result, close_ts, st="greater", floor=None, cap=None, raw=None, sub=None):
    wdb.execute("INSERT INTO wh_markets(ticker, event_ticker, series_ticker, category, sub_title, status, close_ts, result, strike_type, floor_strike, cap_strike, raw, complete) "
                "VALUES(?,?,?,?,?, 'finalized', ?,?,?,?,?,?, 1)", (ticker, ev, ser, cat, sub, close_ts, result, st, floor, cap, json.dumps(raw or {})))


def candle(wdb, ticker, end_ts, bid, ask):
    wdb.execute("INSERT INTO wh_candles(ticker, period, end_ts, bid_c, ask_c) VALUES(?, 60, ?, ?, ?)", (ticker, int(end_ts), bid, ask))


def tsa_test():
    wdb, conn = fresh()
    # 3 years of flat traffic: every day 2.0M, so a year earlier is always 2.0M; one week runs 10% hot
    daily = {}
    d = dt.date(2023, 1, 2)
    while d <= dt.date(2026, 3, 1):
        daily[d] = 2_000_000
        d += dt.timedelta(1)
    hot_mon = dt.date(2026, 2, 16)
    for i in range(7):
        daily[hot_mon + dt.timedelta(i)] = 2_200_000
    daily[dt.date(2025, 6, 2)] = 2_100_000             # some noise so the forecast error is not zero
    daily[dt.date(2025, 7, 9)] = 1_900_000
    check("forecast with 3 hot days known: the hot ratio carries into the rest of the week (2.2M)",
          close(S2.tsa_forecast(daily, hot_mon, 3), 2_200_000, 1))
    ev = "KXTSAW-26FEB22"
    mk(wdb, "KXTSAW-26FEB22-T2.1", ev, "KXTSAW", "Economics", "yes", ts(dt.date(2026, 2, 23), 15), floor=2_100_000)
    # Thursday 11 a.m. ET (3 days known): the market still asks 50c for 'above 2.1M' -> forecast ~100% -> buy YES
    candle(wdb, "KXTSAW-26FEB22-T2.1", ts(dt.date(2026, 2, 19), 16), 0.48, 0.50)
    r = S2.tsa(conn, {}, daily=daily)
    row = {x["key"]: x for x in r["rows"]}
    check("TSA: YES bought at the 50c ask with 3 days known, won: +50c less the fee",
          row["3 days known"]["buys"] == 1 and close(row["3 days known"]["all"]["ret_c"], 100 * (0.5 - 0.07 * 0.25), 0.01), row["3 days known"])
    check("TSA: no quote stored at the other decision times -> nothing else bought", row["all"]["buys"] == 1, row["all"])
    check("TSA: tsa.gov rows parsed from the page's table", S2.TSA_ROW.findall("<td>12/2/2026</td> <td>2,060,916</td>") == [("12", "2", "2026", "2,060,916")])


def cpi_test():
    wdb, conn = fresh()
    raw = [{"chart": {"subcaption": f"2026-{m}"}, "categories": [{"category": [{"label": f"{m:02d}/10"}, {"label": f"{m:02d}/25"}, {"label": "PCE", "vline": "true"}]}],
            "dataset": [{"seriesname": "CPI Inflation", "data": [{"value": "0.20"}, {"value": "0.31"}, {"value": ""}]}]} for m in range(1, 9)]
    now = S2.cf_nowcasts(raw=raw)
    check("Cleveland Fed archive parsed: month, date, value; the vertical marker skipped",
          now[(2026, 3, "cpi")] == [(dt.date(2026, 3, 10), 0.20), (dt.date(2026, 3, 25), 0.31)])
    # 8 months: printed 0.3 every month except one; release on the 28th
    for m in range(1, 9):
        mon = "JAN FEB MAR APR MAY JUN JUL AUG".split()[m - 1]
        ev = f"KXCPI-26{mon}"
        printed = 0.3 if m != 4 else 0.4
        rel = ts(dt.date(2026, m, 28), 13)
        mk(wdb, f"{ev}-T0.2", ev, "KXCPI", "Economics", "yes", rel, floor=0.2, raw={"expiration_value": str(printed)})
        mk(wdb, f"{ev}-T0.3", ev, "KXCPI", "Economics", "yes" if printed > 0.3 else "no", rel, floor=0.3, raw={"expiration_value": str(printed)})
    # August, 1 day before: nowcast 0.31, sd small -> P(print > 0.2) ~ 1; the market asks 60c -> buy YES
    candle(wdb, "KXCPI-26AUG-T0.2", ts(dt.date(2026, 8, 27), 13), 0.58, 0.60)
    r = S2.cpi(conn, {}, nowcasts=now)
    row = {x["key"]: x for x in r["rows"]}
    check("CPI: 'above 0.2%' bought at 60c a day before the release, won", row["1 days before"]["buys"] == 1
          and close(row["1 days before"]["all"]["ret_c"], 100 * (0.4 - 0.07 * 0.24), 0.01), row["1 days before"])
    check("CPI: the nowcast miss is measured from Kalshi's own printed value", r["nowcast_miss_pp"]["cpi"]["n"] == 8
          and close(r["nowcast_miss_pp"]["cpi"]["mean"], (7 * -0.01 + 0.09) / 8, 1e-3), r["nowcast_miss_pp"])


def mention_test():
    wdb, conn = fresh()
    t0 = ts(dt.date(2026, 9, 1), 18)
    # 'tariff' said in 4 of 4 earlier press conferences; in the 5th it is offered at 40c a day before -> buy YES
    for i in range(5):
        ev = f"KXMENTION-26SEP{i + 1:02d}"
        mk(wdb, f"{ev}-TARIFF", ev, "KXMENTION", "Mentions", "yes", t0 + i * 86400 * 7, raw={"custom_strike": {"Word": "Tariff"}})
    candle(wdb, "KXMENTION-26SEP05-TARIFF", t0 + 4 * 86400 * 7 - 24 * 3600, 0.38, 0.40)
    candle(wdb, "KXMENTION-26SEP02-TARIFF", t0 + 1 * 86400 * 7 - 24 * 3600, 0.38, 0.40)     # too early: only 1 prior event
    r = S2.mentionbase(conn, {})
    row = {x["key"]: x for x in r["rows"]}
    check("mentions: base rate (4+1)/(4+2) = 83% vs a 40c ask -> YES bought once, won; the 2nd event (1 prior) skipped",
          row["24 h before"]["buys"] == 1 and close(row["24 h before"]["avg_model_c"], 83.3, 0.1) and row["all"]["buys"] == 1, row)


def fvcal_test():
    from app.fairvalue import SCHEMA as FVS
    wdb, conn = fresh()
    wdb.conn.executescript(FVS)
    start = ts(dt.date(2026, 11, 20), 0)
    for i, (fair, ask, res) in enumerate(((0.60, 0.50, "yes"), (0.55, 0.54, "no"), (0.70, 0.62, "yes"))):
        t = f"KXNBAGAME-26NOV20G{i}-AAA"
        mk(wdb, t, f"KXNBAGAME-26NOV20G{i}", "KXNBAGAME", "Sports", res, start + 3 * 3600)
        wdb.execute("INSERT INTO fv_board2(ticker, side, sport, event_id, fair, bid, ask, books, ts, commence_ts) VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (t, "yes", "basketball_nba", f"g{i}", fair, ask - 0.01, ask, 8, start - 3600, start))
    r = S2.fvcal(conn, {})
    rows = {x["min_edge_c"]: x for x in r["rows"]}
    e = lambda f, a: f - a - 0.07 * a * (1 - a)
    check("sports: the games whose books' fair value beat the ask by 4c+ after the fee are scored (2 of 3)",
          rows[4]["buys"] == sum(1 for f, a in ((0.60, 0.50), (0.55, 0.54), (0.70, 0.62)) if e(f, a) >= 0.04) == 2 and rows[0]["buys"] == 2, rows)
    check("sports: calibration table by fair-value band", r["games"] == 3 and r["calibration"], r)


def sides_category_test():
    wdb, conn = fresh()
    C = 1_790_000_000.0
    wdb.execute("INSERT INTO wh_series VALUES('W', 'Climate and Weather', 'W', 'quadratic', 1.0, 'daily', '{}', 0)")
    for i in range(40):
        t, ev = f"W-E{i}-A", f"W-E{i}"
        wdb.execute("INSERT INTO wh_markets(ticker, event_ticker, series_ticker, category, status, close_ts, result, complete) "
                    "VALUES(?,?, 'W', 'Climate and Weather', 'finalized', ?, 'no', 1)", (t, ev, C + i * 86400))
        candle(wdb, t, C + i * 86400 - 24 * 3600, 0.04, 0.05)
    r = ST.sides(conn, {"series": ["W"]})
    bc = [x for x in r["by_category"] if x["category"] == "Climate and Weather" and x["hours_before"] == 24 and x["side"] == "yes"]
    check("sides by category: long-shot YES at 5c that never hit is scored per category (40 events, -5c less fee)",
          bc and bc[0]["all"]["events"] == 40 and close(bc[0]["all"]["ret_c"], -100 * (0.05 + 0.07 * 0.05 * 0.95), 0.01), bc)


def main():
    tsa_test()
    cpi_test()
    mention_test()
    fvcal_test()
    sides_category_test()
    check("the four new studies are run only when asked for", all(k in ST.EXTRA and k in ST.RUN for k in ("tsa", "cpi", "mentionbase", "fvcal")))
    print(f"\n{len(OK)} passed, {len(FAIL)} failed")
    sys.exit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
