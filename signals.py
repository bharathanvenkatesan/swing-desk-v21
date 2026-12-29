"""Early warning signals for holdings and paper trades. Pure functions on daily candles: no network, no DB.
Each signal is one plain-English check. A stock is 'credibly turning' only when several checks agree (see BEAR/BULL below)."""

def ema_series(v, n):
    if len(v) < n: return []
    k, e = 2 / (n + 1), sum(v[:n]) / n; out = [None] * (n - 1) + [e]
    for x in v[n:]:
        e = x * k + e * (1 - k); out.append(e)
    return out

def rsi_series(v, n=14):
    out = [None] * len(v)
    if len(v) <= n: return out
    ag = sum(max(v[i] - v[i - 1], 0) for i in range(1, n + 1)) / n; al = sum(max(v[i - 1] - v[i], 0) for i in range(1, n + 1)) / n
    out[n] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
    for i in range(n + 1, len(v)):
        d = v[i] - v[i - 1]; ag = (ag * (n - 1) + max(d, 0)) / n; al = (al * (n - 1) + max(-d, 0)) / n
        out[i] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
    return out

def adx_di(c, n=14):
    """Returns (ADX, +DI, -DI) at the last bar, Wilder smoothing."""
    if len(c) < 2 * n + 2: return None
    tr, pdm, mdm = [], [], []
    for i in range(1, len(c)):
        h, l, ph, pl, pc = c[i]["high"], c[i]["low"], c[i - 1]["high"], c[i - 1]["low"], c[i - 1]["close"]
        tr.append(max(h - l, abs(h - pc), abs(l - pc)))
        up, dn = h - ph, pl - l
        pdm.append(up if up > dn and up > 0 else 0); mdm.append(dn if dn > up and dn > 0 else 0)
    def wild(xs):
        s = sum(xs[:n]); out = [s]
        for x in xs[n:]: s = s - s / n + x; out.append(s)
        return out
    atr, p, m = wild(tr), wild(pdm), wild(mdm)
    dx, pdi, mdi = [], [], []
    for a, pp, mm in zip(atr, p, m):
        if a == 0: continue
        pi, mi = 100 * pp / a, 100 * mm / a; pdi.append(pi); mdi.append(mi); dx.append(100 * abs(pi - mi) / (pi + mi) if pi + mi else 0)
    if len(dx) < n: return None
    adx = sum(dx[:n]) / n
    for x in dx[n:]: adx = (adx * (n - 1) + x) / n
    return adx, pdi[-1], mdi[-1]

def swings(c, look=3, bars=120):
    """Indexes (in c) of confirmed swing highs and lows within the last 'bars' candles."""
    start = max(look, len(c) - bars); hs, ls = [], []
    for i in range(start, len(c) - look):
        if c[i]["high"] == max(x["high"] for x in c[i - look:i + look + 1]): hs.append(i)
        if c[i]["low"] == min(x["low"] for x in c[i - look:i + look + 1]): ls.append(i)
    return hs, ls

def double_top(c):
    """Two swing highs within 3% of each other, at least 10 sessions apart, with a neckline (lowest low between them).
    'confirmed' = latest close has broken below the neckline; 'forming' = within 2% above it."""
    hs, _ = swings(c, bars=160)
    if len(hs) < 2: return None
    for b in range(len(hs) - 1, 0, -1):
        a = hs[b - 1]; bi = hs[b]
        if bi - a < 10 or abs(c[bi]["high"] / c[a]["high"] - 1) > .03: continue
        neck = min(x["low"] for x in c[a:bi + 1]); last = c[-1]["close"]
        if last < neck: return {"state": "confirmed", "neckline": round(neck, 2), "peaks": (round(c[a]["high"], 2), round(c[bi]["high"], 2))}
        if last <= neck * 1.02: return {"state": "forming", "neckline": round(neck, 2), "peaks": (round(c[a]["high"], 2), round(c[bi]["high"], 2))}
    return None

