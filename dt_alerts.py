"""
"10X small account" guide strategies -> Telegram alerts (gold, silver, BTC, Nifty, Sensex).

Strategies from the guide, coded as exact rules (every trade: target = 3 x the stop distance):
  FVG pullback      Trend = close vs 50 EMA. A fair value gap at least 1 x ATR(14) tall forms in the trend's
                    direction -> limit order at the near edge of the gap; stop 0.1 ATR beyond the far edge.
                    Order valid 20 candles; cancelled if a candle closes beyond the stop first.
  Trendline breakout  Three falling swing highs (or rising swing lows), 3 candles each side, on one line within
                    0.3 ATR and no candle crossing it by more than 0.3 ATR. First close beyond the line must clear it
                    by at least 0.5 ATR -> limit order on the retest (0.2 ATR beyond the line); stop 0.5 ATR on the
                    other side. Valid 20 candles; cancelled if price closes back through the line by 0.5 ATR.
  Volume reversal   (off by default; lost money in the backtest) Volume oscillator (5/10) spikes above 30% during a
                    trend, drops below 0, then crosses back above 0 as price breaks the previous candle -> enter at
                    the next open against the old trend; stop at the 5-candle swing.
Defaults (best in the Dec 2026 backtest): FVG pullback on 4H, trendline breakout on 1H.
Change with the DT_SETUPS variable, e.g. "fvg:4h,trendline:1h,fvg:1h,volume:1h".

Educational tool only, not financial advice. The guide's 20%-per-trade risk wiped out the account in every
backtest; risk 1-2% per trade.
"""
import csv
import json
import os
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone

import numpy as np
import pandas as pd
import yfinance as yf

# ───────────────────────────── Shared helpers (data, Telegram, spot gap) ─────────────────────────────
ASSETS = {
    # name:      Yahoo symbol, kind
    "XAUUSD": ("GC=F", "metal"),     # COMEX gold futures (trades ~$10-40 above spot XAUUSD)
    "XAGUSD": ("SI=F", "metal"),     # COMEX silver futures
    "BTCUSD": ("BTC-USD", "crypto"),
    "NIFTY":  ("^NSEI", "index"),
    "SENSEX": ("^BSESN", "index"),   # moves almost identically to Nifty
}


TIMEFRAMES = {
    #        Yahoo interval, history, bar seconds, mode, higher timeframe
    "5m":  ("5m", "60d", 300, "Active", "60"),
    "15m": ("15m", "60d", 900, "Intraday", "60"),
    "1h":  ("60m", "730d", 3600, "Standard", "D"),
}


IST = 19800          # IST offset in seconds


def fetch(interval, period, symbols):
    """Download OHLCV for several symbols in one request. Returns {symbol: DataFrame}."""
    for attempt in range(3):
        try:
            raw = yf.download(symbols, period=period, interval=interval, group_by="ticker",
                              auto_adjust=False, progress=False, threads=False)
            out = {}
            for s in symbols:
                try:
                    df = raw[s].dropna(subset=["Open", "High", "Low", "Close"])
                except KeyError:
                    continue
                if len(df):
                    out[s] = df
            if out:
                for s in [s for s in symbols if s not in out]:   # retry anything the batch left out
                    for retry in range(2):
                        time.sleep(3)
                        try:
                            df = yf.download(s, period=period, interval=interval, auto_adjust=False,
                                             progress=False, multi_level_index=False)
                            df = df.dropna(subset=["Open", "High", "Low", "Close"])
                            if len(df):
                                out[s] = df
                                break
                        except Exception as e:
                            print(f"retry {s} {interval} failed: {e}", file=sys.stderr)
                return out
        except Exception as e:  # network hiccup / rate limit
            print(f"download {interval} attempt {attempt + 1} failed: {e}", file=sys.stderr)
        time.sleep(5 * (attempt + 1))
    return {}


