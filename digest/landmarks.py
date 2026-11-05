"""High-impact papers: the most-cited recent work in each area, plus every daily MUST READ.

Each area in areas.json lists a few 'landmarks' searches (Semantic Scholar syntax: "quoted phrases",
| for OR). Every LANDMARK_REFRESH_DAYS the most-cited matches since YEARS back are added and the
citation counts of known ones are updated. Nothing is ever removed.
"""
import json
import os
import re
import time
import urllib.parse
from datetime import datetime

from .util import clip, fetch, strip_html

API = "https://api.semanticscholar.org/graph/v1/paper/search/bulk"
FIELDS = "title,abstract,year,venue,citationCount,externalIds,url"
YEARS = 3          # "recent": published this many years back or later
PER_QUERY = 5      # most-cited papers taken from each search
MIN_CITES = 100    # below this a paper is not (yet) high impact
SNIPPET = 320
BREAKTHROUGH_HOT = 50   # a MUST READ also needs this much community attention (0-100) to be kept forever


def _norm(title):
    return re.sub(r"[^a-z0-9]+", " ", title.lower()).strip()


def search(query, year_from):
    headers = {"x-api-key": os.environ["S2_API_KEY"]} if os.environ.get("S2_API_KEY") else {}
    q = urllib.parse.urlencode({"query": query, "sort": "citationCount:desc",
                                "year": f"{year_from}-", "fields": FIELDS})
    data = json.loads(fetch(f"{API}?{q}", headers=headers, retries=4))
    out = []
    for p in data.get("data") or []:
        if p.get("title") and (p.get("citationCount") or 0) >= MIN_CITES:
            out.append(p)
        if len(out) >= PER_QUERY:
            break
    return out


def refresh(landmarks, areas, now, fits=None, log=print):
    """Adds new high-impact papers and updates citations. Returns how many searches answered.

    fits(found) -> [bool]: optional check that each (area id, paper) really belongs to that area;
    keyword search alone lets a very cited paper that merely mentions a term into every area.
    """
    found, ok = [], 0
    for a in areas:
        for query in a.get("landmarks", []):
            try:
                found += [(a["id"], p) for p in search(query, now.year - YEARS)]
                ok += 1
            except Exception as e:   # one failed search must not stop the rest
                log(f"  landmark search failed ({query}): {type(e).__name__}: {e}")
            time.sleep(1.2)   # Semantic Scholar's shared public rate limit
    if found and fits:
        found = [f for f, good in zip(found, fits(found)) if good]

    by_title = {_norm(v["t"]): k for k, v in landmarks.items()}
    today, added = now.strftime("%Y-%m-%d"), 0
    for area, p in found:
        aid = (p.get("externalIds") or {}).get("ArXiv")
        key = "arxiv:" + aid if aid else "s2:" + p["paperId"]
        key = by_title.get(_norm(p["title"]), key)   # the same paper indexed twice
        cur = landmarks.get(key)
        if cur is None:
            cur = landmarks[key] = {
                "id": key, "t": strip_html(p["title"]),
                "u": f"https://arxiv.org/abs/{aid}" if aid else p.get("url") or "",
                "y": p.get("year"), "v": p.get("venue") or "", "areas": [], "via": "cited",
                "sn": clip(strip_html(p.get("abstract") or ""), SNIPPET), "added": today}
            by_title[_norm(cur["t"])] = key
            added += 1
        cur["cit"] = max(cur.get("cit", 0), int(p.get("citationCount") or 0))
        if area not in cur["areas"]:
            cur["areas"].append(area)
    log(f"  landmarks: {ok} searches, {added} added, {len(landmarks)} total")
    return ok


def promote(landmarks, items, today):
    """A MUST READ that the community confirms becomes a permanent 'breakthrough'.

    Runs every day over the whole pool, so a paper whose attention grows later is still promoted.
    """
    for it in items.values():
        if not it.get("must") or it.get("hot", 0) < BREAKTHROUGH_HOT or it["id"] in landmarks:
            continue
        rel = it.get("rel") or {}
        top = sorted((k for k in rel if rel[k] >= 80), key=lambda k: rel[k], reverse=True)[:2]
        landmarks[it["id"]] = {
            "id": it["id"], "t": it["t"], "u": it["u"], "y": datetime.fromisoformat(it["d"]).year,
            "v": "", "areas": top or ([max(rel, key=rel.get)] if rel else []), "via": "breakthrough",
            "s": it["s"], "sig": it.get("sig"), "why": it.get("why", ""),
            "sn": clip(it.get("sn", ""), SNIPPET), "added": today, "cit": 0}
