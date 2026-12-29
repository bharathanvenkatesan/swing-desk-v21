"""Scanner, retracement scan, ETFs, AI research, plain-English target statistics, journal, alerts. Manual trading only."""
import csv, datetime, gzip, io, json, math, os, random, re, secrets, threading, time
from concurrent.futures import ThreadPoolExecutor
from statistics import median
import requests
from flask import abort, flash, redirect, render_template, request, session
from markupsafe import escape
import brokers, news, technicals, signals

E = lambda x: str(escape("" if x is None else x))
UNIV = "https://www.niftyindices.com/IndexConstituent/ind_nifty500list.csv"
MASTER = "https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz"
_m = {"t": 0, "d": {}}
_st = {k: {"running": False, "done": 0, "total": 0, "msg": "No scan yet"} for k in ("stocks", "retrace", "etf", "news", "screen", "bo", "reco", "nfund", "blast")}
_gm = {}
_br = []  # breadth samples from the latest stock scan: (above 50-day, above 200-day)
THEMES = [("GOLD", "Gold"), ("SILVER", "Silver"), ("BANK", "Banking"), ("PSU", "PSU"), ("CPSE", "PSU"), ("PHARMA", "Pharma"), ("HEALTH", "Healthcare"), ("IT", "IT"), ("TECH", "IT"),
          ("MIDCAP", "Midcap"), ("MID150", "Midcap"), ("SMALL", "Smallcap"), ("NEXT 50", "Large-mid"), ("JUNIOR", "Large-mid"), ("AUTO", "Auto"), ("FMCG", "FMCG"), ("INFRA", "Infra"),
          ("ENERGY", "Energy"), ("METAL", "Metals"), ("NIFTY", "Broad market"), ("SENSEX", "Broad market")]
SKIP = ("LIQUID", "GSEC", "G-SEC", "GILT", "BOND", "OVERNIGHT", "CASH", "SDL", "T-BILL", "MONEY")

def master():
    if not _m["d"] or time.time() - _m["t"] > 86400:
        raw = json.loads(gzip.decompress(requests.get(MASTER, timeout=60).content))
        _m["d"] = {i["trading_symbol"].upper(): i for i in raw if i.get("segment") == "NSE_EQ" and i.get("trading_symbol")}; _m["t"] = time.time()
    return _m["d"]

def etf_list():
    out = []
    for s, i in master().items():
        n = (i.get("name") or "").upper()
        it = str(i.get("instrument_type") or "").upper()
        if (" ETF" in n or n.startswith("ETF") or "BEES" in n or s.endswith(("BEES", "ETF")) or "ETF" in it) and not any(x in n or x in s for x in SKIP): out.append((s, i))
    return out

def theme(sym, name):
    t = f" {sym} {name} ".upper()
    return next((v for k, v in THEMES if (f" {k} " in t or k in sym.upper() and len(k) > 3)), "Other")

def prob_hits(c, tgt, horizon):
    """Historical base rate: share of past days where the high reached +tgt within 'horizon' sessions. Not conditioned on a setup."""
    n = 0; h = 0
    for i in range(len(c) - horizon - 1):
        n += 1
        ref = c[i]["close"]
        if max(x["high"] for x in c[i + 1:i + 1 + horizon]) >= ref * (1 + tgt): h += 1
    return round(100 * h / n, 1) if n else None

def hh_hl(c, bars=150):
    """Uptrend structure: the last two swing highs AND the last two swing lows are both rising (higher highs, higher lows)."""
    seg = c[-bars:]; hs, ls = [], []
    for i in range(3, len(seg) - 3):
        h = seg[i]["high"]; l = seg[i]["low"]
        if h == max(x["high"] for x in seg[i - 3:i + 4]): hs.append(h)
        if l == min(x["low"] for x in seg[i - 3:i + 4]): ls.append(l)
    return len(hs) >= 2 and len(ls) >= 2 and hs[-1] > hs[-2] and ls[-1] > ls[-2]

def weekly_blast(c):
    """Blast-out: the last two weekly closes both above the prior multi-year resistance (highest weekly high before the last 3 weeks),
    with those weeks' lows holding that level (2% tolerance), and price not more than 12% extended."""
    W = weekly(c)
    if len(W) < 60: return None
    R = max(x["h"] for x in W[:-3]); last2 = W[-2:]
    if not all(x["c"] > R * 1.005 for x in last2): return None
    if min(x["l"] for x in last2) < R * .98: return None
    cur = W[-1]["c"]
    if cur > R * 1.12: return None
    return dict(level=round(R, 2), dist=round((cur / R - 1) * 100, 1), week=last2[0]["d"])

def lt_retest(c):
    """Weekly: did price close above a 1-5 year resistance (highest weekly high of that window) in the last 12 weeks,
    and is it now holding or retesting that level (3% below to 8% above)? Returns matched horizons or None."""
    W = weekly(c); cur = W[-1]["c"]; hits = []
    for y in range(1, 6):
        need = y * 52 + 12
        if len(W) < need: continue
        R = max(x["h"] for x in W[-need:-12])
        if any(x["c"] > R * 1.005 for x in W[-12:]) and R * .97 <= cur <= R * 1.08: hits.append((y, round(R, 2)))
    return hits or None

def pct(cl, n): return round((cl[-1] / cl[-1 - n] - 1) * 100, 2) if len(cl) > n else None
def rank(vals, v): vs = [x for x in vals if x is not None]; return 100 * sum(1 for x in vs if x <= v) / len(vs) if vs and v is not None else 50

def outcome(c, i, atr, tgt):
    e = c[i + 1]["open"]; stop, tp = e - 1.5 * atr, e * (1 + tgt / 100)
    for d, j in enumerate(range(i + 1, min(len(c), i + 31)), 1):
        if c[j]["low"] <= stop: return "stop", d  # if both touch in one candle, stop is assumed first
        if c[j]["high"] >= tp: return "hit", d
    return "none", None

def target_stats(c):
    sig = []
    for i in range(200, len(c) - 31):
        a = technicals.analyze(c[max(0, i - 299):i + 1])
        if a.get("plan") and a["score"] >= 6: sig.append((i, a["plan"]["atr"]))
    def summ(S, tgt):
        res = [outcome(c, i, atr, tgt) for i, atr in S]; days = [d for k, d in res if k == "hit"]
        return {"n": len(res), "med": median(days) if days else None,
                "h": {H: (sum(1 for k, d in res if k == "hit" and d <= H), sum(1 for k, d in res if k == "stop" and d <= H)) for H in (5, 10, 15, 20, 30)}}
    k = int(len(sig) * .6)
    return {"n": len(sig), **{t: {"all": summ(sig, t), "ins": summ(sig[:k], t), "oos": summ(sig[k:], t)} for t in (5, 10)}}

def wil(k, n):  # chance and a realistic range; consecutive-day signals overlap, so the sample is treated as n/5
    if not n: return None, None, None
    ne, p, z = max(n / 5, 1), k / n, 1.96; d = 1 + z * z / ne; ctr = (p + z * z / (2 * ne)) / d; hw = z * math.sqrt(p * (1 - p) / ne + z * z / (4 * ne * ne)) / d
    return round(100 * p), round(100 * max(0, ctr - hw)), round(100 * min(1, ctr + hw))

def num(v):
    try: return float(str(v).replace("%", "").replace(",", "").strip())
    except (TypeError, ValueError): return None

def fund_metrics(ratios, inc):
    out = {}
    for r in (ratios if isinstance(ratios, list) else []):
        n = str(r.get("name", "")).strip().lower()
        if n in ("p/e", "pe"): out["pe"], out["spe"] = num(r.get("company_value")), num(r.get("sector_value"))
        elif n in ("roe", "roce"): out[n] = num(r.get("company_value"))
    cats = {x.get("category"): x.get("history", []) for x in (inc or {}).get("income_statement", [])} if isinstance(inc, dict) else {}
    for cat, k in (("revenue", "rev"), ("net_profit", "profit")):
        h = cats.get(cat) or []; out[k] = num(h[0].get("change")) if h and isinstance(h[0], dict) else None
    return out

def fund_score(m):
    pts = mx = 0
    for k, good, ok, w in (("roe", 15, 10, 2), ("roce", 15, 10, 2), ("rev", 10, 0, 2), ("profit", 10, 0, 2)):
        v = m.get(k)
        if v is not None: mx += w; pts += w if v >= good else w / 2 if v > ok else 0
    if m.get("pe") and m.get("spe"): mx += 1; pts += 1 if m["pe"] <= m["spe"] * 1.2 else 0
    return round(pts / mx * 10, 1) if mx >= 3 else None

def next_date(ca, word):
    today, best = time.strftime("%Y-%m-%d"), None
    for it in (ca if isinstance(ca, list) else []):
        t = json.dumps(it).lower()
        if any(w in t for w in word):
            ds = [d for d in re.findall(r"\d{4}-\d{2}-\d{2}", t) if d >= today]
            if ds and (best is None or min(ds) < best): best = min(ds)
    return best

def swing_plan(a):
    i = a["indicators"]; px, atr, s20 = i["close"], i["atr"], i["sma20"]
    if not atr: return None
    sup = [x for x in a["support"] if x < px]; res = [x for x in a["resistance"] if x > px]; sn = max(sup) if sup else None; rn = min(res) if res else None; why = []
    if s20 and px - s20 > 1.5 * atr:
        kind = "Pullback entry"; base = max(s20, sn or 0); lo, hi = base - .25 * atr, base + .25 * atr
        why.append("Price is more than 1.5 ATR above its 20-day average ({:.2f}); buying now chases the move, so wait for a dip into the zone".format(s20))
    elif rn and rn - px <= 1.5 * atr:
        kind = "Breakout entry"; lo = rn + .1 * atr; hi = lo + .4 * atr
        why.append("Price is just under resistance {:.2f}; enter only after a daily close above it on above-average volume".format(rn))
    else:
        kind = "Trend entry"; lo, hi = max(px - .6 * atr, (s20 or px) - .1 * atr), px
        why.append("Price is near its 20-day average ({}) inside an uptrend, so a small dip is a low-risk entry".format(s20))
    e = (lo + hi) / 2; cand = (sn - .4 * atr) if sn else None; stop = cand if cand and 0 < e - cand <= 2.2 * atr else e - 1.5 * atr
    why.append("Stop-loss {:.2f}: ".format(stop) + ("just under support {:.2f}; if it breaks, the setup has failed".format(sn) if stop == cand else "1.5 ATR below entry (no nearby support)"))
    risk = e - stop; t1, t2 = e * 1.05, e * 1.10
    if rn and rn < t1: why.append("Resistance {:.2f} sits before target 1, so expect a pause there".format(rn))
    ts = max(5, min(25, round((5 / (atr / px * 100)) ** 2 * 1.5)))
    return dict(kind=kind, lo=round(lo, 2), hi=round(hi, 2), entry=round(e, 2), stop=round(stop, 2), stop_pct=round(risk / e * 100, 2), t1=round(t1, 2), t2=round(t2, 2), rr1=round((t1 - e) / risk, 2), rr2=round((t2 - e) / risk, 2), why=why,
                exits=["Sell half at target 1 ({:.2f}) and move the stop to your entry price".format(t1), "Sell the rest at target 2 ({:.2f}), or earlier if a daily close falls below the 20-day average".format(t2),
                       "Leave early if RSI drops under 45 while MACD crosses down", "Time stop: if it has not gained about 3% within {} trading days, exit".format(ts)])

def bo_analyze(c, m, inst):
    """Breakout of a 1-year high, then a 1-3 month pullback that holds the old resistance as support, now tightening near the base high."""
    n = len(c)
    if n < 330: return None
    if not hh_hl(c): return None  # no falling structure: lower highs / lower lows are rejected
    hi, lo, cl, vol = [x["high"] for x in c], [x["low"] for x in c], [x["close"] for x in c], [x["volume"] for x in c]; j = None
    for k in range(n - 110, n - 14):
        prior = max(hi[k - 250:k])
        if cl[k] > prior * 1.005 and cl[k - 1] <= prior * 1.005: j = k; R = prior
    if j is None: return None
    pk = max(range(j, n), key=lambda x: hi[x]); peak = hi[pk]
    if n - 1 - pk < 8 or peak <= R: return None
    low_after = min(lo[pk + 1:]); base_days = n - 1 - pk
    if low_after < R * 0.97 or min(cl[j + 1:]) < R * 0.96: return None  # old resistance failed as support
    atr = technicals.atr(c) or 0; s20, s50, s200 = technicals.sma(cl, 20), technicals.sma(cl, 50), technicals.sma(cl, 200); rsi = technicals.rsi(cl); mc = technicals.macd(cl)
    pts, marks = 20, ["Closed above its 1-year high ({:.2f}) on {}".format(R, c[j]["date"])]
    bv = (sum(vol[j - 1:j + 3]) / 4) / (sum(vol[j - 51:j - 1]) / 50 or 1)
    if bv >= 1.5: pts += 10; marks.append("Breakout came on heavy volume ({:.1f}x normal)".format(bv))
    elif bv >= 1.2: pts += 5; marks.append("Breakout volume was above normal ({:.1f}x)".format(bv))
    retr = (peak - low_after) / (peak - R) * 100
    if low_after <= R * 1.05: pts += 20; marks.append("Pulled back to the old resistance and it held as support (low {:.2f})".format(low_after))
    else: pts += 12; marks.append("Shallow pullback: stayed well above the old resistance (low {:.2f})".format(low_after))
    if 20 <= base_days <= 70: pts += 10; marks.append("{} sessions of consolidation since the peak".format(base_days))
    elif 10 <= base_days < 20 or 70 < base_days <= 100: pts += 5; marks.append("{} sessions since the peak (a bit short or long)".format(base_days))
    if (max(hi[-20:]) - min(lo[-20:])) / cl[-1] <= .10: pts += 5; marks.append("Last 4 weeks are tight (range under 10%)")
    if sum(vol[-15:]) / 15 < (sum(vol[j:pk + 1]) / (pk - j + 1)) * .8: pts += 5; marks.append("Volume has dried up in the pullback")
    for ok, t, p in ((s20 and cl[-1] > s20, "Above 20-day average", 5), (s50 and cl[-1] > s50, "Above 50-day average", 5), (s50 and s200 and s50 > s200, "50-day above 200-day", 5)):
        if ok: pts += p; marks.append(t)
    if rsi and 45 <= rsi <= 68: pts += 5; marks.append("RSI {:.0f}: room to run".format(rsi))
    if mc and mc["line"] > mc["signal"]: pts += 5; marks.append("MACD has turned up")
    dist = (peak - cl[-1]) / peak * 100
    if dist <= 3: pts += 10; marks.append("Within 3% of the base high ({:.2f})".format(peak))
    elif dist <= 6: pts += 6; marks.append("Within 6% of the base high ({:.2f})".format(peak))
    elif dist <= 10: pts += 2
    score = min(100, round(pts / 1.05))
    if score < 45: return None
    label = "Ready" if score >= 70 and dist <= 6 and s20 and cl[-1] > s20 else "Building" if score >= 55 else "Early"
    entry = peak * 1.002; stop = low_after - .4 * atr
    if (entry - stop) / entry > .10: stop = entry * .90
    t1 = entry * 1.05; t2 = min(max(entry + (peak - R), entry * 1.08), entry * 1.25); risk = entry - stop
    return dict(symbol=m["symbol"], name=m["name"], industry=m["industry"], key=inst["instrument_key"], score=score, label=label, bo_date=c[j]["date"], level=round(R, 2), peak=round(peak, 2), low_after=round(low_after, 2),
                retr=round(retr), base_days=base_days, dist=round(dist, 1), rsi=round(rsi, 1) if rsi else None, close=cl[-1], entry=round(entry, 2), stop=round(stop, 2), t1=round(t1, 2), t2=round(t2, 2),
                rr1=round((t1 - entry) / risk, 2), rr2=round((t2 - entry) / risk, 2), marks=" · ".join(marks), at=time.time())

def weekly(c):
    wk = {}
    for x in c:
        d = datetime.date.fromisoformat(x["date"][:10]); k = d.isocalendar()[:2]
        w = wk.setdefault(k, {"h": x["high"], "l": x["low"], "c": x["close"], "d": x["date"][:10]})
        w["h"] = max(w["h"], x["high"]); w["l"] = min(w["l"], x["low"]); w["c"] = x["close"]; w["d"] = x["date"][:10]
    return [wk[k] for k in sorted(wk)]

def weekly_trend(c):
    """Simple weekly regime check: is the WEEKLY chart actually in an uptrend, sideways, or still a downtrend?"""
    w = weekly(c)
    if len(w) < 55: return "Unknown"
    cl = [x["c"] for x in w]; s20, s50 = sum(cl[-20:]) / 20, sum(cl[-50:]) / 50; s20p = sum(cl[-30:-10]) / 20
    if cl[-1] > s20 > s50 and s20 >= s20p * 0.999: return "Uptrend"
    if cl[-1] < s20 < s50 and s20 <= s20p * 1.001: return "Downtrend"
    return "Sideways"

def weekly_break(c):
    """For 3, 6 and 12 month resistance: did it break, did the weekly pullback (5+ weeks) hold the old level, and is it ready now?"""
    w = weekly(c); n = len(w); out = {}
    for name, L in (("3 months", 13), ("6 months", 26), ("12 months", 52)):
        res = None
        for k in range(max(L + 1, n - 30), n - 5):
            R = max(x["h"] for x in w[k - L:k])
            if w[k]["c"] > R * 1.005 and w[k - 1]["c"] <= R * 1.005: res = (k, R)
        if not res: out[name] = None; continue
        k, R = res; pk = max(range(k, n), key=lambda i: w[i]["h"]); peak = w[pk]["h"]; wks = n - 1 - pk
        if wks < 5 or peak <= R: out[name] = {"ready": False, "text": "Broke the {} resistance {:.2f} on {}, but the pullback is only {} weeks old (needs 5+) or it is still making new highs".format(name, R, w[k]["d"], max(wks, 0))}; continue
        low = min(x["l"] for x in w[pk + 1:]); held = low >= R * .97 and min(x["c"] for x in w[k + 1:]) >= R * .96; touched = low <= R * 1.04
        sma10 = sum(x["c"] for x in w[-10:]) / 10; dist = (peak - w[-1]["c"]) / peak * 100; ready = bool(held and w[-1]["c"] > sma10 and dist <= 8 and w[-1]["c"] >= w[-2]["c"])
        out[name] = {"ready": ready, "text": "Broke the {} resistance {:.2f} on {}; {} weeks of pullback to {:.2f} ({} the old level, {}); now {:.1f}% below the peak {:.2f}: {}".format(
            name, R, w[k]["d"], wks, low, "touched" if touched else "stayed above", "it held as support" if held else "it FAILED as support", dist, peak, "READY for another move" if ready else "not ready yet")}
    return out

