"""NSE's official MCP endpoints: the only market-data gateway.

Two Streamable HTTP JSON-RPC 2.0 servers, no API key and no login:

  bhavcopy  https://mcp.nseindia.in/bhavcopy/cm/mcp   daily history and analytics (~5 years)
  cmmkt     https://mcp.nseindia.in/cmmkt/mcp         cash-market snapshots, 1–3 min during 09:15–15:30 IST

Daily bars from bhavcopy are raw. get_adjusted_history() scales prices before each split or bonus
ex-date by that event's adjustmentFactor (and divides volume by the same factor) so indicators and
swing levels see a continuous series. Live quotes land in HUB; while this process is running, each
poll also appends a synthetic 1-minute close for the session.
"""
import json
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pandas as pd
import requests

from sm import market as M

IST = ZoneInfo("Asia/Kolkata")
BHAVCOPY_URL = "https://mcp.nseindia.in/bhavcopy/cm/mcp"
CMMKT_URL = "https://mcp.nseindia.in/cmmkt/mcp"
PROTOCOL = "2024-11-05"

# Short names the rest of the app already uses -> official NSE index names. Sensex is BSE, so it has no NSE quote.
INDEX_TOKENS = {
    "NIFTY": "NIFTY 50",
    "BANKNIFTY": "NIFTY BANK",
    "FINNIFTY": "NIFTY FINANCIAL SERVICES",
    "MIDCPNIFTY": "NIFTY MIDCAP SELECT",
    "SENSEX": None,
    "INDIAVIX": "INDIA VIX",
}

HUB = {}          # symbol -> {ltp, open, high, low, prev, vol, t, seq, source}
MIN = {}          # symbol -> {minute_epoch: last price}
_MIN_DAY = {"d": None}
STATUS = {"state": "connecting", "since": None, "ticks": 0, "error": None, "subscribed": 0,
          "last_refresh": None, "bhav_ok": False, "cm_ok": False}
_LOCK = threading.Lock()
_CACHE = {}       # key -> (expires_at, data)
_SQL = {"con": None}


def _num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def _epoch(ts):
    if ts is None:
        return time.time()
    if isinstance(ts, (int, float)):
        return float(ts)
    text = str(ts).strip().replace("Z", "")
    for fmt, n in (("%Y-%m-%d %H:%M:%S", 19), ("%Y-%m-%dT%H:%M:%S", 19), ("%d-%b-%Y %H:%M:%S", 20),
                   ("%d-%b-%Y %H:%M", 17), ("%Y-%m-%d", 10)):
        try:
            return datetime.strptime(text[:n], fmt).replace(tzinfo=IST).timestamp()
        except ValueError:
            continue
    return time.time()


def _ist_date(ts):
    if not ts:
        return None
    text = str(ts).strip()
    for fmt, n in (("%d-%b-%Y %H:%M:%S", 20), ("%d-%b-%Y %H:%M", 17), ("%Y-%m-%d %H:%M:%S", 19),
                   ("%Y-%m-%dT%H:%M:%S", 19), ("%Y-%m-%d", 10)):
        try:
            return datetime.strptime(text[:n], fmt).date()
        except ValueError:
            continue
    return None


def _sql():
    if _SQL["con"] is None:
        con = sqlite3.connect(M.DATA / "mcp_intraday.sqlite", check_same_thread=False)
        con.execute("CREATE TABLE IF NOT EXISTS snaps (sym TEXT, minute INTEGER, ltp REAL, open REAL, high REAL, "
                    "low REAL, prev REAL, vol REAL, PRIMARY KEY (sym, minute))")
        _SQL["con"] = con
    return _SQL["con"]


def _load_minutes():
    """Restore today's synthetic minute closes after a restart."""
    today = datetime.now(IST).date()
    start = int(datetime(today.year, today.month, today.day, tzinfo=IST).timestamp())
    try:
        rows = _sql().execute("SELECT sym, minute, ltp FROM snaps WHERE minute >= ?", (start,)).fetchall()
    except Exception:
        return
    with _LOCK:
        _MIN_DAY["d"] = today
        for sym, minute, ltp in rows:
            MIN.setdefault(sym, {})[int(minute)] = ltp


