"""Backtests added 3 Dec 2026 (Brian: "test 1-6"). All read-only; every price is a real stored 60-minute candle quote
(the bid and ask at the time), every buy pays the ask plus Kalshi's taker fee, and results are held to Kalshi's result.
t is clustered by event; 'first/second half' splits the history in time so one hot streak cannot carry a result.

  tsa         TSA weekly check-ins (KXTSAW / TSAW): the week's average is partly known before the market closes.
  cpi         Monthly CPI (KXCPI / KXCPICORE / CPI / CPICORE) against the Cleveland Fed's daily nowcast.
  mentionbase "Will X say Y" markets against how often the same phrase came up in the same series before.
  fvcal       Kalshi game prices against the sportsbook consensus the sports tracker recorded before each game.
(The category breakdown of the over/under study is in studies.sides; the day-ahead weather forecast was the original
 weather model, tested 13 Nov: the market beat it at every horizon.)"""
from __future__ import annotations

import datetime as dt
import json
import math
import re

TAKER = 0.07
MIN_EDGE = 0.05
MAX_SPREAD = 0.10
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"}
MON = {m: i + 1 for i, m in enumerate("JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC".split())}


def phi(x: float) -> float:
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def _stat(groups: dict) -> dict:
    from .studies import _stat as s
    return s(groups)


def quote_at(conn, ticker: str, t: float, max_age: float = 3 * 3600):
    """(bid, ask) of the latest stored 60-minute candle ending at or before t (and not older than max_age)."""
    r = conn.execute("SELECT bid_c, ask_c FROM wh_candles WHERE ticker=? AND period=60 AND end_ts<=? AND end_ts>=? ORDER BY end_ts DESC LIMIT 1",
                     (ticker, t, t - max_age)).fetchone()
    if not r or r["bid_c"] is None or r["ask_c"] is None or not (0 < r["bid_c"] < r["ask_c"] < 1) or r["ask_c"] - r["bid_c"] > MAX_SPREAD + 1e-9:
        return None
    return r["bid_c"], r["ask_c"]


class Book:
    """Collects paper buys: one per (market, side, decision point), scored per event, split into halves by time."""

    def __init__(self):
        self.g, self.meta = {}, {}

    def take(self, key, ev, ts, mid, p_yes, bid, ask, result, mult=1.0):
        out = None
        for side, fair, price, won in (("yes", p_yes, ask, result == "yes"), ("no", 1 - p_yes, 1 - bid, result == "no")):
            fee = TAKER * mult * price * (1 - price)
            if fair - price - fee >= MIN_EDGE:
                ret = (1.0 if won else 0.0) - price - fee
                for k in (key, "all"):
                    for h in ("all", 0 if ts < mid else 1):
                        e = self.g.setdefault((k, h), {}).setdefault(ev, [0.0, 0.0])
                        e[0] += 1
                        e[1] += ret
                    m = self.meta.setdefault(k, [0, 0, 0.0, 0.0])
                    m[0] += 1
                    m[1] += won
                    m[2] += price
                    m[3] += fair
                out = side
        return out

    def rows(self, keys) -> list:
        out = []
        for k in list(keys) + ["all"]:
            m = self.meta.get(k)
            if not m:
                out.append({"key": k, "buys": 0})
                continue
            out.append({"key": k, "buys": m[0], "win_pct": round(100 * m[1] / m[0], 1), "avg_price_c": round(100 * m[2] / m[0], 1),
                        "avg_model_c": round(100 * m[3] / m[0], 1), "all": _stat(self.g.get((k, "all"), {})),
                        "first_half": _stat(self.g.get((k, 0), {})), "second_half": _stat(self.g.get((k, 1), {}))})
        return out


def p_market(strike_type, floor, cap, prob_above) -> float | None:
    """P(YES) of a greater/less/between market from a function prob_above(x) = P(value > x)."""
    if strike_type == "greater" and floor is not None:
        return prob_above(floor)
    if strike_type == "less" and cap is not None:
        return 1 - prob_above(cap)
    if strike_type == "between" and floor is not None and cap is not None:
        return max(0.0, prob_above(floor) - prob_above(cap))
    return None