def to_arrays(df, bar_sec, now_ts):
    t = (df.index.tz_convert("UTC") if df.index.tz is not None else df.index.tz_localize("UTC"))
    t = np.array([int(x.timestamp()) for x in t])
    keep = t + bar_sec <= now_ts            # closed bars only
    vol = df["Volume"].fillna(0).to_numpy(float) if "Volume" in df else np.zeros(len(df))
    o = df["Open"].to_numpy(float)[keep]
    h = df["High"].to_numpy(float)[keep]
    l = df["Low"].to_numpy(float)[keep]
    c = df["Close"].to_numpy(float)[keep]
    # Bad-tick filter: cap wicks on candles whose range is > 8x the typical range of the last 50 candles
    rng = h - l
    typical = pd.Series(rng).rolling(50, min_periods=10).median().shift(1).bfill().to_numpy()
    bad = rng > 8 * np.maximum(typical, 1e-12)
    body_hi, body_lo = np.maximum(o, c), np.minimum(o, c)
    h = np.where(bad, np.minimum(h, body_hi + 2 * typical), h)
    l = np.where(bad, np.maximum(l, body_lo - 2 * typical), l)
    return {"t": t[keep], "o": o, "h": h, "l": l, "c": c, "v": vol[keep]}


def ema(x, n):
    return pd.Series(x).ewm(span=n, adjust=False).mean().to_numpy()


def rma(x, n):
    return pd.Series(x).ewm(alpha=1.0 / n, adjust=False).mean().to_numpy()