def scrub_broker_keys():
    """Drop Angel One keys left in data/ by older versions. MCP does not use them."""
    for name in ("settings.json", "secrets.json"):
        p = M.DATA / name
        if not p.exists():
            continue
        try:
            d = json.loads(p.read_text())
        except Exception:
            continue
        if not isinstance(d, dict) or "angel" not in d:
            continue
        d.pop("angel", None)
        if d.get("mode") == "angel":
            d.pop("mode", None)
        if d:
            p.write_text(json.dumps(d, indent=1))
        else:
            p.unlink(missing_ok=True)


class NseMcpEndpoint:
    def __init__(self, url, name, timeout=20.0):
        self.url = url
        self.name = name
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers.update({
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "User-Agent": "market-lab/2.0",
        })
        self.mcp_session_id = None
        self._ready = False
        self._req_id = 0
        self._lock = threading.Lock()
        self.tools_schema = {}

    def _next_id(self):
        self._req_id += 1
        return self._req_id

    def _parse_response(self, resp):
        ctype = resp.headers.get("Content-Type", "")
        text = resp.text or ""
        if "text/event-stream" in ctype or text.startswith("event:"):
            for line in text.splitlines():
                if line.startswith("data:"):
                    payload = line[5:].strip()
                    if payload:
                        return json.loads(payload)
            raise RuntimeError(f"[{self.name}] Empty SSE payload")
        if not text.strip():
            return {}
        return resp.json()

    def _post(self, payload, timeout=None):
        headers = {"Mcp-Session-Id": self.mcp_session_id} if self.mcp_session_id else {}
        resp = self.session.post(self.url, json=payload, headers=headers, timeout=timeout or self.timeout)
        sid = resp.headers.get("Mcp-Session-Id") or resp.headers.get("mcp-session-id")
        if sid:
            self.mcp_session_id = sid
        return resp

    def initialize(self):
        payload = {
            "jsonrpc": "2.0",
            "id": self._next_id(),
            "method": "initialize",
            "params": {
                "protocolVersion": PROTOCOL,
                "capabilities": {},
                "clientInfo": {"name": "market-lab", "version": "2.0.0"},
            },
        }
        resp = self._post(payload)
        resp.raise_for_status()
        note = {"jsonrpc": "2.0", "method": "notifications/initialized"}
        self._post(note)
        self._ready = True

    def _unwrap(self, body):
        if not isinstance(body, dict):
            return body
        if "error" in body:
            raise RuntimeError(f"[{self.name}] MCP error: {body['error']}")
        result = body.get("result", {})
        if isinstance(result, dict) and result.get("isError"):
            raise RuntimeError(f"[{self.name}] tool error: {result}")
        content = result.get("content", []) if isinstance(result, dict) else []
        if content and isinstance(content[0], dict) and "text" in content[0]:
            raw = content[0]["text"]
            try:
                return json.loads(raw)
            except json.JSONDecodeError:
                return raw
        return result

    def _call_uncached(self, tool_name, arguments):
        with self._lock:
            if not self._ready:
                self.initialize()
            last = None
            for attempt in range(2):
                payload = {
                    "jsonrpc": "2.0",
                    "id": self._next_id(),
                    "method": "tools/call",
                    "params": {"name": tool_name, "arguments": arguments or {}},
                }
                try:
                    resp = self._post(payload)
                except requests.RequestException as e:
                    last = e
                    self._ready = False
                    if attempt == 0:
                        self.initialize()
                        continue
                    raise
                if resp.status_code in (400, 404) and attempt == 0:
                    self._ready = False
                    self.mcp_session_id = None
                    self.initialize()
                    continue
                resp.raise_for_status()
                return self._unwrap(self._parse_response(resp))
            raise RuntimeError(f"[{self.name}] Failed calling {tool_name}: {last}")

    def call_tool(self, tool_name, arguments=None, ttl=None):
        arguments = arguments or {}
        key = (self.name, tool_name, json.dumps(arguments, sort_keys=True, default=str))
        hit = _CACHE.get(key)
        now = time.time()
        if hit and hit[0] > now:
            return json.loads(json.dumps(hit[1]))
        data = self._call_uncached(tool_name, arguments)
        if ttl is None:
            ttl = 45 if self.name == "cmmkt" else 6 * 3600
        _CACHE[key] = (now + ttl, data)
        return json.loads(json.dumps(data))

    def list_tools(self):
        with self._lock:
            if not self._ready:
                self.initialize()
            payload = {"jsonrpc": "2.0", "id": self._next_id(), "method": "tools/list", "params": {}}
            resp = self._post(payload, timeout=40)
            resp.raise_for_status()
            body = self._unwrap(self._parse_response(resp))
        tools = body.get("tools") if isinstance(body, dict) else None
        if tools is None and isinstance(body, dict):
            tools = (body.get("result") or {}).get("tools")
        self.tools_schema = {t.get("name"): t for t in (tools or []) if t.get("name")}
        return list(self.tools_schema.values())