def _fee_mult(conn, series: str) -> float:
    r = conn.execute("SELECT fee_multiplier FROM wh_series WHERE series_ticker=?", (series,)).fetchone()
    return (r["fee_multiplier"] if r and r["fee_multiplier"] is not None else 1.0)


# ------------------------------------------------------------------------------------------------------------ TSA --
TSA_URL = "https://www.tsa.gov/travel/passenger-volumes"
TSA_ROW = re.compile(r"(\d{1,2})/(\d{1,2})/(\d{4})\s*</td>\s*<td[^>]*>\s*([\d,]+)")
TSA_SERIES = ("KXTSAW", "TSAW")


def tsa_daily(session=None) -> dict:
    """{date: travelers screened} from tsa.gov (current year page + yearly archive pages)."""
    import requests
    http = session or requests
    out = {}
    today = dt.date.today()
    for url in [TSA_URL] + [f"{TSA_URL}/{y}" for y in range(today.year - 1, today.year - 4, -1)]:
        r = http.get(url, headers=UA, timeout=30)
        r.raise_for_status()
        for mo, d, y, n in TSA_ROW.findall(r.text):
            try:
                out[dt.date(int(y), int(mo), int(d))] = int(n.replace(",", ""))
            except ValueError:
                pass
    return out


def week_end(event_ticker: str) -> dt.date | None:
    m = re.search(r"-(\d{2})([A-Z]{3})(\d{2})$", event_ticker or "")
    if not m or m.group(2) not in MON:
        return None
    return dt.date(2000 + int(m.group(1)), MON[m.group(2)], int(m.group(3)))


def tsa_forecast(daily: dict, monday: dt.date, k: int) -> float | None:
    """Forecast of the Mon-Sun average with the first k days known; unknown days = same weekday 52 weeks earlier
    x (this week's known days / the same days a year earlier); with k = 0, the ratio of the 7 days before Monday."""
    days = [monday + dt.timedelta(i) for i in range(7)]
    ly = {d: daily.get(d - dt.timedelta(364)) for d in days}
    if any(v is None for v in ly.values()):
        return None
    known = days[:k]
    if any(d not in daily for d in known):
        return None
    if k:
        ratio = sum(daily[d] for d in known) / sum(ly[d] for d in known)
    else:
        prev = [monday - dt.timedelta(i) for i in range(1, 8)]
        if any(d not in daily or (d - dt.timedelta(364)) not in daily for d in prev):
            return None
        ratio = sum(daily[d] for d in prev) / sum(daily[d - dt.timedelta(364)] for d in prev)
    return (sum(daily[d] for d in known) + ratio * sum(ly[d] for d in days[k:])) / 7


