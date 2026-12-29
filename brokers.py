"""Upstox and Zerodha (Kite Connect) calls. Read-only: no order placement exists in this app."""
import hashlib, threading, time
from datetime import date, timedelta
from urllib.parse import quote, urlencode
import requests

UP, KITE = "https://api.upstox.com", "https://api.kite.trade"

class BrokerError(Exception):
    pass

_rl, _last = threading.Lock(), [0.0]

def rget(url, **kw):
    """requests.get with a shared speed limit (about 6 calls a second) and automatic retry when Upstox/Cloudflare answers 429."""
    for attempt in range(4):
        with _rl:
            wait = 0.16 - (time.time() - _last[0])
            if wait > 0: time.sleep(wait)
            _last[0] = time.time()
        r = requests.get(url, **kw)
        if r.status_code not in (429, 503): return r
        try: ra = float(r.headers.get("Retry-After", 0))
        except ValueError: ra = 0
        time.sleep(ra or 2.5 * (attempt + 1))
    return r

def _check(r, who):
    if r.status_code in (401, 403):
        raise BrokerError(f"{who} session expired or not authorised. Reconnect it from the dashboard.")
    if r.status_code == 429:
        raise BrokerError(f"{who} is rate-limiting requests right now (error 429). Wait a minute and try again; the app already slowed itself down and retried.")
    if not r.ok:
        raise BrokerError(f"{who} returned {r.status_code}: {r.text[:150]}")
    return r.json()

def upstox_login_url(client_id, redirect_uri, state):
    return UP + "/v2/login/authorization/dialog?" + urlencode(
        {"client_id": client_id, "redirect_uri": redirect_uri, "response_type": "code", "state": state})

def upstox_exchange(client_id, secret, redirect_uri, code):
    r = requests.post(UP + "/v2/login/authorization/token", timeout=20, headers={"Accept": "application/json"},
                      data={"code": code, "client_id": client_id, "client_secret": secret,
                            "redirect_uri": redirect_uri, "grant_type": "authorization_code"})
    return _check(r, "Upstox")["access_token"]

def kite_login_url(api_key):
    return "https://kite.zerodha.com/connect/login?v=3&api_key=" + quote(api_key)

def kite_exchange(api_key, secret, request_token):
    checksum = hashlib.sha256((api_key + request_token + secret).encode()).hexdigest()
    r = requests.post(KITE + "/session/token", timeout=20, headers={"X-Kite-Version": "3"},
                      data={"api_key": api_key, "request_token": request_token, "checksum": checksum})
    return _check(r, "Zerodha")["data"]["access_token"]

def _row(src, sym, isin, qty, avg, ltp, tag="", margin=0):
    qty, avg, ltp = qty or 0, avg or 0, ltp or 0
    return {"source": src, "symbol": sym, "isin": isin, "qty": qty, "avg": avg, "ltp": ltp, "tag": tag, "margin": margin or 0,
            "value": round(qty * ltp, 2), "pnl_pct": round((ltp / avg - 1) * 100, 2) if avg else None}

def kite_holdings(api_key, token):
    r = requests.get(KITE + "/portfolio/holdings", timeout=20,
                     headers={"X-Kite-Version": "3", "Authorization": f"token {api_key}:{token}"})
    out = []
    for h in _check(r, "Zerodha")["data"]:
        q = (h.get("quantity") or 0) + (h.get("t1_quantity") or 0)
        out.append(_row("Zerodha", h.get("tradingsymbol"), h.get("isin"), q, h.get("average_price"), h.get("last_price"), "MTF" if str(h.get("product", "")).upper() == "MTF" else ""))
        m = h.get("mtf") if isinstance(h.get("mtf"), dict) else {}
        if (m.get("quantity") or 0) > 0:  # MTF part of the holding, if the broker reports it separately
            out.append(_row("Zerodha", h.get("tradingsymbol"), h.get("isin"), m.get("quantity"), m.get("average_price"), h.get("last_price"), "MTF", m.get("initial_margin")))
    return [o for o in out if o["qty"]]

def _uh(token):
    return {"Accept": "application/json", "Authorization": f"Bearer {token}"}

def upstox_holdings(token):
    r = requests.get(UP + "/v2/portfolio/long-term-holdings", headers=_uh(token), timeout=20)
    return [_row("Upstox", h.get("trading_symbol") or h.get("tradingsymbol"), h.get("isin"), h.get("quantity"),
                 h.get("average_price"), h.get("last_price")) for h in _check(r, "Upstox")["data"]]

_cache = {}

def daily_candles(token, instrument_key, days=260):
    hit = _cache.get((instrument_key, days))
    if hit and time.time() - hit[0] < 6 * 3600:
        return hit[1]
    to = date.today()
    path = f"/v3/historical-candle/{quote(instrument_key, safe='')}/days/1/{to}/{to - timedelta(days=int(days * 1.6))}"
    rows = _check(rget(UP + path, headers=_uh(token), timeout=20), "Upstox")["data"]["candles"]
    out = sorted(({"date": c[0][:10], "open": c[1], "high": c[2], "low": c[3], "close": c[4], "volume": c[5]}
                  for c in rows), key=lambda x: x["date"])[-days:]
    _cache[(instrument_key, days)] = (time.time(), out)
    return out

