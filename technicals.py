"""Pure-Python technical engine: indicators, 0-10 score with reasons, and a swing trade plan.
Input: oldest-to-newest daily candles [{date, open, high, low, close, volume}]."""

def sma(v, n):
    return sum(v[-n:]) / n if len(v) >= n else None

def ema_series(v, n):
    if len(v) < n:
        return []
    k, e = 2 / (n + 1), sum(v[:n]) / n
    out = [e]
    for x in v[n:]:
        e = x * k + e * (1 - k)
        out.append(e)
    return out  # out[j] belongs to v[n-1+j]

def rsi(c, n=14):
    if len(c) < n + 1:
        return None
    ag = sum(max(c[i] - c[i-1], 0) for i in range(1, n + 1)) / n
    al = sum(max(c[i-1] - c[i], 0) for i in range(1, n + 1)) / n
    for i in range(n + 1, len(c)):
        d = c[i] - c[i-1]
        ag = (ag * (n - 1) + max(d, 0)) / n
        al = (al * (n - 1) + max(-d, 0)) / n
    return 100.0 if al == 0 else 100 - 100 / (1 + ag / al)

def macd(c):
    if len(c) < 40:
        return None
    e12, e26 = ema_series(c, 12), ema_series(c, 26)
    line = [a - b for a, b in zip(e12[14:], e26)]
    sig = ema_series(line, 9)
    hist = [l - s for l, s in zip(line[8:], sig)]
    return {"line": line[-1], "signal": sig[-1], "hist": hist[-1], "hist_prev": hist[-2]}

def atr(candles, n=14):
    if len(candles) < n + 1:
        return None
    tr = [max(candles[i]["high"] - candles[i]["low"],
              abs(candles[i]["high"] - candles[i-1]["close"]),
              abs(candles[i]["low"] - candles[i-1]["close"])) for i in range(1, len(candles))]
    a = sum(tr[:n]) / n
    for x in tr[n:]:
        a = (a * (n - 1) + x) / n
    return a

def levels(candles, lookback=120, w=3):
    """Swing-pivot support/resistance levels, merged when within 1% of each other."""
    seg = candles[-lookback:]
    highs, lows = [], []
    for i in range(w, len(seg) - w):
        win = seg[i-w:i+w+1]
        if seg[i]["high"] == max(x["high"] for x in win):
            highs.append(seg[i]["high"])
        if seg[i]["low"] == min(x["low"] for x in win):
            lows.append(seg[i]["low"])
    def merge(vals):
        out = []
        for v in sorted(vals):
            if out and v / out[-1][-1] < 1.01:
                out[-1].append(v)
            else:
                out.append([v])
        return [sum(g) / len(g) for g in out]
    return merge(highs), merge(lows)

