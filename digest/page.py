"""Writes the static site: index.html (data inlined), app.js, and privacy headers."""
import json
import shutil
from datetime import datetime, timezone
from pathlib import Path

from .openalex import venue
from .util import clip

WEB = Path(__file__).parent / "web"
POOL_DAYS = 10
TYPE_LABELS = [
    ("research", "Research papers"),
    ("blog", "AI blogs"),
    ("newsletter", "Newsletters"),
    ("magazine", "News & magazines"),
    ("community", "Community"),
    ("repo", "Repositories"),
]


def build_pool(items, marks, cited, sources, areas, flags, now):
    rows = []
    for it in items.values():
        d = datetime.fromisoformat(it["d"])
        if (now - d).total_seconds() > POOL_DAYS * 86400:
            continue
        row = {"id": it["id"], "t": it["t"], "u": it["u"], "s": it["s"], "k": it["k"], "d": it["d"],
               "sn": clip(it.get("sn", ""), 280), "rel": it["rel"], "sig": it.get("sig"),
               "why": it.get("why", ""), "must": bool(it.get("must")), "hot": bool(it.get("hot")),
               "sg": it.get("sg", {}), "f": it.get("f") or it["d"]}
        for f in ("hf", "cats", "cm", "img"):
            if it.get(f):
                row[f] = it[f]
        if it.get("v"):
            row["v"] = venue(it["v"])   # also cleans names saved before venue() existed
        rows.append(row)
    rows.sort(key=lambda r: r["d"], reverse=True)
    used_types = {s["type"] for s in sources}
    return {
        "generated": now.isoformat(),
        "flags": flags,
        "areas": [{"id": a["id"], "name": a["name"], "group": a.get("group", "topic")} for a in areas],
        "types": [{"id": i, "label": l} for i, l in TYPE_LABELS if i in used_types],
        "sources": [{"id": s["id"], "name": s["name"], "type": s["type"]} for s in sources],
        "items": rows,
        "landmarks": [{k: m[k] for k in ("id", "t", "u", "y", "v", "cit", "areas", "sn", "via", "why", "s", "sig", "added")
                       if m.get(k) not in (None, "")} for m in marks.values()],
        "cited": sorted(({k: venue(c[k]) if k == "v" else c[k] for k in ("id", "t", "u", "v", "y", "d", "sn", "rel", "cit")
                          if c.get(k) not in (None, "")} for c in cited.values()), key=lambda c: -c.get("cit", 0)),
    }


def inline_json(obj):
    s = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
    return s.replace("</", "<\\/").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")


def write(docs, items, marks, cited, sources, areas, flags, now):
    docs = Path(docs)
    docs.mkdir(parents=True, exist_ok=True)
    pool = build_pool(items, marks, cited, sources, areas, flags, now)
    html = (WEB / "index.template.html").read_text(encoding="utf-8")
    html = html.replace("__POOL_JSON__", inline_json(pool))
    (docs / "index.html").write_text(html, encoding="utf-8")
    shutil.copy(WEB / "app.js", docs / "app.js")
    shutil.copytree(WEB / "fonts", docs / "fonts", dirs_exist_ok=True)   # self-hosted: the page loads nothing from outside
    # keep the site out of search engines and stop it leaking referrers
    (docs / "_headers").write_text(
        "/*\n  X-Robots-Tag: noindex, nofollow\n  X-Content-Type-Options: nosniff\n"
        "  Referrer-Policy: no-referrer\n", encoding="utf-8")
    (docs / "robots.txt").write_text("User-agent: *\nDisallow: /\n", encoding="utf-8")
    return pool