def fundamentals(token, isin, endpoint, params=None):
    """Upstox Company Fundamentals API: /v2/fundamentals/{isin}/{endpoint}."""
    if not isin:
        raise BrokerError("No ISIN for this stock.")
    r = rget(f"{UP}/v2/fundamentals/{isin}/{endpoint}", headers=_uh(token), params=params, timeout=20)
    j = _check(r, "Upstox")
    return j.get("data", j)

_ltp = {}

def ltp(token, keys, ttl=300):
    """Live prices from Upstox market quotes, cached for ttl seconds. Returns ({key: price}, newest fetch time)."""
    now = time.time(); need = [k for k in set(keys) if k not in _ltp or now - _ltp[k][0] > ttl]
    for i in range(0, len(need), 100):
        r = rget(UP + "/v2/market-quote/ltp", params={"instrument_key": ",".join(need[i:i + 100])}, headers=_uh(token), timeout=20)
        for v in (_check(r, "Upstox").get("data") or {}).values():
            if v.get("instrument_token") and v.get("last_price") is not None: _ltp[v["instrument_token"]] = (now, v["last_price"])
    got = [k for k in keys if k in _ltp]
    return {k: _ltp[k][1] for k in got}, max([_ltp[k][0] for k in got] or [0])

def kite_cash(api_key, token):
    r = requests.get(KITE + "/user/margins", headers={"X-Kite-Version": "3", "Authorization": f"token {api_key}:{token}"}, timeout=20)
    a = ((_check(r, "Zerodha").get("data") or {}).get("equity") or {}).get("available") or {}
    return a.get("live_balance") if a.get("live_balance") is not None else a.get("cash")

def upstox_cash(token):
    r = requests.get(UP + "/v2/user/get-funds-and-margin", params={"segment": "SEC"}, headers=_uh(token), timeout=20)
    d = _check(r, "Upstox").get("data") or {}
    e = d.get("equity") or d
    return {"cash": e.get("notional_cash"), "margin": e.get("available_margin")}

def upstox_mtf(token):
    """Best effort: the MTF positions endpoint is not confirmed, so any failure just returns nothing (see the Diagnostics page)."""
    try:
        r = requests.get(UP + "/v2/portfolio/mtf-positions", headers=_uh(token), timeout=20)
        if not r.ok: return []
        out = []
        for h in r.json().get("data") or []:
            tok = h.get("instrument_token") or ""
            out.append(_row("Upstox", h.get("trading_symbol") or h.get("tradingsymbol"), h.get("isin") or (tok.split("|")[1] if "|" in tok else None), h.get("quantity"), h.get("average_price"), h.get("last_price"), "MTF"))
        return [o for o in out if o["qty"]]
    except Exception:
        return []

def _kh(key, token): return {"X-Kite-Version": "3", "Authorization": f"token {key}:{token}"}

def kite_positions(key, token):
    d = _check(requests.get(KITE + "/portfolio/positions", headers=_kh(key, token), timeout=20), "Zerodha").get("data") or {}
    return [dict(source="Zerodha", symbol=p.get("tradingsymbol"), product=p.get("product"), qty=p.get("quantity") or 0, avg=p.get("average_price") or 0, ltp=p.get("last_price") or 0, pnl=p.get("pnl") or 0,
                 bought=p.get("day_buy_quantity") or 0, sold=p.get("day_sell_quantity") or 0) for p in (d.get("net") or [])]

def kite_trades(key, token):
    d = _check(requests.get(KITE + "/trades", headers=_kh(key, token), timeout=20), "Zerodha").get("data") or []
    return [dict(source="Zerodha", time=str(t.get("fill_timestamp") or t.get("exchange_timestamp") or "")[-8:], symbol=t.get("tradingsymbol"), side=t.get("transaction_type"), qty=t.get("quantity") or 0, price=t.get("average_price") or 0, product=t.get("product")) for t in d]

def upstox_positions(token):
    d = _check(requests.get(UP + "/v2/portfolio/short-term-positions", headers=_uh(token), timeout=20), "Upstox").get("data") or []
    return [dict(source="Upstox", symbol=p.get("trading_symbol") or p.get("tradingsymbol"), product=p.get("product"), qty=p.get("quantity") or 0, avg=p.get("average_price") or 0, ltp=p.get("last_price") or 0, pnl=p.get("pnl") or 0,
                 bought=p.get("day_buy_quantity") or 0, sold=p.get("day_sell_quantity") or 0) for p in d]

def upstox_trades(token):
    d = _check(requests.get(UP + "/v2/order/trades/get-trades-for-day", headers=_uh(token), timeout=20), "Upstox").get("data") or []
    return [dict(source="Upstox", time=str(t.get("exchange_timestamp") or t.get("order_timestamp") or "")[-8:], symbol=t.get("trading_symbol") or t.get("tradingsymbol"), side=t.get("transaction_type"), qty=t.get("quantity") or 0, price=t.get("average_price") or t.get("price") or 0, product=t.get("product")) for t in d]