def fit(cands, amt, cap):
    """cands {key: (weight score, price)}. Drops names whose share cannot buy a single unit and re-spreads the money."""
    cands = dict(cands)
    while cands:
        w = alloc({k: v[0] for k, v in cands.items()}, cap); bad = [k for k in w if amt * w[k] < cands[k][1]]
        if not bad: return {k: (w[k], int(amt * w[k] // cands[k][1])) for k in w}
        del cands[min(bad, key=lambda k: cands[k][0])]
    return {}

def _sig(z): return 1 / (1 + math.exp(-max(-30, min(30, z))))

def logit_fit(X, y, epochs=150, lr=0.5, l2=0.02):
    n, d = len(X), len(X[0]); w, b = [0.0] * d, 0.0
    for _ in range(epochs):
        gw, gb = [0.0] * d, 0.0
        for xi, yi in zip(X, y):
            e = _sig(b + sum(a * c for a, c in zip(w, xi))) - yi; gb += e
            for j in range(d): gw[j] += e * xi[j]
        w = [wj - lr * (g / n + l2 * wj) for wj, g in zip(w, gw)]; b -= lr * gb / n
    return w, b

def _fit_eval(rows, latest):
    """Walk-forward check: train on the first 70% of history, score the last 30% it never saw; then refit on everything for today's probability."""
    split = int(len(rows) * .7); tr, te = rows[:split], rows[split:]
    def norm(rs):
        d = len(rs[0][0]); mu = [sum(r[0][j] for r in rs) / len(rs) for j in range(d)]
        return mu, [(sum((r[0][j] - mu[j]) ** 2 for r in rs) / len(rs)) ** .5 or 1 for j in range(d)]
    mu, sd = norm(tr); z = lambda x: [(x[j] - mu[j]) / sd[j] for j in range(len(x))]
    w, b = logit_fit([z(r[0]) for r in tr], [r[1] for r in tr])
    pr = [_sig(b + sum(a * c for a, c in zip(w, z(r[0])))) for r in te]; ys = [r[1] for r in te]
    maj = 1 if sum(r[1] for r in tr) * 2 >= len(tr) else 0
    mu2, sd2 = norm(rows); z2 = lambda x: [(x[j] - mu2[j]) / sd2[j] for j in range(len(x))]; w2, b2 = logit_fit([z2(r[0]) for r in rows], [r[1] for r in rows])
    return dict(p=_sig(b2 + sum(a * c for a, c in zip(w2, z2(latest)))), acc=sum((p >= .5) == bool(y) for p, y in zip(pr, ys)) / len(ys), base=sum(y == maj for y in ys) / len(ys),
                brier=sum((p - y) ** 2 for p, y in zip(pr, ys)) / len(ys), n=len(rows), test_n=len(ys))

def _dfeat(cl, t):
    px = cl[t]; s20 = sum(cl[t - 19:t + 1]) / 20; s50 = sum(cl[t - 49:t + 1]) / 50; r = technicals.rsi(cl[t - 60:t + 1]) or 50
    return [px / cl[t - 1] - 1, px / cl[t - 5] - 1, px / cl[t - 20] - 1, px / s20 - 1, px / s50 - 1, r / 100 - .5]

def _wfeat(wc, t):
    px = wc[t]; s10 = sum(wc[t - 9:t + 1]) / 10; s30 = sum(wc[t - 29:t + 1]) / 30; r = technicals.rsi(wc[max(0, t - 40):t + 1]) or 50
    return [px / wc[t - 1] - 1, px / wc[t - 4] - 1, px / wc[t - 13] - 1, px / s10 - 1, px / s30 - 1, r / 100 - .5]

def _cone(series, steps, n_hist):
    """Zero-drift bootstrap: past returns are re-centred to zero mean, so the median path no longer just extrapolates the last year's rally."""
    rets = [series[i] / series[i - 1] - 1 for i in range(max(1, len(series) - n_hist), len(series))]
    mu = sum(rets) / len(rets) if rets else 0; rets = [r - mu for r in rets]; rnd = random.Random(7)
    paths = []
    for _ in range(500):
        v, p = series[-1], []
        for _ in range(steps): v *= 1 + rnd.choice(rets); p.append(v)
        paths.append(p)
    q = lambda k, f: sorted(pp[k] for pp in paths)[int(f * (len(paths) - 1))]
    return {"p10": [q(k, .1) for k in range(steps)], "p50": [q(k, .5) for k in range(steps)], "p90": [q(k, .9) for k in range(steps)], "pup": sum(1 for pp in paths if pp[-1] > series[-1]) / len(paths)}

def cone_coverage(series, steps=4, n_hist=260, start=120):
    """Rolling honesty check: for each past week, build the cone from data available then and see whether the actual value 'steps' weeks later fell inside the 80% band."""
    hit = tot = 0; below = above = 0
    for t in range(max(start, n_hist // 2), len(series) - steps, 2):
        cone = _cone(series[:t + 1], steps, n_hist); actual = series[t + steps]; tot += 1
        if cone["p10"][-1] <= actual <= cone["p90"][-1]: hit += 1
        elif actual < cone["p10"][-1]: below += 1
        else: above += 1
    return {"n": tot, "inside": round(100 * hit / tot) if tot else None, "below": below, "above": above}

def nifty_model(c):
    cl = [x["close"] for x in c]; wk = weekly(c); wc = [x["c"] for x in wk]
    if len(cl) < 400 or len(wc) < 120: return None
    out = {"daily5": _fit_eval([(_dfeat(cl, t), 1 if cl[t + 5] > cl[t] else 0) for t in range(60, len(cl) - 5)], _dfeat(cl, len(cl) - 1)),
           "weekly1": _fit_eval([(_wfeat(wc, t), 1 if wc[t + 1] > wc[t] else 0) for t in range(40, len(wc) - 1)], _wfeat(wc, len(wc) - 1)),
           "weekly4": _fit_eval([(_wfeat(wc, t), 1 if wc[t + 4] > wc[t] else 0) for t in range(40, len(wc) - 4)], _wfeat(wc, len(wc) - 1))}
    out["dcone"], out["wcone"] = _cone(cl, 5, 500), _cone(wc, 4, 260); out["cl"], out["wc"] = cl, wc
    try: out["cov"] = cone_coverage(wc, 4, 260)
    except Exception: out["cov"] = None
    out["wrsi"], out["wrsi_prev"] = technicals.rsi(wc[-41:]), technicals.rsi(wc[-42:-1]); out["years"] = round(len(cl) / 250, 1)
    return out

def svg_chart(hist, cone, unit="days"):
    w, h = 760, 260; n, m = len(hist), len(cone["p50"]); allv = hist + cone["p10"] + cone["p90"]; lo, hi = min(allv), max(allv); pad = (hi - lo) * .08 or 1; lo, hi = lo - pad, hi + pad
    X = lambda i: 46 + i * (w - 66) / (n + m - 1); Y = lambda v: 12 + (hi - v) / (hi - lo) * (h - 44); P = lambda pts: " ".join("{:.1f},{:.1f}".format(X(i), Y(v)) for i, v in pts)
    last = hist[-1]; band = P([(n - 1, last)] + [(n + k, cone["p90"][k]) for k in range(m)] + [(n + k, cone["p10"][k]) for k in range(m - 1, -1, -1)])
    return ('<svg viewBox="0 0 {w} {h}" style="width:100%;height:auto"><polyline fill="none" stroke="#5ee27f" stroke-width="2" points="{a}"/><polygon fill="rgba(94,226,127,.16)" stroke="none" points="{b}"/>'
            '<polyline fill="none" stroke="#f5c451" stroke-width="2" stroke-dasharray="5 4" points="{c}"/><line x1="{x}" x2="{x}" y1="10" y2="{yb}" stroke="rgba(255,255,255,.25)" stroke-dasharray="3 3"/>'
            '<text x="6" y="{y1}" fill="#8a9a91" font-size="11">{hi:,.0f}</text><text x="6" y="{y2}" fill="#8a9a91" font-size="11">{lo:,.0f}</text><text x="{x2}" y="{yb2}" fill="#8a9a91" font-size="11">today {last:,.0f}</text>'
            '<text x="{x3}" y="{y3}" fill="#f5c451" font-size="11">median {med:,.0f}</text></svg>').format(
        w=w, h=h, a=P(list(enumerate(hist))), b=band, c=P([(n - 1, last)] + [(n + k, cone["p50"][k]) for k in range(m)]), x=X(n - 1), yb=h - 30, y1=Y(hi) + 10, y2=Y(lo) - 2, hi=hi - pad, lo=lo + pad,
        x2=max(X(n - 1) - 90, 50), yb2=h - 14, last=last, x3=X(n + m - 1) - 70, y3=Y(cone["p50"][-1]) - 8, med=cone["p50"][-1])

def resilience(sc, nc):
    """Beta and downside capture of a stock against Nifty, from daily returns on shared dates. Downside capture 0.5 = it falls about half as much as Nifty on Nifty's down days."""
    sm = {x["date"][:10]: x["close"] for x in sc}; nm = {x["date"][:10]: x["close"] for x in nc}; ds = sorted(set(sm) & set(nm)); sr, nr = [], []
    for a, b in zip(ds[:-1], ds[1:]): sr.append(sm[b] / sm[a] - 1); nr.append(nm[b] / nm[a] - 1)
    if len(nr) < 60: return None, None
    mn, ms = sum(nr) / len(nr), sum(sr) / len(sr); var = sum((x - mn) ** 2 for x in nr); beta = sum((x - mn) * (y - ms) for x, y in zip(nr, sr)) / var if var else None
    dn = [(x, y) for x, y in zip(nr, sr) if x < 0]; dc = (sum(y for x, y in dn) / len(dn)) / (sum(x for x, y in dn) / len(dn)) if dn else None
    return beta, dc

def alloc(scores, cap):
    cap = max(cap, 1.0 / max(len(scores), 1)); w = {k: max(v, .01) for k, v in scores.items()}
    for _ in range(10):
        t = sum(w.values()); w = {k: v / t for k, v in w.items()}; over = [k for k in w if w[k] > cap + 1e-9]
        if not over: break
        ex = sum(w[k] - cap for k in over); rest = [k for k in w if k not in over]
        for k in over: w[k] = cap
        rt = sum(w[k] for k in rest) or 1
        for k in rest: w[k] += ex * w[k] / rt
    return w

REG_WORDS = ("sebi", "usfda", "fda", "warning letter", "oai", "raid", "fraud", "probe", "ed attaches", "enforcement", "insider", "penalty", "show cause", "arrest", "default", "insolvency", "cyber attack", "cyberattack", "recall")
def cat_of(title):
    t = title.lower()
    for k, c in (("usfda", "Regulatory"), ("fda", "Regulatory"), ("sebi", "Regulatory"), ("warning letter", "Regulatory"), ("oai", "Regulatory"), ("raid", "Regulatory"), ("fraud", "Regulatory"), ("probe", "Regulatory"),
                 ("result", "Results"), ("quarter", "Results"), ("profit", "Results"), ("dividend", "Dividend"), ("bonus", "Corporate action"), ("split", "Corporate action"), ("order", "Orders"), ("contract", "Orders"),
                 ("acqui", "M&A"), ("merger", "M&A"), ("ceo", "Management"), ("resign", "Management"), ("lawsuit", "Legal"), ("court", "Legal")):
        if k in t: return c
    return "General"

def event_gate(dv, rd, titles, today=None):
    """Returns (blocked, warnings). Blocks new entries 2 sessions before results/ex-dividend, or on regulatory headlines."""
    today = today or datetime.date.today(); warn, block = [], False
    for lab, d in (("Results", rd), ("Ex-dividend", dv)):
        if d:
            try: days = (datetime.date.fromisoformat(d[:10]) - today).days
            except Exception: days = None
            if days is not None and 0 <= days <= 3: block = True; warn.append("{} on {} ({} days): no new entries".format(lab, d[:10], days))
            elif days is not None and 3 < days <= 10: warn.append("{} on {} is within 10 days: size smaller".format(lab, d[:10]))
    hits = [t for t in titles if any(w in t.lower() for w in REG_WORDS)]
    if hits: block = True; warn.append("Regulatory headline: " + hits[0][:140])
    return block, warn

def gap_risk(c):
    """95th percentile of overnight gaps DOWN over the last year, as a fraction (0.02 = 2%)."""
    gaps = [c[i]["open"] / c[i - 1]["close"] - 1 for i in range(max(1, len(c) - 250), len(c)) if c[i - 1]["close"]]
    down = sorted(-g for g in gaps if g < 0)
    if len(down) < 10: return None
    return down[min(len(down) - 1, int(len(down) * .95))]

def parse(text):
    t = re.sub(r"```(?:json)?", "", text or ""); return json.loads(t[t.find("{"):t.rfind("}") + 1])

def init(app, db, login_required, get_cred, me, Cred, fernet):
    C, F = db.Column, db.Float
    class Watch(db.Model):
        id = C(db.Integer, primary_key=True); user_id = C(db.Integer, index=True); symbol = C(db.String(40))
    class ScanRow(db.Model):
        id = C(db.Integer, primary_key=True); symbol = C(db.String(40), index=True); name = C(db.String(200)); industry = C(db.String(120)); key = C(db.String(60))
        score = C(F); bias = C(db.String(20)); setup = C(db.String(40)); close = C(F); r1m = C(F); r3m = C(F); rsi = C(F); stop = C(F); at = C(F); p5 = C(F); p10 = C(F)
    class RetraceRow(db.Model):
        id = C(db.Integer, primary_key=True); symbol = C(db.String(40), index=True); name = C(db.String(200)); industry = C(db.String(120)); high = C(F); high_date = C(db.String(20))
        close = C(F); dd = C(F); bounce = C(F); rsi = C(F); score = C(F); stable = C(db.Boolean); lb = C(db.Integer)
    class EtfRow(db.Model):
        id = C(db.Integer, primary_key=True); symbol = C(db.String(40), index=True); name = C(db.String(200)); theme = C(db.String(40)); total = C(F); score = C(F); close = C(F)
        r1m = C(F); r3m = C(F); r1y = C(F); rs = C(F); t5d = C(F); t10d = C(F); parts = C(db.Text); adv = C(F)
    class RetraceScan(db.Model):
        id = C(db.Integer, primary_key=True); symbol = C(db.String(40), index=True); name = C(db.String(200)); industry = C(db.String(120)); key = C(db.String(60))
        high = C(F); high_date = C(db.String(20)); close = C(F); dd = C(F); retr = C(F); bounce = C(F); rsi = C(F); score = C(F); label = C(db.String(30)); marks = C(db.Text); at = C(F)
        weeks_held = C(db.Integer); don_above_boll = C(db.Boolean)
    class NewsRow(db.Model):
        id = C(db.Integer, primary_key=True); symbol = C(db.String(40), index=True); score = C(F); label = C(db.String(20)); headline = C(db.Text); n = C(db.Integer); at = C(F)
    class EtfNews(db.Model):
        id = C(db.Integer, primary_key=True); theme = C(db.String(40)); score = C(F); label = C(db.String(20)); headline = C(db.Text); at = C(F)
    class ScreenRow(db.Model):
        id = C(db.Integer, primary_key=True); symbol = C(db.String(40), index=True); name = C(db.String(200)); industry = C(db.String(120)); final = C(F); tech = C(F); fund = C(F); newss = C(F)
        setup = C(F); price = C(F); data = C(db.Text); at = C(F)
    class BreakoutRow(db.Model):
        id = C(db.Integer, primary_key=True); symbol = C(db.String(40), index=True); name = C(db.String(200)); industry = C(db.String(120)); key = C(db.String(60)); score = C(F); label = C(db.String(20))
        bo_date = C(db.String(20)); level = C(F); peak = C(F); low_after = C(F); retr = C(F); base_days = C(db.Integer); dist = C(F); rsi = C(F); close = C(F); entry = C(F); stop = C(F)
        t1 = C(F); t2 = C(F); rr1 = C(F); rr2 = C(F); marks = C(db.Text); at = C(F)
    class Research(db.Model):
        id = C(db.Integer, primary_key=True); user_id = C(db.Integer, index=True); symbol = C(db.String(40)); data = C(db.Text); at = C(F)
    class Trade(db.Model):
        id = C(db.Integer, primary_key=True); user_id = C(db.Integer, index=True); symbol = C(db.String(40)); entry = C(F); qty = C(db.Integer)
        stop = C(F); target = C(F); thesis = C(db.Text); opened = C(db.String(20)); exit_price = C(F); closed = C(db.String(20))
    class Alert(db.Model):
        id = C(db.Integer, primary_key=True); user_id = C(db.Integer, index=True); symbol = C(db.String(40)); key = C(db.String(60))
        kind = C(db.String(20)); value = C(F); active = C(db.Boolean, default=True); msg = C(db.Text)
    with app.app_context(): db.create_all()

    csrf = lambda: session.setdefault("csrf", secrets.token_hex(16))
    def news_titles(name):
        try: return [(t, w) for t, w in news.fetch(news.short(name) + " share")]
        except Exception: return []
    def form(action, fields, label, extra="", method="post"):
        inner = "".join(f'<input type="hidden" name="{k}" value="{E(v)}">' for k, v in fields.items())
        tok = f'<input type="hidden" name="csrf" value="{csrf()}">' if method == "post" else ""
        return f'<form method="{method}" action="{action}" style="display:inline">{tok}{inner}{extra}<button class="btn" style="padding:4px 12px">{label}</button></form>'
    _cap = {"on": False}
    def page(title, note="", cols=(), rows=(), frm="", after=""):
        if _cap["on"]: return dict(title=title, note=note, cols=cols, rows=rows, form=frm, after=after)
        return render_template("page.html", title=title, note=note, cols=cols, rows=rows, form=regime_chip() + frm, after=after)
    def need_token():
        t = get_cred("upstox_token")
        if not t: flash("Connect Upstox first (Dashboard).")
        return t
    def sym_key(s):
        i = master().get(s.strip().upper()); return (i["instrument_key"], i.get("name") or s) if i else (None, None)
    def links(sym): return f'<a href="/why/{E(sym)}" title="Why this score?">💡</a> <a href="/stats/{E(sym)}">Stats</a> · <a href="/research/{E(sym)}">Research</a>'
    def status_line(k):
        s = _st[k]; prog = "(%d/%d)" % (s["done"], s["total"]) if s["running"] else ""
        return '<span class="mute">%s %s</span>' % (E(s["msg"]), prog)

    # ---------- background scans ----------
    def run_job(kind, token, lb=250):
        st = _st[kind]; st.update(running=True, done=0, total=0, msg="Preparing...")
        if kind == "stocks": _br.clear()
        try:
            mm = master()
            if kind == "etf": items = [({"symbol": s, "name": i.get("name") or s}, i) for s, i in etf_list()]
            else:
                uni = list(csv.DictReader(io.StringIO(requests.get(UNIV, timeout=30, headers={"User-Agent": "Mozilla/5.0"}).text)))
                items = [({"symbol": u["Symbol"], "name": u["Company Name"], "industry": u["Industry"]}, mm[u["Symbol"].upper()]) for u in uni if u["Symbol"].upper() in mm]
            st.update(total=len(items), msg="Scanning...")
            def one(p):
                m, i = p; time.sleep(.1)
                try:
                    c = brokers.daily_candles(token, i["instrument_key"], 400 if kind == "bo" else 260); cl = [x["close"] for x in c]; a = technicals.analyze(c)
                    if a.get("error"): return None
                    ind = a["indicators"]
                    if kind == "bo": return bo_analyze(c, m, i)
                    if kind == "stocks":
                        _br.append((bool(ind["sma50"] and cl[-1] > ind["sma50"]), bool(ind["sma200"] and cl[-1] > ind["sma200"])))
                        return dict(m, key=i["instrument_key"], score=a["score"], bias=a["bias"], setup=a["setup"], close=ind["close"], r1m=pct(cl, 21), r3m=pct(cl, 63), rsi=ind["rsi"], stop=(a["plan"] or {}).get("stop"), p5=prob_hits(c, .05, 10), p10=prob_hits(c, .10, 20))
                    if kind == "retrace":
                        w = c[-lb:]; hi = max(w, key=lambda x: x["close"]); hi_i = c.index(hi); dd = (1 - cl[-1] / hi["close"]) * 100
                        if dd < 10: return None
                        if not hh_hl(c): return None  # breakout/retracement must sit on an uptrend structure
                        lo0 = min(cl[max(0, hi_i - 120):hi_i + 1]); lo_since = min(cl[hi_i:]); s20, s50, s200 = ind["sma20"], ind["sma50"], ind["sma200"]
                        s200_old = sum(cl[-220:-20]) / 200 if len(cl) >= 220 else None
                        ab200 = bool(s200 and cl[-1] > s200); stack = bool(s50 and s200 and s50 > s200); up200 = bool(s200 and s200_old and s200 > s200_old)
                        recent = len(c) - 1 - hi_i <= 90; hl = len(cl) >= 60 and min(cl[-20:]) > min(cl[-60:-20])
                        dry = sum(x["volume"] for x in c[-5:]) < sum(x["volume"] for x in c[-25:-5]) / 4
                        label = ("Strong uptrend pullback" if ab200 and stack and up200 and recent else "Healthy pullback" if ab200 and (stack or up200)
                                 else "Deep repair" if up200 or (s200 and cl[-1] > .9 * s200) else "Broken trend")
                        marks = [n for f, n in ((ab200, "Above 200-day"), (stack, "50-day above 200-day"), (up200, "200-day rising"), (recent, "High was recent"), (hl, "Higher low"),
                                                (dry, "Selling volume drying up"), (bool(s20) and cl[-1] > s20, "Back above 20-day")) if f]
                        wk = weekly(c); weeks_held = max(0, (len(c) - 1 - hi_i) // 5)
                        don_ab = None
                        if len(wk) >= 22:
                            wl = [x["l"] for x in wk[-20:]]; wc = [x["c"] for x in wk[-20:]]; don_lo = min(wl)
                            mean = sum(wc) / 20; sd = (sum((x - mean) ** 2 for x in wc) / 20) ** 0.5; boll_lo = mean - 2 * sd
                            don_ab = don_lo > boll_lo
                        return dict(symbol=m["symbol"], name=m["name"], industry=m["industry"], key=i["instrument_key"], high=hi["close"], high_date=hi["date"], close=cl[-1], dd=round(dd, 1),
                                    retr=round((hi["close"] - cl[-1]) / (hi["close"] - lo0) * 100, 1) if hi["close"] > lo0 else None, bounce=round((cl[-1] / lo_since - 1) * 100, 1),
                                    rsi=ind["rsi"], score=a["score"], label=label, marks=", ".join(marks), weeks_held=weeks_held, don_above_boll=don_ab, at=time.time())
                    adv = sum(x["close"] * x["volume"] for x in c[-20:]) / 20
                    if adv < 1_000_000: return None
                    ap = (a["plan"] or {}).get("atr") or 0; ap = ap / cl[-1] * 100 if ap else None
                    s20e = technicals.sma(cl, 20); a14 = technicals.atr(c)
                    return dict(symbol=m["symbol"], name=m["name"], theme=theme(m["symbol"], m["name"]), score=a["score"], close=cl[-1], ext20=round((cl[-1] / s20e - 1) * 100, 2) if s20e else None, sma20=s20e, atr=a14, r1m=pct(cl, 21), r3m=pct(cl, 63), r6m=pct(cl, 126), r1y=pct(cl, 252),
                                t5d=round((5 / ap) ** 2) if ap else None, t10d=round((10 / ap) ** 2) if ap else None, adv=round(adv))
                except Exception: return None
                finally: st["done"] += 1
            with ThreadPoolExecutor(3) as ex: rows = [r for r in ex.map(one, items) if r]
            with app.app_context():
                if kind == "stocks": ScanRow.query.delete(); db.session.add_all([ScanRow(**r, at=time.time()) for r in rows])
                elif kind == "bo": BreakoutRow.query.delete(); db.session.add_all([BreakoutRow(**r) for r in rows])
                elif kind == "retrace": RetraceScan.query.delete(); db.session.add_all([RetraceScan(**r) for r in rows])
                else:
                    bench = next((r for r in rows if r["symbol"] == "NIFTYBEES"), None); r3 = [r["r3m"] for r in rows]; r1 = [r["r1m"] for r in rows]; b3 = bench["r3m"] if bench and bench["r3m"] is not None else 0
                    tn = {}
                    for th in sorted({r["theme"] for r in rows}):
                        try: tn[th] = news.analyse(news.fetch(news.theme_query(th))) or {"score": 50, "label": "No news", "headline": ""}
                        except Exception: tn[th] = {"score": 50, "label": "No data", "headline": ""}
                    EtfNews.query.delete(); db.session.add_all([EtfNews(theme=t, score=v["score"], label=v["label"], headline=v["headline"], at=time.time()) for t, v in tn.items()])
                    rel = [x["r3m"] - b3 for x in rows if x["r3m"] is not None]
                    for r in rows:
                        pos = [x for x in (r["r1m"], r["r3m"], r.pop("r6m"), r["r1y"]) if x is not None]; rs = (r["r3m"] - b3) if r["r3m"] is not None else 0
                        tr, mo, rl = r["score"] * 3.0, .20 * (rank(r1, r["r1m"]) + rank(r3, r["r3m"])) / 2, .15 * rank(rel, rs)
                        rg, co, se = (bench["score"] if bench else 5), (5 * sum(x > 0 for x in pos) / len(pos) if pos else 2.5), .2 * tn[r["theme"]]["score"]
                        r["rs"], r["total"] = round(rs, 2), round(tr + mo + rl + rg + co + se, 1)
                        r["parts"] = "Trend {:.0f}/30 · Momentum {:.0f}/20 · Vs Nifty {:.0f}/15 · Market mood {:.0f}/10 · Consistency {:.0f}/5 · News mood {:.0f}/20".format(tr, mo, rl, rg, co, se)
                        if r.get("ext20") is not None and (r["ext20"] > 5 or (r.get("r1m") or 0) > 15):
                            r["total"] = round(r["total"] - 10, 1); r["parts"] += " · EXTENDED: {:+.1f}% above its 20-day average (wait for a pullback, do not chase)".format(r["ext20"])
                            if r.get("sma20"): r["parts"] += " · Buy near {:.2f}-{:.2f} (20-day average ±0.5 ATR)".format(r["sma20"] - .5 * (r.get("atr") or 0), r["sma20"] + .5 * (r.get("atr") or 0))
                    EtfRow.query.delete(); db.session.add_all([EtfRow(**r) for r in rows])
                db.session.commit()
            st["msg"] = f"Done: {len(rows)} results from {len(items)} checked ({time.strftime('%d %b %H:%M')})"
            if kind in ("stocks", "bo"): post_scan(kind, rows, token)
        except Exception as e: st["msg"] = f"Scan failed: {str(e)[:160]}"
        finally: st["running"] = False
        if kind == "stocks": run_news()

    def run_news():
        st = _st["news"]; st.update(running=True, done=0, total=0, msg="Reading news headlines...")
        try:
            with app.app_context(): rows = [(r.symbol, r.name) for r in ScanRow.query.all()]
            st["total"] = len(rows)
            def one(p):
                try:
                    res = news.stock_news(p[1])
                    return dict(symbol=p[0], score=res["score"], label=res["label"], headline=res["headline"], n=res["n"], at=time.time()) if res else None
                finally: st["done"] += 1
            with ThreadPoolExecutor(4) as ex: out = [r for r in ex.map(one, rows) if r]
            with app.app_context(): NewsRow.query.delete(); db.session.add_all([NewsRow(**r) for r in out]); db.session.commit()
            st["msg"] = "News done: {} of {} stocks had recent headlines ({})".format(len(out), len(rows), time.strftime("%d %b %H:%M"))
        except Exception as e: st["msg"] = "News failed: " + str(e)[:140]
        finally: st["running"] = False

    @app.post("/scan/start/<kind>")
    @login_required
    def scan_start(kind):
        t = need_token()
        if kind not in _st: abort(404)
        if t and not _st[kind]["running"]:
            tg, ar = (run_blast, (t,)) if kind == "blast" else (run_news, ()) if kind == "news" else (run_screen, (t,)) if kind == "screen" else (run_reco, (t,)) if kind == "reco" else (run_nfund, (t,)) if kind == "nfund" else (run_job, (kind, t, int(request.form.get("lb", 250))))
            threading.Thread(target=tg, args=ar, daemon=True).start()
        elif t: flash("A scan of this type is already running.")
        return redirect({"stocks": "/scanner", "retrace": "/retrace", "etf": "/etfs", "news": "/scanner", "screen": "/screener", "bo": "/breakouts", "reco": "/recommendations", "nfund": "/", "blast": "/blastout"}[kind])

    SC = ("#", "Stock", "Rank score", "Technical /10", "News", "Move vs scan close", "Trend", "Setup", "Price", "3M %", "RSI", "5% in 10 sessions (history)", "10% in 20 sessions (history)", "Stop-loss", "")
    NCHIP = {"Positive": "g", "Neutral": "a", "Negative": "r"}
    def tiles(items): return '<div class="grid" style="margin:14px 0">' + "".join('<div class="tile"><span class="mute">{}</span><div class="stat">{}</div><span class="mute">{}</span></div>'.format(E(a), E(b), E(c)) for a, b, c in items) + "</div>"
    def tiles_link(items): return '<div class="grid" style="margin:14px 0">' + "".join('<a class="tile" href="{}"><span class="mute">{}</span><div class="stat">{}</div><span class="mute">{}</span></a>'.format(href, E(a), E(b), E(c)) for a, b, c, href in items) + "</div>"
    def sel(name, opts, cur, allname):
        return '<select name="{}" onchange="this.form.submit()"><option value="">{}</option>{}</select>'.format(name, allname, "".join('<option {}>{}</option>'.format("selected" if o == cur else "", E(o)) for o in opts))

    @app.get("/scanner")
    @login_required
    def scanner():
        if request.args.get("view") == "screen": return screener()
        ind, nf, q = request.args.get("industry", ""), request.args.get("news", ""), request.args.get("q", "").strip().upper()
        allr = (ScanRow.query.filter_by(industry=ind) if ind else ScanRow.query).order_by(ScanRow.score.desc()).limit(300).all(); nmap = {n.symbol: n for n in NewsRow.query.all()}
        live, lt = live_for([r.key for r in allr]); ranked = []
        for r in allr:
            px = live.get(r.key, r.close); mv = (px / r.close - 1) * 100 if r.close else 0; n = nmap.get(r.symbol)
            rk = max(0, min(100, .75 * (r.score or 0) * 10 + .25 * (n.score if n else 50) + max(-10, min(5, mv * 2)))); ranked.append((round(rk, 1), r, px, mv, n))
        ranked.sort(key=lambda x: -x[0])
        if nf: ranked = [x for x in ranked if x[4] and x[4].label == nf]
        if q: ranked = [x for x in ranked if q in x[1].symbol.upper() or q in (x[1].name or "").upper()]
        byi = {}
        for x in ranked: byi.setdefault(x[1].industry, []).append(x[0])
        topi = max((k for k in byi if len(byi[k]) >= 3), key=lambda k: sum(byi[k]) / len(byi[k]), default="–")
        kp = tiles_link([("Stocks ranked", len(ranked), "from the latest scan", "/scanner"), ("Strong setups", sum(1 for x in ranked if x[0] >= 75), "rank score 75 or more — click to filter", "?min75=1"),
                         ("Positive news", sum(1 for x in ranked if x[4] and x[4].label == "Positive"), "stocks with good headlines", "?news=Positive"),
                         ("Negative news", sum(1 for x in ranked if x[4] and x[4].label == "Negative"), "stocks to double-check", "?news=Negative"), ("Strongest industry", topi, "click to filter", "?industry=" + topi if topi != "–" else "/scanner")])
        inds = sorted(x[0] for x in db.session.query(ScanRow.industry).distinct() if x[0])
        if request.args.get("min75"): ranked = [x for x in ranked if x[0] >= 75]
        flt = '<form method="get" style="margin:12px 0"><input name="q" value="{}" placeholder="Search a stock by name or symbol" style="width:220px"> {} {} <button class="btn" style="padding:6px 14px">Apply</button></form>'.format(E(q), sel("industry", inds, ind, "All industries"), sel("news", ["Positive", "Neutral", "Negative"], nf, "Any news mood"))
        top = form("/scan/start/stocks", {}, "Start Nifty 500 scan") + " " + form("/scan/start/news", {}, "Refresh news only") + " " + status_line("stocks") + " " + status_line("news")
        rows = [[i + 1, "<b>{}</b> <span class='mute'>{}</span>".format(E(r.symbol), E(r.industry)), "<b>{}</b>".format(rk), r.score,
                 ('<span class="chip {}" title="{}">{}</span>'.format(NCHIP.get(n.label, "a"), E(n.headline), E(n.label)) if n else '<span class="mute">–</span>'),
                 '<span class="{}">{:+.1f}%</span>'.format("up" if mv >= 0 else "down", mv), E(r.bias), E(r.setup), px, r.r3m, r.rsi, ("{}%".format(r.p5) if r.p5 is not None else "–"), ("{}%".format(r.p10) if r.p10 is not None else "–"), r.stop, links(r.symbol)] for i, (rk, r, px, mv, n) in enumerate(ranked[:150])]
        tabs_ = '<div class="ctl"><a class="chip g" href="/scanner">Nifty 500 ranking</a> <a class="chip" href="/scanner?view=screen">Stock screener (full checks)</a></div>'
        return page("Nifty 500 scanner", "Probability columns are base rates: how often this stock's high reached the target within the stated sessions over its own history, regardless of setup. Re-run the scan to fill them. Rank score = 75% swing-trading technical score + 25% recent news mood, adjusted for how far the live price has moved since the scan (a sharp drop lowers the rank). Hover the news chip to read the headline. Click any column title to sort.", SC, rows, tabs_ + top + kp + flt)

    def live_for(keys):
        t = get_cred("upstox_token"); keys = [k for k in keys if k]
        if not t or not keys: return {}, ""
        try: p, ts = brokers.ltp(t, keys); return p, (time.strftime("%H:%M", time.localtime(ts)) if ts else "")
        except Exception: return {}, ""

    CHIP = {"Strong uptrend pullback": "g", "Healthy pullback": "g", "Deep repair": "a", "Broken trend": "r"}
    @app.get("/retrace")
    @login_required
    def retrace():
        g = request.args.get; dmin, dmax, lab, ind, wkmin, donf = float(g("dmin", 10)), float(g("dmax", 40)), g("label", ""), g("industry", ""), int(g("wkmin", 0) or 0), g("don", "")
        base = RetraceScan.query.filter(RetraceScan.dd >= dmin, RetraceScan.dd <= dmax)
        counts = {l: base.filter_by(label=l).count() for l in CHIP}
        q = base.filter_by(label=lab) if lab else base
        if ind: q = q.filter_by(industry=ind)
        if wkmin: q = q.filter(RetraceScan.weeks_held >= wkmin)
        if donf == "yes": q = q.filter_by(don_above_boll=True)
        elif donf == "no": q = q.filter_by(don_above_boll=False)
        found = q.order_by(RetraceScan.score.desc()).limit(200).all()
        live, lt = live_for([r.key for r in found])
        order = list(CHIP)
        found.sort(key=lambda r: (order.index(r.label), -(r.score or 0)))
        tiles = "".join('<a class="tile" href="?dmin={}&dmax={}&label={}"><span class="mute">{}</span><div class="stat">{}</div></a>'.format(int(dmin), int(dmax), E(l), E(l), n) for l, n in counts.items())
        inds = sorted(x[0] for x in db.session.query(RetraceScan.industry).distinct() if x[0])
        opt = lambda vals, cur: "".join('<option value="{0}" {1}>{0}</option>'.format(v, "selected" if str(v) == str(cur) else "") for v in vals)
        flt = ('<form method="get" style="margin:14px 0">Fell between <select name="dmin">{}</select> and <select name="dmax">{}</select>% from the high · '
               'Held the support for at least <select name="wkmin"><option value="0">any</option>{}</select> weeks · '
               'Weekly Donchian low vs Bollinger low <select name="don"><option value="">either</option><option value="yes" {}>Donchian above Bollinger</option><option value="no" {}>Donchian below Bollinger</option></select> · '
               '<select name="label"><option value="">All trend types</option>{}</select> <select name="industry"><option value="">All industries</option>{}</select> <button class="btn" style="padding:6px 14px">Apply</button></form>'
               ).format(opt(range(10, 40, 5), int(dmin)), opt(range(15, 45, 5), int(dmax)),
                        opt([4, 6, 8, 10], wkmin), "selected" if donf == "yes" else "", "selected" if donf == "no" else "", opt(order, lab), opt(inds, ind))
        top = form("/scan/start/retrace", {}, "Run retracement scan", 'High measured over <select name="lb"><option value="60">3 months</option><option value="120">6 months</option><option value="250" selected>1 year</option></select> ') + " " + status_line("retrace")
        rows = []
        for r in found:
            px = live.get(r.key, r.close); dd = round((1 - px / r.high) * 100, 1)
            donlabel = "–" if r.don_above_boll is None else ("Above (consolidating tighter than the Bollinger low)" if r.don_above_boll else "Below")
            rows.append(["<b>{}</b> <span class='mute'>{}</span>".format(E(r.symbol), E(r.industry)), '<span class="chip {}">{}</span>'.format(CHIP.get(r.label, "a"), E(r.label)), px, "-{}%".format(dd),
                         "{}%".format(r.retr) if r.retr is not None else "–", "+{}%".format(r.bounce), "{} wk".format(r.weeks_held or 0), donlabel, r.score, E(r.marks), links(r.symbol)])
        note = ("Stocks that fell {}-{}% from their high. The trend label tells a healthy pullback in an uptrend from a stock that is simply falling: 'Strong uptrend pullback' needs price above the 200-day average, the 50-day above the 200-day, a rising 200-day and a recent high. "
                "'Gave back' is how much of the last rally was lost. Prices are live (refreshed every 5 minutes{}); labels come from daily candles at scan time.").format(int(dmin), int(dmax), ", last " + lt if lt else "")
        note += " 'Weekly Donchian vs Bollinger' compares the weekly 20-period Donchian low with the weekly Bollinger lower band — Donchian above Bollinger means the recent weekly range has tightened above the statistical lower band, a mild sign of calming volatility rather than a standalone bullish signal; always read it together with the trend-quality label, not alone."
        return page("Retracement scan", note, ("Stock", "Trend quality", "Price", "Down from high", "Gave back of last rally", "Up from low", "Weeks held", "Donchian vs Bollinger", "Score /10", "Markers", ""), rows, top + '<div class="grid" style="margin:14px 0">' + tiles + "</div>" + flt)

    @app.get("/breakouts")
    @login_required
    def breakouts():
        ind, lab = request.args.get("industry", ""), request.args.get("label", ""); allr = BreakoutRow.query.order_by(BreakoutRow.score.desc()).all()
        shown = [r for r in allr if (not ind or r.industry == ind) and (not lab or r.label == lab)]; live, lt = live_for([r.key for r in shown])
        cnt = {l: sum(1 for r in allr if r.label == l) for l in ("Ready", "Building", "Early")}; byi = {}
        for r in allr: byi[r.industry] = byi.get(r.industry, 0) + 1
        kp = tiles([("Breakout setups found", len(allr), "broke a 1-year high, then pulled back"), ("Ready", cnt["Ready"], "near the base high, trend intact"), ("Building", cnt["Building"], "still tightening"), ("Early", cnt["Early"], "needs more time"),
                    ("Most setups in", max(byi, key=byi.get) if byi else "–", "industry")])
        CH = {"Ready": "g", "Building": "a", "Early": "r"}; rows = []
        for r in shown:
            px = live.get(r.key, r.close); trig = px > r.entry
            rows.append(["<b>{}</b> <span class='mute'>{}</span>".format(E(r.symbol), E(r.industry)), "<b>{}</b>".format(r.score), '<span class="chip {}">{}</span>'.format(CH[r.label], r.label if not (trig and r.label == "Ready") else "Triggered"),
                         "{} at {}".format(r.bo_date, r.level), r.peak, r.low_after, "{}%".format(r.retr), r.base_days, px, "{:.1f}%".format((r.peak - px) / r.peak * 100), "above {}".format(r.entry), r.stop, "{} / {}".format(r.t1, r.t2), "{} / {}".format(r.rr1, r.rr2),
                         "<details><summary>Why</summary>{}</details>".format(E(r.marks)), links(r.symbol)])
        top = form("/scan/start/bo", {}, "Scan for breakout retests") + " " + status_line("bo") + '<form method="get" style="margin:12px 0">' + sel("industry", sorted(byi), ind, "All industries") + " " + sel("label", ["Ready", "Building", "Early"], lab, "Any status") + "</form>"
        return page("Breakout retest setups", "Stocks that closed above a 1-year high, then pulled back for a month or more while the old resistance held as support, and are now tightening near the new high. 'Ready' = score 70+, within 6% of the base high and above the 20-day average. Buy only if price rises above the entry on strong volume; the stop sits under the pullback low. These are higher-probability setups, not guaranteed ones. Prices are live"
                    + (" (" + lt + ")" if lt else "") + "; the first scan fetches extra history and takes longer.", ("Stock", "Score /100", "Status", "Broke out", "Base high", "Pullback low", "Gave back of the move", "Days in base", "Price", "Below base high", "Buy trigger", "Stop-loss", "Targets", "Reward vs risk", "Why", ""), rows, top + kp)

    @app.get("/etfs")
    @login_required
    def etfs():
        th = request.args.get("theme", ""); allr = EtfRow.query.order_by(EtfRow.total.desc()).all(); nm = {n.theme: n for n in EtfNews.query.all()}; shown = [r for r in allr if not th or r.theme == th]
        avg = {}
        for r in allr: avg.setdefault(r.theme, []).append(r.total or 0)
        bt = max(avg, key=lambda k: sum(avg[k]) / len(avg[k])) if avg else "–"; b3 = max(allr, key=lambda r: r.r3m if r.r3m is not None else -999) if allr else None
        kp = tiles_link([("ETFs scanned", len(allr), "liquid NSE ETFs", "/etfs"), ("Strongest theme", bt, "click to filter", "?theme=" + bt if bt != "–" else "/etfs"),
                         ("Themes with good news", sum(1 for n in nm.values() if n.label == "Positive"), "click a positive theme below", "/etfs"),
                         ("Best 3-month ETF", b3.symbol if b3 else "–", "{:+.1f}%".format(b3.r3m) if b3 and b3.r3m is not None else "", "?theme=" + (b3.theme if b3 else "")),
                         ("In strong uptrend", sum(1 for r in allr if (r.score or 0) >= 7), "click to filter", "?strong=1")])
        if request.args.get("strong"): shown = [r for r in shown if (r.score or 0) >= 7]
        rows = []
        for r in shown:
            n = nm.get(r.theme); chip = '<span class="chip {}" title="{}">{}</span>'.format(NCHIP.get(n.label, "a"), E(n.headline), E(n.label)) if n else "–"
            rows.append(["<b>{}</b> <span class='mute'>{}</span>".format(E(r.symbol), E(r.theme)), "<b>{}</b>".format(r.total), chip, r.r1m, r.r3m, r.r1y, r.rs, "{:.2f} (~{} days)".format(r.close * 1.05, r.t5d), "{:.2f} (~{} days)".format(r.close * 1.10, r.t10d),
                         "<details><summary>Why</summary>{}</details>".format(E(r.parts)), links(r.symbol)])
        top = form("/scan/start/etf", {}, "Scan all ETFs") + " " + status_line("etf") + ' · <a href="/etf-planner">ETF planner →</a><form method="get" style="margin:12px 0">' + sel("theme", sorted(avg), th, "All industries / themes") + "</form>"
        return page("ETF scanner", "Score out of 100: Trend 30 + Momentum 20 + Strength vs Nifty 15 + Market mood 10 + Consistency 5 + News mood 20 (recent headlines for the ETF's industry). Click any column title to sort. 'Days' to a target is a rough guide only.",
                    ("ETF / theme", "Score /100", "Industry news", "1M %", "3M %", "1Y %", "Vs Nifty (3M)", "+5% price", "+10% price", "Score detail", ""), rows, top + kp)

    def plan_form(kind, amt, style, n=None):
        return ('<form method="get" style="margin:12px 0">Amount ₹ <input name="amount" type="number" min="1000" step="1000" value="{}" required style="width:150px"> Style <select name="style">{}</select> '.format(
            int(amt) if amt else "", "".join('<option {}>{}</option>'.format("selected" if o == style else "", o) for o in ("conservative", "balanced", "aggressive")))
                + ('How many stocks <input name="n" type="number" min="1" max="25" value="{}" style="width:70px"> '.format(n or "") if kind == "stock" else "") + '<button class="btn">Build {} plan</button></form>'.format(kind))

    @app.get("/etf-planner")
    @login_required
    def etf_planner():
        amt = float(request.args.get("amount", 0) or 0); style = request.args.get("style", "balanced"); rows, after = [], ""
        if amt >= 1000:
            best = {}
            for r in EtfRow.query.order_by(EtfRow.total.desc()).all():
                if r.theme not in best and r.theme != "Other" and r.total: best[r.theme] = r
            cut = {"conservative": 55, "balanced": 45, "aggressive": 35}.get(style, 45); picks = {k: v for k, v in best.items() if v.total >= cut}; mm = master()
            live, _ = live_for([mm[v.symbol]["instrument_key"] for v in picks.values() if v.symbol in mm]); px = {k: live.get(mm.get(v.symbol, {}).get("instrument_key"), v.close) for k, v in picks.items()}
            plan = fit({k: (v.total - cut + 10, px[k]) for k, v in picks.items()}, amt, {"conservative": .20, "balanced": .25, "aggressive": .35}.get(style, .25)); used = 0
            for k in sorted(plan, key=lambda x: -plan[x][0]):
                r = picks[k]; wgt, u = plan[k]; used += u * px[k]
                rows.append(["<b>{}</b>".format(E(r.symbol)), E(k), "<b>{:.0f}%</b>".format(wgt * 100), "₹{:,.0f}".format(amt * wgt), "{:.2f}".format(px[k]), u, "₹{:,.0f}".format(u * px[k]), E(r.parts)])
            after = ("<p>Invested ₹{:,.0f}; ₹{:,.0f} left over (units are whole numbers).</p>".format(used, amt - used)) if plan else "<p class=mute>No theme scores high enough for this style (or the amount is too small for one unit). Run the ETF scan or try a bigger amount.</p>"
        return page("ETF planner", "Enter an amount to get one ETF per industry/theme, weighted by score and sized with each ETF's live price (stocks you cannot afford a unit of are dropped and the money is re-spread). Rules-based, not advice.",
                    ("ETF", "Theme", "Share", "Amount", "Live price", "Units", "Invested", "Score detail"), rows, plan_form("ETF", amt, style), after)

    @app.get("/stock-planner")
    @login_required
    def stock_planner():
        amt = float(request.args.get("amount", 0) or 0); style = request.args.get("style", "balanced"); n = int(request.args.get("n", 0) or 0) or {"conservative": 8, "balanced": 10, "aggressive": 12}.get(style, 10); rows, after = [], ""
        if amt >= 5000:
            cnt, picks = {}, {}
            for r in ScreenRow.query.order_by(ScreenRow.final.desc()).all():
                d = json.loads(r.data)
                if r.final >= 6.5 and d.get("plan") and cnt.get(r.industry, 0) < 2 and len(picks) < n: picks[r.symbol] = (r, d); cnt[r.industry] = cnt.get(r.industry, 0) + 1
            keys = {x.symbol: x.key for x in ScanRow.query.filter(ScanRow.symbol.in_(list(picks) or [""])).all()}; live, lt = live_for(list(keys.values()))
            px = {k: live.get(keys.get(k), picks[k][0].price) for k in picks}
            picks = {k: v for k, v in picks.items() if not v[1].get("blocked")}
            plan = fit({k: (v[0].final - 5, px[k]) for k, v in picks.items()}, amt, {"conservative": .12, "balanced": .16, "aggressive": .22}.get(style, .16)); used = risk = 0
            risk_pct = {"conservative": .5, "balanced": 1.0, "aggressive": 1.5}.get(style, 1.0) / 100
            for k in list(plan):  # gap-aware sizing: never risk more than the style's % of capital if this stock gapped to its stop
                p_ = picks[k][1]["plan"]; cap_u = int(amt * risk_pct // max(px[k] - p_["stop"], .01))
                plan[k] = (plan[k][0], min(plan[k][1], cap_u))
            for k in sorted(plan, key=lambda x: -plan[x][0]):
                r, d = picks[k]; p = d["plan"]; wgt, u = plan[k]; used += u * px[k]; risk += u * max(px[k] - p["stop"], 0)
                now = "Buy now" if px[k] <= p["hi"] * 1.01 else "Wait for {:.2f}-{:.2f}".format(p["lo"], p["hi"])
                rows.append(["<b>{}</b> <span class='mute'>{}</span>".format(E(k), E(r.industry)), "<b>{:.0f}%</b>".format(wgt * 100), "₹{:,.0f}".format(amt * wgt), "{:.2f}".format(px[k]), u, "₹{:,.0f}".format(u * px[k]), now, p["stop"], "{} / {}".format(p["t1"], p["t2"]), r.final])
            blocked_n = sum(1 for v in ScreenRow.query.all() if json.loads(v.data).get("blocked"))
            after = ("<p>Invested about ₹{:,.0f} at live prices ({} stocks). If every stop-loss is hit, the loss would be about ₹{:,.0f} ({:.1f}% of your amount).</p>".format(used, len(plan), risk, risk / amt * 100)) if plan else "<p class=mute>Nothing to plan yet: run the Stock screener first, or your amount is too small for one unit of the picks.</p>"
            if plan and len(plan) < n: after += "<p class=mute>You asked for {} stocks; only {} qualified (score 6.5+, or affordable with this amount).</p>".format(n, len(plan))
        return page("Stock investment planner", "Spreads your amount over the best screener candidates (at most 2 per industry). Units use each stock's live price; unaffordable names are dropped and the money re-spread. 'Wait' means the plan prefers a better entry than today's price. Rules-based, not advice.",
                    ("Stock", "Share", "Amount", "Live price", "Units", "Invested", "Entry", "Stop-loss", "Targets", "Score"), rows, plan_form("stock", amt, style, n), after)

    # ---------- full stock screener ----------
    def run_screen(token):
        st = _st["screen"]; st.update(running=True, done=0, total=0, msg="Preparing...")
        try:
            with app.app_context():
                nmap = {n.symbol: n for n in NewsRow.query.all()}; allr = ScanRow.query.all()
                pool = sorted(allr, key=lambda r: -(.75 * (r.score or 0) * 10 + .25 * (nmap[r.symbol].score if r.symbol in nmap else 50)))[:40]
                pool = [dict(symbol=r.symbol, name=r.name, industry=r.industry, key=r.key) for r in pool]; grp = {}
                for r in allr: grp.setdefault(r.industry, []).append(r)
                health = {k: dict(n=len(v), r3=round(sum(x.r3m or 0 for x in v) / len(v), 1), up=round(100 * sum(1 for x in v if (x.score or 0) >= 6) / len(v))) for k, v in grp.items()}
            st["total"] = len(pool)
            def one(p):
                try:
                    c = brokers.daily_candles(token, p["key"], 480); a = technicals.analyze(c)
                    if a.get("error"): return None
                    wt = weekly_trend(c); wb = weekly_break(c) if len(c) > 400 else {}; wk_ready = any(v and v["ready"] for v in wb.values())
                    isin = p["key"].split("|")[-1]; ev = {}
                    for nme, ep, pr in (("ratios", "key-ratios", None), ("inc", "income-statement", {"type": "consolidated", "time_period": "yearly"}), ("ca", "corporate-actions", None)):
                        try: ev[nme] = brokers.fundamentals(token, isin, ep, pr)
                        except Exception: ev[nme] = None
                    fm = fund_metrics(ev["ratios"], ev["inc"]); fs = fund_score(fm); dv = next_date(ev["ca"], ("dividend",)); rd = next_date(ev["ca"], ("result", "board meeting"))
                    n = nmap.get(p["symbol"]); ns = n.score if n else 50; pl = swing_plan(a); i = a["indicators"]; res = [x for x in a["resistance"] if x > i["close"]]
                    soon = bool(dv and dv <= time.strftime("%Y-%m-%d", time.localtime(time.time() + 10 * 86400)))
                    setup = max(0, min(10, 5 + (2 if pl and pl["rr2"] >= 2 else 0) + (1 if (i["volume_ratio"] or 0) >= 1.2 else 0) + (1 if a["bias"] == "Bullish" else 0) + (1 if not [x for x in res if x < i["close"] * 1.05] else 0) - (1 if soon else 0)))
                    w = {"tech": (.45, a["score"]), "news": (.20, ns / 10), "setup": (.15, setup), "fund": (.20, fs)}; w = {k: v for k, v in w.items() if v[1] is not None}
                    final = round(sum(a_ * b_ for a_, b_ in w.values()) / sum(a_ for a_, b_ in w.values()), 1); odds = None
                    if final >= 8.5 and pl:
                        s9 = target_stats(brokers.daily_candles(token, p["key"], 900)); k1, n1 = s9[5]["all"]["h"][10][0], s9[5]["all"]["n"]; k2, n2 = s9[10]["all"]["h"][20][0], s9[10]["all"]["n"]
                        odds = {"p5": wil(k1, n1), "p10": wil(k2, n2), "n": s9["n"]}
                    weak_weekly = wt == "Downtrend" and not wk_ready
                    if weak_weekly: final = min(final, 6.0)
                    gp = gap_risk(c); blk, ew = event_gate(dv, rd, [x[0] for x in (news_titles(p["name"]) or [])])
                    if pl and gp and (pl["entry"] - pl["stop"]) / pl["entry"] < gp * 1.1:
                        pl["stop"] = round(pl["entry"] * (1 - gp * 1.1), 2); pl["stop_pct"] = round((pl["entry"] - pl["stop"]) / pl["entry"] * 100, 2); pl["gap_adjusted"] = True
                        pl["rr1"] = round((pl["t1"] - pl["entry"]) / (pl["entry"] - pl["stop"]), 2); pl["rr2"] = round((pl["t2"] - pl["entry"]) / (pl["entry"] - pl["stop"]), 2)
                    if blk: final = min(final, 5.5)
                    d = dict(gap=round(gp * 100, 2) if gp else None, blocked=blk, event_warnings=ew, plan=None if weak_weekly else pl, reasons=[x["text"] for x in a["reasons"]][:8], fm=fm, div=dv, results=rd, bias=a["bias"], setup_name=a["setup"], news=(dict(label=n.label, headline=n.headline) if n else None),
                             odds=odds, health=health.get(p["industry"]), has_fund=fs is not None, weekly_trend=wt, weekly_warning=("Weekly chart is still in a downtrend with no confirmed base/retest above the old resistance for 4+ weeks; daily signals can look bullish even while the bigger trend is down." if weak_weekly else None))
                    return dict(symbol=p["symbol"], name=p["name"], industry=p["industry"], final=final, tech=a["score"], fund=fs, newss=ns / 10, setup=round(setup, 1), price=i["close"], data=json.dumps(d), at=time.time())
                except Exception: return None
                finally: st["done"] += 1
            with ThreadPoolExecutor(3) as ex: out = [r for r in ex.map(one, pool) if r]
            with app.app_context(): ScreenRow.query.delete(); db.session.add_all([ScreenRow(**r) for r in out]); db.session.commit()
            st["msg"] = "Done: {} stocks fully screened ({})".format(len(out), time.strftime("%d %b %H:%M"))
            post_screen(out, pool)
        except Exception as e: st["msg"] = "Screen failed: " + str(e)[:140]
        finally: st["running"] = False

    @app.get("/screener")
    @login_required
    def screener():
        ind = request.args.get("industry", ""); allr = ScreenRow.query.order_by(ScreenRow.final.desc()).all(); shown = [r for r in allr if not ind or r.industry == ind]
        byi = {}
        for r in allr: byi.setdefault(r.industry, []).append(r)
        strong = [r for r in allr if r.final >= 8.5]; topi = max(byi, key=lambda k: sum(x.final for x in byi[k]) / len(byi[k]), default="–")
        kp = tiles([("Stocks screened", len(allr), "technical + fundamental + news"), ("Strong candidates", len(strong), "final score 8.5 or more"), ("Average score", round(sum(r.final for r in allr) / len(allr), 1) if allr else "–", "out of 10"),
                    ("Good news mood", sum(1 for r in allr if r.newss >= 5.8), "positive headlines"), ("Strongest industry", topi, "best average score")])
        rows = []
        for i, r in enumerate(shown):
            d = json.loads(r.data); p = d.get("plan"); big = p and r.final >= 7.5; ind_rank = 1 + sum(1 for x in byi[r.industry] if x.final > r.final); h = d.get("health") or {}
            ww = d.get("weekly_warning"); verdict = ("Watch (weekly downtrend)" if ww else "Strong candidate") if r.final >= 8.5 else "Good" if r.final >= 7.5 else "Watch" if r.final >= 6.5 else "Weak"
            if d.get("blocked"): verdict = "BLOCKED: event risk"; ww = ww or "event"
            vc = "a" if ww else "g" if r.final >= 7.5 else "a" if r.final >= 6.5 else "r"; fm = d.get("fm") or {}
            od = d.get("odds"); li = lambda xs: "<ul>" + "".join("<li>{}</li>".format(E(x)) for x in xs) + "</ul>"
            det = "<details><summary>Full plan</summary>"
            if p: det += "<b>{} ({:.2f} to {:.2f})</b>{}<b>How to exit</b>{}".format(E(p["kind"]), p["lo"], p["hi"], li(p["why"]), li(p["exits"]))
            if od: det += "<b>History of similar setups on this stock</b><ul><li>+5% within 10 days: {}% (likely {}-{}%)</li><li>+10% within 20 days: {}% (likely {}-{}%)</li><li>Based on about {} past situations. Not a guarantee.</li></ul>".format(od["p5"][0], od["p5"][1], od["p5"][2], od["p10"][0], od["p10"][1], od["p10"][2], round(od["n"] / 5))
            det += "<b>Why the technical score</b>" + li(d["reasons"]) + "<b>Fundamentals</b>" + li(["ROE {}%, ROCE {}%, P/E {} (industry {})".format(fm.get("roe"), fm.get("roce"), fm.get("pe"), fm.get("spe")), "Latest yearly change reported: revenue {}%, profit {}%".format(fm.get("rev"), fm.get("profit"))] if d.get("has_fund") else ["Not available from Upstox for this stock"])
            if d.get("news"): det += "<b>News</b>" + li([d["news"]["headline"]])
            if d.get("event_warnings"): det += "<b>Event warnings</b>" + li(d["event_warnings"])
            if d.get("gap") is not None: det += "<b>Gap risk</b>" + li(["Biggest overnight drop in the last year (95th percentile): {}%. Stop-loss sized to survive it{}".format(d["gap"], " (stop widened)" if (d.get("plan") or {}).get("gap_adjusted") else "")])
            if d.get("weekly_warning"): det += "<b>Weekly chart caution</b>" + li([d["weekly_warning"]])
            det += "<b>Weekly trend</b>" + li(["{}".format(d.get("weekly_trend", "Unknown"))])
            det += "</details>"
            rows.append([i + 1, "<b>{}</b> <span class='mute'>{}</span>".format(E(r.symbol), E(r.industry)), "<b>{}</b>".format(r.final), '<span class="chip {}">{}</span>'.format(vc, verdict), r.tech, r.fund if r.fund is not None else "–", r.newss, r.setup,
                         "{:.2f} to {:.2f}".format(p["lo"], p["hi"]) if big else "–", p["stop"] if big else "–", "{:.2f} / {:.2f}".format(p["t1"], p["t2"]) if big else "–", d.get("div") or "–", d.get("results") or "Not available",
                         "#{} of {} · {}% of industry in uptrend".format(ind_rank, len(byi[r.industry]), h.get("up", "?")), det])
        top = form("/scan/start/screen", {}, "Run full stock screen") + " " + status_line("screen") + ' · <a href="/stock-planner">Stock planner →</a><form method="get" style="margin:12px 0">' + sel("industry", sorted(byi), ind, "All industries") + "</form>"
        return page("Stock screener", "Takes the best 40 stocks from the Nifty 500 scan (technical + news) and adds fundamentals and upcoming dividends, then scores each out of 10 (technical 45%, fundamentals 20%, news 20%, setup quality 15%). Entry, stop and targets are shown for scores of 7.5 or more. No setup is guaranteed to win; the odds section shows how similar setups worked in the past. Results dates need a results calendar and show 'Not available' unless Upstox lists them.",
                    ("#", "Stock", "Final /10", "Verdict", "Technical", "Fundamental", "News", "Setup", "Entry zone", "Stop-loss", "Targets", "Next dividend", "Results date", "Industry rank", "Details"), rows, top + kp)

    # ---------- detailed score explanation ----------
    @app.get("/why/<symbol>")
    @login_required
    def why(symbol):
        t = need_token(); key, name = sym_key(symbol)
        if not (t and key): flash("Connect Upstox and use a valid NSE symbol."); return redirect("/")
        a = technicals.analyze(brokers.daily_candles(t, key, 260))
        if a.get("error"): return page(f"{E(symbol)}: score details", E(a["error"]))
        i, p = a["indicators"], a["plan"]
        rows = [[("+" if x["pts"] > 0 else "") + str(x["pts"]), E(x["text"])] for x in a["reasons"]]
        gl = ("<h2>How the score is built (10 points maximum)</h2><ul><li>Trend, up to 4: price above the 50 and 200-day averages, 20-day above 50-day, 50 above 200, and the 50-day rising.</li><li>Momentum, up to 3: RSI between 50 and 70, MACD above its signal line, MACD strengthening.</li>"
              "<li>Volume, 1: busy trading while the price rises.</li><li>Structure and room, up to 2: near the 20-day high, and no resistance within 5% above. Stretched prices lose 1 point.</li></ul>")
        lv = f"<h2>Key levels and readings</h2><ul><li>Price {i['close']}; 20 / 50 / 100 / 200-day averages: {i['sma20']} / {i['sma50']} / {i['sma100']} / {i['sma200']}</li><li>RSI {i['rsi']}; MACD {i['macd']} vs signal {i['macd_signal']}; volume vs normal {i['volume_ratio']}x; average daily range (ATR) {i['atr']}</li><li>Support (floors): {E(a['support'])}; resistance (ceilings): {E(a['resistance'])}</li></ul>"
        pl = f"<h2>Trade plan used</h2><ul><li>Entry {p['entry_low']} to {p['entry_high']}; stop-loss {p['stop']} ({p['stop_pct']}% below); targets {p['t1']} (+5%) and {p['t2']} (+10%); reward vs risk {p['rr_blended']}</li>" + "".join(f"<li>{E(n)}</li>" for n in p["notes"]) + "</ul>" if p else ""
        return page(f"💡 {E(symbol)}: why {a['score']}/10", f"{E(a['bias'])} · {E(a['setup'])}. Every rule that added or removed points is below.", ("Points", "Rule"), rows, "", gl + lv + pl + f'<p>{links(symbol)}</p>')

    # ---------- AI research ----------
    def gem_models(key):
        if "l" not in _gm:
            r = requests.get("https://generativelanguage.googleapis.com/v1beta/models?pageSize=200", headers={"x-goog-api-key": key}, timeout=30)
            ms = [m["name"].split("/")[-1] for m in r.json().get("models", []) if "generateContent" in m.get("supportedGenerationMethods", [])]
            ok = [m for m in ms if "flash" in m and not any(x in m for x in ("image", "tts", "live", "audio", "exp", "8b", "robotics", "thinking"))]
            _gm["l"] = (sorted([m for m in ok if "lite" not in m], reverse=True)[:3] + sorted([m for m in ok if "lite" in m], reverse=True)[:2]) or ms[:3]
        return _gm["l"]

    def groq_models(key):
        if "g" not in _gm:
            r = requests.get("https://api.groq.com/openai/v1/models", headers={"Authorization": "Bearer " + key}, timeout=30)
            ids = [m["id"] for m in r.json().get("data", []) if m.get("active", True) and not any(x in m["id"].lower() for x in ("whisper", "guard", "tts", "orpheus", "playai", "embed", "safeguard", "compound"))]
            order = ("gpt-oss-120b", "70b", "versatile", "qwen", "kimi", "scout", "maverick", "gpt-oss-20b", "llama", "8b")
            ids.sort(key=lambda i: next((n for n, k in enumerate(order) if k in i.lower()), 99)); _gm["g"] = ids[:5]
        return _gm["g"]

    def ask(prompt, evidence=False, search=True):
        errs, gk, qk = [], get_cred("gemini_key"), get_cred("groq_key")
        if gk:
            try:
                ms = ([get_cred("gemini_model")] if get_cred("gemini_model") else []) + gem_models(gk)
                for tool in ((True, False) if search else (False,)):  # live web search first; then, only if live Upstox data was supplied, read that data without search
                    if not tool and not evidence: break
                    for m in ms:
                        body = {"contents": [{"parts": [{"text": prompt}]}]}
                        if tool: body["tools"] = [{"google_search": {}}]
                        r = requests.post(f"https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent", timeout=150, headers={"x-goog-api-key": gk}, json=body)
                        if r.status_code in (400, 404, 429): errs.append(f"Gemini {m}{'' if tool else ' (no search)'}: {r.status_code}"); continue
                        if not r.ok: errs.append(f"Gemini {m}: {r.status_code} {r.text[:80]}"); continue
                        try:
                            cand = r.json()["candidates"][0]; d = parse("".join(p.get("text", "") for p in cand["content"]["parts"]))
                        except Exception: errs.append(f"Gemini {m}: unreadable reply"); continue
                        src = [{"title": g["web"].get("title"), "url": g["web"].get("uri")} for g in cand.get("groundingMetadata", {}).get("groundingChunks", []) if "web" in g]
                        return d, src, f"Gemini ({m}) " + ("with live Google Search" if tool else "reading live Upstox fundamentals (web search unavailable)") + (f" · Search was refused: {'; '.join(errs[:4])}" if errs and not tool else "")
            except Exception as e: errs.append(f"Gemini: {str(e)[:120]}")
        if qk and evidence:
            try:
                for m in ([get_cred("groq_model")] if get_cred("groq_model") else []) + groq_models(qk):
                    r = requests.post("https://api.groq.com/openai/v1/chat/completions", timeout=90, headers={"Authorization": "Bearer " + qk},
                                      json={"model": m, "max_tokens": 3000, "temperature": 0.1, "messages": [{"role": "system", "content": "Reply with one JSON object only, no other text."}, {"role": "user", "content": prompt}]})
                    if not r.ok: errs.append(f"Groq {m}: {r.status_code}"); continue
                    try: d = parse(r.json()["choices"][0]["message"]["content"])
                    except Exception: errs.append(f"Groq {m}: unreadable reply"); continue
                    return d, [], f"Groq ({m}) reading live Upstox fundamentals (no web search) · Why Gemini was not used: {'; '.join(errs[:6]) or 'no Gemini key saved in Settings'}"
            except Exception as e: errs.append(f"Groq: {str(e)[:120]}")
        hint = " Gemini quota is used up: check usage and billing in Google AI Studio, or wait and retry." if any("429" in x for x in errs) else ""
        raise RuntimeError(("No live data could be used, so no answer was given (the app will not fall back to AI memory). " + " | ".join(errs[:8]) + "." + hint) if errs or not evidence else "Add a Gemini or Groq API key in Settings.")

    def gather(isin, token):
        plan = [("key_ratios", "key-ratios", None), ("income_yearly", "income-statement", {"type": "consolidated", "time_period": "yearly"}),
                ("income_quarterly", "income-statement", {"type": "consolidated", "time_period": "quarterly"}), ("balance_sheet", "balance-sheet", None),
                ("cash_flow", "cash-flow", None), ("shareholding", "share-holdings", None), ("corporate_actions", "corporate-actions", None), ("profile", "profile", None)]
        if not (isin and token): return {}, [], [("all", "no ISIN or Upstox login")]
        def one(p):
            try: return p[0], brokers.fundamentals(token, isin, p[1], p[2]), None
            except Exception as e: return p[0], None, str(e)[:70]
        ev, ok, bad = {}, [], []
        with ThreadPoolExecutor(4) as ex:
            for n, d, err in ex.map(one, plan):
                if err or not d: bad.append((n, err or "empty"))
                else: ev[n] = json.dumps(d)[:4000]; ok.append(n)
        return ev, ok, bad

    @app.route("/research/<symbol>", methods=["GET", "POST"])
    @login_required
    def research(symbol):
        symbol = symbol.upper()
        if request.method == "POST":
            name = (master().get(symbol) or {}).get("name") or symbol
            sr = ScanRow.query.filter_by(symbol=symbol).first(); ind_ctx = ""
            if sr:
                peers = ScanRow.query.filter_by(industry=sr.industry).all()
                ind_ctx = (" Industry context from our own Nifty 500 scan (use this, don't just guess): {} has {} stocks, average technical score {:.1f}/10, average 3-month return {:+.1f}%, {}% of stocks above their 50-day average. "
                           "This stock's own technical score is {}/10 and 3-month return {:+.1f}%; say explicitly whether it is doing better or worse than its industry peers right now.").format(
                    sr.industry, len(peers), sum(x.score or 0 for x in peers) / len(peers), sum(x.r3m or 0 for x in peers) / len(peers), round(100 * sum(1 for x in peers if (x.score or 0) >= 6) / len(peers)), sr.score, sr.r3m or 0)
            question = (request.form.get("question") or "").strip()[:500]
            prompt = (f"Research the Indian listed company {name} (NSE: {symbol}). Search the web for its latest results, ratios, AND how its industry/sector is doing right now (sector news, peer companies, demand outlook) so you can compare this stock against its sector rather than judging it in isolation. "
                      "Check several sources: the company's NSE/BSE quarterly results and filings, investor presentations, Screener.in, Trendlyne, Tickertape, Moneycontrol, and recent sector-level business news. Search for each metric separately and try at least two sources before giving up on it." + ind_ctx +
                      " Return ONLY a JSON object with keys: as_of (date of the latest financial data used), "
                      "metrics (array of {name, value, period, status, source}) covering: Revenue growth YoY, Profit growth YoY, Operating margin, Debt to equity, ROE, ROCE, EPS (latest year), PE vs sector PE, Promoter holding, Promoter pledge, Operating cash flow, Dividend yield; "
                      "status is 'verified' only when read from a source you cite, 'estimate' if derived, 'unavailable' only if truly not found (then value must be null). "
                      "Also: rating (Strong, Neutral, Weak or Insufficient data), summary (max 100 words), sector_outlook (how the whole industry is doing right now, not just this company), vs_industry (one or two sentences comparing this stock to its peers), strengths (array), risks (array), verify_manually (array). Never invent numbers.")
            if question: prompt += " The user also specifically asked: \"" + question + "\" — answer this directly in a new JSON field called user_answer (a few sentences, grounded in what you found; say so if you cannot answer it from available data)."
            ev, ok, bad = gather(master().get(symbol, {}).get("isin"), get_cred("upstox_token"))
            if ev:
                prompt += (f" LIVE DATA from the Upstox Fundamentals API, fetched {time.strftime('%d %b %Y')} (official and current). Use it as the PRIMARY source for every number: calculate growth by comparing the latest period with the same period a year earlier; "
                           "mark numbers taken from it status 'verified' with source 'Upstox Fundamentals API'. Never use remembered figures. For items missing from this data use web search if available, otherwise status 'unavailable' with value null. as_of = the latest period date found in the data. DATA: " + json.dumps(ev))
            try:
                d, src, prov = ask(prompt, bool(ev)); d["_sources"], d["_provider"], d["_evidence"] = src, prov, {"ok": ok, "bad": bad}
                db.session.add(Research(user_id=me().id, symbol=symbol, data=json.dumps(d), at=time.time())); db.session.commit()
            except Exception as e: flash(f"Research failed: {str(e)[:300]}")
            return redirect(f"/research/{symbol}")
        r = Research.query.filter_by(user_id=me().id, symbol=symbol).order_by(Research.at.desc()).first()
        qbox = '<form method="post" action="/research/{0}" style="margin:10px 0"><input type="hidden" name="csrf" value="{1}"><textarea name="question" rows="2" placeholder="Optional: ask anything specific, e.g. \'How does this compare to its top 2 competitors right now?\'" style="width:100%;resize:vertical"></textarea><button class="btn" style="margin-top:6px">Run with this question</button></form>'.format(symbol, csrf())
        btn = form(f"/research/{symbol}", {}, "Run AI research" if not r else "Refresh research") + qbox
        if not r: return page(f"{E(symbol)}: AI fundamental research", "No research yet. It can take up to a minute. Needs a Gemini key in Settings for real, sourced data.", (), (), btn)
        d = json.loads(r.data); dash = lambda v: "–" if v in (None, "", "N/A", "n/a") else E(v)
        li = lambda xs: "<ul>" + "".join(f"<li>{E(x)}</li>" for x in xs or []) + "</ul>"
        rows = [[dash(m.get("name")), dash(m.get("value")), dash(m.get("period")), dash(m.get("status")), dash(m.get("source"))] for m in d.get("metrics", [])]
        srcs = "".join(f'<li><a href="{E(s["url"])}" target="_blank" rel="noopener">{E(s["title"] or s["url"])}</a></li>' for s in d.get("_sources", []) if s.get("url"))
        after = (f"<h2>Summary</h2><p>{dash(d.get('summary'))}</p>" + (f"<h2>Your question</h2><p>{dash(d.get('user_answer'))}</p>" if d.get('user_answer') else "") +
                 f"<h2>Vs its industry</h2><p>{dash(d.get('vs_industry'))}</p><h2>Sector outlook</h2><p>{dash(d.get('sector_outlook'))}</p><h2>Strengths</h2>{li(d.get('strengths'))}<h2>Risks</h2>{li(d.get('risks'))}<h2>Verify manually</h2>{li(d.get('verify_manually'))}"
                 f"<h2>Sources</h2>{'<ul>' + srcs + '</ul>' if srcs else '<p class=mute>No sources returned: treat every figure as unverified.</p>'}")
        note = f"Rating: <b>{dash(d.get('rating'))}</b> · data as of {dash(d.get('as_of'))} · {E(d['_provider'])} · run {time.strftime('%d %b %H:%M', time.localtime(r.at))}. AI can be wrong: check figures against the sources."
        evd = d.get("_evidence") or {}
        note += " Live Upstox data used: " + (", ".join(evd.get("ok", [])) or "none") + ("; not available: " + ", ".join(f"{a} ({E(b)})" for a, b in evd.get("bad", [])) if evd.get("bad") else "") + "."
        return page(f"{E(symbol)}: AI fundamental research", note, ("Metric", "Value", "Period", "Status", "Source"), rows, btn, after)

    # ---------- plain-English target statistics ----------
    @app.get("/stats/<symbol>")
    @login_required
    def stats(symbol):
        t = need_token(); key, name = sym_key(symbol)
        if not (t and key): flash("Connect Upstox and use a valid NSE symbol."); return redirect("/")
        try: c = brokers.daily_candles(t, key, 900)
        except Exception as e: flash(str(e)[:200]); return redirect("/")
        if len(c) < 300: return page(f"{E(symbol)}: odds of reaching your target", f"Only {len(c)} trading days of history; at least 300 are needed.")
        s, now = target_stats(c), technicals.analyze(c); n_eff = s["n"] / 5
        a10 = wil(s[5]["ins"]["h"][10][0], s[5]["ins"]["n"])[0]; b10 = wil(s[5]["oos"]["h"][10][0], s[5]["oos"]["n"])[0]
        agree = a10 is not None and b10 is not None and abs(a10 - b10) <= 10
        rel = "High" if n_eff >= 40 and agree else "Medium" if n_eff >= 15 else "Low"
        def card(t_, H):
            p, lo, hi = wil(s[t_]["all"]["h"][H][0], s[t_]["all"]["n"]); return f'<div class="tile"><span class="mute">Reach +{t_}% within {H} trading days</span><div class="stat">{p}%</div><span class="mute">likely between {lo}% and {hi}%</span></div>' if p is not None else ""
        top = f'<div class="grid">{card(5, 10)}{card(5, 20)}{card(10, 20)}{card(10, 30)}</div><p><b>How much to trust this: {rel}.</b> Based on about {round(n_eff)} separate past situations{"; the most recent cases gave a similar result" if agree else "; recent cases did NOT give a similar result, so be careful"}.</p>'
        rows = []
        for H in (5, 10, 15, 20, 30):
            r = [f"Within {H} days"]
            for t_ in (5, 10):
                k, st_ = s[t_]["all"]["h"][H]; n = s[t_]["all"]["n"]; r += [f"{wil(k, n)[0]}%", f"{wil(st_, n)[0]}%"]
            rows.append(r)
        sc = now.get("score", 0)
        note = (f"Looked back over the last few years for days when this stock scored 6 or more (a healthy setup): {s['n']} days. For each, we asked: did it gain +5% or +10% before falling to the stop-loss (1.5 times its normal daily range below the buy price)? "
                f"Today it scores {sc}/10, so {'it matches' if sc >= 6 else 'it does not currently match'} that kind of setup. Typical time when it worked: about {s[5]['all']['med']} days for +5% and {s[10]['all']['med']} days for +10%. "
                "Past results do not guarantee future ones. Brokerage, taxes and slippage are not included. Nearby days overlap, so the numbers are less certain than they look; the range shown allows for that.")
        return page(f"{E(symbol)}: odds of reaching your target", note, ("Time allowed", "Reach +5%", "Stop-loss hit first (for +5%)", "Reach +10%", "Stop-loss hit first (for +10%)"), rows, top)

    # ---------- holdings dashboard (Drop 1) ----------
    _ex = {}
    def spark(vals):
        if len(vals) < 3: return ""
        lo, hi = min(vals), max(vals); pts = " ".join("{:.1f},{:.1f}".format(i * 80 / (len(vals) - 1), 22 - (v - lo) / ((hi - lo) or 1) * 20) for i, v in enumerate(vals))
        return '<svg viewBox="0 0 80 24" width="80" height="24"><polyline fill="none" stroke="{}" stroke-width="1.6" points="{}"/></svg>'.format("#5ee27f" if vals[-1] >= vals[0] else "#ff6b5e", pts)

    @app.get("/holdings")
    @login_required
    def holdings():
        ut, zt = get_cred("upstox_token"), get_cred("zerodha_token"); notes, rows, stamps, cash = [], [], {}, {}
        if not ut: flash("Connect Upstox first: it supplies prices and history."); return redirect("/")
        zk = get_cred("zerodha_api_key")
        def pull(label, fn):
            try: r = fn(); stamps[label] = time.strftime("%d %b %H:%M"); return r
            except Exception as e: notes.append("{}: {}".format(label, str(e)[:140])); return []
        if zt: rows += pull("Zerodha", lambda: brokers.kite_holdings(zk, zt))
        rows += pull("Upstox", lambda: brokers.upstox_holdings(ut)); rows += brokers.upstox_mtf(ut)
        for label, fn in (("Zerodha", lambda: brokers.kite_cash(zk, zt) if zt else None), ("Upstox", lambda: brokers.upstox_cash(ut))):
            try: cash[label] = fn()
            except Exception: cash[label] = None
        if zt:
            zr = [r for r in rows if r["source"] == "Zerodha"]; notes.append("Zerodha returned {} holding rows worth ₹{:,.0f} at broker prices ({} marked MTF). Compare with Kite; if it differs, open Broker diagnostics.".format(len(zr), sum(r["qty"] * r["ltp"] for r in zr), sum(1 for r in zr if r["tag"] == "MTF")))
        use = [r for r in rows if r.get("isin")]
        if len(use) < len(rows): notes.append("{} holdings had no ISIN and were skipped.".format(len(rows) - len(use)))
        live, lt = {}, ""
        try: live, ts = brokers.ltp(ut, ["NSE_EQ|" + r["isin"] for r in use]); lt = time.strftime("%H:%M", time.localtime(ts)) if ts else ""
        except Exception as e: notes.append("Live prices unavailable, showing broker prices: {}".format(str(e)[:100]))
        def work(h):
            try: c = brokers.daily_candles(ut, "NSE_EQ|" + h["isin"], 260); return h, technicals.analyze(c), [x["close"] for x in c[-30:]]
            except Exception as e: return h, {"error": str(e)[:100]}, []
        with ThreadPoolExecutor(3) as ex: res = list(ex.map(work, use))
        with ThreadPoolExecutor(4) as ex: nws = list(ex.map(lambda h: news.stock_news((master().get((h["symbol"] or "").upper()) or {}).get("name") or h["symbol"]), use))
        out = []
        for (h, a, sp), nw in zip(res, nws):
            px = live.get("NSE_EQ|" + h["isin"]) or h["ltp"]; p = a.get("plan") or {}; sc = a.get("score"); ind = a.get("indicators") or {}
            status = "No data" if sc is None else "Review" if (sc < 5 or (p.get("stop") and px < p["stop"])) else "Watch" if sc < 7 else "Healthy"
            rec = []
            if p:
                atrp = p["atr"] / px * 100; ts_ = max(5, min(25, round((5 / atrp) ** 2 * 1.5))) if atrp else 10
                rec = ["Stop-loss {:.2f}, about {:.1f}% below the current price".format(p["stop"], (1 - p["stop"] / px) * 100),
                       "Consider booking part near +5% ({:.2f}) and the rest near +10% ({:.2f})".format(px * 1.05, px * 1.10),
                       "Time check: if it has not gained about 3% within {} trading days, review the position".format(ts_),
                       "Early warning: a daily close below the 20-day average ({})".format(ind.get("sma20")), "Dividend and results dates arrive in the next update"]
            if nw and nw["label"] == "Negative" and status == "Healthy": status = "Watch"
            rank = round(.75 * (sc or 0) * 10 + .25 * (nw["score"] if nw else 50), 1)
            out.append(dict(h, ltp=px, value=h["qty"] * px, pnl=(px / h["avg"] - 1) * 100 if h["avg"] else None, score=sc, news=nw, rank=rank, bias=a.get("bias"), setup=a.get("setup"), status=status, spark=spark(sp), rec=rec, err=a.get("error")))
        out.sort(key=lambda r: -r["rank"])
        tv = sum(r["value"] for r in out); inv = sum(r["qty"] * r["avg"] for r in out); mtf = [r for r in out if r["tag"] == "MTF"]
        mv, mm = sum(r["value"] for r in mtf), sum(r["margin"] for r in mtf); fund = (mv - mm) if mm else None
        try: rate = float(get_cred("mtf_rate") or 0)
        except ValueError: rate = 0
        top3 = sum(sorted((r["value"] for r in out), reverse=True)[:3]) / tv * 100 if tv else 0
        zc, uc = cash.get("Zerodha"), cash.get("Upstox"); uc = uc if isinstance(uc, dict) else {"cash": uc, "margin": None}; cs = [v for v in (zc, uc.get("cash")) if v is not None]
        kpi = dict(value=tv, invested=inv, pnl=tv - inv, pnlp=(tv / inv - 1) * 100 if inv else 0, mtf=mv, funded=fund, daily=(fund or mv) * rate / 100 / 365 if rate and mv else None, rate=rate,
                   cash=sum(cs) if cs else None, margin=uc.get("margin"), top3=top3, healthy=sum(1 for r in out if r["status"] == "Healthy"), review=sum(1 for r in out if r["status"] == "Review"), n=len(out),
                   wscore=sum((r["score"] or 0) * r["value"] for r in out) / tv if tv else 0, win=sum(1 for r in out if (r["pnl"] or 0) > 0), pos=sum(1 for r in out if r["news"] and r["news"]["label"] == "Positive"), neg=sum(1 for r in out if r["news"] and r["news"]["label"] == "Negative"))
        return render_template("holdings.html", rows=out, kpi=kpi, notes=notes, stamps=stamps, lt=lt)

    @app.get("/api/ltp")
    @login_required
    def api_ltp():
        t = get_cred("upstox_token"); keys = [k for k in request.args.get("keys", "").split(",") if k][:200]
        try: p, ts = brokers.ltp(t, keys, 240); return {"prices": p, "at": time.strftime("%H:%M", time.localtime(ts)) if ts else ""}
        except Exception as e: return {"error": str(e)[:120]}

    @app.get("/api/ticker")
    @login_required
    def api_ticker():
        names = {"NSE_INDEX|Nifty 50": "Nifty 50", "NSE_INDEX|Nifty Bank": "Bank Nifty", "NSE_INDEX|India VIX": "India VIX"}
        try: p, _ = brokers.ltp(get_cred("upstox_token"), list(names), 240); return {"items": [{"name": n, "price": p[k]} for k, n in names.items() if k in p]}
        except Exception: return {"items": []}

    @app.get("/explain/<symbol>")
    @login_required
    def explain(symbol):
        symbol = symbol.upper(); ck = (me().id, symbol, time.strftime("%Y-%m-%d"))
        if ck in _ex: return _ex[ck]
        t = get_cred("upstox_token"); key, _ = sym_key(symbol)
        if not (t and key): return {"error": "Connect Upstox and use a valid NSE symbol."}
        try:
            a = technicals.analyze(brokers.daily_candles(t, key, 260))
            prompt = ("You explain a stock's technical score to an everyday investor in simple English, no jargon (say 'average price over 50 days' not 'SMA50'). Use ONLY the data below and never invent facts. "
                      "Return ONLY JSON: {\"headline\": one sentence, \"good\": [up to 3 short points], \"watch\": [up to 3 short points], \"what_to_do\": one or two sentences of cautious, practical guidance for a 5-10% swing trade}. DATA: "
                      + json.dumps({"score_out_of_10": a["score"], "trend": a["bias"], "setup": a["setup"], "rules": a["reasons"], "readings": a["indicators"], "plan": a["plan"], "support": a["support"], "resistance": a["resistance"]}))
            d, _, prov = ask(prompt, True, False); d["_by"] = prov; _ex[ck] = d; return d
        except Exception as e: return {"error": str(e)[:300]}

    @app.get("/diagnostics")
    @login_required
    def diagnostics():
        zt, ut, zk = get_cred("zerodha_token"), get_cred("upstox_token"), get_cred("zerodha_api_key")
        kh, uh = {"X-Kite-Version": "3", "Authorization": "token {}:{}".format(zk, zt)}, {"Accept": "application/json", "Authorization": "Bearer {}".format(ut)}
        calls = ([("Zerodha holdings", brokers.KITE + "/portfolio/holdings", kh, None), ("Zerodha positions", brokers.KITE + "/portfolio/positions", kh, None), ("Zerodha funds", brokers.KITE + "/user/margins", kh, None)] if zt else []) + \
                ([("Upstox holdings", brokers.UP + "/v2/portfolio/long-term-holdings", uh, None), ("Upstox MTF positions", brokers.UP + "/v2/portfolio/mtf-positions", uh, None), ("Upstox funds", brokers.UP + "/v2/user/get-funds-and-margin", uh, {"segment": "SEC"})] if ut else [])
        def mask(o):
            if isinstance(o, dict): return {k: ("***" if re.search(r"user|email|client|account|mobile|pan|name", k, re.I) else mask(v)) for k, v in o.items()}
            return [mask(x) for x in o] if isinstance(o, list) else o
        parts = ""
        for label, url, hd, pr in calls:
            try: r = requests.get(url, headers=hd, params=pr, timeout=20); body = json.dumps(mask(r.json()), indent=1)[:3500]; code = r.status_code
            except Exception as e: body, code = str(e)[:300], "error"
            parts += "<h2>{} (status {})</h2><pre style='white-space:pre-wrap;word-break:break-all;font-size:.8rem'>{}</pre>".format(E(label), code, E(body))
        return page("Broker diagnostics", "What each broker actually returns, with names and account fields hidden. Use it to check MTF and funds. Paste a section to me if something looks wrong; never paste tokens or keys.", (), (), "", parts or "<p class=mute>Connect a broker first.</p>")

    # ---------- positions and today's trades ----------
    def htable(cols, rows):
        return "<div class='wrap'><table><thead><tr>{}</tr></thead><tbody>{}</tbody></table></div>".format("".join("<th>{}</th>".format(c) for c in cols), "".join("<tr>" + "".join("<td>{}</td>".format(x) for x in r) + "</tr>" for r in rows) or "<tr><td colspan='{}' class='mute'>Nothing today.</td></tr>".format(len(cols)))

    @app.get("/positions")
    @login_required
    def positions():
        ut, zt, zk = get_cred("upstox_token"), get_cred("zerodha_token"), get_cred("zerodha_api_key"); pos, trd, notes = [], [], []
        for label, fn, bucket in (("Zerodha positions", lambda: brokers.kite_positions(zk, zt) if zt else [], pos), ("Zerodha trades", lambda: brokers.kite_trades(zk, zt) if zt else [], trd),
                                  ("Upstox positions", lambda: brokers.upstox_positions(ut) if ut else [], pos), ("Upstox trades", lambda: brokers.upstox_trades(ut) if ut else [], trd)):
            try: bucket += fn()
            except Exception as e: notes.append("{}: {}".format(label, str(e)[:120]))
        pos = [p for p in pos if p["qty"] or p["bought"] or p["sold"]]; buys = [t for t in trd if str(t["side"]).upper() == "BUY"]; sells = [t for t in trd if str(t["side"]).upper() == "SELL"]
        kp = tiles([("Open positions", len(pos), "across both brokers"), ("Today's P&L", "₹{:,.0f}".format(sum(p["pnl"] for p in pos)), "on open and closed positions"), ("Bought today", len(buys), "{} shares".format(sum(t["qty"] for t in buys))), ("Sold today", len(sells), "{} shares".format(sum(t["qty"] for t in sells)))])
        tabs = '<div class="ctl"><a class="chip" href="/holdings">Holdings</a> <a class="chip g" href="/positions">Positions &amp; today\'s trades</a></div>'
        prow = [["<b>{}</b>".format(E(p["symbol"])), E(p["source"]), E(p["product"]), p["qty"], "{:.2f}".format(p["avg"]), "{:.2f}".format(p["ltp"]), '<span class="{}">{:+,.0f}</span>'.format("up" if p["pnl"] >= 0 else "down", p["pnl"]), p["bought"], p["sold"]] for p in sorted(pos, key=lambda x: -abs(x["pnl"]))]
        trow = [[E(t["time"]), E(t["source"]), "<b>{}</b>".format(E(t["symbol"])), '<span class="chip {}">{}</span>'.format("g" if str(t["side"]).upper() == "BUY" else "r", E(t["side"])), t["qty"], "{:.2f}".format(t["price"]), E(t["product"])] for t in sorted(trd, key=lambda x: x["time"], reverse=True)]
        after = "<h2>Current positions</h2>" + htable(("Stock", "Broker", "Product", "Net qty", "Avg price", "Live price", "P&L ₹", "Bought today", "Sold today"), prow) + "<h2>Today's trades (buying and selling)</h2>" + htable(("Time", "Broker", "Stock", "Side", "Qty", "Price", "Product"), trow)
        return page("Positions & today's trades", "Open intraday/F&O positions and everything bought or sold today. " + "; ".join(E(n) for n in notes), (), (), tabs + kp, after)

    # ---------- one-stock scan and comparison ----------
    def find_sym(q):
        q = q.strip().upper(); mm = master()
        if q in mm: return q
        words = q.split(); hit = [s for s, i in mm.items() if all(w in (i.get("name") or "").upper() or w in s for w in words)]
        return min(hit, key=len) if hit else None

    def _full_scan(sym, token):
        inst = master()[sym]; key = inst["instrument_key"]; isin = inst.get("isin") or key.split("|")[-1]; c = brokers.daily_candles(token, key, 600); a = technicals.analyze(c)
        if a.get("error"): return {"symbol": sym, "error": a["error"]}
        ev = {}
        for nme, ep, pr in (("ratios", "key-ratios", None), ("inc", "income-statement", {"type": "consolidated", "time_period": "yearly"}), ("ca", "corporate-actions", None)):
            try: ev[nme] = brokers.fundamentals(token, isin, ep, pr)
            except Exception: ev[nme] = None
        fm = fund_metrics(ev["ratios"], ev["inc"]); fs = fund_score(fm); dv, rd = next_date(ev["ca"], ("dividend",)), next_date(ev["ca"], ("result", "board meeting"))
        nw = news.stock_news(inst.get("name") or sym); ns = nw["score"] if nw else 50; pl = swing_plan(a); i = a["indicators"]; res = [x for x in a["resistance"] if x > i["close"]]
        soon = bool(dv and dv <= time.strftime("%Y-%m-%d", time.localtime(time.time() + 10 * 86400)))
        try: wb = weekly_break(c) if len(c) > 400 else {}
        except Exception: wb = {}
        ready = [k for k in ("12 months", "6 months", "3 months") if wb.get(k) and wb[k]["ready"]]
        wt = weekly_trend(c); weak_weekly = wt == "Downtrend" and not ready
        setup = max(0, min(10, 5 + (2 if pl and pl["rr2"] >= 2 else 0) + (1 if (i["volume_ratio"] or 0) >= 1.2 else 0) + (1 if a["bias"] == "Bullish" else 0) + (1 if not [x for x in res if x < i["close"] * 1.05] else 0) - (1 if soon else 0)))
        w = {k: v for k, v in {"tech": (.45, a["score"]), "news": (.20, ns / 10), "setup": (.15, setup), "fund": (.20, fs)}.items() if v[1] is not None}
        final = round(sum(x * y for x, y in w.values()) / sum(x for x, y in w.values()), 1)
        if ready: final = min(10, round(final + (.5 if ready[0] == "12 months" else .3), 1))
        if weak_weekly: final = min(final, 6.0)
        nr = RetraceScan.query.filter_by(symbol=sym).first()
        pros, cons = [], []
        (pros if a["score"] >= 7 else cons).append("Technical score {}/10 ({})".format(a["score"], a["setup"]))
        (pros if fs is not None and fs >= 6.5 else cons).append("Fundamental score {}/10".format(fs) if fs is not None else "Fundamentals not available from Upstox for this stock")
        if nw and nw["label"] != "Neutral": (pros if nw["label"] == "Positive" else cons).append("News mood is {}: {}".format(nw["label"].lower(), nw["headline"]))
        if pl: (pros if pl["rr2"] >= 2 else cons).append("Reward vs risk to target 2 is {}".format(pl["rr2"]))
        if pl and pl["kind"] != "Trend entry": cons.append("Not a buy-now point: " + pl["why"][0])
        if soon: cons.append("Dividend ex-date within 10 days ({})".format(dv))
        if ready: pros.append("Weekly chart: retest of a broken {} resistance is complete and it looks ready".format(ready[0]))
        blk_, ew_ = event_gate(dv, rd, [x[0] for x in news_titles(inst.get("name") or sym)])
        if blk_: cons.insert(0, "BLOCKED: no new entries (event risk)")
        cons += ew_
        if weak_weekly: cons.append("Weekly chart is still in a downtrend with no confirmed base/retest for 4+ weeks above the old resistance — daily signals can look bullish even while the bigger trend is down")
        verdict = ("Watch (weekly downtrend)" if weak_weekly else "Worth a swing trade") if final >= 7.5 and not (pl and pl["kind"] == "Pullback entry") else "Good stock, wait for a better entry" if final >= 7.5 else "Watch" if final >= 6 else "Not now"
        if blk_: final = min(final, 5.5); verdict = "BLOCKED: event risk"
        return dict(symbol=sym, name=inst.get("name") or sym, key=key, final=final, verdict=verdict, tech=a["score"], fund=fs, news=nw, setup=round(setup, 1), plan=pl, fm=fm, div=dv, results=rd, wb=wb, ready=ready,
                    weekly_trend=wt, pros=pros, cons=cons, bias=a["bias"], setup_name=a["setup"], ind=i, close=i["close"], retrace=nr)

    def full_scan(sym, token):
        try: return _full_scan(sym, token)
        except Exception as e: return {"symbol": sym, "error": "Could not scan {}: {}".format(sym, str(e)[:170])}

    @app.get("/lookup")
    @login_required
    def lookup():
        q = request.args.get("q", "").strip(); t = get_cred("upstox_token")
        frm = '<form method="get" style="margin:12px 0"><input name="q" value="{}" placeholder="One stock, or up to 4 separated by commas: e.g. PERSISTENT, COFORGE" style="width:min(520px,100%)"> <button class="btn">Scan</button></form>'.format(E(q))
        if not q: return page("360° Stock View", "Type a stock name or symbol (or several, separated by commas) for a complete scan: fundamentals, technicals, news, next dividend and results, industry strength, weekly breakout-retest check and a final swing-trading verdict.", (), (), frm)
        if not t: flash("Connect Upstox first."); return redirect("/")
        syms, bad = [], []
        for part in q.split(",")[:4]:
            s_ = find_sym(part); (syms.append(s_) if s_ and s_ not in syms else bad.append(part.strip()))
        def _fs(x):
            with app.app_context(): return full_scan(x, t)
        with ThreadPoolExecutor(2) as ex: res = list(ex.map(_fs, syms))
        live, lt = live_for([r["key"] for r in res if "key" in r])
        for r in res:
            if "error" in r: continue
            sr = ScanRow.query.filter_by(symbol=r["symbol"]).first(); r["px"] = live.get(r["key"], r["close"])
            allsc = ScanRow.query.order_by(ScanRow.score.desc()).all()
            if sr:
                grp = [x for x in allsc if x.industry == sr.industry]; r["industry"] = "{} (#{} of {} on technicals; {}% of the industry in uptrend; 3M avg {:+.1f}%)".format(sr.industry, 1 + sum(1 for x in grp if (x.score or 0) > (sr.score or 0)), len(grp), round(100 * sum(1 for x in grp if (x.score or 0) >= 6) / len(grp)), sum(x.r3m or 0 for x in grp) / len(grp))
                r["n500_rank"] = "#{} of {} in the Nifty 500 scan (by technical score)".format(1 + sum(1 for x in allsc if (x.score or 0) > (sr.score or 0)), len(allsc))
            else:
                r["industry"] = "Not in the Nifty 500 scan (run the scanner to compare industries)"; r["n500_rank"] = "Not in the latest Nifty 500 scan"
            rc = r.get("retrace")
            r["retrace_text"] = "{}: fell {}% from its {} high, {} weeks held, now {}% above the low".format(rc.label, rc.dd, rc.high_date, rc.weeks_held or 0, rc.bounce) if rc else "Not currently flagged in the retracement scan (either it hasn't fallen 10%+ from a recent high, or the scan hasn't been run)"
        ok = [r for r in res if "error" not in r]; cols = ["Metric"] + [r["symbol"] for r in ok]
        f = lambda fn: [fn(r) for r in ok]; fm_ = lambda r, k, u="": ("{}{}".format(r["fm"].get(k), u) if r["fm"].get(k) is not None else "–")
        rows = [["<b>Final score /10</b>"] + f(lambda r: "<b>{}</b>".format(r["final"])), ["Verdict"] + f(lambda r: '<span class="chip {}">{}</span>'.format("g" if r["final"] >= 7.5 and "Watch" not in r["verdict"] else "a" if r["final"] >= 6 else "r", E(r["verdict"]))),
                ["Nifty 500 rank"] + f(lambda r: E(r["n500_rank"])), ["Retracement scan"] + f(lambda r: E(r["retrace_text"])), ["Weekly chart trend"] + f(lambda r: E(r["weekly_trend"])),
                ["Live price"] + f(lambda r: "{:.2f}".format(r["px"])), ["Technical /10"] + f(lambda r: r["tech"]), ["Fundamental /10"] + f(lambda r: r["fund"] if r["fund"] is not None else "–"),
                ["News mood"] + f(lambda r: '<span class="chip {}" title="{}">{}</span>'.format(NCHIP.get(r["news"]["label"], "a"), E(r["news"]["headline"]), r["news"]["label"]) if r["news"] else "–"), ["Setup quality /10"] + f(lambda r: r["setup"]),
                ["Trend / setup"] + f(lambda r: E(r["bias"] + ", " + r["setup_name"])), ["RSI"] + f(lambda r: r["ind"]["rsi"]), ["ROE / ROCE"] + f(lambda r: fm_(r, "roe", "%") + " / " + fm_(r, "roce", "%")),
                ["P/E (industry)"] + f(lambda r: "{} ({})".format(r["fm"].get("pe") or "–", r["fm"].get("spe") or "–")), ["Latest yearly change: revenue / profit"] + f(lambda r: fm_(r, "rev", "%") + " / " + fm_(r, "profit", "%")),
                ["Industry"] + f(lambda r: E(r["industry"])), ["Next dividend"] + f(lambda r: r["div"] or "None listed"), ["Next results"] + f(lambda r: r["results"] or "Not available"),
                ["Weekly retest: 12 months"] + f(lambda r: "Ready" if "12 months" in r["ready"] else "No"), ["Weekly retest: 6 months"] + f(lambda r: "Ready" if "6 months" in r["ready"] else "No"), ["Weekly retest: 3 months"] + f(lambda r: "Ready" if "3 months" in r["ready"] else "No"),
                ["Entry zone"] + f(lambda r: "{:.2f} to {:.2f}".format(r["plan"]["lo"], r["plan"]["hi"]) if r["plan"] else "–"), ["Stop-loss"] + f(lambda r: r["plan"]["stop"] if r["plan"] else "–"),
                ["Targets"] + f(lambda r: "{} / {}".format(r["plan"]["t1"], r["plan"]["t2"]) if r["plan"] else "–"), ["Reward vs risk"] + f(lambda r: "{} / {}".format(r["plan"]["rr1"], r["plan"]["rr2"]) if r["plan"] else "–")]
        li = lambda xs: "<ul>" + "".join("<li>{}</li>".format(E(x)) for x in xs) + "</ul>"; after = ""
        lr_ = last_regime(); mode_ = lr_.mode if lr_ else "Unknown"
        def readiness(r):
            i = r["ind"]; vr = i.get("volume_ratio") or 0; rc = r.get("retrace"); n = r["news"]; pl = r["plan"]
            ck = [("Fundamentals", r["fund"] is not None and r["fund"] >= 6.5, "Fundamental score {}/10 (needs 6.5+)".format(r["fund"] if r["fund"] is not None else "n/a")),
                  ("Technicals", r["tech"] >= 7, "Technical score {}/10 (needs 7+)".format(r["tech"])),
                  ("News mood", not n or n["label"] != "Negative", "News mood: {}".format(n["label"] if n else "no recent headlines")),
                  ("Volume", vr >= 1.2, "Recent volume is {:.1f}x normal (needs 1.2x+)".format(vr)),
                  ("Weekly trend", r["weekly_trend"] == "Uptrend" or bool(r["ready"]), "Weekly chart: {}{}".format(r["weekly_trend"], "; retest of a broken resistance complete" if r["ready"] else "")),
                  ("Good retracement", bool(rc and rc.label in ("Strong uptrend pullback", "Healthy pullback")) or bool(r["ready"]) or bool(pl and pl["kind"] == "Trend entry"), "Pullback status: {}".format(rc.label if rc else ("breakout retest ready" if r["ready"] else "not in the retracement scan"))),
                  ("Market mode", mode_ != "Risk-off", "Market mode is {}".format(mode_))]
            n_ok = sum(1 for c in ck if c[1])
            big = '<div class="tile"><span class="mute">Buy readiness</span><div class="stat {}">{} of {}</div><span class="mute">{}</span></div>'.format("up" if n_ok >= 6 else "" if n_ok >= 4 else "down", n_ok, len(ck), "Strong across the board" if n_ok >= 6 else "Mixed: check the red tiles" if n_ok >= 4 else "Not ready")
            return '<div class="grid" style="margin:10px 0">' + big + "".join('<details class="tile"><summary><b>{}</b> <span class="{}">{}</span></summary><p class="mute">{}</p></details>'.format(E(a), "up" if ok_ else "down", "✓ pass" if ok_ else "✗ fail", E(t)) for a, ok_, t in ck) + "</div>"
        for r in ok:
            wbt = [v["text"] for v in r["wb"].values() if v] or ["No break above a 3, 6 or 12-month resistance in the last 30 weeks."]
            after += "<h2>{} · {}</h2>".format(E(r["symbol"]), E(r["name"])) + readiness(r) + "<b>For</b>{}<b>Against</b>{}<b>Weekly breakout-retest check</b>{}".format(li(r["pros"] or ["–"]), li(r["cons"] or ["–"]), li(wbt))
            if r["plan"]: after += "<b>Trade plan: {}</b>{}<b>How to exit</b>{}".format(E(r["plan"]["kind"]), li(r["plan"]["why"]), li(r["plan"]["exits"]))
        for r in res:
            if "error" in r: after += "<p class=down>{}: {}</p>".format(E(r["symbol"]), E(r["error"]))
        if bad: after += "<p class=mute>Not found: {}</p>".format(E(", ".join(bad)))
        return page("360° Stock View", "Complete scan with live prices{}. Final score = technical 45% + fundamentals 20% + news 20% + setup quality 15% (a completed weekly breakout-retest adds a little). A verdict is a rules-based view, not a guarantee.".format(" (" + lt + ")" if lt else ""), cols, rows, frm, after)

    # ---------- Drop 3: market regime, signal ledger, Nifty forecast, recommendations ----------
    class RegimeSnap(db.Model):
        id = C(db.Integer, primary_key=True); day = C(db.String(10), index=True); mode = C(db.String(20)); score = C(F); state = C(db.String(20)); breadth50 = C(F); breadth200 = C(F); vix = C(F); detail = C(db.Text); at = C(F)
    class Signal(db.Model):
        id = C(db.Integer, primary_key=True); day = C(db.String(10), index=True); symbol = C(db.String(40), index=True); key = C(db.String(60)); source = C(db.String(20)); score = C(F); price = C(F)
        stop = C(F); t1 = C(F); regime = C(db.String(20)); ret5 = C(F); ret10 = C(F); ret20 = C(F); res10 = C(db.String(10)); done = C(db.Boolean, default=False); at = C(F)
    class RecoRow(db.Model):
        id = C(db.Integer, primary_key=True); symbol = C(db.String(40), index=True); name = C(db.String(200)); industry = C(db.String(120)); combined = C(F); data = C(db.Text); at = C(F)
    class NiftyFund(db.Model):
        id = C(db.Integer, primary_key=True); data = C(db.Text); at = C(F)
    class NewsLog(db.Model):
        id = C(db.Integer, primary_key=True); day = C(db.String(10), index=True); symbol = C(db.String(40), index=True); category = C(db.String(30), index=True)
        pts = C(F); headline = C(db.Text); ret5 = C(F); done = C(db.Boolean, default=False)
    with app.app_context(): db.create_all()

    _rg, _nm = {"t": 0, "v": None}, {"t": 0, "v": None}
    MODES = ("Risk-on", "Neutral", "Risk-off")
    PLAY = {"Risk-on": (1.0, "g", "Full strategy: breakouts, retests and pullbacks in uptrending stocks at normal position size."),
            "Neutral": (0.5, "a", "Only the top-ranked setups, half position size, and take profits earlier (3-5%). Prefer buying support and selling resistance."),
            "Risk-off": (0.0, "r", "No new long entries. Protect capital: hold only what is above its stop, keep cash, lean on defensive sectors and gold, and consider a hedge.")}
    STATE_PLAY = {"Uptrend": "Nifty is in an uptrend: use breakout and retest setups.", "Sideways": "Nifty is range-bound: buy near support, sell near resistance, aim for 3-5%.",
                  "Falling": "Nifty is falling: protect capital, avoid new longs, consider hedging your holdings."}

    def regime_calc(token):
        c = brokers.daily_candles(token, "NSE_INDEX|Nifty 50", 400); cl = [x["close"] for x in c]
        if len(cl) < 210: raise ValueError("Not enough Nifty history ({} sessions)".format(len(cl)))
        px, s50, s200, s50p = cl[-1], technicals.sma(cl, 50), technicals.sma(cl, 200), technicals.sma(cl[:-10], 50); parts = []
        def add(p, mx, text): parts.append((p, mx, text))
        add(10 if px > s200 else 0, 10, "Nifty above its 200-day average"); add(10 if px > s50 else 0, 10, "Nifty above its 50-day average"); add(8 if s50 > s200 else 0, 8, "50-day above 200-day")
        add(6 if s50 > s50p else 0, 6, "50-day average rising"); add(6 if px > cl[-21] else 0, 6, "Nifty higher than 20 sessions ago")
        with app.app_context(): sn = RegimeSnap.query.filter(RegimeSnap.breadth50.isnot(None)).order_by(RegimeSnap.id.desc()).first(); b50, b200 = (sn.breadth50, sn.breadth200) if sn else (None, None)
        if b50 is not None:
            add(15 if b50 >= 60 else 10 if b50 >= 45 else 5 if b50 >= 30 else 0, 15, "{:.0f}% of Nifty 500 stocks above their 50-day average".format(b50))
            add(15 if b200 >= 60 else 10 if b200 >= 45 else 5 if b200 >= 30 else 0, 15, "{:.0f}% above their 200-day average".format(b200))
        vix = None
        try:
            vc = [x["close"] for x in brokers.daily_candles(token, "NSE_INDEX|India VIX", 60)]; vix = vc[-1]; av = sum(vc[-10:]) / 10
            add(18 if vix < 14 else 12 if vix < 18 else 6 if vix < 22 else 0, 18, "India VIX at {:.1f}".format(vix)); add(12 if vix < av else 4 if vix < av * 1.05 else 0, 12, "VIX {} its 10-day average".format("below" if vix < av else "above"))
        except Exception: pass
        score = round(100 * sum(p[0] for p in parts) / sum(p[1] for p in parts))
        state = "Uptrend" if px > s50 > s200 else "Falling" if px < s50 and (s50 < s200 or px < s200) else "Sideways"
        mode = "Risk-on" if score >= 65 else "Neutral" if score >= 40 else "Risk-off"
        if state == "Falling" and mode == "Risk-on": mode = "Neutral"
        return dict(mode=mode, score=score, state=state, nifty=px, s50=s50, s200=s200, breadth50=b50, breadth200=b200, vix=vix, parts=parts, missing=[n for n, v in (("breadth (run the Nifty 500 scan)", b50), ("India VIX", vix)) if v is None], at=time.time())

    def get_regime(token, force=False):
        if not force and _rg["v"] and time.time() - _rg["t"] < 1800: return _rg["v"]
        r = regime_calc(token); _rg.update(t=time.time(), v=r); day = time.strftime("%Y-%m-%d")
        with app.app_context():
            RegimeSnap.query.filter(RegimeSnap.day == day, RegimeSnap.mode.in_(MODES)).delete(synchronize_session=False)
            db.session.add(RegimeSnap(day=day, mode=r["mode"], score=r["score"], state=r["state"], breadth50=r["breadth50"], breadth200=r["breadth200"], vix=r["vix"], detail=json.dumps(r["parts"]), at=time.time())); db.session.commit()
        return r

    def last_regime():
        try: return RegimeSnap.query.filter(RegimeSnap.mode.in_(MODES)).order_by(RegimeSnap.id.desc()).first()
        except Exception: return None

    def regime_chip():
        r = last_regime()
        if not r: return ""
        return '<p><a href="/market" class="chip {}">Market mode: {} · Nifty {} · score {}/100</a> <span class="mute">{}</span></p>'.format(PLAY[r.mode][1], r.mode, r.state, int(r.score), E(PLAY[r.mode][2]))

    def log_signals(rows, source):
        day = time.strftime("%Y-%m-%d"); lr = last_regime(); mode = lr.mode if lr else "Unknown"
        with app.app_context():
            have = {x[0] for x in db.session.query(Signal.symbol).filter_by(day=day, source=source)}; n = 0
            for r in rows:
                if r["symbol"] in have: continue
                db.session.add(Signal(day=day, source=source, regime=mode, at=time.time(), done=False, **r)); n += 1
            db.session.commit()
        return n

    def post_scan(kind, rows, token):
        try:
            if kind == "stocks":
                if _br:
                    with app.app_context(): db.session.add(RegimeSnap(day=time.strftime("%Y-%m-%d"), mode="breadth", breadth50=100.0 * sum(1 for a, b in _br if a) / len(_br), breadth200=100.0 * sum(1 for a, b in _br if b) / len(_br), at=time.time())); db.session.commit()
                try: get_regime(token, True)
                except Exception: pass
                log_signals([dict(symbol=r["symbol"], key=r["key"], score=r["score"], price=r["close"], stop=r["stop"] or r["close"] * .95, t1=r["close"] * 1.05) for r in sorted(rows, key=lambda r: -(r["score"] or 0))[:50]], "scanner")
            elif kind == "bo":
                log_signals([dict(symbol=r["symbol"], key=r["key"], score=r["score"] / 10.0, price=r["close"], stop=r["stop"], t1=r["t1"]) for r in rows if r["label"] in ("Ready", "Building")], "breakout")
        except Exception: pass

    def post_screen(out, pool):
        try:
            km = {p["symbol"]: p["key"] for p in pool}; sig = []
            for r in out:
                pl = json.loads(r["data"]).get("plan")
                sig.append(dict(symbol=r["symbol"], key=km[r["symbol"]], score=r["final"], price=r["price"], stop=pl["stop"] if pl else r["price"] * .95, t1=pl["t1"] if pl else r["price"] * 1.05))
            log_signals(sig, "screener")
        except Exception: pass

    def eval_signals(token, limit=80):
        done_n = 0
        with app.app_context():
            for s_ in Signal.query.filter_by(done=False).order_by(Signal.day).limit(limit).all():
                try:
                    c = brokers.daily_candles(token, s_.key, 300); idx = next((i for i, x in enumerate(c) if x["date"][:10] > s_.day), None)
                    if idx is None: continue
                    av = len(c) - idx
                    for k, attr in ((5, "ret5"), (10, "ret10"), (20, "ret20")):
                        if av >= k: setattr(s_, attr, c[idx + k - 1]["close"] / s_.price - 1)
                    if s_.res10 is None:
                        for x in c[idx:idx + 10]:
                            if x["low"] <= s_.stop: s_.res10 = "stop"; break   # if both touch in one session, the stop is assumed first
                            if x["high"] >= s_.t1: s_.res10 = "hit"; break
                        if s_.res10 is None and av >= 10: s_.res10 = "none"
                    s_.done = av >= 20; done_n += 1
                except Exception: continue
            db.session.commit()
        return done_n

    @app.post("/ledger/update")
    @login_required
    def ledger_update():
        t = need_token()
        if t: threading.Thread(target=eval_signals, args=(t,), daemon=True).start(); flash("Updating outcomes in the background. Reload this page in a minute.")
        return redirect("/ledger")

    @app.get("/ledger")
    @login_required
    def ledger():
        sigs = Signal.query.order_by(Signal.id.desc()).all(); ev = [x for x in sigs if x.ret10 is not None]
        def band(x): return "9-10" if x.score >= 9 else "8-9" if x.score >= 8 else "7-8" if x.score >= 7 else "6-7" if x.score >= 6 else "below 6"
        def table(groups, order):
            rows = []
            for g in order:
                xs = groups.get(g, [])
                if not xs: continue
                n = len(xs); w, lo, hi = wil(sum(1 for x in xs if x.ret10 > 0), n); h = sum(1 for x in xs if x.res10 == "hit"); st_ = sum(1 for x in xs if x.res10 == "stop")
                rows.append([g, n, "{}% ({}-{}%)".format(w, lo, hi) if n >= 5 else "{}% (too few)".format(w), "{:+.1f}%".format(100 * sum(x.ret10 for x in xs) / n), "{}%".format(round(100 * h / n)), "{}%".format(round(100 * st_ / n))])
            return htable(("Group", "Outcomes", "Higher after 10 sessions", "Average 10-day return", "Hit target 1 before stop", "Stopped out first"), rows)
        bands, regs, srcs = {}, {}, {}
        for x in ev: bands.setdefault(band(x), []).append(x); regs.setdefault(x.regime or "Unknown", []).append(x); srcs.setdefault(x.source, []).append(x)
        allw = sum(1 for x in ev if x.ret10 > 0)
        kp = tiles([("Signals logged", len(sigs), "from scans, automatically"), ("Outcomes known", len(ev), "10+ sessions passed"), ("Win rate (10 days)", "{}%".format(round(100 * allw / len(ev))) if ev else "–", "closed higher than logged"),
                    ("Average 10-day return", "{:+.1f}%".format(100 * sum(x.ret10 for x in ev) / len(ev)) if ev else "–", "all signals"), ("Pending", sum(1 for x in sigs if not x.done), "still maturing")])
        cal = "<h2>Hit rate by score band</h2>" + table(bands, ("9-10", "8-9", "7-8", "6-7", "below 6")) + "<h2>By market mode when the signal was logged</h2>" + table(regs, MODES + ("Unknown",)) + "<h2>By source</h2>" + table(srcs, tuple(srcs))
        warn = "<p class=mute>Not enough history yet: expect rough numbers until each band has 30+ outcomes (a few weeks of daily scans).</p>" if len(ev) < 100 else ""
        rows = [[x.day, "<b>{}</b>".format(E(x.symbol)), E(x.source), x.score if x.score is None else round(x.score, 1), E(x.regime), x.price, "{:+.1f}%".format(100 * x.ret5) if x.ret5 is not None else "–", "{:+.1f}%".format(100 * x.ret10) if x.ret10 is not None else "–",
                 "{:+.1f}%".format(100 * x.ret20) if x.ret20 is not None else "–", E(x.res10 or "–")] for x in sigs[:120]]
        return page("Signal ledger and score calibration", "Every candidate from your scans is logged the day it appears, then its real outcome after 5, 10 and 20 sessions is recorded. The tables show what each score really delivered, instead of assuming a high score means a high win rate. 'Hit target 1' means +5% (or the plan's target) before the stop within 10 sessions.",
                    ("Date", "Stock", "Source", "Score", "Mode", "Price logged", "5 days", "10 days", "20 days", "Target vs stop"), rows, form("/ledger/update", {}, "Update outcomes now") + kp + cal + warn)

    @app.get("/market")
    @login_required
    def market():
        t = need_token()
        if not t: return redirect("/")
        try: r = get_regime(t, bool(request.args.get("refresh")))
        except Exception as e: return page("Market regime", "Could not read Nifty data from Upstox: {}. If it says the instrument was not found, tell me and I will change the Nifty instrument key.".format(E(str(e)[:200])), (), (), form("/market", {}, "Retry", method="get"))
        size, cls, text = PLAY[r["mode"]]
        kp = tiles([("Market mode", r["mode"], "score {}/100".format(r["score"])), ("Nifty trend", r["state"], "Nifty {:,.0f}".format(r["nifty"])), ("Position size", "{}%".format(int(size * 100)), "of your normal size"),
                    ("Breadth", "{:.0f}%".format(r["breadth50"]) if r["breadth50"] is not None else "–", "Nifty 500 above 50-day"), ("India VIX", "{:.1f}".format(r["vix"]) if r["vix"] else "–", "fear gauge")])
        rows = [["+{} / {}".format(round(p), mx) if p else "0 / {}".format(mx), E(tx)] for p, mx, tx in r["parts"]]
        play = '<div class="card"><h2>Playbook now</h2><p><span class="chip {}">{}</span> {}</p><p>{}</p>{}<p class=mute>FII flows are not included (I could not confirm an Upstox source).</p></div>'.format(
            cls, r["mode"], E(text), E(STATE_PLAY[r["state"]]), "<p class=mute>Not scored: {}.</p>".format(E(", ".join(r["missing"]))) if r["missing"] else "")
        dfn = [x for x in ScanRow.query.order_by(ScanRow.score.desc()).all() if any(k in (x.industry or "").lower() for k in ("health", "pharma", "fast moving", "consumer goods"))][:6]
        gold = EtfRow.query.filter(EtfRow.theme.in_(["Gold", "Silver"])).order_by(EtfRow.total.desc()).limit(3).all()
        defense = '<div class="card"><h2>Defensive ideas for a falling market</h2>' + htable(("Stock", "Industry", "Score", "Price"), [["<b>{}</b>".format(E(x.symbol)), E(x.industry), x.score, x.close] for x in dfn]) + htable(("ETF", "Theme", "Score /100"), [["<b>{}</b>".format(E(x.symbol)), E(x.theme), x.total] for x in gold]) + \
                  '<p class=mute>Lists come from your latest scans. For your own holdings, open <a href="/holdings">Holdings</a> and click the "Needs review" card to see anything below its stop.</p></div>'
        hedge = ('<div class="card"><h2>Hedge helper (protective put, or a collar)</h2><p class="mute">Estimates only. Type the option premiums from your broker; I could not confirm the current Nifty lot size, so check it.</p>'
                 '<div id="hg">Portfolio value ₹ <input id="h1" type="number" value="500000" style="width:130px"> Beta <input id="h2" type="number" step="0.1" value="1" style="width:70px"> Nifty lot size <input id="h3" type="number" value="75" style="width:70px"> '
                 'Put premium ₹ <input id="h4" type="number" step="0.5" value="150" style="width:80px"> Call premium (collar) ₹ <input id="h5" type="number" step="0.5" value="100" style="width:80px"> <button class="btn" onclick="hedge()">Calculate</button><div id="ho" style="margin-top:10px"></div></div></div>'
                 '<script>const NF={};function hedge(){const v=+h1.value,b=+h2.value,l=+h3.value,pp=+h4.value,cp=+h5.value,n=NF.n;const lots=Math.max(1,Math.round(v*b/(n*l)));const ps=Math.round(n*0.97/50)*50,cs=Math.round(n*1.03/50)*50;const cost=lots*l*pp,cred=lots*l*cp;'
                 'ho.innerHTML="<ul><li>About "+lots+" lot(s) cover your portfolio (value × beta ÷ Nifty ÷ lot).</li><li>Protective put: buy the "+ps+" put (about 3% below Nifty). Cost ≈ ₹"+Math.round(cost).toLocaleString("en-IN")+" ("+(cost/v*100).toFixed(2)+"% of portfolio). Below "+ps+" your Nifty-linked loss is cushioned.</li><li>Collar: also sell the "+cs+" call for ≈ ₹"+Math.round(cred).toLocaleString("en-IN")+", cutting net cost to ≈ ₹"+Math.round(cost-cred).toLocaleString("en-IN")+", but you give up gains above "+cs+".</li></ul>"}</script>').replace("const NF={};", "const NF={n:%d};" % int(r["nifty"]))
        return page("Market regime", "Scores Nifty's trend, market breadth and India VIX daily and sets how aggressive the whole app should be. Every scan and recommendation below uses this mode.", ("Points", "Condition"), rows, kp + play, defense + hedge)

    # ---- Nifty forecast ----
    @app.get("/nifty")
    @login_required
    def nifty():
        t = need_token()
        if not t: return redirect("/")
        if not _nm["v"] or time.time() - _nm["t"] > 21600 or request.args.get("refresh"):
            try:
                try: c = brokers.daily_candles(t, "NSE_INDEX|Nifty 50", 1800)
                except Exception: c = brokers.daily_candles(t, "NSE_INDEX|Nifty 50", 800)
                m = nifty_model(c)
            except Exception as e: return page("Nifty forecast", "Could not load or model Nifty data: {}".format(E(str(e)[:200])), (), (), form("/nifty", {}, "Retry", method="get"))
            if not m: return page("Nifty forecast", "Not enough Nifty history was returned to fit a model (need about 2 years).")
            _nm.update(t=time.time(), v=m)
        m = _nm["v"]; d5, w1, w4 = m["daily5"], m["weekly1"], m["weekly4"]
        def edge(x): return "adds {:+.0f} points over always guessing the common outcome".format(100 * (x["acc"] - x["base"]))
        rsi_n, rsi_p = m["wrsi"] or 50, m["wrsi_prev"] or 50
        lr = last_regime(); state = lr.state if lr else "Sideways"
        flag = ("Possible bottoming: Nifty is in a downtrend, but the models lean up and weekly RSI is turning up." if state == "Falling" and w1["p"] >= .55 and rsi_n > rsi_p else
                "Reversal risk: Nifty has risen, but the models lean down and weekly RSI is stretched." if state == "Uptrend" and w1["p"] <= .45 and rsi_n > 65 else "No clear reversal signal from the models right now.")
        kp = tiles([("Higher next week (daily model)", "{:.0f}%".format(100 * d5["p"]), edge(d5)), ("Higher next week (weekly model)", "{:.0f}%".format(100 * w1["p"]), edge(w1)), ("Higher in 4 weeks (weekly model)", "{:.0f}%".format(100 * w4["p"]), edge(w4)),
                    ("Random-walk baseline", "{:.0f}%".format(100 * m["dcone"]["pup"]), "chance of a rise from past return patterns alone"), ("Weekly RSI", "{:.0f}".format(rsi_n), "rising" if rsi_n > rsi_p else "falling")])
        charts = ("<h2>Daily: last 120 sessions and the next 5 sessions</h2>" + svg_chart(m["cl"][-120:], m["dcone"]) + "<h2>Weekly: last 52 weeks and the next 4 weeks</h2>" + svg_chart(m["wc"][-52:], m["wcone"]) +
                  "<p class=mute>Shaded band = the middle 80% of 500 simulated paths built from Nifty's own past returns; the dashed line is the median path.</p>")
        note = ("{} Models: simple logistic regressions on momentum, distance from the 10/20/30/50-period averages and RSI, trained on about {} years of Nifty history and tested on the most recent 30% they had not seen. "
                "Direction is very hard to predict: if 'adds' is near zero or negative, treat the probability as roughly a coin flip. This is context for your regime decision, not a trading signal. "
                "The shaded band is NOT a price target. Its honesty is checked below: the share of past weeks where the actual 4-week-later level fell inside the band.").format(E(flag), m["years"])
        cv = m.get("cov") or {}
        if cv.get("inside") is not None: note += " Band check on Nifty's own history: {}% of 4-week outcomes landed inside the 80% band (ideal is about 80%; {} fell below, {} above).".format(cv["inside"], cv["below"], cv["above"])
        return page("Nifty outlook", note, (), (), form("/nifty", {"refresh": 1}, "Refit models", method="get") + kp, charts)

    # ---- recommendations ----
    def run_reco(token):
        st = _st["reco"]; st.update(running=True, done=0, total=0, msg="Combining ranks...")
        try:
            with app.app_context():
                scr = ScreenRow.query.all(); scan = {r.symbol: r for r in ScanRow.query.all()}; nm_ = {n.symbol: n for n in NewsRow.query.all()}; rt = {r.symbol: r for r in RetraceScan.query.all()}; bo = {r.symbol: r for r in BreakoutRow.query.all()}
                byi = {}
                for r in scan.values(): byi.setdefault(r.industry, []).append(r.score or 0)
            if not scr: raise ValueError("Run the Stock screener first")
            try: get_regime(token)
            except Exception: pass
            nc = brokers.daily_candles(token, "NSE_INDEX|Nifty 50", 480); st["total"] = len(scr); out = []
            for r in scr:
                st["done"] += 1; d = json.loads(r.data); sr_ = scan.get(r.symbol)
                if not d.get("plan") or d.get("weekly_warning") or not sr_: continue
                try: c = brokers.daily_candles(token, sr_.key, 480)
                except Exception: continue
                beta, dc = resilience(c, nc); a = technicals.analyze(c); vr = (a.get("indicators") or {}).get("volume_ratio") or 1; mc = {}
                for x in c: mc[x["date"][:7]] = x["close"]
                mcl = [mc[k] for k in sorted(mc)]; monthly = len(mcl) >= 11 and mcl[-1] > sum(mcl[-10:]) / 10 and mcl[-1] > mcl[-2]
                n = nm_.get(r.symbol); rk = .75 * (sr_.score or 0) * 10 + .25 * (n.score if n else 50); pct_ = sum(1 for v in byi[sr_.industry] if v <= (sr_.score or 0)) / len(byi[sr_.industry])
                rtr, b_ = rt.get(r.symbol), bo.get(r.symbol); wk = d.get("weekly_trend")
                rq = 10 if rtr and rtr.label in ("Strong uptrend pullback", "Healthy pullback") else 6 if not rtr else 3 if rtr.label == "Deep repair" else 0
                parts = [("Screener score", r.final * 3, 30), ("Nifty 500 rank with news", rk * .15, 15), ("Industry standing", pct_ * 10, 10), ("Pullback quality", rq, 10), ("Breakout setup", 5 if b_ and b_.label == "Ready" else 3 if b_ and b_.label == "Building" else 0, 5),
                         ("Weekly trend", 10 if wk == "Uptrend" else 4 if wk == "Sideways" else 0, 10), ("Monthly trend", 5 if monthly else 0, 5), ("Holds up when Nifty falls", 2 if dc is None else 15 if dc <= .5 else 10 if dc <= .8 else 6 if dc <= 1.0 else 2, 15), ("Volume", 5 if vr >= 1.2 else 2, 5)]
                tot = sum(p[1] for p in parts) / sum(p[2] for p in parts) * 100
                tags = [x for x, ok in (("Weekly uptrend", wk == "Uptrend"), ("Monthly uptrend", monthly), ("Healthy pullback" if rtr else "", bool(rtr) and rtr.label in ("Strong uptrend pullback", "Healthy pullback")), ("Breakout " + (b_.label.lower() if b_ else ""), bool(b_) and b_.label in ("Ready", "Building")),
                                  ("Falls {:.0f}% as much as Nifty on down days".format(100 * dc) if dc is not None else "", dc is not None and dc <= .8), ("News " + (n.label.lower() if n else ""), bool(n) and n.label == "Positive"), ("Volume {:.1f}x normal".format(vr), vr >= 1.2)) if ok and x]
                try: lt = lt_retest(brokers.daily_candles(token, sr_.key, 1300))
                except Exception: lt = None
                srcs = [x for x, ok in (("Nifty 500 top", (sr_.score or 0) >= 7), ("Screener", True), ("Retracement", bool(rtr) and rtr.label in ("Strong uptrend pullback", "Healthy pullback")),
                                        ("Breakout retest", bool(b_) and b_.label in ("Ready", "Building")), ("Long-term resistance retest", bool(lt))) if ok]
                out.append(RecoRow(symbol=r.symbol, name=r.name, industry=r.industry, combined=round(tot, 1), at=time.time(),
                                   data=json.dumps(dict(parts=[(a_, round(b_x, 1), c_) for a_, b_x, c_ in parts], plan=d["plan"], tags=tags, src=srcs, lt=lt, beta=beta, dc=dc, weekly=wk, monthly=monthly, retrace=rtr.label if rtr else None, bo=b_.label if b_ else None, final=r.final))))
            with app.app_context(): RecoRow.query.delete(); db.session.add_all(out); db.session.commit()
            st["msg"] = "Done: {} recommendations built ({})".format(len(out), time.strftime("%d %b %H:%M"))
        except Exception as e: st["msg"] = "Failed: " + str(e)[:150]
        finally: st["running"] = False

    def pick_card(r, d, mode):
        p = d["plan"]; small = mode != "Risk-on"; t1, t2 = (p["entry"] * 1.03, p["entry"] * 1.05) if small else (p["t1"], p["t2"]); risk = p["entry"] - p["stop"]; size = PLAY.get(mode, PLAY["Neutral"])[0]
        bars = "".join("<li>{}: {}/{}</li>".format(E(a), b, c) for a, b, c in d["parts"])
        key_ = (master().get(r.symbol) or {}).get("instrument_key"); lv_ = live_for([key_])[0] if key_ else {}; px_ = (lv_ or {}).get(key_) if key_ else None
        ext_html, bl = "", "Buy near"
        if px_ and px_ > p["hi"] * 1.01:
            bl = "Buy zone (missed)"
            ext_html = '<div class="flash" style="background:rgba(255,92,122,.18)">Extended: the buy zone {:.2f}-{:.2f} is behind the price ({:.2f}). Do not chase; wait for a pullback into the zone or a weekly-breakout retest.</div>'.format(p["lo"], p["hi"], px_)
        return ('<div class="pick"><div class="head"><b>{sym}</b><span class="chip g">{sc:.0f}/100</span></div><div class="mute">{ind}</div>{ext}<div class="levels"><div><small>{bl}</small><b>{lo:.2f}-{hi:.2f}</b></div><div><small>Target 1</small><b class="up">{t1:.2f}</b></div>'
                '<div><small>Target 2</small><b class="up">{t2:.2f}</b></div><div><small>Stop-loss</small><b class="down">{stop:.2f}</b></div></div><div class="mute">Reward vs risk {rr1:.1f} / {rr2:.1f} · suggested size {size}</div><div>{tags}</div>'
                '<details><summary>Why</summary><ul>{bars}</ul><p class="mute">{kind}</p></details><p><a href="/lookup?q={sym}">360° view</a> · <a href="/why/{sym}">💡</a></p></div>').format(
            sym=E(r.symbol), sc=r.combined, ind=E(r.industry), ext=ext_html, bl=bl, lo=p["lo"], hi=p["hi"], t1=t1, t2=t2, stop=p["stop"], rr1=(t1 - p["entry"]) / risk, rr2=(t2 - p["entry"]) / risk, size="none (watch only)" if size == 0 else "{}%".format(int(size * 100)),
            tags="".join('<span class="chip g" style="margin:2px">{}</span>'.format(E(x)) for x in d["tags"]), bars=bars, kind=E(p["kind"]))

    @app.get("/recommendations")
    @login_required
    def recommendations():
        rows = RecoRow.query.order_by(RecoRow.combined.desc()).all(); lr = last_regime(); mode = lr.mode if lr else "Neutral"
        data = [(r, json.loads(r.data)) for r in rows]
        has = lambda d, n: n in (d.get("src") or [])
        tabs = [("Best of the best", sorted(data, key=lambda x: (-len(x[1].get("src") or []), -x[0].combined))[:10], "Stocks that appear in 3 or more of the sources below, ranked by combined score."),
                ("Nifty 500 top", [x for x in data if has(x[1], "Nifty 500 top")][:8], "Top of the Nifty 500 ranking (technical score 7+ with news)."),
                ("Screener 40", [x for x in data if has(x[1], "Screener")][:8], "Passed the full stock screener with an entry, stop and targets."),
                ("Retracement", [x for x in data if has(x[1], "Retracement")][:8], "Healthy or strong pullbacks in an uptrend."),
                ("Breakout retest", [x for x in data if has(x[1], "Breakout retest")][:8], "Broke a 1-year high, pulled back, and is tightening near the new high."),
                ("Long-term resistance retest", [x for x in data if has(x[1], "Long-term resistance retest")][:8], "Weekly close above a 1-5 year resistance in the last 3 months, now holding or retesting that level (3% below to 8% above). This is a retest of a long-term breakout, not the classic double-top chart pattern."),
                ("Holds up if Nifty falls", sorted([x for x in data if x[1]["dc"] is not None and x[0].combined >= 50], key=lambda x: x[1]["dc"])[:8], "Falls less than Nifty on Nifty's down days."),
                ("Weekly + monthly uptrend", [x for x in data if x[1]["weekly"] == "Uptrend" and x[1]["monthly"]][:8], "Uptrend on both the weekly and monthly charts.")]
        btns = "".join('<button class="chip f{}" onclick="tab({})">{} ({})</button>'.format(" on" if i == 0 else "", i, E(n), len(v)) for i, (n, v, _) in enumerate(tabs))
        btns += '<button class="chip f" onclick="tab({})">Top 2 ETFs</button>'.format(len(tabs))
        panes = "".join('<div class="pane" id="p{}" {}><p class="mute">{}</p><div class="picks">{}</div></div>'.format(i, "" if i == 0 else "hidden", E(note), "".join(pick_card(r, d, mode) for r, d in v) or "<p class=mute>Nothing matches yet. Run the scans first.</p>") for i, (n, v, note) in enumerate(tabs))
        etfs = EtfRow.query.order_by(EtfRow.total.desc()).limit(2).all()
        etf_html = htable(("ETF", "Theme", "Score /100", "Price", "Target 1 (+5%)", "Target 2 (+10%)", "3M %"), [["<b>{}</b>".format(E(e.symbol)), E(e.theme), e.total, "{:.2f}".format(e.close), "{:.2f}".format(e.close * 1.05), "{:.2f}".format(e.close * 1.10), e.r3m] for e in etfs]) if etfs else "<p class=mute>Run the ETF scan first.</p>"
        panes += '<div class="pane" id="p{}" hidden><p class="mute">The two highest-scoring ETFs from the ETF scanner (trend, momentum, news and industry).</p>{}</div>'.format(len(tabs), etf_html)
        top = form("/scan/start/reco", {}, "Build recommendations") + " " + status_line("reco") + '<p class="mute">Order: Nifty 500 scan, Stock screener, Retracement scan, Breakout scan, then this.</p>'
        warn = '<p class="flash">Market mode is Risk-off: these are watch-list ideas, not new buys.</p>' if mode == "Risk-off" else ""
        js = '<script>function tab(i){document.querySelectorAll(".pane").forEach((p,j)=>p.hidden=j!==i);document.querySelectorAll(".chip.f").forEach((b,j)=>b.classList.toggle("on",j===i))}</script>'
        return page("Stock recommendations", "Best stocks across every view, with entry, targets and stop-loss from the screener plan. Use the tabs to see each source, the best of the best, and the top 2 ETFs.", (), (), top + warn + '<div class="ctl">' + btns + "</div>" + panes + js)

    # ---------- Outlook and regime on one page ----------
    @app.get("/outlook")
    @login_required
    def outlook():
        _cap["on"] = True
        try: a = market(); b = nifty()
        finally: _cap["on"] = False
        if not isinstance(a, dict): return a
        if not isinstance(b, dict): return b
        sec = lambda d: '<h2>{}</h2><p class="mute">{}</p>{}{}{}'.format(E(d["title"]), d["note"], d["form"], htable(d["cols"], d["rows"]) if d["cols"] else "", d["after"])
        return page("Nifty outlook and market regime", "", (), (), "", sec(a) + "<hr style='border:0;border-top:1px solid var(--line);margin:22px 0'>" + sec(b))

    # ---------- home desk KPIs (data for the dashboard) ----------
    @app.get("/api/desk")
    @login_required
    def api_desk():
        out = {}; t = get_cred("upstox_token")
        try:
            if t:
                c = brokers.daily_candles(t, "NSE_INDEX|Nifty 50", 5); out["nifty"] = c[-1]["close"]; out["nifty_day"] = round((c[-1]["close"] / c[-2]["close"] - 1) * 100, 2)
        except Exception: pass
        lr = last_regime(); out["mode"] = lr.mode if lr else None
        out["meter"] = (_mt["v"] or {}).get("score") if _mt.get("v") else None
        out["ranked"] = ScanRow.query.count(); out["strong"] = ScreenRow.query.filter(ScreenRow.final >= 8.5).count(); out["ready"] = BreakoutRow.query.filter_by(label="Ready").count(); out["reco"] = RecoRow.query.count()
        try:
            if t:
                hs = brokers.upstox_holdings(t); val = sum(h["qty"] * h["ltp"] for h in hs); inv = sum(h["qty"] * h["avg"] for h in hs)
                out.update(port_value=round(val), port_pnl=round(val - inv), port_pnlp=round((val / inv - 1) * 100, 2) if inv else 0, port_n=len(hs))
        except Exception: pass
        return out

    # ---------- walkthrough ----------
    # ---------- Nifty acceleration meter (home page) ----------
    N50 = "https://www.niftyindices.com/IndexConstituent/ind_nifty50list.csv"
    def run_nfund(token):
        st = _st["nfund"]; st.update(running=True, done=0, total=0, msg="Reading the Nifty 50 list...")
        try:
            uni = list(csv.DictReader(io.StringIO(requests.get(N50, timeout=30, headers={"User-Agent": "Mozilla/5.0"}).text)))
            items = [(u["Symbol"], u.get("ISIN Code") or (master().get(u["Symbol"].upper()) or {}).get("isin")) for u in uni]; st["total"] = len(items)
            def one(p):
                try:
                    if not p[1]: return None
                    fm = fund_metrics(brokers.fundamentals(token, p[1], "key-ratios"), brokers.fundamentals(token, p[1], "income-statement", {"type": "consolidated", "time_period": "yearly"}))
                    return fm if any(v is not None for v in fm.values()) else None
                except Exception: return None
                finally: st["done"] += 1
            with ThreadPoolExecutor(2) as ex: fms = [f for f in ex.map(one, items) if f]
            if len(fms) < 10: raise ValueError("Only {} of {} companies returned fundamentals".format(len(fms), len(items)))
            roe = [f["roe"] for f in fms if f.get("roe") is not None]; gr = [f for f in fms if f.get("rev") is not None and f.get("profit") is not None]
            pr = sorted(f["pe"] / f["spe"] for f in fms if f.get("pe") and f.get("spe") and f["spe"] > 0)
            d = dict(n=len(fms), of=len(items), roe_share=100 * sum(1 for x in roe if x >= 15) / len(roe) if roe else None, growth_share=100 * sum(1 for f in gr if f["rev"] > 0 and f["profit"] > 0) / len(gr) if gr else None,
                     pe_ratio=pr[len(pr) // 2] if pr else None, median_roe=sorted(roe)[len(roe) // 2] if roe else None)
            with app.app_context(): NiftyFund.query.delete(); db.session.add(NiftyFund(data=json.dumps(d), at=time.time())); db.session.commit()
            st["msg"] = "Done: {} of {} Nifty 50 companies ({})".format(len(fms), len(items), time.strftime("%d %b %H:%M"))
        except Exception as e: st["msg"] = "Failed: " + str(e)[:150]
        finally: st["running"] = False

    _mt = {"t": 0, "v": None}
    @app.get("/api/meter")
    @login_required
    def api_meter():
        t = get_cred("upstox_token")
        if not t: return {"error": "Connect Upstox on the dashboard to see the meter."}
        if _mt["v"] and time.time() - _mt["t"] < 900 and not request.args.get("refresh"): return _mt["v"]
        parts, notes = [], []
        key_state = key_level = None
        try:
            c = brokers.daily_candles(t, "NSE_INDEX|Nifty 50", 450); cl = [x["close"] for x in c]; a = technicals.analyze(c); wt = weekly_trend(c)
            s50, s200 = technicals.sma(cl, 50), technicals.sma(cl, 200); state = "Uptrend" if cl[-1] > s50 > s200 else "Falling" if cl[-1] < s50 and (s50 < s200 or cl[-1] < s200) else "Sideways"
            lvl = float(get_cred("nifty_key_level") or 26000)
            last3 = cl[-3:]; recent = cl[-10:]; hi10 = [x["high"] for x in c[-10:]]
            if all(x > lvl for x in last3): ks, kv = "decisive", 90
            elif cl[-1] > lvl: ks, kv = "above but not yet confirmed", 65
            elif any(h > lvl for h in hi10): ks, kv = "rejected at the level", 35
            elif cl[-1] < lvl * 0.98: ks, kv = "below support", 15
            else: ks, kv = "just below the level", 45
            key_part = dict(name="Key level", value=kv, weight=15, why=["Nifty {:,.0f} vs key level {:,.0f}: {}".format(cl[-1], lvl, ks),
                "Decisive means three straight closes above the level; a single intraday poke does not count",
                "Closes above level in last 10 sessions: {}".format(sum(1 for x in recent if x > lvl))])
            key_state = ks; key_level = lvl
            tech = .5 * a["score"] * 10 + .25 * {"Uptrend": 100, "Sideways": 50, "Falling": 15}[state] + .25 * {"Uptrend": 100, "Sideways": 50, "Downtrend": 10}.get(wt, 50)
            parts.append(dict(name="Technicals", value=round(tech), weight=35, why=["Nifty technical score {}/10 ({})".format(a["score"], a["setup"]), "Daily trend: {}; weekly trend: {}".format(state, wt), "RSI {} · 50-day {:.0f} · 200-day {:.0f}".format(a["indicators"]["rsi"], s50, s200)]))
            parts.append(key_part)
        except Exception as e: notes.append("Technicals unavailable: " + str(e)[:100])
        sent, why = [], []
        try:
            nw = news.analyse(news.fetch(news.theme_query("Broad market")))
            if nw: sent.append((nw["score"], .4)); why.append("Market headlines: {} (score {}/100). Latest tone: {}".format(nw["label"].lower(), nw["score"], nw["headline"]))
        except Exception: pass
        try:
            vc = [x["close"] for x in brokers.daily_candles(t, "NSE_INDEX|India VIX", 60)]; v = vc[-1]; vp = 100 if v < 14 else 75 if v < 18 else 45 if v < 22 else 15; sent.append((vp, .3)); why.append("India VIX {:.1f} (lower = calmer)".format(v))
        except Exception: pass
        sn = RegimeSnap.query.filter(RegimeSnap.breadth50.isnot(None)).order_by(RegimeSnap.id.desc()).first()
        if sn and sn.breadth50 is not None: sent.append((min(100, sn.breadth50 * 1.25), .3)); why.append("{:.0f}% of Nifty 500 stocks above their 50-day average".format(sn.breadth50))
        if sent: parts.append(dict(name="Sentiment", value=round(sum(v * w for v, w in sent) / sum(w for v, w in sent)), weight=25, why=why))
        else: notes.append("Sentiment unavailable (no headlines, VIX or breadth)")
        nf = NiftyFund.query.order_by(NiftyFund.id.desc()).first(); fa = None
        if nf:
            d = json.loads(nf.data); fa = nf.at; pv = d["pe_ratio"]; vp = None if pv is None else 100 if pv <= .9 else 70 if pv <= 1.1 else 40 if pv <= 1.3 else 15
            comps = [(d["roe_share"], .35), (d["growth_share"], .4), (vp, .25)]; comps = [(v, w) for v, w in comps if v is not None]
            if comps: parts.append(dict(name="Fundamentals", value=round(sum(v * w for v, w in comps) / sum(w for v, w in comps)), weight=25, why=[
                "{} of {} Nifty 50 companies returned data (equal-weighted view, not the index P/E)".format(d["n"], d["of"]), "{:.0f}% earn a return on equity of 15% or more; median {}%".format(d["roe_share"] or 0, round(d["median_roe"], 1) if d["median_roe"] is not None else "–"),
                "{:.0f}% grew both revenue and profit in the latest year".format(d["growth_share"] or 0), "Median P/E vs their sector P/E: {}x".format(round(pv, 2) if pv is not None else "n/a")]))
        else: notes.append("Fundamentals not loaded yet: press 'Load Nifty 50 fundamentals'")
        if not parts: return {"error": "; ".join(notes) or "No data"}
        score = max(1, min(100, round(sum(p["value"] * p["weight"] for p in parts) / sum(p["weight"] for p in parts))))
        kst = key_state
        situation = None
        if kst == "decisive": situation = "Nifty has closed above the key level for three sessions: the market is supporting new buying."
        elif kst == "above but not yet confirmed": situation = "Nifty is above the key level, but it has not yet held there for three closes. Buying support is not confirmed."
        elif kst == "rejected at the level": situation = "Nifty has repeatedly failed at the key level and has not closed decisively above it. Limited buying support: keep new positions small."
        elif kst == "below support": situation = "Nifty is well below the key level. Market support is weak: protect capital, avoid new entries."
        elif kst == "just below the level": situation = "Nifty is just below the key level, waiting for a decisive close. Be selective."
        if kst in ("rejected at the level", "just below the level", "above but not yet confirmed") and score > 60: score = 60

        label = "Strong tailwind" if score >= 75 else "Supportive" if score >= 55 else "Moderate: be selective" if score >= 35 else "Little support: protect capital"
        out = dict(score=score, label=label, situation=situation, parts=parts, notes=notes, fund_at=time.strftime("%d %b %H:%M", time.localtime(fa)) if fa else None, nfund=_st["nfund"]["msg"], n_parts=len(parts))
        _mt.update(t=time.time(), v=out); return out


    # ---------- Headlines board (scrolling ticker), news impact study, global cues ----------
    _bd = {"t": 0, "items": []}
    def board_items():
        if _bd["items"] and time.time() - _bd["t"] < 1800: return _bd["items"]
        mm = master(); sy = [(w.symbol, mm.get(w.symbol, {}).get("name") or w.symbol, "Holding") for w in []]
        try:
            tok = get_cred("upstox_token")
            if tok:
                for h in brokers.upstox_holdings(tok)[:15]: sy.append((h["symbol"], (mm.get(h["symbol"] or "") or {}).get("name") or h["symbol"], "Holding"))
        except Exception: pass
        for r in ScreenRow.query.order_by(ScreenRow.final.desc()).limit(10).all(): sy.append((r.symbol, r.name, "Shortlist"))
        seen, qs = set(), []
        for s_, n_, src in sy:
            if s_ not in seen: seen.add(s_); qs.append((s_, news.short(n_) + " share", src))
        qs += [("GOLD", "gold price India MCX", "Commodity"), ("SILVER", "silver price India MCX", "Commodity"), ("NIFTY", "Nifty 50 market today", "Market"), ("ETF", "NSE ETF gold bees nifty bees", "ETF")]
        out = []
        for lab, q, src in qs:
            try:
                for t, when in news.fetch(q)[:6]:
                    p_ = news._pts(t); out.append(dict(label=lab, src=src, title=t, pts=p_, when=when.strftime("%d %b %H:%M") if hasattr(when, "strftime") else "", cat=cat_of(t)))
            except Exception: continue
        out.sort(key=lambda x: -abs(x["pts"]))
        _bd.update(t=time.time(), items=out); return out
    def sent_chip(p):
        return ("g", "Good") if p >= 2 else ("r", "Bad") if p <= -2 else ("y", "Neutral")

    @app.get("/news")
    @login_required
    def news_board():
        items = board_items(); q = request.args.get("q", "").strip().lower(); cat = request.args.get("cat", "")
        shown = [x for x in items if (not q or q in x["title"].lower() or q in x["label"].lower()) and (not cat or x["cat"] == cat)]
        g = sum(1 for x in items if x["pts"] >= 2); r_ = sum(1 for x in items if x["pts"] <= -2); n_ = len(items) - g - r_
        kp = tiles_link([("Headlines", len(items), "for your holdings, shortlist, gold, silver, market", "/news"), ("Good news", g, "green", "/news"), ("Bad news", r_, "red", "/news"), ("Neutral", n_, "yellow", "/news")])
        rows = [["<span class='chip {0}'>{1}</span>".format(*sent_chip(x["pts"])), "<b>{}</b>".format(E(x["label"])), E(x["src"]), E(x["cat"]), E(x["title"]), x["when"]] for x in shown[:150]]
        form_ = '<form method="get" style="margin:12px 0"><input name="q" value="{}" placeholder="Search headlines or a stock" style="width:260px"> <select name="cat"><option value="">All categories</option>{}</select> <button class="btn" style="padding:6px 14px">Search</button></form>'.format(E(q), "".join('<option {}>{}</option>'.format("selected" if c == cat else "", c) for c in sorted({x["cat"] for x in items})))
        ticker = "".join('<span class="tk {}">{} · {}</span>'.format(sent_chip(x["pts"])[0], E(x["label"]), E(x["title"][:120])) for x in items[:40]) or '<span class="tk y">No headlines loaded yet</span>'
        return page("Headlines", "Ranked by sentiment strength: the strongest good and bad headlines come first. Green = good, red = bad, yellow = neutral. Headlines are scored by keyword, so read the title before acting. Events (results, ex-dividend, regulatory) also block new entries in the screener.",
                    ("Sentiment", "For", "Source", "Category", "Headline", "Time"), rows, kp + form_ + '<div class="ticker"><div class="tk-track">' + ticker + ticker + "</div></div>")

    @app.get("/news/study")
    @login_required
    def news_study():
        t = get_cred("upstox_token")
        if t: threading.Thread(target=eval_newslog, args=(t,), daemon=True).start()
        logs = NewsLog.query.all(); done = [x for x in logs if x.done and x.ret5 is not None]
        def grp(xs):
            out = []
            for c in sorted({x.category for x in xs}):
                g = [x for x in xs if x.category == c]; n = len(g); v = [x.ret5 for x in g]
                out.append([c, n, "{:+.2f}%".format(100 * sum(v) / n), "{}%".format(round(100 * sum(1 for x in v if x > 0) / n)) if n else "–", "enough data" if n >= 30 else "too few: keep logging"])
            return htable(("Headline category", "Cases", "Average 5-session move after", "Went up", "Confidence"), out)
        kp = tiles([("Headlines logged", len(logs), "since you started the board"), ("Outcomes measured", len(done), "5 sessions have passed"), ("Pending", len(logs) - len(done), "still too recent")])
        note = "For each logged headline, the stock's move over the next 5 sessions is recorded. Patterns only become reliable with 30+ cases per category, so this fills in over weeks. Headlines are only logged while the board is opened or refreshed."
        return page("News impact study", note, (), (), kp, "<h2>By headline category</h2>" + grp(done) if done else "<p class=mute>No outcomes yet. Keep the headlines board in use; results appear after 5 trading sessions.</p>")

    def eval_newslog(token):
        try:
            with app.app_context():
                for x in NewsLog.query.filter_by(done=False).all():
                    if (datetime.date.today() - datetime.date.fromisoformat(x.day)).days < 8: continue
                    key = master().get(x.symbol, {}).get("instrument_key")
                    if not key: x.done = True; continue
                    c = brokers.daily_candles(token, key, 260); ds = [r["date"][:10] for r in c]
                    if x.day in ds:
                        i = ds.index(x.day)
                        if i + 5 < len(c): x.ret5 = c[i + 5]["close"] / c[i]["close"] - 1
                    x.done = True; db.session.commit()
        except Exception: pass

    @app.get("/cues")
    @login_required
    def cues():
        rows, neg = [], 0
        for lab, sym, kind in (("S&P 500 (US)", "%5EGSPC", "pct"), ("Nasdaq (US)", "%5EIXIC", "pct"), ("Crude oil (Brent)", "BZ%3DF", "pct"), ("USD/INR", "INR%3DX", "pct"), ("Gold", "GC%3DF", "pct"), ("Silver", "SI%3DF", "pct")):
            try:
                j = requests.get("https://query1.finance.yahoo.com/v8/finance/chart/" + sym + "?range=5d&interval=1d", timeout=10, headers={"User-Agent": "Mozilla/5.0"}).json()
                m = j["chart"]["result"][0]["meta"]; px, pv = m["regularMarketPrice"], m["chartPreviousClose"]; ch = (px / pv - 1) * 100
                bad = (lab.startswith(("S&P", "Nasdaq")) and ch <= -0.5) or (lab.startswith("Crude") and ch >= 2) or (lab.startswith("USD") and ch >= .3)
                neg += bad; rows.append([lab, "{:,.2f}".format(px), '<span class="{}">{:+.2f}%</span>'.format("down" if ch < 0 else "up", ch), '<span class="chip {}">{}</span>'.format("r" if bad else "g", "Negative for India" if bad else "OK")])
            except Exception: rows.append([lab, "–", "–", '<span class="chip a">Not available</span>'])
        try:
            v = [x["close"] for x in brokers.daily_candles(get_cred("upstox_token"), "NSE_INDEX|India VIX", 10)]; vc = (v[-1] / v[-2] - 1) * 100; vb = vc >= 5
            neg += vb; rows.append(["India VIX", "{:.2f}".format(v[-1]), '<span class="{}">{:+.1f}%</span>'.format("down" if vc > 0 else "up", vc), '<span class="chip {}">{}</span>'.format("r" if vb else "g", "Fear rising" if vb else "OK")])
        except Exception: rows.append(["India VIX", "–", "–", '<span class="chip a">Connect Upstox</span>'])
        fii = get_cred("fii_net_cr"); rows.append(["FII / DII flows", fii or "–", "", '<span class="chip {}">{}</span>'.format("a", "Enter yesterday's net FII figure in Settings (field fii_net_cr); automatic flow data not yet confirmed")])
        alert = ('<div class="flash" style="background:rgba(255,92,92,.18)"><b>Alert: {} negative global cues at once.</b> Avoid new entries today; the risk-off playbook applies.</div>'.format(neg) if neg >= 3 else
                 '<div class="flash" style="background:rgba(94,226,127,.14)">Cues are mostly OK ({} negative). Normal playbook.</div>'.format(neg))
        return page("Global cue monitor", "Overnight and global signals that often move Indian stocks. An alert fires when 3 or more turn negative together. Free sources (Yahoo Finance) can be interrupted; 'Not available' means that feed failed.", ("Signal", "Level", "Change", "Status"), rows, alert)

    @app.get("/api/cue-count")
    @login_required
    def api_cue_count():
        return {"ok": True}



    # ---------- progress feed for the global bar ----------
    @app.get("/api/progress")
    @login_required
    def api_progress():
        run = [(k, v) for k, v in _st.items() if v.get("running")]
        if not run: return {"running": False, "msg": ""}
        k, v = run[0]; tot = v.get("total") or 0
        return {"running": True, "job": k, "done": v.get("done", 0), "total": tot, "pct": round(100 * v.get("done", 0) / tot) if tot else 0, "msg": v.get("msg", "")}

    # ---------- per-scrip hedge helper ----------
    @app.get("/hedge")
    @login_required
    def hedge():
        g = request.args.get; t = get_cred("upstox_token"); zt, zk = get_cred("zerodha_token"), get_cred("zerodha_api_key")
        if not t: flash("Connect Upstox first."); return redirect("/")
        try: lot = int(g("lot", 65)); otm = float(g("otm", 3)) / 100; cotm = float(g("cotm", 5)) / 100; pp = float(g("pp", 150)); pc = float(g("pc", 100)); nl = int(g("lots", 0) or 0)
        except ValueError: lot, otm, cotm, pp, pc, nl = 65, .03, .05, 150, 100, 0
        rows, notes = [], []
        try: hs = (brokers.kite_holdings(zk, zt) if zt else []) + brokers.upstox_holdings(t) + brokers.upstox_mtf(t)
        except Exception as e: return page("Hedge helper", "Could not read holdings: " + E(str(e)[:160]), (), (), form("/hedge", {}, "Retry", method="get"))
        nc = brokers.daily_candles(t, "NSE_INDEX|Nifty 50", 400); N = nc[-1]["close"]
        tot_val = 0; tot_bv = 0
        for h in hs:
            if not h.get("isin") or not h.get("qty"): continue
            try:
                sc = brokers.daily_candles(t, "NSE_EQ|" + h["isin"], 400); beta, _dc = resilience(sc, nc)
            except Exception: beta = None
            beta = beta if beta is not None else 1.0; val = h["qty"] * h["ltp"]; tot_val += val; tot_bv += val * beta
            rows.append([E(h["symbol"]), E(h["source"]), "{:,.0f}".format(val), "{:.2f}".format(beta) + ("" if beta != 1.0 or True else ""), "{:.2f}".format(val * beta / (N * lot))])
        if not rows: return page("Hedge helper", "No holdings with an ISIN found.", (), (), form("/hedge", {}, "Retry", method="get"))
        need = tot_bv / (N * lot); n = nl or max(1, round(need))
        K = N * (1 - otm); Kc = N * (1 + cotm); cost_put = n * lot * pp; cost_call = n * lot * pc
        scen = []; ms = [-10, -5, -3, 0, 3, 5, 10]; best = []
        for m in ms:
            mv = m / 100; unh = tot_bv * mv; put = n * lot * max(K - N * (1 + mv), 0) - cost_put
            call = -n * lot * max(N * (1 + mv) - Kc, 0) + cost_call
            p_only = unh + put; collar = unh + put + call
            scen.append([("%+d%%" % m), "{:,.0f}".format(unh), "{:,.0f}".format(p_only), "{:,.0f}".format(collar)])
            best.append((p_only, collar, unh))
        mx_loss_p = min(b[0] for b in best); mx_loss_c = min(b[1] for b in best); mx_gain_p = max(b[0] for b in best); mx_gain_c = max(b[1] for b in best); mx_loss_u = min(b[2] for b in best)
        kp = tiles([("Nifty now", "{:,.0f}".format(N), "lot size used: {}".format(lot)), ("Portfolio value", "₹{:,.0f}".format(tot_val), "beta-adjusted ₹{:,.0f}".format(tot_bv)),
                    ("Lots to hedge", str(n), "about {:.2f} lots needed".format(need)), ("Max loss: unhedged", "₹{:,.0f}".format(mx_loss_u), "in the scenarios below"),
                    ("Max loss: put hedge", "₹{:,.0f}".format(mx_loss_p), "limit with the put"), ("Max loss: collar", "₹{:,.0f}".format(mx_loss_c), "collar: capped gains too")])
        sc_ = htable(("Nifty move", "Unhedged ₹", "With protective put ₹", "With collar ₹"), scen)
        rh = htable(("Holding", "Broker", "Value ₹", "Beta vs Nifty", "Nifty lots for this holding"), rows)
        form_ = ('<form method="get" style="margin:12px 0">Lot size <input name="lot" value="{}" style="width:70px"> Put strike below Nifty % <input name="otm" value="{:g}" style="width:70px"> '
                 'Call strike above Nifty % <input name="cotm" value="{:g}" style="width:70px"> Put premium ₹ <input name="pp" value="{:g}" style="width:80px"> Call premium ₹ <input name="pc" value="{:g}" style="width:80px"> '
                 'Lots (blank = auto) <input name="lots" value="{}" style="width:70px"> <button class="btn">Recalculate</button></form>').format(lot, otm * 100, cotm * 100, pp, pc, nl or "")
        after = ("<h2>What each scenario means</h2><p class=mute>Unhedged = your holdings moved by their beta vs Nifty. Protective put = adds the put's payoff minus its premium, so losses below {:,.0f} are capped. Collar = also sells the call at {:,.0f}, which pays part of the premium but gives back gains above it.</p>").format(K, Kc) + sc_ + "<h2>Holdings</h2>" + rh +                  "<p class=mute>Estimates: betas are from the last year of daily returns; premiums and lot size are inputs you should check on your broker. This is a hedge plan, not advice.</p>"
        return page("Hedge helper", "Shows which holdings drive your Nifty exposure, how many Nifty lots offset them, and what each scenario does to your money with and without a put or collar.", (), (), form_ + kp, after)


    # ---------- run all scanners, one combined progress ----------
    ALL_ORDER = [("stocks", "Nifty 500 scanner"), ("news", "Headlines sentiment"), ("screen", "Stock screener"), ("retrace", "Retracement scan"), ("bo", "Breakout retest"),
                 ("etf", "ETF scanner"), ("blast", "Blast-out (weekly)"), ("reco", "Recommendations")]
    _all = {"running": False, "completed": [], "cur": None, "msg": ""}
    def run_all(token):
        _all.update(running=True, completed=[], cur=None, msg="Starting all scanners")
        try:
            for k, lab in ALL_ORDER:
                _all.update(cur=k, msg="Running " + lab)
                if k == "news": run_news()
                elif k == "screen": run_screen(token)
                elif k == "reco": run_reco(token)
                elif k == "blast": run_blast(token)
                else: run_job(k, token, 250)
                _all["completed"].append(k)
            _all["msg"] = "All scanners finished at " + time.strftime("%H:%M")
        except Exception as e: _all["msg"] = "Stopped: " + str(e)[:120]
        finally: _all.update(running=False, cur=None)

    @app.post("/scan/all")
    @login_required
    def scan_all():
        t = need_token()
        if t and not _all["running"]: threading.Thread(target=run_all, args=(t,), daemon=True).start()
        elif t: flash("All scanners are already running.")
        return redirect("/")

    @app.get("/api/all")
    @login_required
    def api_all():
        secs = []
        for k, lab in ALL_ORDER:
            st = _st.get(k, {}); done = k in _all["completed"]
            pct = 100 if done else (round(100 * st.get("done", 0) / st["total"]) if st.get("running") and st.get("total") else 0)
            secs.append({"key": k, "label": lab, "pct": pct, "state": "done" if done else ("running" if _all["cur"] == k else "waiting"), "msg": st.get("msg", "")})
        return {"running": _all["running"], "overall": round(sum(x["pct"] for x in secs) / len(secs)), "msg": _all["msg"], "sections": secs}

    # ---------- blast-out: last two weekly closes above multi-year resistance, held ----------
    class BlastRow(db.Model):
        id = C(db.Integer, primary_key=True); symbol = C(db.String(40), index=True); name = C(db.String(200)); industry = C(db.String(120)); key = C(db.String(60))
        level = C(F); dist = C(F); week = C(db.String(20)); at = C(F)
    def run_blast(token):
        st = _st["blast"]; st.update(running=True, done=0, total=0, msg="Building the universe...")
        try:
            mm = master(); syms = {}
            with app.app_context():
                for r in ScanRow.query.all(): syms[r.symbol] = (r.name, r.industry, r.key)
            extra = get_cred("nifty1000_url")
            if extra:
                for u in csv.DictReader(io.StringIO(requests.get(extra, timeout=30, headers={"User-Agent": "Mozilla/5.0"}).text)):
                    sym = (u.get("Symbol") or "").upper(); inst = mm.get(sym)
                    if inst and sym not in syms: syms[sym] = (u.get("Company Name") or sym, u.get("Industry") or "", inst["instrument_key"])
            st["total"] = len(syms)
            def one(item):
                sym, (nm, ind_, key) = item
                try:
                    b = weekly_blast(brokers.daily_candles(token, key, 1500))
                    return dict(symbol=sym, name=nm, industry=ind_, key=key, level=b["level"], dist=b["dist"], week=b["week"], at=time.time()) if b else None
                except Exception: return None
                finally: st["done"] += 1
            with ThreadPoolExecutor(2) as ex: out = [x for x in ex.map(one, list(syms.items())) if x]
            with app.app_context(): BlastRow.query.delete(); db.session.add_all([BlastRow(**x) for x in out]); db.session.commit()
            st["msg"] = "Done: {} blast-outs from {} stocks ({})".format(len(out), len(syms), time.strftime("%d %b %H:%M"))
        except Exception as e: st["msg"] = "Blast scan failed: " + str(e)[:140]
        finally: st["running"] = False

    @app.get("/blastout")
    @login_required
    def blastout():
        rows = BlastRow.query.order_by(BlastRow.dist.asc()).all(); live, lt = live_for([r.key for r in rows])
        tr = [["<b>{}</b> <span class='mute'>{}</span>".format(E(r.symbol), E(r.industry)), E(r.name), r.week, "{:.2f}".format(r.level), "{:+.1f}%".format(r.dist), "{:.2f}".format(live[r.key]) if live.get(r.key) else "–", links(r.symbol)] for r in rows]
        top = form("/scan/start/blast", {}, "Scan blast-outs") + " " + status_line("blast")
        note = ("Stocks whose last two weekly closes are above their multi-year resistance, with those weeks' lows holding that level (2% tolerance), and price not more than 12% above it. "
                "Uses about 5 years of history, not literal all-time data. To add Nifty 1000 names, save the official constituent CSV link in Settings as nifty1000_url.")
        return page("Blast-out (weekly resistance hold)", note, ("Stock", "Name", "Week", "Resistance held", "Distance now", "Live price", ""), tr, top)

    # ---------- ledger backup: keep a copy on your PC and restore it later ----------
    def rows_json(model):
        cols = [c.name for c in model.__table__.columns]
        return [{c: getattr(r, c) for c in cols} for r in model.query.all()]

    @app.get("/ledger/export")
    @login_required
    def ledger_export():
        from flask import Response
        body = json.dumps({"version": 1, "exported": time.strftime("%Y-%m-%d %H:%M"), "signals": rows_json(Signal), "regime": rows_json(RegimeSnap)}, default=str)
        return Response(body, mimetype="application/json", headers={"Content-Disposition": "attachment; filename=swing_ledger_{}.json".format(time.strftime("%Y%m%d"))})

    @app.post("/ledger/import")
    @login_required
    def ledger_import():
        f = request.files.get("file")
        if not f: flash("Choose a ledger JSON file first."); return redirect("/ledger/backup")
        try: data = json.loads(f.read().decode("utf-8"))
        except Exception: flash("That file is not a valid ledger export."); return redirect("/ledger/backup")
        def load(model, items):
            cols = {c.name for c in model.__table__.columns}; n = 0
            for it in items or []:
                kw = {k: v for k, v in it.items() if k in cols and k != "id"}
                if not model.query.filter_by(**kw).first(): db.session.add(model(**kw)); n += 1
            return n
        n1 = load(Signal, data.get("signals")); n2 = load(RegimeSnap, data.get("regime")); db.session.commit()
        flash("Restored {} signals and {} regime days (duplicates skipped).".format(n1, n2)); return redirect("/ledger/backup")

    @app.get("/ledger/backup")
    @login_required
    def ledger_backup():
        n_s, n_r = Signal.query.count(), RegimeSnap.query.count()
        top = '<a class="btn" href="/ledger/export" style="display:inline-block;padding:9px 16px;text-decoration:none">Download ledger backup (JSON)</a>'
        imp = '<form method="post" action="/ledger/import" enctype="multipart/form-data" style="margin-top:14px"><input type="hidden" name="csrf" value="{}"><input type="file" name="file" accept=".json" required> <button class="btn">Restore from a backup file</button></form>'.format(csrf())
        note = ("Stored in a local database file inside this app folder (on your Mac). {} signals and {} regime days are recorded so far. Download a backup now and then, and keep it in iCloud Drive or another folder: "
                "restore it after any update or folder change. Restoring skips rows that already exist.").format(n_s, n_r)
        return page("Ledger backup", note, (), (), top, imp)

    # ---------- keep these tables in the database ----------
    with app.app_context(): db.create_all()


    # ---------- paper trading and early-warning alerts ----------
    class PaperTrade(db.Model):
        id = C(db.Integer, primary_key=True); symbol = C(db.String(40), index=True); key = C(db.String(60)); name = C(db.String(200))
        lo = C(F); hi = C(F); entry = C(F); stop = C(F); t1 = C(F); t2 = C(F); opened = C(db.String(20)); status = C(db.String(30)); last = C(F)
        exit_price = C(F); closed = C(db.String(20)); note = C(db.Text)
    with app.app_context(): db.create_all()

    _nifty_cache = {"t": 0, "c": None}
    def nifty_candles(token):
        if not _nifty_cache["c"] or time.time() - _nifty_cache["t"] > 600:
            _nifty_cache.update(t=time.time(), c=brokers.daily_candles(token, "NSE_INDEX|Nifty 50", 300))
        return _nifty_cache["c"]
    _sg = {}
    def sig_status(key, token):
        hit = _sg.get(key)
        if hit and time.time() - hit[0] < 600: return hit[1]
        c = brokers.daily_candles(token, key, 300); nc = nifty_candles(token)
        nb, rb = signals.bearish(c, nc); nu, ru = signals.bullish(c, nc)
        res = dict(bear=nb, why_bear=rb, bull=nu, why_bull=ru, last=c[-1]["close"])
        _sg[key] = (time.time(), res); return res

    def holdings_list(token):
        out = []
        try:
            zt, zk = get_cred("zerodha_token"), get_cred("zerodha_api_key")
            hs = (brokers.kite_holdings(zk, zt) if zt else []) + brokers.upstox_holdings(token)
            for h in hs:
                if h.get("isin") and h.get("qty"): out.append(dict(symbol=h["symbol"], key="NSE_EQ|" + h["isin"], source=h["source"]))
        except Exception: pass
        return out

    def auto_open_paper(token):
        """Opens a paper trade for every recommendation whose live price is inside its buy zone (no real order is placed)."""
        opened = []
        recs = RecoRow.query.all(); mm = master()
        keys = {r.symbol: (mm.get(r.symbol) or {}).get("instrument_key") for r in recs}
        live, _ = live_for([k for k in keys.values() if k])
        for r in recs:
            d = json.loads(r.data); p = d.get("plan"); key = keys.get(r.symbol); px = live.get(key) if key else None
            if not p or not px or not (p["lo"] * .99 <= px <= p["hi"] * 1.01): continue
            if PaperTrade.query.filter(PaperTrade.symbol == r.symbol, PaperTrade.status.in_(("Open", "Target 1 hit"))).first(): continue
            db.session.add(PaperTrade(symbol=r.symbol, key=key, name=r.name, lo=p["lo"], hi=p["hi"], entry=p["entry"], stop=p["stop"], t1=p["t1"], t2=p["t2"],
                                      opened=time.strftime("%Y-%m-%d"), status="Open", last=px, note="Opened automatically: price inside the buy zone")); opened.append(r.symbol)
        db.session.commit(); return opened

    def manage_paper(token):
        """Updates each open paper trade with the live price: stop-loss, target 1 and target 2."""
        trades = PaperTrade.query.filter(PaperTrade.status.in_(("Open", "Target 1 hit"))).all()
        live, _ = live_for([t.key for t in trades if t.key])
        for t in trades:
            px = live.get(t.key)
            if not px: continue
            t.last = px
            if px <= t.stop: t.status, t.exit_price, t.closed = "Stopped out", px, time.strftime("%Y-%m-%d")
            elif px >= t.t2: t.status, t.exit_price, t.closed = "Target 2 hit", px, time.strftime("%Y-%m-%d")
            elif px >= t.t1 and t.status == "Open": t.status = "Target 1 hit"
        db.session.commit()

    def alert_rows(token):
        """Pop-up candidates: holdings and open paper trades with 2+ bearish checks (red at 3+)."""
        rows = []
        for h in holdings_list(token):
            try:
                st = sig_status(h["key"], token)
                if st["bear"] >= signals.ALERT: rows.append(dict(symbol=h["symbol"], where="Holding (" + h["source"] + ")", n=st["bear"], reasons=st["why_bear"], last=st["last"], red=st["bear"] >= signals.BEAR_CONFIRM))
            except Exception: continue
        for t in PaperTrade.query.filter(PaperTrade.status.in_(("Open", "Target 1 hit"))).all():
            try:
                st = sig_status(t.key, token)
                if st["bear"] >= signals.ALERT: rows.append(dict(symbol=t.symbol, where="Paper trade", n=st["bear"], reasons=st["why_bear"], last=st["last"], red=st["bear"] >= signals.BEAR_CONFIRM))
            except Exception: continue
        return rows

    @app.get("/api/alerts")
    @login_required
    def api_alerts():
        t = get_cred("upstox_token")
        if not t: return {"alerts": []}
        try:
            auto_open_paper(t); manage_paper(t)
            return {"alerts": alert_rows(t)}
        except Exception as e: return {"alerts": [], "error": str(e)[:120]}

    @app.post("/paper/refresh")
    @login_required
    def paper_refresh():
        t = need_token()
        if t:
            try: auto_open_paper(t); manage_paper(t); flash("Paper trades and signals refreshed.")
            except Exception as e: flash("Refresh failed: " + str(e)[:160])
        return redirect("/paper")

    @app.post("/paper/open/<symbol>")
    @login_required
    def paper_open(symbol):
        r = RecoRow.query.filter_by(symbol=symbol.upper()).first(); p = json.loads(r.data).get("plan") if r else None
        if not p: flash("No buy-zone plan for this stock."); return redirect("/paper")
        key = (master().get(symbol.upper()) or {}).get("instrument_key")
        db.session.add(PaperTrade(symbol=symbol.upper(), key=key, name=r.name, lo=p["lo"], hi=p["hi"], entry=p["entry"], stop=p["stop"], t1=p["t1"], t2=p["t2"],
                                  opened=time.strftime("%Y-%m-%d"), status="Open", last=p["entry"], note="Opened manually from recommendations")); db.session.commit()
        return redirect("/paper")

    @app.get("/paper")
    @login_required
    def paper():
        t = get_cred("upstox_token")
        if t:
            try: auto_open_paper(t); manage_paper(t)
            except Exception as e: flash("Could not refresh prices: " + str(e)[:140])
        trades = PaperTrade.query.order_by(PaperTrade.id.desc()).all(); open_ = [x for x in trades if x.status in ("Open", "Target 1 hit")]
        rows = []
        for x in open_:
            st = _sg.get(x.key, (0, {}))[1] if t else {}
            bear = st.get("bear", 0); pnl = ((x.last or x.entry) / x.entry - 1) * 100
            badge = '<span class="chip r">RED: credible bearish turn ({} checks)</span>'.format(bear) if bear >= signals.BEAR_CONFIRM else ('<span class="chip a">Early warning ({} checks)</span>'.format(bear) if bear >= signals.ALERT else '<span class="chip g">No warning</span>')
            rows.append(["<b>{}</b> <span class='mute'>{}</span>".format(E(x.symbol), E(x.name)), x.status, "{:.2f}".format(x.entry), "{:.2f}".format(x.stop), "{:.2f} / {:.2f}".format(x.t1, x.t2), "{:.2f}".format(x.last or x.entry), "{:+.1f}%".format(pnl), badge, links(x.symbol)])
        hold = []
        for h in (holdings_list(t) if t else []):
            try:
                st = sig_status(h["key"], t); hold.append([E(h["symbol"]), E(h["source"]), st["last"], '<span class="chip {}">{}</span>'.format("r" if st["bear"] >= signals.BEAR_CONFIRM else "a" if st["bear"] >= signals.ALERT else "g", "RED ({} checks)".format(st["bear"]) if st["bear"] >= signals.BEAR_CONFIRM else ("Early warning ({})".format(st["bear"]) if st["bear"] >= signals.ALERT else "No warning")), "<br>".join(E(x) for x in st["why_bear"]) or "–"])
            except Exception as e: hold.append([E(h["symbol"]), E(h["source"]), "–", "Unavailable", E(str(e)[:80])])
        cands = []
        if t:
            recs = RecoRow.query.all(); mm = master(); keys = {r.symbol: (mm.get(r.symbol) or {}).get("instrument_key") for r in recs}
            live, _ = live_for([k for k in keys.values() if k])
            for r in recs:
                p = json.loads(r.data).get("plan"); px = live.get(keys.get(r.symbol)) if keys.get(r.symbol) else None
                if p and px and p["lo"] * .99 <= px <= p["hi"] * 1.01: cands.append([E(r.symbol), "{:.2f}-{:.2f}".format(p["lo"], p["hi"]), "{:.2f}".format(px), "{:.2f}".format(p["stop"]), form("/paper/open/" + r.symbol, {}, "Open paper trade")])
        red = [x for x in rows if "RED" in x[7]]
        banner = ('<div class="flash" style="background:rgba(255,92,122,.25);font-weight:700">RED SIGNAL: {} paper or holding stock(s) show a credible bearish turn (3+ checks).</div>'.format(len(red)) if red else "")
        checklist = ("<h2>Bearish checks (any 2 = early warning pop-up; 3 or more = red signal)</h2><ol>"
                     "<li>Daily close below the last swing low.</li><li>Below a falling 50-day average (and the 200-day, if it is falling too).</li>"
                     "<li>Could not reclaim the prior swing high, then closed below the prior swing low.</li><li>Down days carry heavier volume than up days.</li>"
                     "<li>RSI fell back to 50 while ADX is above 20 with sellers (-DI above +DI).</li><li>Bearish divergence: higher price high, lower RSI high.</li>"
                     "<li>Lagging Nifty by 3% or more over 10 sessions.</li><li>Double top (confirmed when the neckline breaks on a close).</li></ol>"
                     "<h2>Bullish checks (mirror image)</h2><ol><li>Close above the last swing high.</li><li>Above a rising 50-day average.</li><li>Retested the breakout level and closed back above it.</li>"
                     "<li>Up days carry heavier volume than down days.</li><li>RSI held above 50 on the pullback, ADX above 20 with buyers.</li><li>Bullish divergence: lower price low, higher RSI low.</li><li>Outperforming Nifty by 3% or more.</li></ol>"
                     "<p class=mute>Paper trades are not real orders. They show what the rules would have done, so you can judge them before any real money is involved.</p>")
        kp = tiles([("Open paper trades", len(open_), "simulated, no real orders"), ("Red signals", len(red), "credible bearish turn"), ("Candidates in buy zone", len(cands), "opened automatically"), ("Closed paper trades", len(trades) - len(open_), "stopped or target hit")])
        after = banner + "<h2>Open paper trades</h2>" + htable(("Stock", "Status", "Entry", "Stop-loss", "Target 1 / 2", "Last price", "P&amp;L", "Warning", ""), rows) + \
                "<h2>Candidates in their buy zone now</h2>" + htable(("Stock", "Buy zone", "Live price", "Stop-loss", ""), cands) + \
                "<h2>Your holdings: early warnings</h2>" + htable(("Stock", "Broker", "Last price", "Warning", "Why"), hold) + checklist
        return page("Paper trading and early warnings", "Trades open automatically when a recommended stock is inside its buy zone. The red signal appears when a stock shows 3 or more bearish checks. Refresh to update prices.",
                    (), (), form("/paper/refresh", {}, "Refresh prices and signals") + " " + kp, after)
