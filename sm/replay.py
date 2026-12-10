"""Smart Money replay: rebuild the tape for any past session, minute by minute, from the saved 5-minute bars.

data/bars/5m holds 5-minute bars (Yahoo, extended every evening after 16:00). NSE's cash-market MCP publishes
snapshots, not a historical minute tape, so replay stays on those saved bars and does not need a broker.
data/bars/1d is the bhavcopy daily series (adjusted for splits and bonuses) and supplies the previous day's
high, low and close. A replay frame has the same shape as the live snapshot, so the page draws it with the same code.

Structure reads (BOS / CHoCH, order block, gap) are the slow part (~25 ms a stock), so a frame reads only the 40
stocks that sit in the tiles and the indices; frames are cached."""
import threading
from collections import OrderedDict
from datetime import date as Date

import numpy as np
import pandas as pd

from . import feed as F
from . import market as M

BARS = M.DATA / "bars"
IDX = ("NIFTY", "BANKNIFTY", "SENSEX")
_DAY = OrderedDict()           # date -> prepared day (a few kept)
_FRAME = OrderedDict()         # (date, minute) -> frame
LOCK = threading.Lock()


def _load(sym, tf):
    p = BARS / tf / f"{sym}.pkl"
    if not p.exists():
        return None
    try:
        return pd.read_pickle(p)
    except Exception:
        return None


def dates():
    """Sessions that can be replayed: every complete day in the saved 5-minute history, newest first."""
    n = _load("NIFTY", "5m")
    if n is None or not len(n):
        return []
    cnt = pd.Series(1, index=n.index).groupby(n.index.date).sum()
    today = M.now_ist().date()
    out = [d for d, c in cnt.items() if c >= 60 and not (d == today and M.is_open())]
    return [d.isoformat() for d in sorted(out, reverse=True)]


def _minutes(idx):
    lt = idx.tz_convert(M.IST)
    return (lt.hour - 9) * 60 + lt.minute - 15


def _prep(day):
    """Everything about one session that does not depend on the replay minute."""
    with LOCK:
        if day in _DAY:
            _DAY.move_to_end(day)
            return _DAY[day]
    d0 = Date.fromisoformat(day)
    meta = F.STATE.get("meta") or {}
    syms = list(meta) or [p.stem for p in (BARS / "5m").glob("*.pkl") if p.stem not in IDX]
    out = {}
    for s in syms + list(IDX):
        b5, b1 = _load(s, "5m"), _load(s, "1d")
        if b5 is None or not len(b5):
            continue
        dd = b5[b5.index.date == d0]
        if len(dd) < 3:
            continue
        dd = dd[~dd.index.duplicated()]
        m = _minutes(dd.index)
        prev = pdh = pdl = rng = None
        if b1 is not None and len(b1):
            past = b1[b1.index.date < d0].tail(25)
            if len(past):
                prev, pdh, pdl = float(past["close"].iloc[-1]), float(past["high"].iloc[-1]), float(past["low"].iloc[-1])
                r = ((past["high"] - past["low"]) / past["close"] * 100).tail(20)
                rng = float(r.mean()) if len(r) >= 5 else None
        if prev is None:                                          # fall back to the last 5-minute close before the day
            before = b5[b5.index.date < d0]
            prev = float(before["close"].iloc[-1]) if len(before) else None
        out[s] = {"bars": dd[["open", "high", "low", "close"]].astype(float), "m": np.asarray(m), "open": float(dd["open"].iloc[0]),
                  "prev": prev, "pdh": pdh, "pdl": pdl, "range": rng}
    with LOCK:
        _DAY[day] = out
        while len(_DAY) > 4:
            _DAY.popitem(last=False)
    return out


def _upto(x, minute):
    """Bars that have closed by `minute` (a 5-minute bar starting at k closes at k+5)."""
    keep = x["m"] + 5 <= max(minute, 5)
    return x["bars"][keep], x["m"][keep]


def _path(bars, mins, base):
    if not len(bars) or not base:
        return []
    pts = [[0, round((float(bars["open"].iloc[0]) / base - 1) * 100, 3)]]
    pts += [[int(min(375, k + 5)), round((float(c) / base - 1) * 100, 3)] for k, c in zip(mins, bars["close"].values)]
    return pts