def tsa(conn, flt: dict | None = None, daily: dict | None = None) -> dict:
    flt = flt or {}
    try:
        daily = daily if daily is not None else tsa_daily()
    except Exception as e:
        return {"markets": 0, "note": f"could not read tsa.gov: {str(e)[:200]}"}
    if not daily:
        return {"markets": 0, "note": "tsa.gov returned no daily numbers"}
    series = flt.get("series") or list(TSA_SERIES)
    mks = conn.execute(f"SELECT ticker, event_ticker, series_ticker, result, strike_type, floor_strike, cap_strike, close_ts FROM wh_markets "
                       f"WHERE series_ticker IN ({','.join('?' * len(series))}) AND result IN ('yes','no')", series).fetchall()
    if not mks:
        return {"markets": 0, "note": "no settled TSA weekly markets stored yet (the collector was told to fetch them on 3 Dec)"}
    weeks = sorted({we for we in (week_end(m["event_ticker"]) for m in mks) if we})
    # forecast error by days known, from TSA's own history only (weeks before each event's week, no look-ahead)
    errs = {k: [] for k in range(7)}
    first = min(daily)
    w0 = first + dt.timedelta((7 - first.weekday()) % 7) + dt.timedelta(371)
    actual = lambda mon: (sum(daily[mon + dt.timedelta(i)] for i in range(7)) / 7) if all((mon + dt.timedelta(i)) in daily for i in range(7)) else None
    mon = w0
    hist = []
    while mon + dt.timedelta(6) < max(daily):
        a = actual(mon)
        if a:
            hist.append((mon, {k: (tsa_forecast(daily, mon, k), a) for k in range(7)}))
        mon += dt.timedelta(7)

    def sd_before(mon, k):
        e = [(f - a) / a for m0, row in hist if m0 < mon for f, a in [row[k]] if f is not None]
        return (math.sqrt(sum(x * x for x in e) / len(e)), len(e)) if len(e) >= 20 else (None, len(e))
    span = [m["close_ts"] for m in mks if m["close_ts"]]
    mid = (min(span) + max(span)) / 2
    book = Book()
    used = 0
    for m in mks:
        we = week_end(m["event_ticker"])
        if not we:
            continue
        monday = we - dt.timedelta(6)
        for k in range(7):
            f = tsa_forecast(daily, monday, k)
            sd_rel, n_hist = sd_before(monday, k)
            if f is None or sd_rel is None:
                continue
            d = monday + dt.timedelta(k)
            t = dt.datetime(d.year, d.month, d.day, 16, tzinfo=dt.timezone.utc).timestamp()       # 11 a.m. Eastern
            if m["close_ts"] and t >= m["close_ts"]:
                continue
            q = quote_at(conn, m["ticker"], t)
            if not q:
                continue
            sd = sd_rel * f
            p = p_market(m["strike_type"], m["floor_strike"], m["cap_strike"], lambda x: 1 - phi((x - f) / sd))
            if p is None:
                continue
            used += 1
            book.take(f"{k} days known", m["event_ticker"], m["close_ts"] or t, mid, p, q[0], q[1], m["result"], _fee_mult(conn, m["series_ticker"]))
    acc = {f"{k} days known": round(100 * sd_before(dt.date(2100, 1, 1), k)[0], 2) if sd_before(dt.date(2100, 1, 1), k)[0] else None for k in range(7)}
    return {"markets": len(mks), "weeks": len(weeks), "tsa_days": len(daily), "quotes_priced": used,
            "forecast_error_pct_by_days_known": acc, "rule": f"buy a side priced {int(MIN_EDGE * 100)}c+ under the forecast after the fee, at 11 a.m. ET",
            "rows": book.rows([f"{k} days known" for k in range(7)])}


# ------------------------------------------------------------------------------------------------------------ CPI --
CF_URL = "https://www.clevelandfed.org/-/media/files/webcharts/inflationnowcasting/nowcast_month.json"
CPI_SERIES = {"KXCPI": "cpi", "CPI": "cpi", "KXCPICORE": "core", "CPICORE": "core"}
CPI_DAYS = (7, 3, 1)


def cf_nowcasts(session=None, raw=None) -> dict:
    """{(year, month, 'cpi'|'core'): [(date, nowcast MoM %)]} from the Cleveland Fed's nowcast archive."""
    if raw is None:
        import requests
        http = session or requests
        r = http.get(CF_URL, headers={**UA, "Referer": "https://www.clevelandfed.org/indicators-and-data/inflation-nowcasting"}, timeout=30)
        r.raise_for_status()
        raw = r.json()
    out = {}
    for m in (raw if isinstance(raw, list) else [raw]):
        try:
            y, mo = (int(x) for x in m["chart"]["subcaption"].split("-"))
        except (KeyError, ValueError):
            continue
        labs = [None if c.get("vline") else c.get("label") for c in m["categories"][0]["category"]]
        for ds in m.get("dataset", []):
            kind = {"CPI Inflation": "cpi", "Core CPI Inflation": "core"}.get(ds.get("seriesname"))
            if not kind:
                continue
            pts = []
            for lab, x in zip(labs, ds.get("data", [])):
                if not lab or x.get("value") in ("", None):
                    continue
                lm, ld = (int(v) for v in lab.split("/"))
                yy = y + (1 if lm < mo else 0)
                pts.append((dt.date(yy, lm, ld), float(x["value"])))
            if pts:
                out[(y, mo, kind)] = sorted(pts)
    return out


