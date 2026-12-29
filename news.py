"""Free headline sentiment from Google News RSS (no key). Transparent keyword scoring, recent headlines weigh more."""
import re, time, xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import quote
import requests

NEG = {"plunge": 3, "plunges": 3, "slump": 3, "slumps": 3, "tumble": 3, "tumbles": 3, "crash": 4, "falls": 2, "drops": 2, "slides": 2, "sinks": 2, "downgrade": 3, "downgrades": 3, "probe": 3, "raid": 3, "raids": 3,
       "fraud": 5, "outage": 3, "breach": 3, "cyber attack": 4, "cyberattack": 4, "penalty": 2, "resigns": 2, "resignation": 2, "loss": 2, "losses": 2, "misses": 2, "weak": 1, "cuts": 2, "default": 4, "insolvency": 5,
       "lawsuit": 2, "fire": 2, "shutdown": 3, "recall": 3, "dispute": 2, "incident": 2, "layoffs": 2, "warning": 2, "sebi order": 3, "sell rating": 2, "target cut": 2, "profit falls": 3, "declines": 1, "pressure": 1}
POS = {"surge": 3, "surges": 3, "jumps": 3, "rallies": 3, "rally": 2, "soars": 3, "upgrade": 3, "upgrades": 3, "record": 2, "beats": 2, "profit rises": 3, "order win": 3, "wins": 2, "bags": 2, "buyback": 2,
       "dividend": 1, "bonus": 1, "expansion": 2, "strong": 1, "gains": 2, "rises": 1, "outperform": 2, "buy rating": 2, "target raised": 2, "acquires": 1, "growth": 1, "boost": 1}
_cache = {}

def short(name):
    return re.sub(r"\b(limited|ltd\.?|corporation|corp\.?|industries|india)\b\.?", "", name or "", flags=re.I).strip(" .,") or name

def fetch(query, days=7):
    if query in _cache and time.time() - _cache[query][0] < 7200: return _cache[query][1]
    url = "https://news.google.com/rss/search?q=" + quote("{} when:{}d".format(query, days)) + "&hl=en-IN&gl=IN&ceid=IN:en"
    r = requests.get(url, timeout=10, headers={"User-Agent": "Mozilla/5.0"}); r.raise_for_status()
    out = []
    for it in ET.fromstring(r.content).iter("item"):
        try: when = parsedate_to_datetime(it.findtext("pubDate"))
        except Exception: when = datetime.now(timezone.utc)
        out.append((it.findtext("title") or "", when))
    _cache[query] = (time.time(), out[:25]); return out[:25]

def _pts(text):
    t = text.lower(); p = sum(w for k, w in POS.items() if re.search(r"\b" + re.escape(k) + r"\b", t)) - sum(w for k, w in NEG.items() if re.search(r"\b" + re.escape(k) + r"\b", t))
    return max(-6, min(6, p))

def analyse(items):
    if not items: return None
    now, tot, wt, worst = datetime.now(timezone.utc), 0.0, 0.0, (0, items[0][0])
    for title, when in items:
        age = (now - when).total_seconds() / 86400 if when.tzinfo else 3; w = 2.0 if age <= 2 else 1.0; p = _pts(title); tot += w * p; wt += w
        if p < worst[0]: worst = (p, title)
    score = max(0, min(100, 50 + tot / wt * 8))
    return {"score": round(score), "label": "Positive" if score >= 58 else "Negative" if score <= 42 else "Neutral", "n": len(items), "headline": worst[1] if worst[0] < 0 else items[0][0]}

def stock_news(name):
    try: return analyse(fetch(short(name) + " share"))
    except Exception: return None

def theme_query(theme):
    return {"Broad market": "Nifty Sensex market", "Gold": "gold price India", "Silver": "silver price India", "Banking": "Indian banking sector bank stocks", "PSU": "PSU stocks India",
            "IT": "Indian IT sector stocks", "Pharma": "Indian pharma sector", "Healthcare": "Indian healthcare sector", "Midcap": "midcap stocks India", "Smallcap": "smallcap stocks India",
            "Auto": "Indian auto sector", "FMCG": "FMCG sector India", "Infra": "infrastructure sector India", "Energy": "energy sector India oil", "Metals": "metal stocks India steel", "Large-mid": "Nifty Next 50"}.get(theme, theme + " India market")
