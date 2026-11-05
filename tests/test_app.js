// Runs the browser ranking code in node against the pool inlined in the generated page.
const fs = require("fs");
const assert = require("assert");
const app = require("../digest/web/app.js");

const html = fs.readFileSync(process.argv[2], "utf8");
const pool = JSON.parse(html.match(/<script id="pool" type="application\/json">([\s\S]*?)<\/script>/)[1].replace(/<\\\//g, "</"));
const now = Date.parse(pool.generated);
const all = { areas: ["rag"], types: pool.types.map((t) => t.id), sources: pool.sources.map((s) => s.id) };

const today = app.rankToday(pool.items, all, now);
assert(today.length > 0 && today.length <= 20, "today size " + today.length);
assert(today.every((x) => x.rel >= 60 && app.ageDays(x.it, now) <= 2.5), "relevance/age filter");
const musts = today.filter((x) => x.must);
assert(musts.length <= 5, "must cap");
assert(today.slice(0, musts.length).every((x) => x.must), "must items come first");
assert(musts.every((x) => x.it.must && x.rel >= 70), "must needs LLM flag and relevance");
const ragCount = today.filter((x) => /retrieval/i.test(x.it.t)).length;
assert(ragCount >= 4, "RAG interest should surface RAG papers, got " + ragCount);

// a different interest changes the list
const rl = app.rankToday(pool.items, { ...all, areas: ["rl"] }, now);
assert(rl.some((x) => /GRPO|reinforcement/i.test(x.it.t)), "RL interest surfaces RL papers");
assert(JSON.stringify(rl.map((x) => x.it.id)) !== JSON.stringify(today.map((x) => x.it.id)), "lists differ per user");

// source / type filters
const onlyBlogs = app.rankToday(pool.items, { ...all, types: ["blog"] }, now);
assert(onlyBlogs.every((x) => x.it.k === "blog"), "type filter");
const noHF = app.rankToday(pool.items, { ...all, sources: pool.sources.map((s) => s.id).filter((s) => s !== "hf-papers") }, now);
assert(noHF.every((x) => x.it.s !== "hf-papers"), "source filter");

// rising only contains older, hot items
const later = now + 5 * 86400000;
const rising = app.rankRising(pool.items, all, later);
assert(rising.every((x) => app.ageDays(x.it, later) > 2.5 && x.it.hot >= 35), "rising rules");

// search
const found = app.search(pool.items, all, "reranking", now);
assert(found.length > 0 && found.every((x) => /reranking/i.test(x.it.t + x.it.sn)), "search");
assert(app.search(pool.items, all, "   ", now).length === 0, "blank search");

// high impact: per area, breakthroughs first, then by citations; not filtered by interests
const rag = app.rankLandmarks(pool.landmarks, "rag");
assert(rag.length > 0 && rag.every((m) => m.areas.indexOf("rag") >= 0), "landmarks per area");
const fake = [{ id: "a", areas: ["x"], cit: 50, via: "cited" }, { id: "b", areas: ["x"], cit: 900, via: "cited" },
  { id: "c", areas: ["x"], via: "breakthrough", added: "2026-11-01" }, { id: "d", areas: ["y"], cit: 5000, via: "cited" }];
assert.deepStrictEqual(app.rankLandmarks(fake, "x").map((m) => m.id), ["c", "b", "a"], "landmark order");

console.log(`app.js OK: ${today.length} today (${musts.length} must-read), ${rising.length} rising, ${found.length} search hits`);