def cpi_month(event_ticker: str):
    m = re.search(r"-(\d{2})([A-Z]{3})$", event_ticker or "")
    return (2000 + int(m.group(1)), MON[m.group(2)]) if m and m.group(2) in MON else None


def _expiration(raw) -> float | None:
    try:
        v = json.loads(raw or "{}").get("expiration_value")
        return float(str(v).strip().rstrip("%")) if v not in (None, "") else None
    except (ValueError, TypeError):
        return None


def cpi(conn, flt: dict | None = None, nowcasts: dict | None = None) -> dict:
    flt = flt or {}
    try:
        nowcasts = nowcasts if nowcasts is not None else cf_nowcasts()
    except Exception as e:
        return {"markets": 0, "note": f"could not read the Cleveland Fed nowcast: {str(e)[:200]}"}
    series = [s for s in (flt.get("series") or CPI_SERIES) if s in CPI_SERIES]
    mks = conn.execute(f"SELECT ticker, event_ticker, series_ticker, result, strike_type, floor_strike, cap_strike, close_ts, raw FROM wh_markets "
                       f"WHERE series_ticker IN ({','.join('?' * len(series))}) AND result IN ('yes','no')", series).fetchall()
    if not mks:
        return {"markets": 0, "note": "no settled CPI markets stored yet (the collector was told to fetch them on 3 Dec)"}

    def now_at(y, mo, kind, d):
        pts = [v for (dd, v) in nowcasts.get((y, mo, kind), []) if dd < d]
        return pts[-1] if pts else None
    # the actual print per event (from Kalshi's own expiration value) and the nowcast the day before release
    ev = {}
    for m in mks:
        ym = cpi_month(m["event_ticker"])
        if not ym or not m["close_ts"]:
            continue
        x = ev.setdefault(m["event_ticker"], {"ym": ym, "kind": CPI_SERIES[m["series_ticker"]], "close": m["close_ts"], "actual": None})
        x["actual"] = x["actual"] if x["actual"] is not None else _expiration(m["raw"])
    resid = {}
    for e, x in ev.items():
        rel = dt.datetime.fromtimestamp(x["close"], dt.timezone.utc).date()
        n1 = now_at(*x["ym"], x["kind"], rel)
        if x["actual"] is not None and n1 is not None:
            resid[e] = (x["kind"], x["actual"] - n1)
    span = [m["close_ts"] for m in mks if m["close_ts"]]
    mid = (min(span) + max(span)) / 2
    book = Book()
    priced = 0
    for m in mks:
        x = ev.get(m["event_ticker"])
        if not x:
            continue
        others = [r for e, (k, r) in resid.items() if e != m["event_ticker"] and k == x["kind"]]       # leave this month out
        if len(others) < 4:
            continue
        bias = sum(others) / len(others)
        sd = max(0.05, math.sqrt(sum((r - bias) ** 2 for r in others) / (len(others) - 1)))
        rel_ts = x["close"]
        for days in CPI_DAYS:
            t = rel_ts - days * 86400
            nc = now_at(*x["ym"], x["kind"], dt.datetime.fromtimestamp(t, dt.timezone.utc).date())
            if nc is None:
                continue
            q = quote_at(conn, m["ticker"], t)
            if not q:
                continue
            mu = nc + bias
            # the print is rounded to 0.1: P(printed > s) = P(true >= s + 0.05)
            p = p_market(m["strike_type"], m["floor_strike"], m["cap_strike"], lambda s: 1 - phi((round(s, 2) + 0.05 - mu) / sd))
            if p is None:
                continue
            priced += 1
            book.take(f"{days} days before", m["event_ticker"], rel_ts, mid, p, q[0], q[1], m["result"], _fee_mult(conn, m["series_ticker"]))
    err = {k: [r for (kk, r) in resid.values() if kk == k] for k in ("cpi", "core")}
    return {"markets": len(mks), "months": len(ev), "months_with_nowcast_and_print": len(resid), "quotes_priced": priced,
            "nowcast_miss_pp": {k: {"n": len(v), "mean": round(sum(v) / len(v), 3) if v else None,
                                    "rmse": round(math.sqrt(sum(x * x for x in v) / len(v)), 3) if v else None} for k, v in err.items()},
            "rule": f"buy a side priced {int(MIN_EDGE * 100)}c+ under the nowcast (bias-corrected, error spread from other months) after the fee",
            "rows": book.rows([f"{d} days before" for d in CPI_DAYS])}


