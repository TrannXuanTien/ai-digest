#!/usr/bin/env python3
"""Daily AI reading digest: fetch, embed, rank, publish a static site.

  python build.py              run the whole pipeline (needs FPT_API_KEY for ranking)
  python build.py --selftest   check the FPT endpoint, model names and key

Stages: fetch (arXiv date window, HF papers, HN, RSS) -> merge community signals ->
embed new items and score them against each AI area -> keep the best per source ->
ask the LLM for a significance score once per item -> write docs/ for Cloudflare Pages.
"""
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from digest import landmarks, page, rank, store
from digest.fpt import FPT, FPTError, selftest
from digest.sources import READERS
from digest.util import clip

MAX_AGE_DAYS = 10     # ignore items published longer ago than this when first seen
KEEP_DAYS = 14        # drop items from the state after this long
LLM_MAX = 60          # items sent to the LLM per run
LLM_BATCH = 12        # items per LLM call (smaller batches keep a 70B model reliable)
LLM_AGE_DAYS = 7      # only score items newer than this
SNIPPET_KEEP = 700    # abstract characters kept until the LLM has seen the item
SNIPPET_FINAL = 280   # characters kept afterwards
SEEN_DAYS = 4         # remember rejected ids this long so they are not embedded again
ARCHIVE_DAYS = 365    # same, for sources with "dated": "seen" (their feeds keep old papers for months)
LANDMARK_REFRESH_DAYS = 7   # how often the most-cited papers per area are searched again


def load_json(p):
    return json.loads(Path(p).read_text(encoding="utf-8"))


def age_days(iso, now):
    return (now - datetime.fromisoformat(iso)).total_seconds() / 86400


def merge_signals(into, new):
    for k, s in new.items():
        cur = into.setdefault(k, {})
        for f, v in s.items():
            cur[f] = max(cur.get(f, 0), v)


def landmark_fits(fpt, areas, area_vecs):
    """A found paper belongs to an area only if that area is one of its two closest by meaning."""
    def fits(found):
        try:
            avecs = area_vecs()
            vecs = fpt.embed([clip(f"{p['title']}. {p.get('abstract') or ''}", 1800) for _, p in found], "passage")
        except FPTError:
            return [True] * len(found)
        ids = [a["id"] for a in areas]
        out = []
        for (area, _), v in zip(found, vecs):
            cos = [rank.dot(rank.normalize(v), av) for av in avecs]
            out.append(ids.index(area) in sorted(range(len(ids)), key=cos.__getitem__, reverse=True)[:2])
        return out
    return fits