def _from_cm_stock(st):
    ltp = _num(st.get("lastTradedPrice") if st.get("lastTradedPrice") not in (None, 0, 0.0) else None)
    if ltp is None:
        ltp = _num(st.get("ltp") or st.get("last") or st.get("close"))
    prev = _num(st.get("preClosePrice") or st.get("prevClose") or st.get("previousClose") or st.get("prev_close"))
    pct = _num(st.get("perChange") if st.get("perChange") is not None else st.get("pChange") or st.get("pct_change"))
    change = _num(st.get("change"))
    if pct is None and ltp and prev:
        pct = (ltp / prev - 1) * 100
    if change is None and ltp is not None and prev is not None:
        change = ltp - prev
    return {
        "symbol": (st.get("symbol") or "").upper(),
        "ltp": ltp,
        "open": _num(st.get("openPrice") or st.get("open")),
        "high": _num(st.get("highPrice") or st.get("high")),
        "low": _num(st.get("lowPrice") or st.get("low")),
        "prev_close": prev,
        "change": None if change is None else round(change, 4),
        "pct_change": None if pct is None else round(pct, 2),
        "volume": _num(st.get("volume") or st.get("totalTradedVolume")),
        "timestamp": st.get("latestTimestamp") or st.get("timestamp") or st.get("updatedAt"),
        "source": "NSE_MCP_CM",
    }


def _from_bhav_quote(q):
    ltp = _num(q.get("close") or q.get("ltp"))
    prev = _num(q.get("prev_close") or q.get("prevClose"))
    pct = _num(q.get("pct_change") or q.get("perChange"))
    change = (ltp - prev) if ltp is not None and prev is not None else None
    if pct is None and ltp and prev:
        pct = (ltp / prev - 1) * 100
    return {
        "symbol": (q.get("symbol") or "").upper(),
        "ltp": ltp,
        "open": _num(q.get("open")),
        "high": _num(q.get("high")),
        "low": _num(q.get("low")),
        "prev_close": prev,
        "change": None if change is None else round(change, 4),
        "pct_change": None if pct is None else round(pct, 2),
        "volume": _num(q.get("volume")),
        "timestamp": q.get("date"),
        "source": "NSE_MCP_BHAVCOPY",
    }


def _iter_stocks(payload):
    if isinstance(payload, list):
        return payload
    if not isinstance(payload, dict):
        return []
    for key in ("stocks", "data", "equity", "items", "quotes"):
        val = payload.get(key)
        if isinstance(val, list):
            return val
    for val in payload.values():
        if isinstance(val, list) and val and isinstance(val[0], dict) and ("symbol" in val[0] or "lastTradedPrice" in val[0]):
            return val
        if isinstance(val, dict):
            found = _iter_stocks(val)
            if found:
                return found
    return []


def _remember(q):
    sym = q.get("symbol")
    if not sym or q.get("ltp") is None:
        return
    t = _epoch(q.get("timestamp"))
    with _LOCK:
        STATUS["ticks"] += 1
        row = {"ltp": q["ltp"], "open": q.get("open"), "high": q.get("high"), "low": q.get("low"),
               "prev": q.get("prev_close"), "vol": q.get("volume"), "t": t, "seq": STATUS["ticks"],
               "source": q.get("source")}
        HUB[sym] = row
        ist = datetime.fromtimestamp(t, IST)
        if _MIN_DAY["d"] != ist.date():
            MIN.clear()
            _MIN_DAY["d"] = ist.date()
        mins = ist.hour * 60 + ist.minute
        if 555 <= mins <= 930 and q.get("source") == "NSE_MCP_CM":
            minute = int(t) // 60 * 60
            MIN.setdefault(sym, {})[minute] = q["ltp"]
            try:
                _sql().execute(
                    "INSERT INTO snaps (sym, minute, ltp, open, high, low, prev, vol) VALUES (?,?,?,?,?,?,?,?) "
                    "ON CONFLICT(sym, minute) DO UPDATE SET ltp=excluded.ltp, open=excluded.open, high=excluded.high, "
                    "low=excluded.low, prev=excluded.prev, vol=excluded.vol",
                    (sym, minute, q["ltp"], q.get("open"), q.get("high"), q.get("low"), q.get("prev_close"), q.get("volume")),
                )
                _sql().commit()
            except Exception:
                pass
    return row


