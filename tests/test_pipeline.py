#!/usr/bin/env python3
"""Offline end-to-end test: fake feeds + a fake FPT server on localhost. Run: python tests/test_pipeline.py"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import urllib.error
import urllib.parse
import zlib
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["NO_PROXY"] = os.environ["no_proxy"] = "127.0.0.1,localhost"

import build                      # noqa: E402
from digest import openalex, rank, sources  # noqa: E402
from digest.fpt import FPT, FPTError, selftest  # noqa: E402

NOW = datetime(2026, 11, 5, 3, 0, tzinfo=timezone.utc)
AREAS = json.loads((ROOT / "areas.json").read_text())["areas"]

# ---------------------------------------------------------------- fake FPT server
GROUPS = [["retrieval", "rerank", "augmented", "rag"], ["agent", "tool", "multi-agent"],
          ["reinforcement", "reward", "grpo"], ["fine-tuning", "lora", "instruction"],
          ["benchmark", "evaluation", "hallucination"], ["image", "vision", "video"],
          ["language model", "llm", "reasoning"], ["production", "serving", "latency"],
          ["safety", "jailbreak", "interpretab"]]


def fake_vec(text):
    t = text.lower()
    v = [float(sum(t.count(w) for w in g)) for g in GROUPS]
    v += [((zlib.crc32(f"{t}{d}".encode()) % 1000) / 1000) * 0.02 for d in range(8)]
    return v


class Fake(BaseHTTPRequestHandler):
    stats = {"embed_inputs": 0, "bad_prefix": 0, "bad_auth": 0, "chat_calls": 0, "query_inputs": 0}

    def log_message(self, *a):
        pass

    def reply(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        s = Fake.stats
        if self.headers.get("Authorization") != "Bearer testkey":
            s["bad_auth"] += 1
            return self.reply(401, {"error": "bad key"})
        if self.path == "/v1/embeddings":
            rows = []
            for i, text in enumerate(body["input"]):
                if text.startswith("query: "):
                    s["query_inputs"] += 1
                elif not text.startswith("passage: "):
                    s["bad_prefix"] += 1
                s["embed_inputs"] += 1
                rows.append({"index": i, "embedding": fake_vec(text)})
            return self.reply(200, {"data": rows})
        if self.path == "/v1/chat/completions":
            s["chat_calls"] += 1
            if s["chat_calls"] == 2:   # one garbage reply to prove the pipeline survives it
                return self.reply(200, {"choices": [{"message": {"content": "Sorry, I cannot help with that."}}]})
            user = body["messages"][1]["content"]
            res = []
            for iid, block in re.findall(r'<item id="(i\d+)">(.*?)</item>', user, re.S):
                st = int(re.search(r"GitHub stars=(\d+)", block).group(1))
                res.append({"id": iid, "sig": 9 if st >= 1000 else 14 if "Evil" in block else 4,
                            "must": st >= 1000, "why": "Because reasons."})
            text = "Here you go:\n```json\n" + json.dumps({"results": res}) + "\n```"
            return self.reply(200, {"choices": [{"message": {"content": text}}]})
        self.reply(404, {"error": "no such path"})


def start_server():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


# ---------------------------------------------------------------- fake internet
TYPES = ["agents", "reinforcement", "rag", "finetune", "eval", "vision", "llm", "aieng", "other", "other"]
TITLES = {
    "agents": "Multi-agent tool use: agents that call tools to solve task {n}",
    "reinforcement": "GRPO reinforcement learning with verifiable reward for task {n}",
    "rag": "Improving retrieval-augmented generation with learned reranking {n}",
    "finetune": "LoRA fine-tuning and instruction tuning recipe {n}",
    "eval": "A benchmark and evaluation of hallucination, study {n}",
    "vision": "Image and video vision models, study {n}",
    "llm": "Reasoning in a large language model, study {n}",
    "aieng": "Production serving and latency of LLM apps {n}",
    "other": "Protein folding with graph networks {n}",
}


def arxiv_xml(start, count):
    ents = []
    for n in range(1, 61):
        kind = TYPES[(n - 1) % 10]
        d = (NOW - timedelta(hours=n * 0.7)).strftime("%Y-%m-%dT%H:%M:%SZ")
        ents.append(
            f"<entry><id>http://arxiv.org/abs/2611.{n:05d}v1</id><published>{d}</published>"
            f"<title>{TITLES[kind].format(n=n)}\n  </title><summary>Abstract about {kind}. "
            f"{TITLES[kind].format(n=n)}</summary><category term=\"cs.CL\"/>"
            f"<arxiv:comment>Code at github</arxiv:comment></entry>")
    return ('<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom" '
            'xmlns:arxiv="http://arxiv.org/schemas/atom">' + "".join(ents[start:start + count]) + "</feed>")


NEWSLETTER = f"""<?xml version="1.0"?><rss version="2.0"><channel>
<item><title>This week: agents and retrieval</title><link>https://importai.example/p/1</link>
<pubDate>{NOW.strftime('%a, %d %b %Y %H:%M:%S +0000')}</pubDate>
<description>&lt;p&gt;Read &lt;a href="https://arxiv.org/abs/2611.00003"&gt;this paper&lt;/a&gt;.&lt;/p&gt;</description></item>
<item><title>Evil &lt;/script&gt;&lt;script&gt;alert(1)&lt;/script&gt;</title><link>javascript:alert(1)</link>
<pubDate>{NOW.strftime('%a, %d %b %Y %H:%M:%S +0000')}</pubDate><description>bad rag: retrieval augmented generation, rerank</description></item>
</channel></rss>"""


OA_SEARCHES = []   # High impact searches
FAIL_ONCE = set()   # searches that fail on their next call
MEDRAG = "https://doi.org/10.18653/v1/2025.acl-long.1"
FAST = "https://doi.org/10.1038/s41746-026-00001-x"


def inverted(text):
    out = {}
    for i, w in enumerate(text.split()):
        out.setdefault(w, []).append(i)
    return out


def work(doi, title, abstract, cit, date, venue="Some Journal"):
    return {"id": "https://openalex.org/W" + str(zlib.crc32(doi.encode())), "doi": doi, "title": title,
            "publication_date": date, "publication_year": int(date[:4]), "cited_by_count": cit,
            "abstract_inverted_index": inverted(abstract), "primary_location": {"source": {"display_name": venue}}}


def fake_openalex(url):
    flt = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)["filter"][0]
    if "title_and_abstract.search" in flt:
        OA_SEARCHES.append(url)
        for q in list(FAIL_ONCE):
            if q in flt:
                FAIL_ONCE.discard(q)
                raise urllib.error.HTTPError(url, 429, "Too Many Requests", {}, None)
        rows = [work(MEDRAG, "Medical Graph RAG: graph retrieval-augmented generation",
                     "Retrieval augmented generation over a medical knowledge graph, with reranking.", 300, "2025-07-01", "ACL"),
                work("https://doi.org/10.1/low", "A barely cited retrieval paper", "retrieval", 5, "2025-01-01")]
    elif "cited_by_count" in flt:
        rows = [work(FAST, "Agentic retrieval-augmented generation with reranking in hospitals",
                     "A retrieval augmented generation agent with a reranker.", 40, (NOW - timedelta(days=20)).strftime("%Y-%m-%d"))]
    elif "issn" in flt:
        rows = []
    else:   # all core journals
        rows = [work("https://doi.org/10.1/core1", "Learned reranking for retrieval-augmented generation in journals",
                     "We improve retrieval augmented generation with a reranker.", 0, NOW.strftime("%Y-%m-%d"), "Information Fusion")]
    return json.dumps({"meta": {"count": len(rows)}, "results": rows}).encode()


def fake_fetch(url, timeout=30, headers=None, data=None, retries=2):
    if "api.openalex.org/works" in url:
        return fake_openalex(url)
    if "export.arxiv.org" in url:
        q = dict(p.split("=") for p in url.split("?", 1)[1].split("&"))
        return arxiv_xml(int(q["start"]), int(q["max_results"])).encode()
    if "daily_papers?date=" in url:
        if url.endswith(NOW.strftime("%Y-%m-%d")):
            d = (NOW - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
            return json.dumps([
                {"paper": {"id": "2611.00003", "title": "HF copy", "summary": "x", "upvotes": 150,
                           "githubStars": 1200, "publishedAt": d}},
                {"paper": {"id": "2611.99999", "title": "Agentic retrieval only on HF",
                           "summary": "retrieval agent", "upvotes": 12, "publishedAt": d}}]).encode()
        raise urllib.error.HTTPError(url, 500, "boom", {}, None)   # other days fail: must be tolerated
    if "hn.algolia.com/api/v1/search_by_date" in url and "query=arxiv.org" in url:
        return json.dumps({"hits": [{"url": "https://arxiv.org/abs/2611.00005v2", "points": 200}]}).encode()
    if "hn.algolia.com/api/v1/search_by_date" in url:   # big stories since the last run
        assert "points%3E%3D100" in url and "created_at_i%3E" in url, url
        return json.dumps({"hits": [{"title": "Show HN: RAG toolkit, retrieval augmented generation with a reranker",
                                     "url": "https://example.com/hn1", "points": 550,
                                     "created_at": NOW.isoformat()}]}).encode()
    if "jack-clark.net/feed" in url:
        return NEWSLETTER.encode()
    if "jmlr.org" in url:   # no dates in this feed
        return ('<?xml version="1.0"?><rss version="2.0"><channel><item><title>A retrieval-augmented '
                'generation theory</title><link>https://jmlr.org/papers/v27/1.html</link>'
                '<description>retrieval augmented rag</description></item></channel></rss>').encode()
    if "api.github.com/search/repositories" in url and "topic%3Allm+" in url:
        return json.dumps({"items": [{"full_name": "acme/rag-kit", "html_url": "https://github.com/acme/rag-kit",
                                      "description": "Retrieval augmented generation toolkit",
                                      "topics": ["rag", "llm"], "stargazers_count": 800,
                                      "created_at": NOW.isoformat()}]}).encode()
    raise urllib.error.HTTPError(url, 404, "not found", {}, None)


# ---------------------------------------------------------------- tests
def unit_tests():
    assert rank.relevance(0.70) == 0 and rank.relevance(0.95) == 100 and rank.relevance(0.84) == 60
    two = [{"id": "llm", "group": "topic"}, {"id": "energy", "group": "field"}]
    assert rank.area_relevance([0.85, 0.86], two)["energy"] > 60, "an AI paper counts for its field"
    assert rank.area_relevance([0.81, 0.86], two)["energy"] == 0, "a non-AI paper does not count for a field"
    assert not rank.is_hot({}) and not rank.is_hot({"st": 999, "hn": 499, "men": ["a"]})
    assert rank.is_hot({"st": 1000}) and rank.is_hot({"hn": 500}) and rank.is_hot({"men": ["a", "b"]})
    assert openalex.abstract({"b": [1], "a": [0], "c": [2, 3]}) == "a b c c" and openalex.abstract(None) == ""
    assert openalex.venue("Physical review. D/Physical review. D.") == "Physical review. D" and openalex.venue("A/B") == "A/B"
    import xml.etree.ElementTree as ET
    media = ET.fromstring('<item xmlns:media="http://search.yahoo.com/mrss/"><media:thumbnail url="https://x.org/t.jpg"/></item>')
    assert sources.feed_image(media, "") == "https://x.org/t.jpg"
    plain = ET.fromstring("<item/>")
    assert sources.feed_image(plain, '<img src="https://x.org/px.gif" width="1"><img src="https://x.org/a.png">') == "https://x.org/a.png", "skip pixels"
    assert sources.feed_image(plain, '<img src="http://x.org/a.png">') == "", "https only"
    rows = rank.parse_llm_json('noise ```json\n{"results":[{"id":"i1","sig":5}]}\n``` tail')
    assert rows[0]["id"] == "i1"
    rows = rank.parse_llm_json('<think>maybe {"results": []}?</think>{"results":[{"id":"i2","sig":5}]}')
    assert rows[0]["id"] == "i2", "reasoning before the answer is ignored"
    rows = rank.parse_llm_json('{"results":[{"id":"i1","sig":5,"why":"a "quoted" word"},{"id":"i2","sig":6,"why":"fine"}]}')
    assert [r["id"] for r in rows] == ["i2"], "one broken row does not lose the batch"
    for bad in ("no json here", '{"x":1}'):
        try:
            rank.parse_llm_json(bad)
            raise AssertionError("should fail")
        except ValueError:
            pass
    assert rank.keyword_relevance([{"id": "rag", "keywords": ["rag", "retrieval"]}], "On RAG today")["rag"] == 85
    assert rank.keyword_relevance([{"id": "rag", "keywords": ["rag"]}], "storage garage")["rag"] == 0
    print("unit tests OK")


def make_root():
    tmp = Path(tempfile.mkdtemp(prefix="digest_test_"))
    feeds = json.loads((ROOT / "feeds.json").read_text())
    for s in feeds["sources"]:
        s["enabled"] = True                         # exercise every reader, even ones switched off
    feeds["sources"][0]["page_size"] = 25          # exercise pagination (60 items -> 3 pages)
    feeds["sources"][0]["keep_top"] = 20
    (tmp / "feeds.json").write_text(json.dumps(feeds))
    shutil.copy(ROOT / "areas.json", tmp / "areas.json")
    return tmp


def pool_from(docs):
    html = (docs / "index.html").read_text(encoding="utf-8")
    m = re.search(r'<script id="pool" type="application/json">(.*?)</script>', html, re.S)
    assert m and "__POOL_JSON__" not in html
    return html, json.loads(m.group(1).replace("<\\/", "</"))


def main():
    unit_tests()
    srv = start_server()
    fpt = FPT("testkey", f"http://127.0.0.1:{srv.server_address[1]}", "Llama-3.3-70B-Instruct",
              "multilingual-e5-large")
    assert selftest(fpt), "selftest failed"
    for k in Fake.stats:
        Fake.stats[k] = 0

    # the fake embeddings spread similarities far wider than E5's narrow band: rescale to match
    with mock.patch("digest.sources.fetch", fake_fetch), mock.patch("digest.openalex.fetch", fake_fetch), \
            mock.patch("time.sleep"), mock.patch.multiple(rank, REL_LO=0.40, REL_HI=0.80, FIELD_GATE=0.40):
        # ---- run 1: everything works (one LLM batch is garbage) ----
        root = make_root()
        res = build.run(root, NOW, fpt, log=lambda *a: None)
        state = json.loads((root / "data" / "state.json").read_text())["items"]
        assert res["items"] == len(state) and res["items"] > 20, res
        assert len(res["failed"]) >= 10, "unreachable RSS feeds must be reported, not fatal"
        assert not res["flags"].get("relevance"), res["flags"]
        hot = state["arxiv:2611.00003"]
        assert hot["sg"]["up"] == 150 and hot["sg"]["st"] == 1200 and hot["sg"]["men"] == ["import-ai"], hot["sg"]
        assert hot["hot"] is True and hot["sig"] == 9 and hot["must"] is True, hot
        assert hot["f"] == NOW.isoformat(), "first-seen time drives the NEW marker"
        assert state["https://example.com/hn1"]["hot"] is True, "500+ HN points is hot"
        assert state["arxiv:2611.00005"]["sg"]["hn"] == 200 if "arxiv:2611.00005" in state else True
        assert "arxiv:2611.99999" in state, "HF-only paper must be added"
        assert state["arxiv:2611.99999"]["u"].startswith("https://arxiv.org/abs/"), "links go to the original site"
        rag = [v for v in state.values() if "retrieval-augmented" in v["t"]]
        assert rag and all(v["rel"]["rag"] >= 85 for v in rag), [v["rel"]["rag"] for v in rag]
        repo = state["https://github.com/acme/rag-kit"]
        assert repo["k"] == "repo" and repo["sg"]["st"] == 800 and repo["hot"] is False, "800 stars is not hot"
        core = state["https://doi.org/10.1/core1"]
        assert core["v"] == "Information Fusion" and core["k"] == "research" and "reranker" in core["sn"], core
        full = json.loads((root / "data" / "state.json").read_text())
        jmlr = state["https://jmlr.org/papers/v27/1.html"]
        assert jmlr["d"] == NOW.isoformat() and jmlr["id"] in full["archive"], "undated feed: dated when first seen"
        marks = full["landmarks"]
        med = marks[MEDRAG]
        assert med["cit"] == 300 and med["u"] == MEDRAG and med["v"] == "ACL" and "rag" in med["areas"] and len(med["areas"]) <= 2, med
        assert "https://doi.org/10.1/low" not in marks, "papers under the citation minimum are not high impact"
        assert marks["arxiv:2611.00003"]["via"] == "breakthrough", "a hot MUST READ becomes a permanent breakthrough"
        oa_calls = len(OA_SEARCHES)
        assert oa_calls == sum(len(a["landmarks"]) for a in AREAS)
        fast = full["cited"][FAST]
        assert fast["cit"] == 40 and fast["rel"]["rag"] >= 60 and "reranker" in fast["sn"], fast
        assert full["v"] == build.STATE_VERSION
        unscored = [v for v in state.values() if v["sig"] is None]
        assert unscored and all(v["tries"] == 1 for v in unscored[:1]), "garbage batch should leave retries"
        assert Fake.stats["bad_prefix"] == 0 and Fake.stats["bad_auth"] == 0, Fake.stats
        assert Fake.stats["query_inputs"] == sum(len(a["queries"]) for a in AREAS), Fake.stats   # embedded once per run
        print("run 1 OK:", res["items"], "items,", res["scored"], "scored, unscored:", len(unscored))

        # ---- run 2: same data, nothing new to embed; unscored items get their retry ----
        Fake.stats["embed_inputs"] = 0
        res2 = build.run(root, NOW + timedelta(minutes=5), fpt, log=lambda *a: None)
        assert res2["new"] == 0 and Fake.stats["embed_inputs"] == 0, (res2, Fake.stats)
        state2 = json.loads((root / "data" / "state.json").read_text())["items"]
        assert sum(v["sig"] is None for v in state2.values()) < len(unscored)
        evil = state2["javascript:alert(1)"]
        assert evil["sig"] == 10, evil          # the fake model said 14: must be clamped to 10
        assert evil["must"] is False, "must needs the model's own flag, not just a high score"
        assert len(OA_SEARCHES) == oa_calls, "landmarks are refreshed weekly, not on every run"
        print("run 2 OK: nothing re-embedded, retries scored")

        # ---- page output ----
        docs = root / "docs"
        html, pool = pool_from(docs)
        assert "</script><script>alert" not in html, "feed text must not break out of the data block"
        assert (docs / "_headers").exists() and "noindex" in (docs / "_headers").read_text()
        assert {t["id"] for t in pool["types"]} == {"research", "blog", "newsletter", "magazine", "community", "repo"}
        assert len(pool["areas"]) == len(AREAS) and pool["items"]
        assert {m["id"] for m in pool["landmarks"]} >= {MEDRAG, "arxiv:2611.00003"}
        assert [c["id"] for c in pool["cited"]] == [FAST]
        assert {a["group"] for a in pool["areas"]} == {"topic", "field"}
        print("page OK:", len(html) // 1024, "KB html")

        # ---- ranking logic in the browser code, run under node ----
        r = subprocess.run(["node", str(ROOT / "tests" / "test_app.js"), str(docs / "index.html")],
                           capture_output=True, text=True)
        print(r.stdout.strip())
        assert r.returncode == 0, r.stderr

        # ---- an area added after the refresh is searched at once, and only once ----
        areas_new = AREAS + [{"id": "newarea", "name": "New", "queries": ["retrieval augmented rag"],
                              "keywords": ["rag"], "landmarks": ["\"graph rag\""]}]
        (root / "areas.json").write_text(json.dumps({"areas": areas_new}))
        for minutes in (10, 15):
            build.run(root, NOW + timedelta(minutes=minutes), fpt, log=lambda *a: None)
        assert len(OA_SEARCHES) == oa_calls + 1, "only the new area is searched, and not again"
        (root / "areas.json").write_text(json.dumps({"areas": AREAS}))

        # ---- a week later one search fails: that area is tried again the next run, the rest wait ----
        FAIL_ONCE.add('"deepfake detection"')
        week = NOW + timedelta(days=8)
        build.run(root, week, fpt, log=lambda *a: None)
        before = len(OA_SEARCHES)
        build.run(root, week + timedelta(minutes=5), fpt, log=lambda *a: None)
        security = next(a for a in AREAS if a["id"] == "security")
        assert len(OA_SEARCHES) - before == len(security["landmarks"]), "only the failed area is searched again"
        print("landmark retry OK")

        # ---- a month later: daily items are gone, high-impact papers stay ----
        build.run(root, NOW + timedelta(days=30), fpt, log=lambda *a: None)
        later = json.loads((root / "data" / "state.json").read_text())
        assert "arxiv:2611.00003" not in later["items"]
        assert {MEDRAG, "arxiv:2611.00003"} <= set(later["landmarks"]), "high impact is never removed"
        print("high impact OK:", len(later["landmarks"]), "kept after 30 days")

        # ---- a state from before v2 starts the pool again, keeping breakthroughs only ----
        root4 = make_root()
        (root4 / "data").mkdir()
        (root4 / "data" / "state.json").write_text(json.dumps({
            "items": {"old": {"id": "old", "t": "old", "d": NOW.isoformat(), "s": "arxiv", "rel": {"rag": 99}}},
            "seen": {"x": "2026-11-04"}, "archive": {"y": "2026-11-01"}, "landmarks_at": NOW.isoformat(),
            "landmarks": {"s2:a": {"id": "s2:a", "t": "A preprint", "via": "cited", "areas": ["rag"]},
                          "b": {"id": "b", "t": "A breakthrough", "u": "https://x.org/b", "via": "breakthrough", "areas": ["rag"]}}}))
        build.run(root4, NOW, fpt, log=lambda *a: None)
        mig = json.loads((root4 / "data" / "state.json").read_text())
        assert "old" not in mig["items"] and "s2:a" not in mig["landmarks"] and "b" in mig["landmarks"], "migration"
        assert "y" in mig["archive"] and MEDRAG in mig["landmarks"], "archive kept, High impact searched again"
        print("migration OK")

        # ---- fallback: no API key at all ----
        root2 = make_root()
        res3 = build.run(root2, NOW, None, log=lambda *a: None)
        assert res3["flags"].get("relevance") and res3["flags"].get("significance"), res3["flags"]
        _, pool3 = pool_from(root2 / "docs")
        assert pool3["items"] and all(i["sig"] is None for i in pool3["items"])
        print("fallback OK:", res3["flags"])

        # ---- fallback: FPT is down mid-run ----
        bad = FPT("testkey", "http://127.0.0.1:9", "m", "e")
        root3 = make_root()
        res4 = build.run(root3, NOW, bad, log=lambda *a: None)
        assert res4["flags"].get("relevance") and res4["items"] > 0, res4
        print("outage fallback OK")
    srv.shutdown()
    shutil.rmtree(root, ignore_errors=True)
    print("ALL TESTS PASSED")


if __name__ == "__main__":
    main()