def run(root, now, fpt, log=print):
    root = Path(root)
    sources = load_json(root / "feeds.json")["sources"]
    areas = load_json(root / "areas.json")["areas"]
    area_names = {a["id"]: a["name"] for a in areas}
    state_path = root / "data" / "state.json"
    state = store.load(state_path)
    items = state["items"]
    seen = state.setdefault("seen", {})     # id -> day first seen, for items we looked at but did not keep
    archive = state.setdefault("archive", {})   # id -> day first seen, for "dated": "seen" sources
    today = now.strftime("%Y-%m-%d")
    flags, failed = {}, []
    cache = {}

    def area_vecs():   # embedded at most once per run
        if "v" not in cache:
            cache["v"] = rank.area_vectors(fpt, areas)
        return cache["v"]

    # ---- 1. fetch ----
    fetched, signals, mentions, ok_sources = [], {}, {}, 0
    listed = set()   # ids that HF/HN list: kept even past a source's keep_top
    for src in sources:
        try:
            got, sg = READERS[src["reader"]](src, now)
        except Exception as e:   # one broken source must not stop the rest
            failed.append(src["name"])
            log(f"  FAILED {src['name']}: {type(e).__name__}: {e}")
            continue
        ok_sources += 1
        merge_signals(signals, sg)
        if src["reader"] != "github":   # stars still count towards hotness, but repos obey keep_top
            listed.update(sg)
        for it in got:
            it["src"] = src
            if src.get("dated") == "seen":   # feed has no dates, or lists papers weeks after publication
                it["date"] = now
            fetched.append(it)
            if src.get("mentions"):
                for aid in it.get("mentions", []):
                    mentions.setdefault("arxiv:" + aid, set()).add(src["id"])
        log(f"  {src['name']}: {len(got)} fetched")
    if not ok_sources:
        raise SystemExit("every source failed; nothing to publish")

    # ---- 2. new items only (de-duplicated across sources) ----
    new = {}
    for it in fetched:
        k = it["id"]
        if k in items or k in seen or k in archive or not it["title"]:
            continue
        if (now - it["date"]).total_seconds() / 86400 > MAX_AGE_DAYS:
            continue
        if k in new:
            new[k].setdefault("hf", it.get("hf"))
            new[k]["srcs"].append(it["src"])
            continue
        it["srcs"] = [it["src"]]
        new[k] = it
    new = list(new.values())

    # ---- 3. relevance: embed each new item, rank against every area ----
    rel_all = None
    if new and fpt:
        try:
            avecs = area_vecs()
            vecs = fpt.embed([clip(f"{it['title']}. {it['text']}", 1800) for it in new], "passage")
            cos = [[rank.dot(rank.normalize(v), av) for av in avecs] for v in vecs]
            per_area = [rank.percentile_ranks([row[j] for row in cos]) for j in range(len(areas))]
            rel_all = [{a["id"]: per_area[j][i] for j, a in enumerate(areas)} for i in range(len(new))]
        except FPTError as e:
            log(f"  embeddings unavailable, using keyword fallback: {e}")
    if new and rel_all is None:
        flags["relevance"] = "keyword fallback"
        rel_all = [rank.keyword_relevance(areas, f"{it['title']} {it['text']}") for it in new]
    for it, rel in zip(new, rel_all or []):
        it["rel"] = rel
        it["maxrel"] = max(rel.values()) if rel else 0

    # ---- 4. keep: curated by source (top-N, minimum relevance); HF/HN-listed papers always stay ----
    keep = set()
    by_src = {}
    for it in new:
        for s in it["srcs"]:
            by_src.setdefault(s["id"], (s, []))[1].append(it)
    for s, its in by_src.values():
        pool = sorted((i for i in its if i["maxrel"] >= s.get("min_rel", 0)),
                      key=lambda i: i["maxrel"], reverse=True)
        keep.update(i["id"] for i in pool[: s.get("keep_top") or len(pool)])
    keep.update(i["id"] for i in new if i["id"] in listed)
    for it in new:
        if it["id"] not in keep:
            continue
        s = it["srcs"][0]
        items[it["id"]] = {
            "id": it["id"], "t": it["title"], "u": it["url"], "s": s["id"], "k": s["type"],
            "d": it["date"].isoformat(), "sn": clip(it["text"], SNIPPET_KEEP),
            "rel": it["rel"], "sig": None, "why": "", "must": False, "sg": {}, "tries": 0,
            **({"hf": it["hf"]} if it.get("hf") else {}),
            **({"cats": it["cats"]} if it.get("cats") else {}),
            **({"cm": it["comment"]} if it.get("comment") else {}),
        }
    for it in new:
        seen[it["id"]] = today
        if any(s.get("dated") == "seen" for s in it["srcs"]):
            archive[it["id"]] = today
    for memo, days in ((seen, SEEN_DAYS), (archive, ARCHIVE_DAYS)):
        cutoff = (now - timedelta(days=days)).strftime("%Y-%m-%d")
        for k in [k for k, day in memo.items() if day < cutoff]:
            del memo[k]
    log(f"  new: {len(new)} fetched, {len(keep)} kept")

    # ---- 5. community signals -> hotness (for every stored item, so late risers surface) ----
    for k, it in items.items():
        sg = it.setdefault("sg", {})
        for f, v in signals.get(k, {}).items():
            sg[f] = max(sg.get(f, 0), v)
        if k in mentions:
            sg["men"] = sorted(set(sg.get("men", [])) | mentions[k])
        it["hot"] = rank.hotness(sg)

    # ---- 6. LLM significance: once per item, most promising first ----
    cands = [it for it in items.values()
             if it["sig"] is None and it.get("tries", 0) < 3 and age_days(it["d"], now) <= LLM_AGE_DAYS]
    cands.sort(key=lambda i: 0.6 * max(i["rel"].values(), default=0) + 0.4 * i["hot"], reverse=True)
    cands = cands[:LLM_MAX]
    scored = 0
    if cands and not fpt:
        flags["significance"] = "off (no API key)"
    elif cands:
        for i in range(0, len(cands), LLM_BATCH):
            batch = cands[i:i + LLM_BATCH]
            try:
                res = rank.llm_score(fpt, batch, area_names)
            except FPTError as e:
                log(f"  LLM batch failed: {e}")
                res = {}
            for it in batch:
                r = res.get(it["id"])
                if r:
                    it.update(r)
                    it["sn"] = clip(it["sn"], SNIPPET_FINAL)
                    scored += 1
                else:
                    it["tries"] = it.get("tries", 0) + 1
        if cands and not scored:
            flags["significance"] = "unavailable today"
    log(f"  LLM scored {scored}/{len(cands)}")

    # ---- 7. high impact: most-cited recent papers per area (weekly) + every MUST READ; never removed ----
    marks = state.setdefault("landmarks", {})
    last = state.get("landmarks_at")
    fits = landmark_fits(fpt, areas, area_vecs) if fpt else None
    searched = state.setdefault("landmark_areas", sorted({a for m in marks.values() for a in m["areas"]}))
    if not last or age_days(last, now) >= LANDMARK_REFRESH_DAYS:
        todo = areas
    else:   # an area added since the last refresh gets its papers now, not next week
        todo = [a for a in areas if a.get("landmarks") and a["id"] not in searched]
    if todo and landmarks.refresh(marks, todo, now, fits, log):
        if todo is areas:
            state["landmarks_at"] = now.isoformat()
        searched[:] = sorted(set(searched) | {a["id"] for a in todo})
    landmarks.promote(marks, items, today)

    # ---- 8. tidy, save, publish ----
    for k in [k for k, it in items.items() if age_days(it["d"], now) > KEEP_DAYS]:
        del items[k]
    for it in items.values():
        if it["sig"] is None and age_days(it["d"], now) > LLM_AGE_DAYS:
            it["sn"] = clip(it["sn"], SNIPPET_FINAL)
    state["updated"] = now.isoformat()
    store.save(state_path, state)
    page.write(root / "docs", items, marks, sources, areas, flags, now)
    return {"items": len(items), "new": len(new), "scored": scored, "failed": failed, "flags": flags}


def main():
    fpt = FPT.from_env()
    if "--selftest" in sys.argv:
        if not fpt:
            sys.exit("Set FPT_API_KEY first (see README).")
        sys.exit(0 if selftest(fpt) else 1)
    if not fpt:
        print("FPT_API_KEY not set: running with keyword relevance and no LLM scores.", file=sys.stderr)
    res = run(Path(__file__).parent, datetime.now(timezone.utc), fpt)
    print(f"Done: {res['items']} items in pool, {res['new']} new, {res['scored']} newly scored.")
    for f in res["failed"]:
        print("  source failed:", f, file=sys.stderr)


if __name__ == "__main__":
    main()