def _apply_ca(rows, actions):
    """Scale pre-ex-date OHLC by each split/bonus factor. Bars on the ex-date are already at the new price."""
    factors = []
    for a in actions or []:
        kind = str(a.get("actionType") or "").upper()
        if kind not in ("SPLIT", "BONUS"):
            continue
        fac = _num(a.get("adjustmentFactor"))
        ex = str(a.get("exDate") or "")[:10]
        if not ex or fac is None or fac <= 0 or abs(fac - 1) < 1e-9:
            continue
        factors.append((ex, fac))
    out = []
    for src in rows:
        r = dict(src)
        mult = 1.0
        day = str(r.get("date") or "")[:10]
        for ex, fac in factors:
            if day < ex:
                mult *= fac
        if abs(mult - 1) > 1e-12:
            for k in ("open", "high", "low", "close", "ltp"):
                v = _num(r.get(k))
                if v is not None:
                    r[k] = v * mult
            vol = _num(r.get("volume"))
            if vol is not None:
                r["volume"] = vol / mult
        out.append(r)
    return out


def _frame(rows):
    recs = []
    for r in rows:
        o, h, l, c = _num(r.get("open")), _num(r.get("high")), _num(r.get("low")), _num(r.get("close") or r.get("ltp"))
        if None in (o, h, l, c):
            continue
        recs.append({"date": str(r["date"])[:10], "open": o, "high": h, "low": l, "close": c, "volume": _num(r.get("volume")) or 0.0})
    if not recs:
        return None
    df = pd.DataFrame(recs).drop_duplicates("date", keep="last")
    df.index = pd.to_datetime(df["date"]).dt.tz_localize(IST)
    return df[["open", "high", "low", "close", "volume"]].sort_index()


