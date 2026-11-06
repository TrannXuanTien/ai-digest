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
import zlib
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["NO_PROXY"] = os.environ["no_proxy"] = "127.0.0.1,localhost"

import build                      # noqa: E402
from digest import rank, sources  # noqa: E402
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
                up = int(re.search(r"HF upvotes=(\d+)", block).group(1))
                res.append({"id": iid, "sig": 9 if up >= 100 else 14 if "Evil" in block else 4,
                            "must": up >= 100, "why": "Because reasons."})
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
<pubDate>{NOW.strftime('%a, %d %b %Y %H:%M:%S +0000')}</pubDate><description>bad</description></item>
</channel></rss>"""


S2_CALLS = []


def fake_fetch(url, timeout=30, headers=None, data=None, retries=2):
    if "api.semanticscholar.org" in url:
        S2_CALLS.append(url)
        return json.dumps({"data": [
            {"paperId": "abc", "title": "Medical Graph RAG: graph retrieval-augmented generation", "year": 2024,
             "abstract": "Retrieval augmented generation over a medical knowledge graph, with reranking.",
             "venue": "ACL", "citationCount": 300, "externalIds": {"ArXiv": "2408.04187"}},
            {"paperId": "low", "title": "A barely cited retrieval paper", "citationCount": 5}]}).encode()
    if "export.arxiv.org" in url:
        q = dict(p.split("=") for p in url.split("?", 1)[1].split("&"))
        return arxiv_xml(int(q["start"]), int(q["max_results"])).encode()
    if "daily_papers?date=" in url:
        if url.endswith(NOW.strftime("%Y-%m-%d")):
            d = (NOW - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
            return json.dumps([
                {"paper": {"id": "2611.00003", "title": "HF copy", "summary": "x", "upvotes": 150,
                           "githubStars": 900, "publishedAt": d}},
                {"paper": {"id": "2611.99999", "title": "Agentic retrieval only on HF",
                           "summary": "retrieval agent", "upvotes": 12, "publishedAt": d}}]).encode()
        raise urllib.error.HTTPError(url, 500, "boom", {}, None)   # other days fail: must be tolerated
    if "hn.algolia.com/api/v1/search_by_date" in url:
        return json.dumps({"hits": [{"url": "https://arxiv.org/abs/2611.00005v2", "points": 200}]}).encode()
    if "hn.algolia.com/api/v1/search?" in url:
        return json.dumps({"hits": [{"title": "Show HN: retrieval augmented generation toolkit",
                                     "url": "https://example.com/hn1", "points": 50,
                                     "created_at": NOW.isoformat()}]}).encode()
    if "importai.substack.com" in url:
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
    assert rank.percentile_ranks([5, 5, 5]) == [50, 50, 50]
    assert rank.percentile_ranks([1, 2, 3]) == [0, 50, 100]
    assert rank.percentile_ranks([7]) == [50]
    assert rank.hotness({}) == 0 and rank.hotness({"up": 150, "hn": 300, "st": 1500, "men": ["a", "b"]}) == 100
    rows = rank.parse_llm_json('noise ```json\n{"results":[{"id":"i1","sig":5}]}\n``` tail')
    assert rows[0]["id"] == "i1"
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

    with mock.patch("digest.sources.fetch", fake_fetch), mock.patch("digest.landmarks.fetch", fake_fetch), \
            mock.patch("time.sleep"):
        # ---- run 1: everything works (one LLM batch is garbage) ----
        root = make_root()
        res = build.run(root, NOW, fpt, log=lambda *a: None)
        state = json.loads((root / "data" / "state.json").read_text())["items"]
        assert res["items"] == len(state) and res["items"] > 20, res
        assert len(res["failed"]) >= 10, "unreachable RSS feeds must be reported, not fatal"
        assert not res["flags"].get("relevance"), res["flags"]
        hot = state["arxiv:2611.00003"]
        assert hot["sg"]["up"] == 150 and hot["sg"]["st"] == 900 and hot["sg"]["men"] == ["import-ai"], hot["sg"]
        assert hot["hot"] >= 60 and hot["sig"] == 9 and hot["must"] is True, hot
        assert state["arxiv:2611.00005"]["sg"]["hn"] == 200 if "arxiv:2611.00005" in state else True
        assert "arxiv:2611.99999" in state, "HF-only paper must be added"
        assert state["arxiv:2611.99999"]["u"].startswith("https://arxiv.org/abs/"), "links go to the original site"
        rag = [v for v in state.values() if "retrieval-augmented" in v["t"]]
        assert rag and all(v["rel"]["rag"] >= 85 for v in rag), [v["rel"]["rag"] for v in rag]
        repo = state["https://github.com/acme/rag-kit"]
        assert repo["k"] == "repo" and repo["sg"]["st"] == 800, repo
        full = json.loads((root / "data" / "state.json").read_text())
        jmlr = state["https://jmlr.org/papers/v27/1.html"]
        assert jmlr["d"] == NOW.isoformat() and jmlr["id"] in full["archive"], "undated feed: dated when first seen"
        marks = full["landmarks"]
        med = marks["arxiv:2408.04187"]
        assert med["cit"] == 300 and "rag" in med["areas"] and len(med["areas"]) <= 2, med
        assert "s2:low" not in marks, "papers under the citation minimum are not high impact"
        assert marks["arxiv:2611.00003"]["via"] == "breakthrough", "a MUST READ becomes a permanent breakthrough"
        s2_calls = len(S2_CALLS)
        assert s2_calls == sum(len(a["landmarks"]) for a in AREAS)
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
        assert len(S2_CALLS) == s2_calls, "landmarks are refreshed weekly, not on every run"
        print("run 2 OK: nothing re-embedded, retries scored")

        # ---- page output ----
        docs = root / "docs"
        html, pool = pool_from(docs)
        assert "</script><script>alert" not in html, "feed text must not break out of the data block"
        assert (docs / "_headers").exists() and "noindex" in (docs / "_headers").read_text()
        assert {t["id"] for t in pool["types"]} == {"research", "blog", "newsletter", "magazine", "community", "repo"}
        assert len(pool["areas"]) == len(AREAS) and pool["items"]
        assert {m["id"] for m in pool["landmarks"]} >= {"arxiv:2408.04187", "arxiv:2611.00003"}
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
        assert len(S2_CALLS) == s2_calls + 1, "only the new area is searched, and not again"
        (root / "areas.json").write_text(json.dumps({"areas": AREAS}))

        # ---- a month later: daily items are gone, high-impact papers stay ----
        build.run(root, NOW + timedelta(days=30), fpt, log=lambda *a: None)
        later = json.loads((root / "data" / "state.json").read_text())
        assert "arxiv:2611.00003" not in later["items"]
        assert {"arxiv:2408.04187", "arxiv:2611.00003"} <= set(later["landmarks"]), "high impact is never removed"
        print("high impact OK:", len(later["landmarks"]), "kept after 30 days")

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
