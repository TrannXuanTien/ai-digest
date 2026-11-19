"""OpenAlex: the open catalogue of published papers (journals and conferences).

Used for journals without a usable feed, the weekly search of all core journals,
fast-cited papers and the High impact list. Free API, no login; an optional
OPENALEX_API_KEY raises the daily limit.
"""
import json
import os
import urllib.parse

from .util import fetch, item_key, parse_date, strip_html

API = "https://api.openalex.org/works"
SELECT = "id,doi,title,publication_date,publication_year,abstract_inverted_index,cited_by_count,primary_location"
AI_SUBFIELDS = (1702, 1707)   # Artificial Intelligence; Computer Vision and Pattern Recognition


def works(filters, sort=None, per_page=200, max_results=200):
    """All works matching the filters (a dict), page by page up to max_results.

    Page numbers, not cursors: cursor paging needs an API key, page paging reaches 10,000 results without.
    """
    out, page = [], 1
    while len(out) < max_results:
        q = {"filter": ",".join(f"{k}:{v}" for k, v in filters.items()), "select": SELECT,
             "per-page": per_page, "page": page}
        if sort:
            q["sort"] = sort
        if os.environ.get("OPENALEX_API_KEY"):
            q["api_key"] = os.environ["OPENALEX_API_KEY"]
        data = json.loads(fetch(f"{API}?{urllib.parse.urlencode(q)}", timeout=60, retries=3))
        rows = data.get("results") or []
        out += rows
        if len(rows) < per_page:
            break
        page += 1
    return out[:max_results]


def abstract(inverted):
    """OpenAlex stores abstracts as {word: [positions]}; put the words back in order."""
    if not inverted:
        return ""
    pos = [(i, w) for w, idx in inverted.items() for i in idx]
    return " ".join(w for _, w in sorted(pos))


def venue(name):
    """Some sources are named twice, like 'Physical review. D/Physical review. D.'"""
    parts = [p.strip() for p in (name or "").split("/")]
    return parts[0] if len(parts) == 2 and parts[0].rstrip(".") == parts[1].rstrip(".") else (name or "")


def paper(w):
    """A work as a plain dict: id, title, url, date, year, venue, abstract, cit."""
    url = w.get("doi") or w.get("id") or ""
    src = (w.get("primary_location") or {}).get("source") or {}
    return {
        "id": item_key(url), "title": strip_html(w.get("title") or ""), "url": url,
        "date": parse_date(w.get("publication_date")), "year": w.get("publication_year"),
        "venue": venue(src.get("display_name")), "abstract": strip_html(abstract(w.get("abstract_inverted_index"))),
        "cit": int(w.get("cited_by_count") or 0),
    }

