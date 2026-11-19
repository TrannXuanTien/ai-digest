"""Source readers.  Each reader returns (items, signals).

item   = {id, title, url, date, text, mentions, cats, comment, hf, img}
signal = {item_id: {"up": hf upvotes, "st": github stars, "hn": hacker news points, "cit": citations}}

Only feeds and public APIs are used: no page scraping, no PDF downloads.
"""
import json
import os
import re
import time
import urllib.parse
import xml.etree.ElementTree as ET
from datetime import timedelta

from . import openalex
from .util import arxiv_ids, child_text, clip, fetch, item_key, local, parse_date, strip_html

TEXT_CHARS = 1800   # abstract text kept for embedding (the embedding model reads at most 512 tokens)
IMG_TAG = re.compile(r"<img\b[^>]*>", re.I)
IMG_SRC = re.compile(r'\bsrc="(https://[^"]+)"', re.I)


def feed_image(el, raw):
    """The post's picture as the feed gives it (media tags, an image enclosure, or the first <img>).

    Only the address is kept; the page loads it from the publisher. https only, no tracking pixels.
    """
    for c in el.iter():
        tag, url = local(c.tag), c.get("url") or ""
        if not url.startswith("https://"):
            continue
        kind = c.get("type") or ""
        if tag == "thumbnail" or (tag in ("content", "enclosure") and (kind.startswith("image") or c.get("medium") == "image")):
            return url
    for m in IMG_TAG.finditer(raw or ""):
        tag = m.group(0)
        src = IMG_SRC.search(tag)
        if src and not re.search(r'\b(width|height)="1"', tag):
            return src.group(1)
    return ""


def read_rss(src, now):
    root = ET.fromstring(fetch(src["url"]))
    skip = re.compile(src["skip"], re.I) if src.get("skip") else None   # e.g. journal front matter
    items = []
    for el in root.iter():
        if local(el.tag) not in ("item", "entry"):
            continue
        link = child_text(el, "link")
        if not link:  # Atom: <link href="..."/>
            for c in el:
                if local(c.tag) == "link" and c.get("href") and c.get("rel") in (None, "alternate"):
                    link = c.get("href")
                    break
        title = strip_html(child_text(el, "title"))
        if not title or not link or (skip and skip.search(title)):
            continue
        raw = " ".join((c.text or "") for c in el
                       if local(c.tag) in ("description", "summary", "content", "encoded"))
        items.append({
            "id": item_key(link),
            "title": title,
            "url": link,
            "date": parse_date(child_text(el, "pubDate", "published", "updated", "date")) or now,
            "text": clip(strip_html(raw), TEXT_CHARS),
            "mentions": arxiv_ids(raw),
            "img": feed_image(el, raw),
        })
    return items, {}


def read_arxiv(src, now):
    """One windowed, paginated query: every new paper in the chosen categories."""
    cats = " OR ".join(f"cat:{c}" for c in src["categories"])
    fmt = "%Y%m%d%H%M"
    start = now - timedelta(hours=src.get("window_hours", 48))
    query = f"({cats}) AND submittedDate:[{start.strftime(fmt)} TO {now.strftime(fmt)}]"
    page, cap, offset, items = src.get("page_size", 200), src.get("max_results", 4000), 0, []
    while offset < cap:
        params = urllib.parse.urlencode({
            "search_query": query, "sortBy": "submittedDate", "sortOrder": "descending",
            "start": offset, "max_results": page})
        root = ET.fromstring(fetch("https://export.arxiv.org/api/query?" + params, timeout=90))
        entries = [e for e in root if local(e.tag) == "entry"]
        for e in entries:
            ids = arxiv_ids(child_text(e, "id"))
            if not ids:
                continue
            aid = ids[0]
            items.append({
                "id": "arxiv:" + aid,
                "title": strip_html(child_text(e, "title")),
                "url": f"https://arxiv.org/abs/{aid}",
                "date": parse_date(child_text(e, "published")) or now,
                "text": clip(strip_html(child_text(e, "summary")), TEXT_CHARS),
                "cats": [c.get("term") for c in e if local(c.tag) == "category" and c.get("term")][:3],
                "comment": clip(strip_html(child_text(e, "comment")), 120),
                "mentions": [],
            })
        if len(entries) < page:
            break
        offset += page
        time.sleep(3)   # arXiv asks for one request every ~3 seconds
    return items, {}


def read_hf(src, now):
    """Hugging Face daily papers: community upvotes and linked GitHub repo stars."""
    items, signals, ok = [], {}, 0
    for d in range(src.get("days", 3)):
        day = (now - timedelta(days=d)).strftime("%Y-%m-%d")
        try:
            rows = json.loads(fetch(f"https://huggingface.co/api/daily_papers?date={day}"))
        except Exception:
            continue
        ok += 1
        for row in rows:
            p = row.get("paper") or {}
            aid = p.get("id")
            if not aid:
                continue
            key = "arxiv:" + aid
            signals[key] = {"up": int(p.get("upvotes") or 0), "st": int(p.get("githubStars") or 0)}
            items.append({
                "id": key,
                "title": strip_html(p.get("title") or row.get("title") or ""),
                "url": f"https://arxiv.org/abs/{aid}",
                "hf": f"https://huggingface.co/papers/{aid}",
                "date": parse_date(p.get("publishedAt") or row.get("publishedAt")) or now,
                "text": clip(strip_html(p.get("summary") or row.get("summary") or ""), TEXT_CHARS),
                "mentions": [],
            })
    if not ok:
        raise RuntimeError("no daily_papers response")
    return items, signals