def frame(day, minute):
    minute = int(max(5, min(375, (int(minute) // 5) * 5)))
    key = (day, minute)
    with LOCK:
        if key in _FRAME:
            _FRAME.move_to_end(key)
            return _FRAME[key]
    P = _prep(day)
    meta = F.STATE.get("meta") or {}
    ind = F.STATE.get("industry") or {}
    stocks = {}
    for s, x in P.items():
        if s in IDX:
            continue
        b, mins = _upto(x, minute)
        if not len(b) or not x["prev"]:
            continue
        ltp, opn = float(b["close"].iloc[-1]), x["open"]
        fo = (ltp / opn - 1) * 100
        nm = (meta.get(s) or {}).get("name") or s
        p = _path(b, mins, opn)
        row = {"sym": s, "name": nm, "sector": F.sector_of(s, ind.get(s, "")), "ltp": round(ltp, 2),
               "pct": round((ltp / x["prev"] - 1) * 100, 2), "from_open": round(fo, 2), "disp": round(fo / (x["range"] or 2.0), 2),
               "path": p, "value_cr": (meta.get(s) or {}).get("value_cr"), "ffmc": (meta.get(s) or {}).get("ffmc", 0),
               "bars": [[round(float(v), 2) for v in r] for r in b.values], "read": None,
               "trail": next((v for mm, v in reversed(p) if mm <= minute - 15), None)}
        if x["pdh"]:
            hi, lo = float(b["high"].max()), float(b["low"].min())
            row["pdh"], row["pdl"] = round(x["pdh"], 2), round(x["pdl"], 2)
            row["liq"] = [k for k, hit in (("PDH", hi > x["pdh"]), ("PDL", lo < x["pdl"])) if hit]
        stocks[s] = row
    bull = sorted([r for r in stocks.values() if r["from_open"] > 0], key=lambda r: -r["disp"])
    bear = sorted([r for r in stocks.values() if r["from_open"] <= 0], key=lambda r: r["disp"])
    for side, lst in (("bull", bull), ("bear", bear)):
        for i, r in enumerate(lst):
            r["rank"], r["side"] = i + 1, side
    # structure for the 40 stocks in the tiles
    for r in bull[:20] + bear[:20]:
        b, _ = _upto(P[r["sym"]], minute)
        rd = F._read(b.assign(volume=0.0))
        r["read"] = rd and {k: rd[k] for k in ("struct", "ob", "fvg", "ev")}
    idx = {}
    for k in IDX:
        x = P.get(k)
        if not x:
            continue
        b, mins = _upto(x, minute)
        if not len(b):
            continue
        ltp = float(b["close"].iloc[-1])
        idx[k] = {"ltp": round(ltp, 2), "pct": round((ltp / x["prev"] - 1) * 100, 2) if x["prev"] else None,
                  "from_open": round((ltp / x["open"] - 1) * 100, 2), "path": _path(b, mins, x["open"]),
                  "bars": [[round(float(v), 2) for v in r] for r in b.values],
                  "read": F._read(b.assign(volume=0.0)),
                  "expiry": None, "delay": None}
    rows = list(stocks.values())
    secs = {}
    for r in rows:
        secs.setdefault(r["sector"], []).append(r)
    sectors = sorted([{"name": k, "pct": round(float(np.mean([r["pct"] for r in v])), 2), "up": sum(r["pct"] > 0 for r in v),
                       "down": sum(r["pct"] < 0 for r in v), "n": len(v)} for k, v in secs.items()], key=lambda s: -s["pct"])
    hh, mm = divmod(555 + minute, 60)
    out = {"time": f"{day}T{hh:02d}:{mm:02d}:00+05:30", "market": "replay", "replay": {"date": day, "minute": minute},
           "errors": 0, "indices": idx, "stocks": rows, "sectors": sectors,
           "bull": [r["sym"] for r in bull], "bear": [r["sym"] for r in bear]}
    with LOCK:
        _FRAME[key] = out
        while len(_FRAME) > 160:
            _FRAME.popitem(last=False)
    return out