def analyze(candles):
    n = len(candles)
    if n < 40:
        return {"error": "Not enough price history (need at least 40 sessions)."}
    cl = [x["close"] for x in candles]
    vol = [x["volume"] for x in candles]
    last = cl[-1]
    s20, s50, s100, s200 = sma(cl, 20), sma(cl, 50), sma(cl, 100), sma(cl, 200)
    s50_prev = sma(cl[:-10], 50)
    r, m, a = rsi(cl), macd(cl), atr(candles)
    pts, why = 0.0, []

    def add(p, text):
        nonlocal pts
        pts += p
        why.append({"pts": p, "text": text})

    # Trend (max 4)
    if s50: add(1 if last > s50 else 0, f"Close {'above' if last > s50 else 'below'} 50-DMA")
    if s200: add(1 if last > s200 else 0, f"Close {'above' if last > s200 else 'below'} 200-DMA")
    elif n < 200: why.append({"pts": 0, "text": f"Only {n} sessions of history, so no 200-DMA"})
    if s20 and s50: add(1 if s20 > s50 else 0, f"20-DMA {'above' if s20 > s50 else 'below'} 50-DMA")
    if s50 and s200 and s50 > s200: add(0.5, "50-DMA above 200-DMA")
    if s50 and s50_prev and s50 > s50_prev: add(0.5, "50-DMA sloping up")
    # Momentum (max 3)
    if r is not None:
        if 45 <= r <= 62: add(1.0, f"RSI {r:.0f}: healthy momentum")
        elif 62 < r <= 70: add(0.25, f"RSI {r:.0f}: strong but getting warm")
        elif 40 <= r < 45: add(0.25, f"RSI {r:.0f}: weak momentum")
        elif r > 70: add(-1.0, f"RSI {r:.0f}: overbought, selling pressure risk")
        else: add(-1, f"RSI {r:.0f}: oversold, no sign of a turn yet")
    if m:
        if m["line"] > m["signal"]: add(1, "MACD above signal line")
        else: add(0, "MACD below signal line")
        if m["hist"] > m["hist_prev"]: add(0.5, "MACD histogram rising")
    # Volume (max 1)
    vr = None
    if n >= 25 and sum(vol[-25:-5]) > 0:
        vr = (sum(vol[-5:]) / 5) / (sum(vol[-25:-5]) / 20)
        if vr >= 1.2 and last >= cl[-6]: add(1, f"Volume {vr:.1f}x the 20-day average on rising price")
        elif vr >= 1.2: add(-0.5, f"Volume {vr:.1f}x the 20-day average on falling price")
        else: why.append({"pts": 0, "text": f"Volume {vr:.1f}x the 20-day average, no confirmation"})
    # Structure and room (max 2)
    h20 = max(x["high"] for x in candles[-20:])
    if last >= h20 * 0.97: add(1, "Within 3% of the 20-day high")
    res, sup = levels(candles)
    res = [x for x in res if x > last * 1.002]
    sup = [x for x in sup if x < last * 0.998]
    if n >= 250: res = sorted(set(res + ([max(x["high"] for x in candles[-250:])] if max(x["high"] for x in candles[-250:]) > last * 1.002 else [])))
    near_res = min(res) if res else None
    if near_res is None or near_res / last - 1 >= 0.05: add(1, "No resistance within 5% above")
    else: add(0, f"Resistance {near_res:.2f} is only {(near_res / last - 1) * 100:.1f}% away")
    if a and s20 and (last - s20) > 3 * a: add(-1, "Price stretched more than 3 ATR above the 20-DMA")

    score = max(0.0, min(10.0, round(pts, 1)))
    bias = "Bullish" if score >= 7 else "Neutral" if score >= 4 else "Bearish"
    if s50 and s20 and last > s50 and s20 > s50 and r and r > 70: setup = "Extended uptrend"
    elif s50 and last > s50 and last >= h20 * 0.97: setup = "Trend continuation near highs"
    elif s50 and last > s50 and s20 and last < s20 * 1.01: setup = "Pullback in uptrend"
    elif s50 and last < s50: setup = "Below trend"
    else: setup = "Mixed"

    plan = None
    if a:
        stop = last - 1.5 * a
        risk = last - stop
        t1, t2 = last * 1.05, last * 1.10
        rr1, rr2 = (t1 - last) / risk, (t2 - last) / risk
        blended = (rr1 + rr2) / 2
        notes = [f"A 5% move is {last * 0.05 / a:.1f} ATR and 10% is {last * 0.10 / a:.1f} ATR (ATR = {a / last * 100:.1f}% of price)"]
        blockers = [x for x in res if x < t1]
        if blockers: notes.append("Resistance before target 1: " + ", ".join(f"{x:.2f}" for x in sorted(blockers)[:3]))
        decision = "Candidate" if score >= 6.5 and blended >= 1.5 else "Watch" if score >= 5 else "Avoid"
        if score >= 6.5 and blended < 1.5: notes.append("Score is fine but the stop is too wide for a 5-10% target; wait for a tighter entry")
        plan = {"entry_low": round(last - 0.5 * a, 2), "entry_high": round(last, 2), "stop": round(stop, 2),
                "stop_pct": round(risk / last * 100, 2), "t1": round(t1, 2), "t2": round(t2, 2),
                "rr1": round(rr1, 2), "rr2": round(rr2, 2), "rr_blended": round(blended, 2),
                "atr": round(a, 2), "decision": decision, "notes": notes}
    r2 = lambda x: None if x is None else round(x, 2)
    return {"score": score, "bias": bias, "setup": setup, "reasons": why, "plan": plan,
            "indicators": {"close": r2(last), "sma20": r2(s20), "sma50": r2(s50), "sma100": r2(s100), "sma200": r2(s200),
                           "rsi": r2(r), "macd": r2(m["line"]) if m else None, "macd_signal": r2(m["signal"]) if m else None,
                           "volume_ratio": r2(vr), "atr": r2(a)},
            "support": [round(x, 2) for x in sorted(sup, reverse=True)[:3]],
            "resistance": [round(x, 2) for x in sorted(res)[:3]]}
