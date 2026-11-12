"""High-impact papers: the most-cited recent work in each area, plus every hot MUST READ.

Each area in areas.json lists a few 'landmarks' searches of titles and abstracts in OpenAlex
("quoted phrases", OR, AND, parentheses; no commas). Every LANDMARK_REFRESH_DAYS the most-cited
articles in core journals since YEARS back are added and the citation counts of known ones are
updated. Nothing is ever removed.
"""
import re
import time
from datetime import datetime

from . import openalex
from .util import clip

YEARS = 3          # "recent": published this many years back or later
PER_QUERY = 5      # most-cited papers taken from each search
MIN_CITES = 100    # below this a paper is not (yet) high impact
SNIPPET = 320


def _norm(title):
    return re.sub(r"[^a-z0-9]+", " ", title.lower()).strip()


def search(query, year_from):
    flt = {"title_and_abstract.search": query, "from_publication_date": f"{year_from}-01-01",
           "type": "article", "primary_location.source.is_core": "true"}
    found = map(openalex.paper, openalex.works(flt, sort="cited_by_count:desc", max_results=PER_QUERY))
    return [p for p in found if p["title"] and p["cit"] >= MIN_CITES]


def refresh(landmarks, areas, now, fits=None, log=print):
    """Adds new high-impact papers and updates citations. Returns the ids of areas whose searches all answered.

    fits(found) -> [bool]: optional check that each (area id, paper) really belongs to that area;
    keyword search alone lets a very cited paper that merely mentions a term into every area.
    """
    found, ok, done = [], 0, set()
    for a in areas:
        failed = False
        for query in a.get("landmarks", []):
            try:
                found += [(a["id"], p) for p in search(query, now.year - YEARS)]
                ok += 1
            except Exception as e:   # one failed search must not stop the rest
                failed = True
                log(f"  landmark search failed ({query}): {type(e).__name__}: {e}")
            time.sleep(0.2)   # stay well under OpenAlex's 10 requests a second
        if not failed:
            done.add(a["id"])
    if found and fits:
        found = [f for f, good in zip(found, fits(found)) if good]

    by_title = {_norm(v["t"]): k for k, v in landmarks.items()}
    today, added = now.strftime("%Y-%m-%d"), 0
    for area, p in found:
        key = by_title.get(_norm(p["title"]), p["id"])   # the same paper indexed twice
        cur = landmarks.get(key)
        if cur is None:
            cur = landmarks[key] = {
                "id": key, "t": p["title"], "u": p["url"], "y": p["year"], "v": p["venue"],
                "areas": [], "via": "cited", "sn": clip(p["abstract"], SNIPPET), "added": today}
            by_title[_norm(cur["t"])] = key
            added += 1
        cur["cit"] = max(cur.get("cit", 0), p["cit"])
        if area not in cur["areas"]:
            cur["areas"].append(area)
    log(f"  landmarks: {ok} searches, {added} added, {len(landmarks)} total")
    return done


def promote(landmarks, items, today):
    """A MUST READ that is also hot becomes a permanent 'breakthrough'.

    Runs every day over the whole pool, so a paper whose attention grows later is still promoted.
    """
    for it in items.values():
        if not it.get("must") or not it.get("hot") or it["id"] in landmarks:
            continue
        rel = it.get("rel") or {}
        top = sorted((k for k in rel if rel[k] >= 80), key=lambda k: rel[k], reverse=True)[:2]
        landmarks[it["id"]] = {
            "id": it["id"], "t": it["t"], "u": it["u"], "y": datetime.fromisoformat(it["d"]).year,
            "v": "", "areas": top or ([max(rel, key=rel.get)] if rel else []), "via": "breakthrough",
            "s": it["s"], "sig": it.get("sig"), "why": it.get("why", ""),
            "sn": clip(it.get("sn", ""), SNIPPET), "added": today, "cit": 0}