def bearish(c, nifty_c=None):
    """Returns (count, reasons). Each reason is one early-warning check (see module doc)."""
    cl = [x["close"] for x in c]; n = len(c)
    if n < 60: return 0, []
    out = []; e50 = ema_series(cl, 50); e200 = ema_series(cl, 200) if n >= 200 else None; rs = rsi_series(cl)
    hs, ls = swings(c)
    # 1 structure: daily close below the most recent swing low
    if ls and cl[-1] < c[ls[-1]]["low"] and ls[-1] < n - 1: out.append("Broke below the last swing low ({:.2f}) on a closing basis".format(c[ls[-1]]["low"]))
    # 2 moving averages: below a falling 50 EMA (and 200 EMA when available)
    if e50[-1] and cl[-1] < e50[-1] and e50[-1] < e50[-6]:
        extra = " and below a falling 200 EMA" if e200 and e200[-1] and cl[-1] < e200[-1] and e200[-1] < e200[-6] else ""
        out.append("Closed below a falling 50-day average{}".format(extra))
    # 3 failed reclaim of the prior swing high, then a close below the prior swing low
    if len(hs) >= 2 and len(ls) >= 2 and max(cl[-20:]) < c[hs[-2]]["high"] and cl[-1] < c[ls[-2]]["low"]:
        out.append("Could not reclaim the prior swing high and closed below the prior swing low")
    # 4 volume: recent down days heavier than up days
    vols = [x["volume"] for x in c[-10:]]; dn = [c[i]["volume"] for i in range(n - 10, n) if c[i]["close"] < c[i - 1]["close"]]; up = [c[i]["volume"] for i in range(n - 10, n) if c[i]["close"] > c[i - 1]["close"]]
    avg20 = sum(x["volume"] for x in c[-30:-10]) / 20 if n >= 30 else None
    if dn and up and avg20 and sum(dn) / len(dn) > 1.3 * sum(up) / len(up) and max(dn) > 1.2 * avg20:
        out.append("Down days carry heavier volume than up days (breakdown volume)")
    # 5 momentum: RSI rejected at 50 and ADX shows sellers in control
    recent = [r for r in rs[-12:] if r is not None]
    ad = adx_di(c)
    if recent and max(recent) > 55 and rs[-1] is not None and rs[-1] <= 50 and ad and ad[0] > 20 and ad[2] > ad[1]:
        out.append("RSI fell back to 50 and ADX {:.0f} shows sellers in control (-DI above +DI)".format(ad[0]))
    # 6 divergence: higher price high with a lower RSI high
    if len(hs) >= 2 and hs[-1] > hs[-2] and rs[hs[-1]] is not None and rs[hs[-2]] is not None and c[hs[-1]]["high"] > c[hs[-2]]["high"] and rs[hs[-1]] < rs[hs[-2]]:
        out.append("Bearish divergence: higher price high, lower RSI high")
    # 7 relative weakness vs Nifty
    if nifty_c and len(nifty_c) > 11 and n > 11:
        s_ret = cl[-1] / cl[-11] - 1; n_ret = nifty_c[-1]["close"] / nifty_c[-11]["close"] - 1
        if s_ret < n_ret - .03: out.append("Lagging Nifty by {:.1f}% over 10 sessions".format((n_ret - s_ret) * 100))
    dt = double_top(c)
    if dt: out.append("Double top {} at {:.2f} (peaks {} and {}); neckline {:.2f}".format(dt["state"], dt["neckline"], dt["peaks"][0], dt["peaks"][1], dt["neckline"]))
    return len(out), out

def bullish(c, nifty_c=None):
    """Mirror of bearish: breakout, trend, volume, momentum, divergence, relative strength, and a double bottom."""
    cl = [x["close"] for x in c]; n = len(c)
    if n < 60: return 0, []
    out = []; e50 = ema_series(cl, 50); rs = rsi_series(cl); hs, ls = swings(c)
    if hs and cl[-1] > c[hs[-1]]["high"] and hs[-1] < n - 1: out.append("Closed above the last swing high ({:.2f})".format(c[hs[-1]]["high"]))
    if e50[-1] and cl[-1] > e50[-1] and e50[-1] > e50[-6]: out.append("Above a rising 50-day average")
    if hs and len(hs) >= 1 and min(x["low"] for x in c[-6:]) <= c[hs[-1]]["high"] * 1.02 and cl[-1] > c[hs[-1]]["high"] and hs[-1] < n - 6:
        out.append("Retested the breakout level and closed back above it")
    vol_up = [c[i]["volume"] for i in range(n - 10, n) if c[i]["close"] > c[i - 1]["close"]]; vol_dn = [c[i]["volume"] for i in range(n - 10, n) if c[i]["close"] < c[i - 1]["close"]]
    if vol_up and vol_dn and sum(vol_up) / len(vol_up) > 1.3 * sum(vol_dn) / len(vol_dn): out.append("Up days carry heavier volume than down days")
    recent = [r for r in rs[-12:] if r is not None]; ad = adx_di(c)
    if recent and min(recent) >= 45 and rs[-1] is not None and rs[-1] > 50 and ad and ad[0] > 20 and ad[1] > ad[2]: out.append("RSI held above 50 on the pullback and ADX {:.0f} shows buyers in control".format(ad[0]))
    if len(ls) >= 2 and ls[-1] > ls[-2] and rs[ls[-1]] is not None and rs[ls[-2]] is not None and c[ls[-1]]["low"] < c[ls[-2]]["low"] and rs[ls[-1]] > rs[ls[-2]]:
        out.append("Bullish divergence: lower price low, higher RSI low")
    if nifty_c and len(nifty_c) > 11 and n > 11 and (cl[-1] / cl[-11] - 1) > (nifty_c[-1]["close"] / nifty_c[-11]["close"] - 1) + .03: out.append("Outperforming Nifty by 3%+ over 10 sessions")
    return len(out), out

BEAR_CONFIRM, BULL_CONFIRM, ALERT = 3, 3, 2   # alert (pop-up) at 2 checks; 'credible' turn at 3 or more
