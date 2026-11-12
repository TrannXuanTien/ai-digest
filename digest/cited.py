"""Fast-cited papers: published in the last few months and already cited a lot (OpenAlex).

Citations take weeks to arrive, so these are older than the weekly list; the page shows
them as a second section of the Hot tab.
"""
from datetime import datetime, timedelta

from . import openalex
from .util import clip

DAYS = 90         # published at most this long ago
MIN_CITES = 25    # and cited at least this often
MAX = 300         # most-cited first; about 120 qualify in the AI subfields
SNIPPET = 320


def refresh(cited, now, score, log=print):
    """Adds new fast-cited papers, updates citation counts, drops papers older than DAYS.

    score(texts) -> one {area: 0-100} dict per text, used for the papers seen for the first time.
    """
    flt = {"type": "article", "primary_location.source.is_core": "true",
           "topics.subfield.id": "|".join(str(s) for s in openalex.AI_SUBFIELDS),
           "from_publication_date": (now - timedelta(days=DAYS)).strftime("%Y-%m-%d"),
           "cited_by_count": f">{MIN_CITES - 1}"}
    found = [p for p in map(openalex.paper, openalex.works(flt, sort="cited_by_count:desc", max_results=MAX))
             if p["title"] and p["date"]]
    new = [p for p in found if p["id"] not in cited]
    for p, rel in zip(new, score([f"{p['title']}. {p['abstract']}" for p in new]) if new else []):
        cited[p["id"]] = {"id": p["id"], "t": p["title"], "u": p["url"], "v": p["venue"], "y": p["year"],
                          "d": p["date"].isoformat(), "sn": clip(p["abstract"], SNIPPET), "rel": rel}
    for p in found:
        cited[p["id"]]["cit"] = max(cited[p["id"]].get("cit", 0), p["cit"])
    cutoff = now - timedelta(days=DAYS)
    for k in [k for k, c in cited.items() if datetime.fromisoformat(c["d"]) < cutoff]:
        del cited[k]
    log(f"  fast-cited: {len(found)} found, {len(new)} new, {len(cited)} kept")