def read_hn(src, now):
    """Stories with front-page-level points since the last run, plus points on stories that link to arXiv."""
    since = int((now - timedelta(days=src.get("days", 5))).timestamp())
    q = urllib.parse.urlencode({"tags": "story", "hitsPerPage": 300,
                                "numericFilters": f"created_at_i>{since},points>={src.get('min_points', 100)}"})
    data = json.loads(fetch("https://hn.algolia.com/api/v1/search_by_date?" + q))
    items, signals = [], {}
    for h in data.get("hits", []):
        title = h.get("title") or ""
        url = h.get("url") or f"https://news.ycombinator.com/item?id={h.get('objectID')}"
        if title:
            items.append({"id": item_key(url), "title": title, "url": url,
                          "date": parse_date(h.get("created_at")) or now, "text": "", "mentions": []})
            signals[item_key(url)] = {"hn": int(h.get("points") or 0)}
    try:
        q = urllib.parse.urlencode({
            "query": "arxiv.org", "tags": "story",
            "numericFilters": f"created_at_i>{since},points>3", "hitsPerPage": 100})
        for h in json.loads(fetch("https://hn.algolia.com/api/v1/search_by_date?" + q)).get("hits", []):
            for aid in arxiv_ids(h.get("url") or ""):
                s = signals.setdefault("arxiv:" + aid, {})
                s["hn"] = max(s.get("hn", 0), int(h.get("points") or 0))
    except Exception:
        pass   # signals are a bonus; never fail the source over them
    return items, signals


def read_github(src, now):
    """New repositories on AI topics that are already gathering stars (GitHub search API)."""
    headers = {"Accept": "application/vnd.github+json"}
    if os.environ.get("GITHUB_TOKEN"):   # optional: lifts the search limit from 10 to 30 calls a minute
        headers["Authorization"] = "Bearer " + os.environ["GITHUB_TOKEN"]
    since = (now - timedelta(days=src.get("days", 10))).strftime("%Y-%m-%d")
    items, signals, ok = {}, {}, 0
    for topic in src["topics"]:
        q = urllib.parse.urlencode({
            "q": f"topic:{topic} created:>={since} stars:>={src.get('min_stars', 100)}",
            "sort": "stars", "order": "desc", "per_page": src.get("per_topic", 30)})
        try:
            data = json.loads(fetch("https://api.github.com/search/repositories?" + q, headers=headers))
        except Exception:
            continue
        ok += 1
        for r in data.get("items", []):
            key = item_key(r["html_url"])
            signals[key] = {"st": int(r.get("stargazers_count") or 0)}
            items[key] = {
                "id": key,
                "title": r["full_name"] + (": " + clip(r["description"], 140) if r.get("description") else ""),
                "url": r["html_url"],
                "date": parse_date(r.get("created_at")) or now,
                "text": clip(" ".join([r.get("description") or "", "Topics:", *r.get("topics", [])]), TEXT_CHARS),
                "mentions": [],
                "img": "https://opengraph.githubassets.com/1/" + r["full_name"],   # GitHub's own preview card
            }
    if not ok:
        raise RuntimeError("no GitHub search response")
    return list(items.values()), signals


def read_openalex(src, now):
    """Published articles from OpenAlex: one journal ("issn"), or every core journal in AI subfields."""
    flt = {"type": "article", "from_publication_date": (now - timedelta(days=src.get("days", 14))).strftime("%Y-%m-%d")}
    if src.get("issn"):
        flt["primary_location.source.issn"] = src["issn"]
    else:
        flt["primary_location.source.is_core"] = "true"
        flt["topics.subfield.id"] = "|".join(str(s) for s in src.get("subfields", openalex.AI_SUBFIELDS))
    items, signals = [], {}
    for w in openalex.works(flt, max_results=src.get("max_results", 1000)):
        p = openalex.paper(w)
        if not p["title"] or not p["url"]:
            continue
        signals[p["id"]] = {"cit": p["cit"]}
        items.append({"id": p["id"], "title": p["title"], "url": p["url"], "date": p["date"] or now,
                      "text": clip(p["abstract"], TEXT_CHARS), "mentions": [],
                      **({"venue": p["venue"]} if not src.get("issn") else {})})
    return items, signals


READERS = {"openalex": read_openalex, "rss": read_rss, "arxiv": read_arxiv, "hf_papers": read_hf, "hn": read_hn, "github": read_github}
