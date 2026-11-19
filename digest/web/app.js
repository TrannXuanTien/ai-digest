/* AI Reading Digest: ranking happens here, in the browser, from per-area scores computed by the build (Monday and Thursday).
   Everything user-controlled is written with textContent; links are limited to http(s). */
(function (root) {
  "use strict";

  const REL_MIN = 60;       // minimum relevance (0-100) to your chosen areas
  const WEEK_DAYS = 7;      // "This week" = a rolling window, rebuilt every Monday and Thursday
  const HOT_DAYS = 10;
  const TOP_N = 20, HOT_N = 15, CITED_N = 15, MUST_CAP = 5, SEARCH_N = 60;
  const W = { rel: 0.55, sig: 0.45 };
  const UNSCORED_SIG = 4;   // neutral-low stand-in until the LLM has scored an item

  // ---------- ranking (pure functions, also used by the tests) ----------
  function ageDays(it, nowMs) { return (nowMs - Date.parse(it.d)) / 86400000; }

  function eligible(it, prefs) {
    if (prefs.types && prefs.types.length && prefs.types.indexOf(it.k) < 0) return false;
    if (prefs.sources && prefs.sources.length && prefs.sources.indexOf(it.s) < 0) return false;
    return true;
  }

  function userRel(it, prefs) {
    const ids = prefs.areas && prefs.areas.length ? prefs.areas : Object.keys(it.rel || {});
    let m = 0;
    for (const a of ids) m = Math.max(m, (it.rel || {})[a] || 0);
    return m;
  }

  function score(it, rel) { return W.rel * rel + W.sig * (it.sig == null ? UNSCORED_SIG : it.sig) * 10; }

  function rankWeek(items, prefs, nowMs) {
    const c = [];
    for (const it of items) {
      if (!eligible(it, prefs)) continue;
      const rel = userRel(it, prefs);
      if (ageDays(it, nowMs) > WEEK_DAYS || rel < REL_MIN) continue;
      c.push({ it, rel, score: score(it, rel) });
    }
    c.sort((a, b) => b.score - a.score);
    const top = c.filter((x, i) => i < TOP_N || x.it.hot);   // a relevant hot item always makes the list
    let n = 0;
    for (const x of top) { x.must = !!(x.it.must && x.rel >= 70 && n < MUST_CAP); if (x.must) n++; }
    top.sort((a, b) => (b.must - a.must) || (b.score - a.score));
    return top;
  }

  function rankHot(items, prefs, nowMs) {
    const c = [];
    for (const it of items) {
      if (!it.hot || !eligible(it, prefs)) continue;
      const rel = userRel(it, prefs);
      if (ageDays(it, nowMs) > HOT_DAYS || rel < REL_MIN) continue;
      c.push({ it, rel, must: false, score: score(it, rel) });
    }
    c.sort((a, b) => b.score - a.score);
    return c.slice(0, HOT_N);
  }

  // Fast-cited: recent journal papers that are already widely cited, most cited first
  function rankCited(cited, prefs) {
    if (prefs.types && prefs.types.length && prefs.types.indexOf("research") < 0) return [];
    return (cited || []).filter((p) => userRel(p, prefs) >= REL_MIN)
      .sort((a, b) => (b.cit || 0) - (a.cit || 0)).slice(0, CITED_N);
  }

  // "Newest" sort: the same list, most recent first (papers from journals that list late use the day found)
  function byNewest(rows) { return rows.slice().sort((a, b) => Date.parse((b.it || b).d) - Date.parse((a.it || a).d)); }

  // NEW = found by the digest after the viewer's previous visit (not published after: journals list late)
  function isNew(it, sinceMs) { return sinceMs != null && Date.parse(it.f || it.d) > sinceMs; }

  function search(items, prefs, q, nowMs) {
    const s = q.trim().toLowerCase();
    if (!s) return [];
    const out = [];
    for (const it of items) {
      if (!eligible(it, prefs)) continue;
      if ((it.t + " " + (it.sn || "")).toLowerCase().indexOf(s) < 0) continue;
      out.push({ it, rel: userRel(it, prefs), must: false });
    }
    out.sort((a, b) => Date.parse(b.it.d) - Date.parse(a.it.d));
    return out.slice(0, SEARCH_N);
  }

  // High impact: permanent list per area. Breakthroughs (hot MUST READs) first, newest first; then by citations.
  function rankLandmarks(marks, areaId) {
    const out = (marks || []).filter((m) => (m.areas || []).indexOf(areaId) >= 0);
    out.sort((a, b) => ((b.via === "breakthrough") - (a.via === "breakthrough")) ||
      (a.via === "breakthrough" ? String(b.added).localeCompare(String(a.added)) : (b.cit || 0) - (a.cit || 0)));
    return out;
  }

  const api = { rankWeek, rankHot, rankCited, rankLandmarks, search, userRel, eligible, ageDays, isNew, byNewest };
  if (typeof module !== "undefined" && module.exports) { module.exports = api; }
  if (typeof document === "undefined") return;

  // ---------- page ----------
  const pool = JSON.parse(document.getElementById("pool").textContent);
  const marks = pool.landmarks || [];
  const $ = (id) => document.getElementById(id);
  const KEY = "aidigest.prefs.v1", THEME_KEY = "aidigest.theme", VISIT_KEY = "aidigest.visit", SORT_KEY = "aidigest.sort";
  const IMPACT_SHOWN = 6;
  const INTRO = {
    week: "This week's edition for your interests, section by section, refreshed every Monday and Thursday. Items marked New arrived since your last visit.",
    foryou: "Your top picks of the last 7 days, ranked by relevance to your interests and significance. Must reads, the rare items the LLM rates 9 or 10 out of 10, come first.",
    hot: "Exceptional attention right now (1,000+ GitHub stars, 500+ Hacker News points or picked by 2+ newsletters), then recent journal papers that are already widely cited.",
    impact: "Landmark papers: the most-cited journal articles of recent years in each area, plus every must read that turned out hot. Kept permanently.",
    search: "Search everything in the digest, including the High impact papers.",
  };
  const OLD_TABS = { today: "week", rising: "hot" };   // bookmarks from before the weekly digest
  const GROUPS = [["topic", "AI topics"], ["field", "Application fields"]];
  let tab = "week", prefs, since, sortBy = "best";
  const expanded = {};   // area id -> show all high-impact papers

  function loadPrefs() {
    const all = { areas: pool.areas.map((a) => a.id), types: pool.types.map((t) => t.id), sources: pool.sources.map((s) => s.id) };
    let p = null;
    try { p = JSON.parse(localStorage.getItem(KEY) || "null"); } catch (e) { /* storage may be blocked */ }
    if (!p || !Array.isArray(p.areas)) return { ...all, known: all };
    // switch on whatever was added to the site since these choices were saved
    const known = p.known || { areas: p.areas.length ? all.areas : [], types: [], sources: [] };
    for (const f of ["areas", "types", "sources"]) {
      p[f] = (p[f] || []).concat(all[f].filter((id) => (known[f] || []).indexOf(id) < 0 && (p[f] || []).indexOf(id) < 0));
    }
    p.known = all;
    return p;
  }
  function savePrefs() {
    try { localStorage.setItem(KEY, JSON.stringify(prefs)); } catch (e) { /* ignore */ }
  }
  // Time of the previous visit; a visit ends after 30 minutes away. Null on the first visit.
  function previousVisit() {
    const now = Date.now();
    let v = null;
    try { v = JSON.parse(localStorage.getItem(VISIT_KEY) || "null"); } catch (e) { /* storage may be blocked */ }
    if (!v || typeof v.at !== "number") v = { prev: null, at: now };
    else if (now - v.at > 30 * 60000) v = { prev: v.at, at: now };
    else v.at = now;
    try { localStorage.setItem(VISIT_KEY, JSON.stringify(v)); } catch (e) { /* ignore */ }
    return v.prev;
  }

  function el(tag, cls, text) {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  }
  function toggle(list, id) {
    const i = list.indexOf(id);
    if (i >= 0) list.splice(i, 1); else list.push(id);
  }
  function changed() { savePrefs(); renderAll(); }

  function safeUrl(u) { return /^https?:\/\//i.test(u || "") ? u : "#"; }
  function fmtNum(n) { return n >= 1000 ? (n / 1000).toFixed(1).replace(/\.0$/, "") + "k" : String(n); }
  function fmtAge(it) {
    const d = ageDays(it, Date.now());
    return d < 1 ? "today" : Math.round(d) + "d ago";
  }
  const srcOf = {}, areaName = {}, typeLabel = {};
  pool.sources.forEach((s) => { srcOf[s.id] = s; });
  pool.areas.forEach((a) => { areaName[a.id] = a.name; });
  pool.types.forEach((t) => { typeLabel[t.id] = t.label; });
  const SHORT = { research: "Paper", blog: "Blog", newsletter: "Newsletter", magazine: "News", community: "Community", repo: "Repo" };
  const DAY = 86400000;
  function tdot(k) { const d = el("span", "tdot"); d.style.setProperty("--c", "var(--t-" + k + ")"); return d; }

  // small line icons (24x24, stroked with the current text colour)
  const ICONS = {
    research: "M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8zM14 3v5h5M9 13h6M9 17h6",
    blog: "M12 20h9M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4z",
    newsletter: "M4 6h16v12H4zM4 7l8 6 8-6",
    magazine: "M4 5h13v14H6a2 2 0 0 1-2-2zM17 9h3v8a2 2 0 0 1-2 2M7 9h7M7 13h7M7 17h4",
    community: "M21 12a8 8 0 0 1-11.6 7.1L4 20l1-4.6A8 8 0 1 1 21 12z",
    repo: "M8 8l-4 4 4 4M16 8l4 4-4 4M14 5l-4 14",
    moon: "M12 3a6 6 0 0 0 9 9 9 9 0 1 1-9-9z",
    bookmark: "M6 3h12v18l-6-4-6 4z",
    sliders: "M4 6h10M18 6h2M4 12h4M12 12h8M4 18h12M20 18h0M16 4v4M10 10v4M18 16v4",
    contrast: "M12 2a10 10 0 1 0 0 20 10 10 0 0 0 0-20zM12 18a6 6 0 0 0 0-12z",
    sun: "M12 8a4 4 0 1 0 0 8 4 4 0 0 0 0-8zM12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4",
    flame: "M12 3c1 3 4 5 4 9a4 4 0 0 1-8 0c0-2 1-3 1-3 .5 1.5 1.5 2 2 2 0-3-1-5 1-8z",
    trophy: "M8 4h8v5a4 4 0 0 1-8 0zM8 6H5a3 3 0 0 0 3 4M16 6h3a3 3 0 0 1-3 4M12 13v4M8 21h8M10 17h4",
    search: "M11 4a7 7 0 1 0 0 14 7 7 0 0 0 0-14zM20 20l-4-4",
  };
  function icon(name, cls) {
    const s = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    s.setAttribute("viewBox", "0 0 24 24");
    s.setAttribute("class", "ico" + (cls ? " " + cls : ""));
    s.setAttribute("aria-hidden", "true");
    const p = document.createElementNS("http://www.w3.org/2000/svg", "path");
    p.setAttribute("d", ICONS[name] || "");
    s.appendChild(p);
    return s;
  }

  // ---------- left column ----------
  function option(label, pressed, count, onClick, ic) {
    const b = el("button", "opt");
    b.type = "button";
    b.setAttribute("aria-pressed", pressed ? "true" : "false");
    b.appendChild(el("span", "box"));
    if (ic) b.style.setProperty("--c", "var(--t-" + ic + ")");
    b.appendChild(el("span", "lbl", label));
    if (count != null) b.appendChild(el("span", "n", String(count)));
    b.addEventListener("click", onClick);
    return b;
  }

  function renderPrefs() {
    const now = Date.now();
    const fresh = pool.items.filter((it) => ageDays(it, now) <= WEEK_DAYS && eligible(it, prefs));
    const areas = $("areas");
    areas.replaceChildren();
    for (const [g, label] of GROUPS) {
      const list = pool.areas.filter((a) => (a.group || "topic") === g);
      if (!list.length) continue;
      areas.appendChild(el("div", "agrp", label));
      for (const a of list) {
        const n = fresh.filter((it) => ((it.rel || {})[a.id] || 0) >= REL_MIN).length;
        areas.appendChild(option(a.name, prefs.areas.indexOf(a.id) >= 0, n, () => { toggle(prefs.areas, a.id); changed(); }));
      }
    }
    const types = $("types");
    types.replaceChildren();
    for (const t of pool.types) {
      const n = pool.items.filter((it) => it.k === t.id).length;
      types.appendChild(option(t.label, prefs.types.indexOf(t.id) >= 0, n, () => { toggle(prefs.types, t.id); changed(); }, t.id));
    }
    // sources grouped by post type, each group collapsible
    const box = $("sources");
    const open = {};
    box.querySelectorAll("details").forEach((d) => { open[d.dataset.type] = d.open; });
    box.replaceChildren();
    for (const t of pool.types) {
      if (prefs.types.indexOf(t.id) < 0) continue;
      const srcs = pool.sources.filter((s) => s.type === t.id);
      if (!srcs.length) continue;
      const g = el("details", "grp");
      g.dataset.type = t.id;
      g.open = !!open[t.id];
      const sum = el("summary");
      sum.append(tdot(t.id), el("span", null, t.label + " (" + srcs.filter((s) => prefs.sources.indexOf(s.id) >= 0).length + "/" + srcs.length + ")"));
      g.appendChild(sum);
      const chips = el("div", "chips");
      for (const s of srcs) {
        const c = el("button", "chip", s.name);
        c.type = "button";
        c.setAttribute("aria-pressed", prefs.sources.indexOf(s.id) >= 0 ? "true" : "false");
        c.addEventListener("click", () => { toggle(prefs.sources, s.id); changed(); });
        chips.appendChild(c);
      }
      g.appendChild(chips);
      box.appendChild(g);
    }
  }

  // ---------- cards ----------
  function titleLink(text, url) {
    const h = el("h3");
    const a = el("a", null, text);
    a.href = safeUrl(url);
    a.target = "_blank";
    a.rel = "noopener noreferrer";
    h.appendChild(a);
    return h;
  }
  function abstract(text) {
    const p = el("p", "abs", text);
    p.title = "Click to expand";
    p.addEventListener("click", () => p.classList.toggle("open"));
    return p;
  }
  function why(text) {
    const p = el("p", "why");
    p.append(el("b", null, "Why it matters: "), document.createTextNode(text));
    return p;
  }
  function areaTags(foot, ids) {
    for (const k of ids) foot.appendChild(el("span", "tag", areaName[k] || k));
  }
  function topAreas(rel) {
    return Object.keys(rel || {}).filter((k) => rel[k] >= 80).sort((p, q) => rel[q] - rel[p]).slice(0, 3);
  }
  function cite(parts) { return el("span", "cite", parts.filter(Boolean).join(" · ")); }
  function badge(text, cls, ic) {
    const b = el("span", "badge" + (cls ? " " + cls : ""), text);
    if (ic) b.prepend(icon(ic));
    return b;
  }

  function where(it) { return it.v || (srcOf[it.s] || {}).name || it.s; }
  // badges, the citation line and the score: the same on every story, card or front page
  function metaRow(x, withScore) {
    const it = x.it, r1 = el("div", "row1");
    if (isNew(it, since)) r1.appendChild(badge("New", "new"));
    if (x.must) r1.appendChild(badge("Must read", "must"));
    if (it.hot) r1.appendChild(badge("Hot", "hot", "flame"));
    const c = cite([SHORT[it.k] || it.k, where(it), fmtAge(it)]);
    c.prepend(tdot(it.k));
    r1.append(c, el("span", "spacer"));
    if (withScore && it.sig != null) {
      const sc = el("span", "score");
      sc.title = "LLM significance score";
      const m = el("span", "meter"), i = el("i");
      i.style.width = (it.sig * 10) + "%";
      m.appendChild(i);
      sc.append(m, document.createTextNode(it.sig + "/10"));
      r1.appendChild(sc);
    }
    return r1;
  }

  function card(x) {
    const it = x.it;
    const root = el("article", "card" + (x.must ? " must" : ""));
    root.append(metaRow(x, true), titleLink(it.t, it.u));
    if (it.why) root.appendChild(why(it.why));
    if (it.sn) root.appendChild(abstract(it.sn));

    const foot = el("div", "foot");
    areaTags(foot, topAreas(it.rel));
    const sg = it.sg || {}, bits = [];
    if (sg.up) bits.push(fmtNum(sg.up) + " HF upvotes");
    if (sg.hn) bits.push(fmtNum(sg.hn) + " HN points");
    if (sg.st) bits.push(fmtNum(sg.st) + " stars");
    if (sg.men && sg.men.length) bits.push("in " + sg.men.length + " newsletter" + (sg.men.length > 1 ? "s" : ""));
    if (sg.cit) bits.push("cited " + fmtNum(sg.cit) + "×");
    if (bits.length) { foot.appendChild(el("span", "spacer")); foot.appendChild(el("span", "sig", bits.join(" · "))); }
    if (foot.childNodes.length) root.appendChild(foot);
    return root;
  }

  function markCard(m, rank) {
    const root = el("article", "card mark" + (m.via === "breakthrough" ? " must" : ""));
    const r1 = el("div", "row1");
    if (rank != null && rank < 3 && m.via !== "breakthrough") r1.appendChild(el("span", "rank", String(rank + 1)));
    r1.appendChild(m.via === "fast" ? badge("Fast-cited", "hot", "flame")
      : m.via === "breakthrough" ? badge("Breakthrough", "must") : badge("High impact", null, "trophy"));
    const where = m.via === "breakthrough" ? ((srcOf[m.s] || {}).name || "") : m.v;
    r1.append(cite([where, m.y && String(m.y)]), el("span", "spacer"));
    if (m.cit) r1.appendChild(el("span", "score", fmtNum(m.cit) + " citations"));
    else if (m.sig != null) r1.appendChild(el("span", "score", m.sig + "/10"));
    root.append(r1, titleLink(m.t, m.u));
    if (m.why) root.appendChild(why(m.why));
    if (m.sn) root.appendChild(abstract(m.sn));
    const foot = el("div", "foot");
    areaTags(foot, m.areas || topAreas(m.rel));
    if (foot.childNodes.length) root.appendChild(foot);
    return root;
  }

  // ---------- front page (This week) ----------
  // Like a newspaper, each section has its own top stories (same ranking, its own post types)
  const SECTIONS = [["Research", ["research"], "toc", 12], ["Industry & blogs", ["blog", "newsletter", "magazine"], "tiles", 6],
    ["Repos & community", ["repo", "community"], "mini", 6]];
  // The feed's own image, loaded from the publisher. No image, or a broken one: no picture, never a placeholder
  function picture(it, cls) {
    if (!/^https:\/\//i.test(it.img || "")) return null;
    const f = el("div", "pic " + cls), img = el("img");
    img.alt = "";
    img.loading = "lazy";
    img.decoding = "async";
    img.referrerPolicy = "no-referrer";
    img.addEventListener("error", () => f.remove());
    img.src = it.img;
    f.appendChild(img);
    return f;
  }
  function headline(it, cls) {
    const h = el("h3", cls), a = el("a", null, it.t);
    a.href = safeUrl(it.u);
    a.target = "_blank";
    a.rel = "noopener noreferrer";
    h.appendChild(a);
    return h;
  }
  function deck(text) {
    const p = el("p", "deck");
    p.append(el("b", null, "Why it matters: "), document.createTextNode(text));
    return p;
  }
  function story(x, cls, pic, score) {
    const a = el("article", cls + (x.must ? " must" : ""));
    if (pic) a.appendChild(pic);
    a.append(metaRow(x, score), headline(x.it, cls === "lead" ? "h-lead" : "h-second"));
    if (x.it.why) a.appendChild(deck(x.it.why));
    return a;
  }

  function renderFront(list, rows, now) {
    const [lead, ...rest] = rows;
    const front = el("section", "front"), seconds = el("div", "seconds");
    const L = story(lead, "lead", picture(lead.it, "wide"), true);
    if (lead.it.sn) L.appendChild(el("p", "lede", lead.it.sn));   // the lead tells its whole story, no clamp
    for (const x of rest.slice(0, 2)) seconds.appendChild(story(x, "second", picture(x.it, "thumb"), false));
    front.append(L, seconds);
    list.appendChild(front);
    const shown = new Set(rows.slice(0, 3).map((x) => x.it.id));
    for (const [title, kinds, kind, cap] of SECTIONS) {
      const allowed = kinds.filter((k) => !prefs.types.length || prefs.types.indexOf(k) >= 0);
      if (!allowed.length) continue;
      const best = rankWeek(pool.items, { ...prefs, types: allowed }, now).filter((x) => !shown.has(x.it.id));
      const xs = (sortBy === "new" ? byNewest(best) : best).slice(0, cap);
      if (!xs.length) continue;
      const s = el("section", "sect"), h = el("div", "sec");
      h.append(el("h2", null, title), el("span", null, xs.length + (xs.length === 1 ? " item" : " items")));
      s.appendChild(h);
      if (kind === "toc") {
        const ol = el("ol", "toc");
        xs.forEach((x, i) => {
          const li = el("li", x.must ? "must" : null), body = el("div");
          body.append(metaRow(x, true), headline(x.it, "h-toc"));
          if (x.it.why) body.appendChild(deck(x.it.why));
          li.append(el("span", "toc-n", String(i + 1)), body);
          ol.appendChild(li);
        });
        s.appendChild(ol);
      } else if (kind === "tiles") {
        const g = el("div", "grid3");
        for (const x of xs) g.appendChild(story(x, "tile", picture(x.it, "thumb"), false));
        s.appendChild(g);
      } else {
        const ul = el("ul", "mini");
        for (const x of xs) {
          const li = el("li");
          li.append(metaRow(x, true), headline(x.it, "h-mini"));
          ul.appendChild(li);
        }
        s.appendChild(ul);
      }
      list.appendChild(s);
    }
  }

  // ---------- middle column ----------
  function empty(list, msg) { list.appendChild(el("div", "empty", msg)); }
  function section(list, title, note) {
    const h = el("div", "sec");
    h.append(el("h2", null, title), el("span", null, note));
    list.appendChild(h);
  }

  function renderForYou(list, now) {
    const picks = rankWeek(pool.items, prefs, now);
    if (!picks.length) return empty(list, "Nothing matched your interests this week");
    const musts = picks.filter((x) => x.must), rest = picks.filter((x) => !x.must);
    const order = (xs) => (sortBy === "new" ? byNewest(xs) : xs);
    section(list, "Must reads", musts.length ? musts.length + (musts.length === 1 ? " item" : " items") : "none this week");
    for (const x of order(musts)) list.appendChild(card(x));
    section(list, "Picked for you", rest.length + (rest.length === 1 ? " item" : " items"));
    for (const x of order(rest)) list.appendChild(card(x));
  }

  function renderHot(list) {
    const now = Date.now();
    let hot = rankHot(pool.items, prefs, now), fast = rankCited(pool.cited, prefs);
    if (sortBy === "new") { hot = byNewest(hot); fast = byNewest(fast); }
    if (!hot.length && !fast.length) return empty(list, "Nothing exceptional for your interests right now");
    section(list, "Hot this week", hot.length ? hot.length + (hot.length === 1 ? " item" : " items") : "nothing yet");
    for (const x of hot) list.appendChild(card(x));
    section(list, "Fast-cited papers", "published in the last 3 months, 25+ citations");
    if (!fast.length) empty(list, "No fast-cited papers for your interests yet");
    for (const p of fast) list.appendChild(markCard(Object.assign({ via: "fast" }, p)));
  }

  function renderImpact(list) {
    if (!marks.length) return empty(list, "High-impact papers appear after the first weekly refresh");
    // your interests first, then every other area: this tab is not filtered by interest
    const order = pool.areas.filter((a) => prefs.areas.indexOf(a.id) >= 0)
      .concat(pool.areas.filter((a) => prefs.areas.indexOf(a.id) < 0));
    const groups = order.map((a) => ({ a, rows: rankLandmarks(marks, a.id) })).filter((g) => g.rows.length);
    const jump = el("div", "jump");
    for (const g of groups) {
      const c = el("button", "chip", g.a.name + " · " + g.rows.length);
      c.type = "button";
      c.addEventListener("click", () => $("sec-" + g.a.id).scrollIntoView({ behavior: "smooth", block: "start" }));
      jump.appendChild(c);
    }
    list.appendChild(jump);
    for (const g of groups) {
      const h = el("div", "sec");
      h.id = "sec-" + g.a.id;
      h.style.scrollMarginTop = "86px";
      h.append(el("h2", null, g.a.name), el("span", null, g.rows.length + " papers"));
      list.appendChild(h);
      const all = expanded[g.a.id];
      const cited = g.rows.filter((m) => m.via !== "breakthrough");
      for (const m of all ? g.rows : g.rows.slice(0, IMPACT_SHOWN)) list.appendChild(markCard(m, cited.indexOf(m)));
      if (g.rows.length > IMPACT_SHOWN) {
        const b = el("button", "btn more", all ? "Show fewer" : "Show all " + g.rows.length + " in " + g.a.name);
        b.type = "button";
        b.addEventListener("click", () => { expanded[g.a.id] = !all; renderList(); });
        list.appendChild(b);
      }
    }
  }

  function renderList() {
    const list = $("list");
    list.replaceChildren();
    $("q").hidden = tab !== "search";
    $("intro").textContent = INTRO[tab];
    if (tab === "impact") return renderImpact(list);
    const now = Date.now();
    if (tab === "search") {
      const q = $("q").value;
      const rows = search(pool.items, prefs, q, now);
      const s = q.trim().toLowerCase();
      const hits = s ? marks.filter((m) => (m.t + " " + (m.sn || "")).toLowerCase().indexOf(s) >= 0) : [];
      if (!rows.length && !hits.length) return empty(list, s ? "No matches" : "Type to search the last 10 days and the High impact papers");
      for (const x of rows) list.appendChild(card(x));
      for (const m of hits) list.appendChild(markCard(m));
      return;
    }
    if (!prefs.areas.length) return empty(list, "Pick at least one topic or field under “Your interests” to see your digest");
    if (tab === "hot") return renderHot(list);
    if (tab === "foryou") return renderForYou(list, now);
    const best = rankWeek(pool.items, prefs, now), rows = sortBy === "new" ? byNewest(best) : best;
    if (!rows.length) return empty(list, "Nothing matched your interests this week");
    renderFront(list, rows, now);
  }

  // ---------- right column ----------
  function renderRail() {
    const counts = pool.types.map((t) => fmtNum(pool.items.filter((it) => it.k === t.id).length) + " " + t.label.toLowerCase());
    stats.textContent = "In the digest: " + counts.concat(fmtNum(marks.length) + " high-impact papers").join(" · ");
  }

  function renderHeader() {
    $("sub").textContent = pool.items.length + " items from the last 10 days · " + marks.length + " high-impact papers";
    const b = $("banner");
    b.replaceChildren();
    const f = pool.flags || {};
    const msgs = [];
    if (f.relevance) msgs.push("Relevance used a keyword fallback today.");
    if (f.significance) msgs.push("Must-read scoring is unavailable (" + f.significance + ").");
    if (msgs.length) b.appendChild(el("div", "banner", msgs.join(" ")));
  }

  // ---------- theme ----------
  function theme() { try { return localStorage.getItem(THEME_KEY) || "auto"; } catch (e) { return "auto"; } }
  function applyTheme(t) {
    if (t === "auto") delete document.documentElement.dataset.theme;
    else document.documentElement.dataset.theme = t;
    const [ic, label] = { auto: ["contrast", "Auto"], light: ["sun", "Light"], dark: ["moon", "Dark"] }[t];
    $("themeBtn").replaceChildren(icon(ic), document.createTextNode(label));
  }

  // "9–15 November 2026": the 7 days that end on the build date
  function weekTitle(endMs) {
    const end = new Date(endMs), start = new Date(endMs - (WEEK_DAYS - 1) * DAY);
    const dm = { day: "numeric", month: "long" };
    const from = start.getMonth() === end.getMonth() ? String(start.getDate()) : start.toLocaleDateString("en-GB", dm);
    return "Week of " + from + "–" + end.toLocaleDateString("en-GB", dm) + " " + end.getFullYear();
  }
  function nextRun(fromMs) {   // the build runs on Monday and Thursday at 00:00 UTC
    const d = new Date(fromMs);
    d.setUTCHours(0, 0, 0, 0);
    do d.setUTCDate(d.getUTCDate() + 1); while (d.getUTCDay() !== 1 && d.getUTCDay() !== 4);
    return d;
  }

  function renderHero() {
    const gen = Date.parse(pool.generated), now = Date.now();
    const when = { weekday: "short", day: "numeric", month: "short" };
    $("greet").textContent = weekTitle(gen);
    $("hdate").textContent = "Updated " + new Date(gen).toLocaleString("en-GB", { ...when, hour: "2-digit", minute: "2-digit" }) +
      " · next issue " + nextRun(gen).toLocaleDateString("en-GB", when);
    const week = prefs.areas.length ? rankWeek(pool.items, prefs, now) : [];
    const fresh = since != null ? week.filter((x) => isNew(x.it, since)).length
      : pool.items.filter((it) => ageDays(it, now) <= 1).length;
    const mustN = week.filter((x) => x.must).length;
    const figs = [
      [week.length, "Picked for you", "foryou"],
      [mustN, "Must reads", "foryou"],
      [fresh, since != null ? "New since your last visit" : "New in the last day"],
      [marks.length, "High-impact papers", "impact"],
    ];
    const tally = $("hstats");
    tally.replaceChildren();
    figs.forEach(([n, label, to], i) => {
      if (i) tally.appendChild(document.createTextNode(" · "));
      const text = n + " " + label.toLowerCase();
      if (!to) return tally.appendChild(document.createTextNode(text));
      const b = el("button", null, text);
      b.type = "button";
      b.addEventListener("click", () => go(to));
      tally.appendChild(b);
    });
  }

  // Switching tabs or sort only redraws the list: no full-page redraw, no scrolling
  function go(to) {
    tab = to;
    history.replaceState(null, "", "#" + tab);
    renderList();
    syncTabs();
  }
  function syncTabs() {
    document.querySelectorAll(".tab").forEach((t) =>
      t.setAttribute("aria-selected", t.dataset.tab === tab ? "true" : "false"));
    $("sort").hidden = ["week", "foryou", "hot"].indexOf(tab) < 0;
    $("sort").querySelectorAll("button").forEach((b) => b.setAttribute("aria-pressed", b.dataset.sort === sortBy ? "true" : "false"));
  }

  function renderAll() {
    renderPrefs();
    renderHero();
    renderList();
    renderRail();
    syncTabs();
  }

  function init() {
    prefs = loadPrefs();
    try { sortBy = localStorage.getItem(SORT_KEY) === "new" ? "new" : "best"; } catch (e) { /* storage may be blocked */ }
    since = previousVisit();
    document.querySelectorAll("[data-icon]").forEach((s) => s.replaceWith(icon(s.dataset.icon, s.dataset.class)));
    renderHeader();
    applyTheme(theme());
    $("themeBtn").addEventListener("click", () => {
      const next = { auto: "light", light: "dark", dark: "auto" }[theme()];
      try { localStorage.setItem(THEME_KEY, next); } catch (e) { /* ignore */ }
      applyTheme(next);
    });
    const drawer = (open) => {
      $("side").classList.toggle("open", open);
      $("scrim").classList.toggle("on", open);
      $("filtersBtn").setAttribute("aria-expanded", open ? "true" : "false");
      if (open) $("sideClose").focus();
    };
    $("filtersBtn").addEventListener("click", () => drawer(!$("side").classList.contains("open")));
    $("sideClose").addEventListener("click", () => drawer(false));
    $("scrim").addEventListener("click", () => drawer(false));
    document.addEventListener("keydown", (e) => { if (e.key === "Escape" && $("side").classList.contains("open")) drawer(false); });
    $("areasAll").addEventListener("click", () => { prefs.areas = pool.areas.map((a) => a.id); changed(); });
    $("areasNone").addEventListener("click", () => { prefs.areas = []; changed(); });
    $("srcAll").addEventListener("click", () => { prefs.sources = pool.sources.map((s) => s.id); changed(); });
    $("srcNone").addEventListener("click", () => { prefs.sources = []; changed(); });
    const fromHash = () => { const h = OLD_TABS[location.hash.slice(1)] || location.hash.slice(1); if (INTRO[h]) tab = h; };
    fromHash();
    window.addEventListener("hashchange", () => { fromHash(); renderAll(); });
    document.querySelectorAll(".tab").forEach((t) => t.addEventListener("click", () => go(t.dataset.tab)));
    $("q").addEventListener("input", renderList);
    $("sort").querySelectorAll("button").forEach((b) => b.addEventListener("click", () => {
      sortBy = b.dataset.sort;
      try { localStorage.setItem(SORT_KEY, sortBy); } catch (e) { /* ignore */ }
      renderList();
      syncTabs();
    }));
    renderAll();
  }
  init();
})(typeof window !== "undefined" ? window : this);