def in_session(kind, ts):
    m = ((ts + IST) % 86400) // 60
    wd = ((ts + IST) // 86400 + 4) % 7          # 0 = Sunday
    if kind == "metal":
        return 750 <= m < 1290 and 1 <= wd <= 5   # 12:30-21:30 IST, Mon-Fri
    if kind == "index":
        return 570 <= m < 900                     # 09:30-15:00 IST
    return True


def fmt(x):
    return f"{x:,.2f}"


def ist(ts):
    return datetime.fromtimestamp(ts + IST, tz=timezone.utc).strftime("%d %b %H:%M IST")


def send(text):
    token, chat = os.environ.get("TELEGRAM_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat:
        print("[dry run]\n" + text + "\n")
        return True
    data = urllib.parse.urlencode({"chat_id": chat, "text": text}).encode()
    for attempt in range(3):
        try:
            with urllib.request.urlopen(f"https://api.telegram.org/bot{token}/sendMessage", data, timeout=20) as r:
                return r.status == 200
        except Exception as e:
            detail = ""
            try:
                detail = " - " + e.read().decode()[:200]          # Telegram's own explanation
            except Exception:
                pass
            print(f"telegram attempt {attempt + 1} failed: {e}{detail}", file=sys.stderr)
            time.sleep(3)
    return False


SPOT_API = {"XAUUSD": ("GC=F", "XAU"), "XAGUSD": ("SI=F", "XAG")}
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130 Safari/537.36",
      "Accept": "application/json"}


def _get_json(url):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.load(r)


def spot_price(metal):
    """Spot price for XAU or XAG, trying three free sources in turn. Returns None if all fail."""
    sources = [
        # Swissquote public quote feed: list of platforms, each with bid/ask
        ("swissquote", f"https://forex-data-feed.swissquote.com/public-quotes/bboquotes/instrument/{metal}/USD",
         lambda d: (d[0]["spreadProfilePrices"][0]["bid"] + d[0]["spreadProfilePrices"][0]["ask"]) / 2),
        ("gold-api", f"https://api.gold-api.com/price/{metal}", lambda d: d["price"]),
        ("goldprice.org", "https://data-asg.goldprice.org/dbXRates/USD",
         lambda d: d["items"][0]["xauPrice" if metal == "XAU" else "xagPrice"]),
    ]
    for name, url, pick in sources:
        try:
            v = float(pick(_get_json(url)))
            if v > 0:
                return v
        except Exception as e:
            print(f"spot {metal} via {name} failed: {e}", file=sys.stderr)
    return None


def spot_gaps():
    """Current futures-minus-spot gap for gold and silver, e.g. {"XAUUSD": 23.4}. Missing on failure."""
    gaps = {}
    try:
        fut = yf.download([f for f, _ in SPOT_API.values()], period="1d", interval="1m",
                          group_by="ticker", auto_adjust=False, progress=False, threads=False)
    except Exception as e:
        print(f"futures quote failed: {e}", file=sys.stderr)
        return gaps
    for name, (fsym, metal) in SPOT_API.items():
        try:
            f_last = float(fut[fsym]["Close"].dropna().iloc[-1])
            spot = spot_price(metal)
            if spot is None:
                continue                          # keep using the saved gap readings
            gap = f_last - spot
            if abs(gap) < 0.03 * spot:            # sanity check: ignore obviously bad quotes
                gaps[name] = gap
        except Exception as e:
            print(f"spot gap {name} failed: {e}", file=sys.stderr)
    return gaps


def smooth_gaps(state, fresh):
    """Keep the last 12 readings per metal and use their median (fetch-timing noise cancels out)."""
    hist = state.setdefault("gap_hist", {})
    out = {}
    for name in SPOT_API:
        h = hist.get(name, [])
        if name in fresh:
            h = (h + [round(fresh[name], 3)])[-12:]
        hist[name] = h
        if h:
            out[name] = float(np.median(h))
    return out


def spot_block(name, levels, gaps):
    if name not in gaps or not levels:
        return ""
    g = gaps[name]
    lines = "\n".join(f"{k} {fmt(v - g)}" for k, v in levels.items())
    return (f"\n\nSpot {name} equivalent (futures {g:+.2f} vs spot):\n{lines}")


STATE_FILE = "ema_state.json"
LOG_FILE = "ema_signals_log.csv"
STOP_SWING = 5
STOP_ATR = 1.0
TARGET_R = 3.0
DEFAULT_TIMEFRAMES = "15m,1h"      # backtest: 1H +0.12R/trade, 15m about breakeven, 5m lost money
HEARTBEAT_HOUR_IST = 9             # daily "still running" message after 09:00 IST


# ───────────────────────────── Guide strategies ─────────────────────────────
STATE_FILE = "dt_state.json"
LOG_FILE = "dt_signals_log.csv"
DEFAULT_SETUPS = "fvg:4h,trendline:1h"
PLANS = (1, 2, 3)                 # every alert shows 1:1, 1:2 and 1:3 targets; the trade is followed until 1:3 or the stop
HEARTBEAT_HOUR_IST = 9
COST = {"XAUUSD": 0.0005, "XAGUSD": 0.0009, "BTCUSD": 0.0006, "NIFTY": 0.00045, "SENSEX": 0.00045}
TF_SPEC = {"15m": ("15m", "60d", 900, None), "1h": ("60m", "60d", 3600, None), "4h": ("60m", "180d", 14400, "4h")}
NAMES = {"fvg": "FVG pullback", "trendline": "Trendline breakout", "volume": "Volume reversal"}


def resample_4h(df):
    df = df.copy()
    idx = df.index.tz_convert("UTC") if df.index.tz is not None else df.index.tz_localize("UTC")
    df.index = idx
    agg = {"Open": "first", "High": "max", "Low": "min", "Close": "last"}
    if "Volume" in df:
        agg["Volume"] = "sum"
    return df.resample("4h", origin="epoch").agg(agg).dropna(subset=["Open", "High", "Low", "Close"])


def prep(d):
    t, o, h, l, c, v = d["t"], d["o"], d["h"], d["l"], d["c"], d["v"]
    prev = np.concatenate([[c[0]], c[:-1]])
    tr = np.maximum(h - l, np.maximum(abs(h - prev), abs(l - prev)))
    v5, v10 = ema(v, 5), ema(v, 10)
    vo = np.where(v10 > 0, 100 * (v5 - v10) / np.where(v10 > 0, v10, 1), 0.0)
    return {"n": len(c), "t": t, "o": o, "h": h, "l": l, "c": c, "v": v, "e50": ema(c, 50), "atr": rma(tr, 14), "vo": vo}


def pivots(D, w=3):
    H, L, n = D["h"], D["l"], D["n"]
    ph, pl = [], []
    for k in range(w, n - w):
        win_h = np.concatenate([H[k - w:k], H[k + 1:k + w + 1]])
        win_l = np.concatenate([L[k - w:k], L[k + 1:k + w + 1]])
        if H[k] > win_h.max():
            ph.append(k)
        if L[k] < win_l.min():
            pl.append(k)
    return ph, pl


def decide_fvg(D, i, st, has_order):
    H, L, C, a, e50 = D["h"], D["l"], D["c"], D["atr"][i], D["e50"]
    if L[i] > H[i - 2] and L[i] - H[i - 2] >= 1.0 * a and C[i] > e50[i]:
        top, bot = float(L[i]), float(H[i - 2])
        sl = bot - 0.1 * a
        return {"d": 1, "px": top, "sl": sl, "exp": i + 20, "cancel": lambda j, sl=sl: C[j] < sl,
                "why": f"bullish fair value gap {fmt(bot)}-{fmt(top)}, price above the 50 EMA"}
    if H[i] < L[i - 2] and L[i - 2] - H[i] >= 1.0 * a and C[i] < e50[i]:
        bot, top = float(H[i]), float(L[i - 2])
        sl = top + 0.1 * a
        return {"d": -1, "px": bot, "sl": sl, "exp": i + 20, "cancel": lambda j, sl=sl: C[j] > sl,
                "why": f"bearish fair value gap {fmt(bot)}-{fmt(top)}, price below the 50 EMA"}
    return None


def decide_trendline(D, i, st, has_order):
    if "ph" not in st:
        st["ph"], st["pl"] = pivots(D, 3)
        st["used"] = set()
    H, L, C, atr = D["h"], D["l"], D["c"], D["atr"]
    a = atr[i]
    for d in (1, -1):
        arr = [x for x in (st["ph"] if d > 0 else st["pl"]) if x + 3 <= i and x >= i - 150]
        if len(arr) < 3:
            continue
        p1, p2, p3 = arr[-3:]
        P = H if d > 0 else L
        if d > 0 and not (H[p1] > H[p2] > H[p3]):
            continue
        if d < 0 and not (L[p1] < L[p2] < L[p3]):
            continue
        slope = (P[p3] - P[p1]) / (p3 - p1)
        y = lambda x, p1=p1, P1=P[p1], slope=slope: P1 + slope * (x - p1)
        if abs(P[p2] - y(p2)) > 0.3 * atr[p2]:
            continue
        if any((H[x] > y(x) + 0.3 * atr[x]) if d > 0 else (L[x] < y(x) - 0.3 * atr[x]) for x in range(p1, p3 + 1)):
            continue
        key = (d, p3)
        if key in st["used"]:
            continue
        if (C[i] > y(i)) if d > 0 else (C[i] < y(i)):
            st["used"].add(key)
            if (C[i] < y(i) + 0.5 * a) if d > 0 else (C[i] > y(i) - 0.5 * a):
                continue                                         # weak break: likely false breakout
            return {"d": d, "px": y(i + 1) + d * 0.2 * a, "sl": y(i + 1) - d * 0.5 * a, "exp": i + 20,
                    "cancel": (lambda j, y=y, a=a: C[j] < y(j) - 0.5 * a) if d > 0 else (lambda j, y=y, a=a: C[j] > y(j) + 0.5 * a),
                    "line": y, "a": a,
                    "why": f"clear break of a 3-touch {'falling' if d > 0 else 'rising'} trendline (now at {fmt(y(i))}); entry on the retest"}
    return None


def decide_volume(D, i, st, has_order):
    if has_order:
        return None
    vo, C, H, L, e50, atr = D["vo"], D["c"], D["h"], D["l"], D["e50"], D["atr"]
    if st.get("stage") and i - st["t"] > 30:
        st["stage"] = 0
    if not st.get("stage") and vo[i] > 30 and vo[i - 1] <= 30:
        st.update(stage=1, t=i, d=1 if C[i] < e50[i] else -1)
        return None
    if st.get("stage") == 1 and vo[i] < 0:
        st.update(stage=2, t=i)
        return None
    if st.get("stage") == 2 and vo[i] > 0 and vo[i - 1] <= 0 and ((C[i] > H[i - 1]) if st["d"] > 0 else (C[i] < L[i - 1])):
        d = st["d"]
        st["stage"] = 0
        lo, hi, a = float(L[i - 4:i + 1].min()), float(H[i - 4:i + 1].max()), atr[i]
        return {"d": d, "mkt": True, "exp": i + 1,
                "sl_at": (lambda e: min(lo, e - 0.3 * a)) if d > 0 else (lambda e: max(hi, e + 0.3 * a)),
                "why": "volume spike, fade below the middle line, then volume back above it as price turns"}
    return None


DECIDERS = {"fvg": decide_fvg, "trendline": decide_trendline, "volume": decide_volume}


def replay(name, strat, tf, D, bar_sec):
    """Run one strategy over the candles. Returns (events, open-trade text)."""
    O, H, L, C, T = D["o"], D["h"], D["l"], D["c"], D["t"]
    tag = f"{name} {tf} [{NAMES[strat]}]"
    decide = DECIDERS[strat]
    ev, st = [], {}
    pos = order = None

    def add(i, kind, text, levels=None, key="", res=None):
        ts = int(T[i]) + bar_sec
        ev.append((ts, f"{name}|{tf}|{strat}|{kind}|{ts}|{key}", kind, text, levels or {}, res or {}))

    def targets(e, s, R):
        return {k: e + s * k * R for k in PLANS}

    for i in range(60, D["n"]):
        if order and not pos:
            s = order["d"]
            if order.get("line"):
                order["px"] = order["line"](i) + s * 0.2 * order["a"]
                order["sl"] = order["line"](i) - s * 0.5 * order["a"]
            if i > order["exp"] or (order.get("cancel") and order["cancel"](i)):
                if not order.get("mkt"):
                    add(i, "CANCEL", f"CANCELLED {tag}: {'not filled in time' if i > order['exp'] else 'setup invalidated'}.\n"
                        f"Remove the {'buy' if s > 0 else 'sell'} limit.", key=str(int(T[order["i"]])))
                order = None
            elif order.get("mkt") or ((L[i] <= order["px"]) if s > 0 else (H[i] >= order["px"])):
                e = float(O[i]) if order.get("mkt") else float(min(O[i], order["px"]) if s > 0 else max(O[i], order["px"]))
                sl = order["sl_at"](e) if order.get("sl_at") else order["sl"]
                R = s * (e - sl)
                if R > 0:
                    tps = targets(e, s, R)
                    pos = {"d": s, "e": e, "sl": float(sl), "tps": tps, "hit": [], "R": R, "i": i}
                    add(i, "FILLED", f"FILLED {tag} {'BUY' if s > 0 else 'SELL'} at {fmt(e)}\nSL {fmt(sl)}\n"
                        + "\n".join(f"Target 1:{k} {fmt(v)}" for k, v in tps.items()),
                        {"Entry": e, "SL": sl, **{f"Target 1:{k}": v for k, v in tps.items()}}, key=str(int(T[order["i"]])))
                order = None
        if pos:
            s, x, why = pos["d"], None, ""
            last = max(PLANS)
            if (L[i] <= pos["sl"]) if s > 0 else (H[i] >= pos["sl"]):     # stop checked first (conservative)
                x, why = (min(O[i], pos["sl"]) if s > 0 else max(O[i], pos["sl"])), "stop loss"
            else:
                for k in PLANS:
                    v = pos["tps"][k]
                    if k not in pos["hit"] and ((H[i] >= v) if s > 0 else (L[i] <= v)):
                        pos["hit"].append(k)
                        if k == last:
                            x, why = v, f"1:{k} target"
                        else:
                            add(i, "TARGET", f"TARGET 1:{k} HIT {tag} at {fmt(v)}\n1:{k} plan: close the trade here (+{k}R).\n"
                                + "Still open for: " + ", ".join(f"1:{q} {fmt(pos['tps'][q])}" for q in PLANS if q > k)
                                + f"\nStop stays at {fmt(pos['sl'])}.", {f"1:{k} target": v}, key=f"{int(T[pos['i']])}-{k}")
            if x is not None:
                r = s * (x - pos["e"]) / pos["R"]
                res = {k: (float(k) if k in pos["hit"] else round(r, 2)) for k in PLANS}
                add(i, "EXIT", f"EXIT {tag} {'LONG' if s > 0 else 'SHORT'}\nClosed at {fmt(x)} by {why}.\n"
                    + "\n".join(f"1:{k} plan: {v:+.2f}R" for k, v in res.items()) + "\n(before costs)",
                    {"Closed at": x}, key=str(int(T[pos["i"]])), res=res)
                pos = None
            continue
        o = decide(D, i, st, order is not None)
        if o:
            if order and not order.get("mkt"):
                add(i, "CANCEL", f"CANCELLED {tag}: replaced by a newer setup.\nRemove the previous limit.", key=str(int(T[order["i"]])))
            o["i"] = i
            order = o
            s = o["d"]
            if o.get("mkt"):
                add(i, "SIGNAL", f"{'BUY' if s > 0 else 'SELL'} NOW {tag}\nWhy: {o['why']}.\nEnter at the next candle's open "
                    f"(~{fmt(C[i])}); stop at the 5-candle swing.\nTargets 1:1, 1:2 and 1:3 follow in the FILLED message.\nRisk 1-2% of your account.", {}, key=str(int(T[i])))
            else:
                r_ = s * (o["px"] - o["sl"])
                tps = targets(o["px"], s, r_)
                add(i, "ORDER", f"{'BUY' if s > 0 else 'SELL'} LIMIT {tag}\nWhy: {o['why']}.\nEntry {fmt(o['px'])}\nSL {fmt(o['sl'])}\n"
                    + "\n".join(f"Target 1:{k} {fmt(v)}" for k, v in tps.items())
                    + f"\nValid for 20 candles (until {ist(int(T[i]) + bar_sec * 21)}).\nRisk 1-2% of your account, not 20%.",
                    {"Entry": o["px"], "SL": o["sl"], **{f"Target 1:{k}": v for k, v in tps.items()}}, key=str(int(T[i])))
    open_txt = None
    if pos:
        open_txt = (f"{tag}: {'LONG' if pos['d'] > 0 else 'SHORT'} from {fmt(pos['e'])}, SL {fmt(pos['sl'])}, "
                    + ", ".join(f"1:{k} {fmt(v)}{' (hit)' if k in pos['hit'] else ''}" for k, v in pos["tps"].items()))
    elif order and not order.get("mkt"):
        open_txt = f"{tag}: {'buy' if order['d'] > 0 else 'sell'} limit {fmt(order['px'])} waiting"
    return ev, open_txt


def load_state():
    try:
        with open(STATE_FILE) as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {"sent": [], "gap_hist": {}}


def save_state(s):
    s["sent"] = s.get("sent", [])[-3000:]
    with open(STATE_FILE, "w") as f:
        json.dump(s, f, indent=1, sort_keys=True)


def log_row(ts, asset, tf, kind, text):
    new = not os.path.exists(LOG_FILE)
    with open(LOG_FILE, "a", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["time_ist", "asset", "timeframe", "event", "details"])
        w.writerow([ist(ts), asset, tf, kind, text.replace("\n", " | ")])


def main():
    now = int(time.time())
    state = load_state()
    first = "started" not in state
    setups = []
    for item in os.environ.get("DT_SETUPS", DEFAULT_SETUPS).split(","):
        if ":" in item:
            s, tf = (x.strip() for x in item.split(":", 1))
            if s in DECIDERS and tf in TF_SPEC:
                setups.append((s, tf))
    gaps = smooth_gaps(state, spot_gaps())
    sent = set(state.get("sent", []))
    cache, outbox, errors, active = {}, [], [], []
    syms = [s for s, _ in ASSETS.values()]
    for strat, tf in setups:
        interval, period, bar_sec, res = TF_SPEC[tf]
        if (interval, period) not in cache:
            cache[(interval, period)] = fetch(interval, period, syms)
        data = cache[(interval, period)]
        for name, (sym, kind) in ASSETS.items():
            key = f"{name}|{tf}|{strat}"
            if sym not in data:
                errors.append(key)
                continue
            try:
                df = resample_4h(data[sym]) if res == "4h" else data[sym]
                D = prep(to_arrays(df, bar_sec, now))
                if strat == "volume" and np.mean(D["v"] > 0) < 0.8:
                    continue                                    # no usable volume (e.g. Nifty index)
                events, open_txt = replay(name, strat, tf, D, bar_sec)
            except Exception as e:
                print(f"{key} failed: {e}", file=sys.stderr)
                errors.append(key)
                continue
            if open_txt:
                active.append(open_txt)
            for ts, eid, kind_ev, text, levels, res in events:
                if eid in sent:
                    continue
                sent.add(eid)
                if first or now - ts > 2 * bar_sec + 1800:
                    continue
                outbox.append((ts, name, tf, kind_ev, text + spot_block(name, levels, gaps), res))
    rank = {"CANCEL": 0, "EXIT": 1, "FILLED": 2, "ORDER": 3, "SIGNAL": 3}
    rank["TARGET"] = 1
    stats = state.setdefault("stats", {})
    for ts, name, tf, kind_ev, text, res in sorted(outbox, key=lambda e: (e[0], rank.get(e[3], 9))):
        if send(text):
            log_row(ts, name, tf, kind_ev, text)
            for k, r in res.items():                      # running results per target plan
                p = stats.setdefault(f"1:{k}", {"win": 0, "loss": 0, "R": 0.0})
                p["win" if r > 0 else "loss"] += 1
                p["R"] = round(p["R"] + r, 2)
            state["since_hb"] = state.get("since_hb", 0) + 1
    state["sent"] = list(sent)
    if first:
        state["started"] = now
        send("10X-guide alerts started.\nSetups: " + ", ".join(f"{NAMES[s]} {tf}" for s, tf in setups)
             + "\nAssets: " + ", ".join(ASSETS) + "\nEvery alert shows 1:1, 1:2 and 1:3 targets; exits report the result for each plan.\nRisk 1-2% per trade: the guide's 20% "
               "wiped out the account in every backtest.")
    today = datetime.fromtimestamp(now + IST, tz=timezone.utc)
    if not first and today.hour >= HEARTBEAT_HOUR_IST and state.get("last_hb") != today.strftime("%Y-%m-%d"):
        msg = (f"10X-guide alerts running ({today.strftime('%d %b')}).\nAlerts since last check-in: {state.get('since_hb', 0)}\n"
               + ("Active:\n" + "\n".join(active) if active else "Nothing active.")
               + ("\nResults so far (before costs):\n" + "\n".join(
                   f"{k} plan: {v['win']} profit / {v['loss']} loss, {v['R']:+.1f}R" for k, v in sorted(stats.items()))
                  if stats else "")
               + (f"\nData problems: {', '.join(errors)}" if errors else ""))
        if send(msg):
            state["last_hb"], state["since_hb"] = today.strftime("%Y-%m-%d"), 0
    save_state(state)
    if errors:
        print("Data unavailable for: " + ", ".join(errors), file=sys.stderr)


if __name__ == "__main__":
    main()
