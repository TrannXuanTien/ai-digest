#!/usr/bin/env python3
"""AI reading digest (Monday and Thursday): fetch, embed, rank, publish a static site.

  python build.py              run the whole pipeline (needs FPT_API_KEY for ranking)
  python build.py --selftest   check the FPT endpoint, model names and key
  python build.py --page-only  rebuild docs/ from the saved state: no fetching, no embeddings, no LLM

Stages: fetch (RSS, OpenAlex, HN, GitHub) -> merge community signals -> embed new items and
score them against each area -> keep the best per source -> ask the LLM for a significance
score once per item -> fast-cited and High impact papers (OpenAlex) -> write docs/.
"""
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from digest import cited, landmarks, page, rank, store
from digest.fpt import FPT, FPTError, selftest
from digest.sources import READERS
from digest.util import clip

MAX_AGE_DAYS = 10     # ignore items published longer ago than this when first seen
KEEP_DAYS = 14        # drop items from the state after this long
LLM_MAX = 60          # items sent to the LLM per run (two runs a week)
LLM_BATCH = 12        # items per LLM call (smaller batches keep a 70B model reliable)
LLM_AGE_DAYS = 7      # only score items newer than this
SNIPPET_KEEP = 700    # abstract characters kept until the LLM has seen the item
SNIPPET_FINAL = 280   # characters kept afterwards
MIN_REL = 60          # default minimum relevance to keep an item: the page's bar to show it
SEEN_DAYS = 12        # remember rejected ids this long so they are not embedded again (> MAX_AGE_DAYS)
ARCHIVE_DAYS = 365    # same, for sources with "dated": "seen" (their feeds keep old papers for months)
LANDMARK_REFRESH_DAYS = 6.5   # weekly (every Monday); half a day of slack for a late scheduled run
STATE_VERSION = 2   # 2: fixed relevance scale and OpenAlex High impact; older scores do not compare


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
    sources = [s for s in load_json(root / "feeds.json")["sources"] if s.get("enabled", True)]
    areas = load_json(root / "areas.json")["areas"]
    area_names = {a["id"]: a["name"] for a in areas}
    state_path = root / "data" / "state.json"
    state = store.load(state_path)
    items = state["items"]
    seen = state.setdefault("seen", {})     # id -> day first seen, for items we looked at but did not keep
    archive = state.setdefault("archive", {})   # id -> day first seen, for "dated": "seen" sources
    marks = state.setdefault("landmarks", {})
    if state.get("v", 1) < STATE_VERSION:   # start the pool again; feeds still list the recent items
        items.clear()
        seen.clear()
        for k in [k for k, m in marks.items() if m.get("via") == "cited"]:
            del marks[k]
        for k in ("landmarks_at", "landmark_areas"):
            state.pop(k, None)
        state["v"] = STATE_VERSION
    today = now.strftime("%Y-%m-%d")
    flags, failed = {}, []
    cache = {}

    def area_vecs():   # embedded at most once per run
        if "v" not in cache:
            cache["v"] = rank.area_vectors(fpt, areas)
        return cache["v"]

    def score(texts):   # one 0-100 score per area for each text; keyword match if embeddings fail
        if fpt and not flags.get("relevance"):
            try:
                avecs = area_vecs()
                vecs = fpt.embed([clip(t, 1800) for t in texts], "passage")
                return [rank.area_relevance([rank.dot(rank.normalize(v), av) for av in avecs], areas) for v in vecs]
            except FPTError as e:
                log(f"  embeddings unavailable, using keyword fallback: {e}")
        flags["relevance"] = "keyword fallback"
        return [rank.keyword_relevance(areas, t) for t in texts]

    # ---- 1. fetch ----
    fetched, signals, mentions, ok_sources = [], {}, {}, 0
    listed = set()   # ids that HF lists: kept even past a source's keep_top
    for src in sources:
        try:
            got, sg = READERS[src["reader"]](src, now)
        except Exception as e:   # one broken source must not stop the rest
            failed.append(src["name"])
            log(f"  FAILED {src['name']}: {type(e).__name__}: {e}")
            continue
        ok_sources += 1
        merge_signals(signals, sg)
        if src["reader"] == "hf_papers":   # other signals count towards hot, but obey keep_top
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

    # ---- 3. relevance: embed each new item, score it against every area ----
    rel_all = score([f"{it['title']}. {it['text']}" for it in new]) if new else []
    for it, rel in zip(new, rel_all):
        it["rel"] = rel
        it["maxrel"] = max(rel.values()) if rel else 0

    # ---- 4. keep: curated by source (top-N, minimum relevance); HF/HN-listed papers always stay ----
    keep = set()
    by_src = {}
    for it in new:
        for s in it["srcs"]:
            by_src.setdefault(s["id"], (s, []))[1].append(it)
    for s, its in by_src.values():
        pool = sorted((i for i in its if i["maxrel"] >= s.get("min_rel", MIN_REL)),
                      key=lambda i: i["maxrel"], reverse=True)
        keep.update(i["id"] for i in pool[: s.get("keep_top") or len(pool)])
    keep.update(i["id"] for i in new if i["id"] in listed)
    for it in new:
        if it["id"] not in keep:
            continue
        s = it["srcs"][0]
        items[it["id"]] = {
            "id": it["id"], "t": it["title"], "u": it["url"], "s": s["id"], "k": s["type"],
            "d": it["date"].isoformat(), "f": now.isoformat(), "sn": clip(it["text"], SNIPPET_KEEP),
            "rel": it["rel"], "sig": None, "why": "", "must": False, "sg": {}, "tries": 0,
            **({"hf": it["hf"]} if it.get("hf") else {}),
            **({"cats": it["cats"]} if it.get("cats") else {}),
            **({"cm": it["comment"]} if it.get("comment") else {}),
            **({"v": it["venue"]} if it.get("venue") else {}),
            **({"img": it["img"]} if it.get("img") else {}),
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

    # ---- 5. community signals -> hot (for every stored item, so late risers surface) ----
    for k, it in items.items():
        sg = it.setdefault("sg", {})
        for f, v in signals.get(k, {}).items():
            sg[f] = max(sg.get(f, 0), v)
        if k in mentions:
            sg["men"] = sorted(set(sg.get("men", [])) | mentions[k])
        it["hot"] = rank.is_hot(sg)

    # ---- 6. LLM significance: once per item, most promising first ----
    cands = [it for it in items.values()
             if it["sig"] is None and it.get("tries", 0) < 3 and age_days(it["d"], now) <= LLM_AGE_DAYS]
    cands.sort(key=lambda i: (i["hot"], max(i["rel"].values(), default=0)), reverse=True)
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

    # ---- 7. fast-cited papers (every run); high impact: most-cited recent papers per area (weekly)
    #         + every hot MUST READ, never removed ----
    fast = state.setdefault("cited", {})
    try:
        cited.refresh(fast, now, score, log)
    except Exception as e:   # keep yesterday's list
        log(f"  fast-cited search failed: {type(e).__name__}: {e}")
    last = state.get("landmarks_at")
    fits = landmark_fits(fpt, areas, area_vecs) if fpt else None
    searched = state.setdefault("landmark_areas", sorted({a for m in marks.values() for a in m["areas"]}))
    if not last or age_days(last, now) >= LANDMARK_REFRESH_DAYS:
        todo = areas
    else:   # an area added, or whose searches failed, since the last refresh is searched now
        todo = [a for a in areas if a.get("landmarks") and a["id"] not in searched]
    done = landmarks.refresh(marks, todo, now, fits, log) if todo else set()
    if done:
        if todo is areas:
            state["landmarks_at"] = now.isoformat()
        # an area whose searches failed is tried again tomorrow, not next week
        searched[:] = sorted((set(searched) | done) - ({a["id"] for a in todo} - done))
    landmarks.promote(marks, items, today)

    # ---- 8. tidy, save, publish ----
    active = {s["id"] for s in sources}   # items of a source that was switched off leave the page
    for k in [k for k, it in items.items() if it["s"] not in active]:
        del items[k]
    for k in [k for k, it in items.items() if age_days(it["d"], now) > KEEP_DAYS]:
        del items[k]
    for it in items.values():
        if it["sig"] is None and age_days(it["d"], now) > LLM_AGE_DAYS:
            it["sn"] = clip(it["sn"], SNIPPET_FINAL)
    state["updated"] = now.isoformat()
    store.save(state_path, state)
    page.write(root / "docs", items, marks, fast, sources, areas, flags, now)
    return {"items": len(items), "new": len(new), "scored": scored, "failed": failed, "flags": flags}


def page_only(root):
    """Writes the page from data/state.json and the current web files, for UI changes and previews."""
    root = Path(root)
    state = store.load(root / "data" / "state.json")
    sources = [s for s in load_json(root / "feeds.json")["sources"] if s.get("enabled", True)]
    areas = load_json(root / "areas.json")["areas"]
    now = datetime.fromisoformat(state["updated"]) if state.get("updated") else datetime.now(timezone.utc)
    pool = page.write(root / "docs", state["items"], state.get("landmarks", {}), state.get("cited", {}),
                      sources, areas, {}, now)
    return pool


def main():
    if "--page-only" in sys.argv:
        pool = page_only(Path(__file__).parent)
        print(f"Page rebuilt from saved state ({pool['generated'][:16]}): {len(pool['items'])} items.")
        return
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