# ----------------------------------------------------------------------------------------------- mention base rates --
MENTION_HOURS = (24, 3)
MIN_PRIOR = 3


def _phrase(raw, sub) -> str | None:
    try:
        r = json.loads(raw or "{}")
    except ValueError:
        r = {}
    for v in ((r.get("custom_strike") or {}).get("Word"), r.get("yes_sub_title"), sub):
        if isinstance(v, str) and v.strip():
            return re.sub(r"\s+", " ", v.strip().lower())
    return None


def mentionbase(conn, flt: dict | None = None) -> dict:
    flt = flt or {}
    cats = flt.get("categories") or ["Mentions"]
    where = f"m.category IN ({','.join('?' * len(cats))}) AND m.result IN ('yes','no')"
    args = list(cats)
    if flt.get("series"):
        where += f" AND m.series_ticker IN ({','.join('?' * len(flt['series']))})"
        args += list(flt["series"])
    rows = conn.execute(f"""SELECT m.ticker, m.event_ticker ev, m.series_ticker ser, m.result, m.raw, m.sub_title, e.end_ts
        FROM wh_markets m JOIN (SELECT event_ticker ev2, MAX(close_ts) end_ts FROM wh_markets WHERE result IN ('yes','no') GROUP BY event_ticker) e
        ON e.ev2 = m.event_ticker WHERE {where} ORDER BY e.end_ts""", args).fetchall()
    if not rows:
        return {"markets": 0, "note": "no settled mention markets stored"}
    mid = (rows[0]["end_ts"] + rows[-1]["end_ts"]) / 2
    seen = {}                                        # (series, phrase) -> [times it came up, times asked]
    book = Book()
    calib = {}
    i, priced = 0, 0
    while i < len(rows):                             # one event at a time: its markets use only EARLIER events
        j = i
        while j < len(rows) and rows[j]["ev"] == rows[i]["ev"]:
            j += 1
        batch = rows[i:j]
        for r in batch:
            ph = _phrase(r["raw"], r["sub_title"])
            if not ph:
                continue
            hits, n = seen.get((r["ser"], ph), [0, 0])
            if n < MIN_PRIOR:
                continue
            base = (hits + 1) / (n + 2)
            b = min(9, int(base * 10))
            c = calib.setdefault(b, [0, 0])
            c[0] += 1
            c[1] += r["result"] == "yes"
            for h in MENTION_HOURS:
                q = quote_at(conn, r["ticker"], r["end_ts"] - h * 3600)
                if not q:
                    continue
                priced += 1
                book.take(f"{h} h before", r["ev"], r["end_ts"], mid, base, q[0], q[1], r["result"], _fee_mult(conn, r["ser"]))
        for r in batch:
            ph = _phrase(r["raw"], r["sub_title"])
            if ph:
                x = seen.setdefault((r["ser"], ph), [0, 0])
                x[0] += r["result"] == "yes"
                x[1] += 1
        i = j
    return {"markets": len(rows), "phrases_tracked": len(seen), "quotes_priced": priced,
            "base_rate_calibration": [{"base_rate_band": f"{b * 10}-{b * 10 + 9}%", "markets": n, "said_pct": round(100 * y / n, 1)}
                                      for b, (n, y) in sorted(calib.items())],
            "rule": f"base rate = (times said + 1) / (times asked + 2) over {MIN_PRIOR}+ earlier events of the same series; "
                    f"buy a side priced {int(MIN_EDGE * 100)}c+ under it after the fee",
            "rows": book.rows([f"{h} h before" for h in MENTION_HOURS])}