class NseMcpClient:
    def __init__(self):
        self.bhav = NseMcpEndpoint(BHAVCOPY_URL, "bhavcopy")
        self.cmmkt = NseMcpEndpoint(CMMKT_URL, "cmmkt")
        self._open_cache = None  # (monotonic, bool)

    def discover(self):
        errors = []
        for ep, flag in ((self.bhav, "bhav_ok"), (self.cmmkt, "cm_ok")):
            try:
                ep.list_tools()
                STATUS[flag] = True
            except Exception as e:
                STATUS[flag] = False
                errors.append(f"{ep.name}: {e}")
        if errors and not (STATUS["bhav_ok"] or STATUS["cm_ok"]):
            raise RuntimeError("; ".join(errors))
        STATUS["error"] = "; ".join(str(e)[:80] for e in errors) or None
        return {"bhavcopy": len(self.bhav.tools_schema), "cmmkt": len(self.cmmkt.tools_schema)}

    def is_market_open_ist(self):
        """Weekdays 09:15–15:35 IST, and not an exchange holiday (live index date must be today)."""
        now = datetime.now(IST)
        if now.weekday() >= 5:
            return False
        mins = now.hour * 60 + now.minute
        if mins < 9 * 60 + 15 or mins > 15 * 60 + 35:
            return False
        cached = self._open_cache
        if cached and time.time() - cached[0] < 600:
            return cached[1]
        open_ = True
        try:
            q = self.cmmkt.call_tool("cm_get_index_quote", {"indexName": "NIFTY 50"}, ttl=60)
            stamp = (q.get("index") or {}).get("timeVal") or q.get("nseTimestamp")
            day = _ist_date(stamp)
            if day and day != now.date():
                open_ = False
        except Exception:
            open_ = True
        self._open_cache = (time.time(), open_)
        return open_

    def _one_cm(self, symbol):
        raw = self.cmmkt.call_tool("cm_get_stock_quote", {"symbol": symbol})
        st = raw.get("stock") if isinstance(raw, dict) and "stock" in raw else raw
        if not isinstance(st, dict):
            return None
        q = _from_cm_stock(st)
        q["symbol"] = symbol
        if not q.get("timestamp"):
            q["timestamp"] = raw.get("updatedAt") if isinstance(raw, dict) else None
        return q if q.get("ltp") else None

    def _cm_quotes(self, symbols):
        out = []
        if not symbols:
            return out
        workers = min(6, len(symbols))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for q in pool.map(self._safe_cm, symbols):
                if q:
                    _remember(q)
                    out.append(q)
        return out

    def _safe_cm(self, symbol):
        try:
            fresh = HUB.get(symbol)
            if fresh and fresh.get("source") == "NSE_MCP_CM" and time.time() - (fresh.get("t") or 0) < 45:
                return {"symbol": symbol, "ltp": fresh["ltp"], "open": fresh.get("open"), "high": fresh.get("high"),
                        "low": fresh.get("low"), "prev_close": fresh.get("prev"), "change": None,
                        "pct_change": round((fresh["ltp"] / fresh["prev"] - 1) * 100, 2) if fresh.get("prev") else None,
                        "volume": fresh.get("vol"), "timestamp": fresh.get("t"), "source": "NSE_MCP_CM"}
            return self._one_cm(symbol)
        except Exception:
            return None

    def _eod_quotes(self, symbols):
        out = []
        for i in range(0, len(symbols), 50):
            batch = symbols[i:i + 50]
            try:
                raw = self.bhav.call_tool("get_bulk_quote", {"symbols": batch})
            except Exception:
                continue
            for qsrc in (raw.get("quotes") if isinstance(raw, dict) else None) or []:
                q = _from_bhav_quote(qsrc)
                if q.get("ltp"):
                    _remember(q)
                    out.append(q)
        return out

    def get_live_quotes(self, symbols):
        """Normalized quotes. CM snapshots on weekdays 09:15–15:35 IST, else the latest bhavcopy close."""
        wanted = []
        for s in symbols or []:
            s = str(s).upper().strip()
            if s and s not in wanted and s not in INDEX_TOKENS:
                wanted.append(s)
        if self.is_market_open_ist():
            return self._cm_quotes(wanted)
        return self._eod_quotes(wanted)

    def quote_index(self, alias, official):
        if self.is_market_open_ist():
            raw = self.cmmkt.call_tool("cm_get_index_quote", {"indexName": official})
            ix = raw.get("index") if isinstance(raw, dict) else None
            if not isinstance(ix, dict):
                return None
            q = {"symbol": alias, "ltp": _num(ix.get("last")), "open": _num(ix.get("open")), "high": _num(ix.get("high")),
                 "low": _num(ix.get("low")), "prev_close": _num(ix.get("previousClose")), "change": _num(ix.get("change")),
                 "pct_change": _num(ix.get("percChange")), "volume": None,
                 "timestamp": ix.get("timeVal") or raw.get("nseTimestamp"), "source": "NSE_MCP_CM"}
        else:
            raw = self.bhav.call_tool("get_index_snapshot", {"date": "today", "filter": official})
            rows = [r for r in (raw.get("indices") or []) if str(r.get("indexName") or "").upper() == official.upper()]
            if not rows:
                rows = raw.get("indices") or []
            if not rows:
                return None
            r = rows[0]
            last, chg = _num(r.get("close")), _num(r.get("pointsChange"))
            q = {"symbol": alias, "ltp": last, "open": _num(r.get("open")), "high": _num(r.get("high")),
                 "low": _num(r.get("low")), "prev_close": (last - chg) if last is not None and chg is not None else None,
                 "change": chg, "pct_change": _num(r.get("pctChange")), "volume": _num(r.get("volume")),
                 "timestamp": r.get("date"), "source": "NSE_MCP_BHAVCOPY"}
        if q.get("ltp") is None:
            return None
        _remember(q)
        also = dict(q)
        also["symbol"] = official.upper()
        _remember(also)
        return q

    def ingest_equity_board(self):
        """One cash-market call covering up to 500 equities; per-symbol quotes fill whatever this misses."""
        raw = self.cmmkt.call_tool("cm_get_equity_stocks", {"limit": 500, "symbolFilter": ""}, ttl=45)
        n = 0
        for st in _iter_stocks(raw):
            q = _from_cm_stock(st)
            if q.get("symbol") and q.get("ltp"):
                _remember(q)
                n += 1
        return n

    def index_board(self):
        """All NSE indices in the shape sx.live.all_indices() already returns."""
        out = {}

        def put(name, row):
            if not name:
                return
            row = {**row, "name": name}
            out[name] = row
            out[name.upper()] = row

        if self.is_market_open_ist():
            raw = self.cmmkt.call_tool("cm_get_live_indices", {"group": "all", "nameFilter": ""}, ttl=45)
            groups = raw.get("indices") if isinstance(raw, dict) else None
            rows = []
            if isinstance(groups, dict):
                for val in groups.values():
                    if isinstance(val, list):
                        rows.extend(val)
            elif isinstance(groups, list):
                rows = groups
            for r in rows:
                name = r.get("indexName")
                put(name, {"last": _num(r.get("last")), "pct": _num(r.get("percChange")), "chg": _num(r.get("change")),
                           "prev": _num(r.get("previousClose")), "open": _num(r.get("open")), "high": _num(r.get("high")),
                           "low": _num(r.get("low")), "w1": None, "m1": None, "y1": None, "pe": None,
                           "high52": _num(r.get("yearHigh")), "low52": _num(r.get("yearLow")), "live": True})
            return out
        raw = self.bhav.call_tool("get_index_snapshot", {"date": "today", "filter": ""})
        for r in raw.get("indices") or []:
            name = r.get("indexName")
            last, chg = _num(r.get("close")), _num(r.get("pointsChange"))
            put(name, {"last": last, "pct": _num(r.get("pctChange")), "chg": chg,
                       "prev": (last - chg) if last is not None and chg is not None else None,
                       "open": _num(r.get("open")), "high": _num(r.get("high")), "low": _num(r.get("low")),
                       "w1": None, "m1": None, "y1": None, "pe": _num(r.get("pe")), "pb": _num(r.get("pb")),
                       "div_yield": _num(r.get("divYield")), "live": False})
        return out

    def leaders(self):
        return {
            "volume": self.bhav.call_tool("get_top_by_volume", {"date": "today", "n": 20, "sortBy": "volume"}),
            "gainers": self.bhav.call_tool("get_top_movers", {"date": "today", "n": 10, "direction": "gain"}),
            "losers": self.bhav.call_tool("get_top_movers", {"date": "today", "n": 10, "direction": "loss"}),
        }

    def ex_event(self, symbol, day):
        """Split, bonus, or dividend whose ex-date is `day` (yyyy-mm-dd). Empty when the day is clean."""
        day = str(day)[:10]
        ca = self.bhav.call_tool("get_corporate_actions", {"symbol": str(symbol).upper(), "fromDate": day, "toDate": day})
        return [a for a in (ca.get("actions") or [])
                if str(a.get("exDate") or "")[:10] == day and str(a.get("actionType") or "").upper() in ("SPLIT", "BONUS", "DIVIDEND")]

    def get_adjusted_history(self, symbol, months=12):
        """Daily OHLCV chained in 3-month bhavcopy chunks, adjusted for splits and bonuses."""
        symbol = str(symbol).upper().strip()
        if symbol in INDEX_TOKENS or not symbol:
            return None
        months = max(1, int(months))
        key = ("adj", symbol, months)
        hit = _CACHE.get(key)
        if hit and hit[0] > time.time():
            return hit[1].copy()
        end = "today"
        by_date = {}
        seen = set()
        cutoff = (datetime.now(IST).date() - timedelta(days=int(months * 30.5))).isoformat()
        for _ in range(max(1, (months + 2) // 3 + 2)):
            if end in seen:
                break
            seen.add(end)
            chunk = self.bhav.call_tool("get_stock_history", {"symbol": symbol, "months": 3, "endDate": end})
            rows = chunk.get("data") if isinstance(chunk, dict) else None
            if not rows:
                break
            for r in rows:
                by_date[str(r.get("date"))[:10]] = r
            nxt = chunk.get("next_end_date")
            if not nxt or nxt == end or (by_date and min(by_date) <= cutoff):
                break
            end = nxt
        if not by_date:
            return None
        ca = self.bhav.call_tool("get_corporate_actions", {
            "symbol": symbol, "fromDate": min(by_date), "toDate": max(by_date),
        })
        df = _frame(_apply_ca(list(by_date.values()), ca.get("actions") or []))
        if df is None or not len(df):
            return None
        start = pd.Timestamp.now(tz=IST).normalize() - pd.DateOffset(months=months)
        df = df[df.index >= start]
        _CACHE[key] = (time.time() + 6 * 3600, df)
        return df.copy()

    def public_status(self):
        try:
            live = self.is_market_open_ist()
        except Exception:
            live = False
        mode = "CM_LIVE" if live else "BHAVCOPY_EOD"
        label = "NSE Official MCP • CM Live (1–3m)" if live else "NSE Official MCP • Bhavcopy EOD"
        state = STATUS["state"]
        if state == "connecting" and (STATUS["bhav_ok"] or STATUS["cm_ok"] or STATUS["last_refresh"]):
            state = "live" if live else "eod"
        return {
            "mode": mode,
            "state": state,
            "error": STATUS["error"],
            "subscribed": len(HUB),
            "ticks": STATUS["ticks"],
            "last_refresh": STATUS["last_refresh"],
            "source": "NSE_MCP_CM" if live else "NSE_MCP_BHAVCOPY",
            "label": label,
            "bhavcopy": {"ok": bool(STATUS["bhav_ok"]), "tools": len(self.bhav.tools_schema), "url": BHAVCOPY_URL},
            "cmmkt": {"ok": bool(STATUS["cm_ok"]), "tools": len(self.cmmkt.tools_schema), "url": CMMKT_URL},
        }


CLIENT = NseMcpClient()


def is_market_open():
    return CLIENT.is_market_open_ist()


def public_status():
    return CLIENT.public_status()


def get_live_quotes(symbols):
    return CLIENT.get_live_quotes(symbols)


def get_adjusted_history(symbol, months=12):
    return CLIENT.get_adjusted_history(symbol, months)


def adjusted_daily(symbol, months=12):
    return get_adjusted_history(symbol, months)


def ex_event(symbol, day):
    return CLIENT.ex_event(symbol, day)


def minute_closes(sym):
    with _LOCK:
        return dict(MIN.get(sym) or {})


def snapshot(since=-1):
    with _LOCK:
        if since < 0:
            return {s: dict(v) for s, v in HUB.items()}
        return {s: dict(v) for s, v in HUB.items() if v.get("seq", 0) > since}


def run(symbols_fn, log=print):
    """Poll cmmkt every minute during the session, and bhavcopy after the close. Sleeps outside 09:15–15:35 IST."""
    scrub_broker_keys()
    _load_minutes()
    try:
        found = CLIENT.discover()
        log(f"NSE MCP: bhavcopy {found['bhavcopy']} tools, cmmkt {found['cmmkt']} tools")
    except Exception as e:
        log(f"NSE MCP discover failed: {str(e)[:160]}")
    cursor = 0
    while True:
        open_ = False
        try:
            open_ = CLIENT.is_market_open_ist()
            syms = [s for s in (symbols_fn() or []) if s not in INDEX_TOKENS]
            if open_:
                if cursor == 0:
                    try:
                        CLIENT.ingest_equity_board()
                    except Exception as e:
                        log(f"cmmkt board: {str(e)[:140]}")
                batch = syms[cursor:cursor + 80]
                cursor = 0 if not batch or cursor + 80 >= len(syms) else cursor + 80
                fresh = [s for s in (batch or syms[:80]) if time.time() - ((HUB.get(s) or {}).get("t") or 0) > 45]
                if fresh:
                    CLIENT.get_live_quotes(fresh)
                for alias, official in INDEX_TOKENS.items():
                    if official:
                        try:
                            CLIENT.quote_index(alias, official)
                        except Exception:
                            pass
                STATUS["state"] = "live"
            else:
                cursor = 0
                if syms:
                    CLIENT.get_live_quotes(syms[:200])
                for alias, official in INDEX_TOKENS.items():
                    if official:
                        try:
                            CLIENT.quote_index(alias, official)
                        except Exception:
                            pass
                STATUS["state"] = "eod"
            STATUS["subscribed"] = len(HUB)
            STATUS["last_refresh"] = datetime.now(IST).isoformat(timespec="seconds")
            STATUS["since"] = STATUS["since"] or int(time.time())
            if STATUS["state"] != "error":
                STATUS["error"] = None
        except Exception as e:
            STATUS.update(state="error", error=str(e)[:160])
            log(f"NSE MCP poll: {str(e)[:140]}")
        time.sleep(60 if open_ else 300)
