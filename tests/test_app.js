// Runs the browser ranking code in node against the pool inlined in the generated page.
const fs = require("fs");
const assert = require("assert");
const app = require("../digest/web/app.js");

const html = fs.readFileSync(process.argv[2], "utf8");
const pool = JSON.parse(html.match(/<script id="pool" type="application\/json">([\s\S]*?)<\/script>/)[1].replace(/<\\\//g, "</"));
const now = Date.parse(pool.generated);
const all = { areas: ["rag"], types: pool.types.map((t) => t.id), sources: pool.sources.map((s) => s.id) };

const week = app.rankWeek(pool.items, all, now);
assert(week.length > 0, "week size " + week.length);
assert(week.filter((x) => !x.it.hot).length <= 20, "top 20 (plus hot items)");
assert(week.every((x) => x.rel >= 60 && app.ageDays(x.it, now) <= 7), "relevance/age filter");
const musts = week.filter((x) => x.must);
assert(musts.length <= 5, "must cap");
assert(week.slice(0, musts.length).every((x) => x.must), "must items come first");
assert(musts.every((x) => x.it.must && x.rel >= 70), "must needs LLM flag and relevance");
const ragCount = week.filter((x) => /retrieval/i.test(x.it.t)).length;
assert(ragCount >= 4, "RAG interest should surface RAG papers, got " + ragCount);

// a different interest changes the list
const rl = app.rankWeek(pool.items, { ...all, areas: ["rl"] }, now);
assert(rl.some((x) => /GRPO|reinforcement/i.test(x.it.t)), "RL interest surfaces RL papers");
assert(JSON.stringify(rl.map((x) => x.it.id)) !== JSON.stringify(week.map((x) => x.it.id)), "lists differ per user");

// source / type filters
const onlyBlogs = app.rankWeek(pool.items, { ...all, types: ["blog"] }, now);
assert(onlyBlogs.every((x) => x.it.k === "blog"), "type filter");
const noHF = app.rankWeek(pool.items, { ...all, sources: pool.sources.map((s) => s.id).filter((s) => s !== "hf-papers") }, now);
assert(noHF.every((x) => x.it.s !== "hf-papers"), "source filter");

// a relevant hot item makes the week even below the top 20
const d = new Date(now).toISOString();
const many = Array.from({ length: 25 }, (_, i) => ({ id: "s" + i, k: "research", s: "x", d, rel: { rag: 95 }, sig: 8 }));
many.push({ id: "hot", k: "repo", s: "x", d, rel: { rag: 61 }, sig: 1, hot: true });
const w2 = app.rankWeek(many, { areas: ["rag"], types: [], sources: [] }, now);
assert(w2.length === 21 && w2.some((x) => x.it.id === "hot"), "hot item always included");

// hot tab: hot items only, at most 10 days old
const hot = app.rankHot(pool.items, all, now);
assert(hot.length > 0 && hot.every((x) => x.it.hot && app.ageDays(x.it, now) <= 10), "hot rules");
assert(app.rankHot(pool.items, all, now + 11 * 86400000).length === 0, "hot items expire");

// fast-cited: by relevance to your areas, most cited first, research type only
const cited = app.rankCited(pool.cited, all);
assert(cited.length === pool.cited.length && cited.length > 0, "fast-cited for rag");
assert(app.rankCited(pool.cited, { ...all, areas: ["robotics"] }).length === 0, "fast-cited filtered by interest");
assert(app.rankCited(pool.cited, { ...all, types: ["blog"] }).length === 0, "fast-cited are research");

// NEW = found after the previous visit
assert(app.isNew({ f: "2026-11-05T03:00:00Z" }, Date.parse("2026-11-04T00:00:00Z")), "new since visit");
assert(!app.isNew({ f: "2026-11-03T03:00:00Z" }, Date.parse("2026-11-04T00:00:00Z")), "seen before");
assert(!app.isNew({ f: "2026-11-05T03:00:00Z" }, null), "nothing is NEW on a first visit");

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

console.log(`app.js OK: ${week.length} this week (${musts.length} must-read), ${hot.length} hot, ${cited.length} fast-cited, ${found.length} search hits`);

// "Newest" sort: same items, most recent first
const newest = app.byNewest(week);
assert(newest.length === week.length && newest.every((x, i) => i === 0 || Date.parse(newest[i - 1].it.d) >= Date.parse(x.it.d)), "newest first");
assert.deepStrictEqual(new Set(newest.map((x) => x.it.id)), new Set(week.map((x) => x.it.id)), "sorting keeps the same items");
console.log("sort OK");