# ---------------------------------------------------------------------------------- sportsbook consensus vs Kalshi --
FV_EDGES = (0.0, 0.02, 0.04, 0.06, 0.10)


def fvcal(conn, flt: dict | None = None) -> dict:
    """Every Kalshi game market the sports tracker priced: its last pre-game snapshot (sportsbook fair value, Kalshi
    bid/ask for that side) against the result. Buying at the ask when the books' fair value was X cents above it."""
    try:
        rows = conn.execute("""SELECT b.ticker, b.side, b.sport, b.event_id, b.fair, b.bid, b.ask, b.books, b.ts, b.commence_ts, m.result, m.close_ts
            FROM fv_board2 b JOIN wh_markets m ON m.ticker = b.ticker
            WHERE m.result IN ('yes','no') AND b.ask IS NOT NULL AND b.fair IS NOT NULL AND b.ts < b.commence_ts""").fetchall()
    except Exception as e:
        return {"markets": 0, "note": f"no sports board stored: {str(e)[:120]}"}
    if not rows:
        return {"markets": 0, "note": "no priced game has a stored Kalshi result yet (the collector was told to fetch game results on 3 Dec)"}
    mid = (min(r["ts"] for r in rows) + max(r["ts"] for r in rows)) / 2
    g, meta, cal = {}, {}, {}
    for r in rows:
        won = (r["result"] == "yes") == (r["side"] == "yes")
        fee = TAKER * r["ask"] * (1 - r["ask"])
        edge = r["fair"] - r["ask"] - fee
        ret = (1.0 if won else 0.0) - r["ask"] - fee
        b = min(9, int(r["fair"] * 10))
        c = cal.setdefault(b, [0, 0, 0.0, 0.0])
        c[0] += 1
        c[1] += won
        c[2] += r["fair"]
        c[3] += r["ask"]
        for lo in FV_EDGES:
            if edge >= lo:
                for h in ("all", 0 if r["ts"] < mid else 1):
                    e = g.setdefault((lo, h), {}).setdefault(r["event_id"], [0.0, 0.0])
                    e[0] += 1
                    e[1] += ret
                x = meta.setdefault(lo, [0, 0])
                x[0] += 1
                x[1] += won
    return {"markets": len({r["ticker"] for r in rows}), "sides_priced": len(rows), "games": len({r["event_id"] for r in rows}),
            "calibration": [{"fair_band": f"{b * 10}-{b * 10 + 9}%", "n": n, "won_pct": round(100 * w / n, 1),
                             "avg_fair_c": round(100 * f / n, 1), "avg_kalshi_ask_c": round(100 * a / n, 1)} for b, (n, w, f, a) in sorted(cal.items())],
            "rows": [{"min_edge_c": int(lo * 100), "buys": meta.get(lo, [0])[0],
                      "win_pct": round(100 * meta[lo][1] / meta[lo][0], 1) if meta.get(lo) else None,
                      "all": _stat(g.get((lo, "all"), {})), "first_half": _stat(g.get((lo, 0), {})), "second_half": _stat(g.get((lo, 1), {}))}
                     for lo in FV_EDGES],
            "note": "uses the LAST board snapshot before each game (the board keeps one per market); the fair value is the sportsbooks' vig-free consensus"}
