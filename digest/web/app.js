/* AI Reading Digest: ranking happens here, in the browser, from per-area scores computed by the daily build.
   Everything user-controlled is written with textContent; links are limited to http(s). */
(function (root) {
  "use strict";

  const REL_MIN = 60;       // minimum relevance (0-100) to your chosen areas
  const TODAY_DAYS = 2.5;   // "Today" = items newer than this
  const RISING_MAX_DAYS = 10;
  const TOP_N = 20, RISING_N = 10, MUST_CAP = 5, SEARCH_N = 60;
  const W = { rel: 0.45, sig: 0.35, hot: 0.20 };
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

  function rankToday(items, prefs, nowMs) {
    const c = [];
    for (const it of items) {
      if (!eligible(it, prefs)) continue;
      const age = ageDays(it, nowMs);
      const rel = userRel(it, prefs);
      if (age > TODAY_DAYS || rel < REL_MIN) continue;
      const sig = it.sig == null ? UNSCORED_SIG : it.sig;
      c.push({ it, rel, score: W.rel * rel + W.sig * sig * 10 + W.hot * (it.hot || 0) });
    }
    c.sort((a, b) => b.score - a.score);
    const top = c.slice(0, TOP_N);
    let n = 0;
    for (const x of top) { x.must = !!(x.it.must && x.rel >= 70 && n < MUST_CAP); if (x.must) n++; }
    top.sort((a, b) => (b.must - a.must) || (b.score - a.score));
    return top;
  }

  function rankRising(items, prefs, nowMs) {
    const c = [];
    for (const it of items) {
      if (!eligible(it, prefs)) continue;
      const age = ageDays(it, nowMs);
      const rel = userRel(it, prefs);
      if (age <= TODAY_DAYS || age > RISING_MAX_DAYS || rel < REL_MIN || (it.hot || 0) < 35) continue;
      c.push({ it, rel, must: false, score: 0.6 * it.hot + 0.4 * rel });
    }
    c.sort((a, b) => b.score - a.score);
    return c.slice(0, RISING_N);
  }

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

  // High impact: permanent list per area. Breakthroughs (daily MUST READs) first, newest first; then by citations.
  function rankLandmarks(marks, areaId) {
    const out = (marks || []).filter((m) => (m.areas || []).indexOf(areaId) >= 0);
    out.sort((a, b) => ((b.via === "breakthrough") - (a.via === "breakthrough")) ||
      (a.via === "breakthrough" ? String(b.added).localeCompare(String(a.added)) : (b.cit || 0) - (a.cit || 0)));
    return out;
  }

  const api = { rankToday, rankRising, rankLandmarks, search, userRel, eligible, ageDays };
  if (typeof module !== "undefined" && module.exports) { module.exports = api; }
  if (typeof document === "undefined") return;

  // ---------- page ----------
  const pool = JSON.parse(document.getElementById("pool").textContent);
  const marks = pool.landmarks || [];
  const $ = (id) => document.getElementById(id);
  const KEY = "aidigest.prefs.v1", THEME_KEY = "aidigest.theme";
  const IMPACT_SHOWN = 6;
  const INTRO = {
    today: "The best new items of the last 2–3 days for the interests you picked.",
    rising: "Items from the past 10 days that are drawing attention now.",
    impact: "Landmark papers: the most-cited work of recent years in each area, plus every MUST READ from the daily digest. Kept permanently.",
    search: "Search everything in the digest, including the High impact papers.",
  };
  let tab = "today", prefs;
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
  const typeColor = (k) => "var(--t-" + k + ", var(--mut))";
  const SHORT = { research: "Research", blog: "Blog", newsletter: "Newsletter", magazine: "News", community: "Community", repo: "Repo" };

  // ---------- left column ----------
  function option(label, pressed, count, onClick, color) {
    const b = el("button", "opt");
    b.type = "button";
    b.setAttribute("aria-pressed", pressed ? "true" : "false");
    b.appendChild(el("span", "box"));
    if (color) { const d = el("span", "dot"); d.style.background = color; b.appendChild(d); }
    b.appendChild(el("span", "lbl", label));
    if (count != null) b.appendChild(el("span", "n", String(count)));
    b.addEventListener("click", onClick);
    return b;
  }

  function renderPrefs() {
    const now = Date.now();
    const fresh = pool.items.filter((it) => ageDays(it, now) <= 2.5 && eligible(it, prefs));
    const areas = $("areas");
    areas.replaceChildren();
    for (const a of pool.areas) {
      const n = fresh.filter((it) => ((it.rel || {})[a.id] || 0) >= 60).length;
      areas.appendChild(option(a.name, prefs.areas.indexOf(a.id) >= 0, n, () => { toggle(prefs.areas, a.id); changed(); }));
    }
    const types = $("types");
    types.replaceChildren();
    for (const t of pool.types) {
      const n = pool.items.filter((it) => it.k === t.id).length;
      types.appendChild(option(t.label, prefs.types.indexOf(t.id) >= 0, n, () => { toggle(prefs.types, t.id); changed(); }, typeColor(t.id)));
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
      const d = el("span", "dot"); d.style.background = typeColor(t.id);
      sum.append(d, el("span", null, t.label + " (" + srcs.filter((s) => prefs.sources.indexOf(s.id) >= 0).length + "/" + srcs.length + ")"));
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

  function card(x) {
    const it = x.it;
    const root = el("article", "card" + (x.must ? " must" : ""));
    const r1 = el("div", "row1");
    if (x.must) r1.appendChild(el("span", "badge", "MUST READ"));
    const kind = el("span", "kind", SHORT[it.k] || it.k);
    kind.style.setProperty("--c", typeColor(it.k));
    r1.append(kind, el("span", null, (srcOf[it.s] || {}).name || it.s), el("span", null, "·"), el("span", null, fmtAge(it)),
      el("span", "spacer"));
    if (it.sig != null) {
      const sc = el("span", "score");
      sc.title = "LLM significance score";
      const m = el("span", "meter"), i = el("i");
      i.style.width = (it.sig * 10) + "%";
      m.appendChild(i);
      sc.append(m, document.createTextNode(it.sig + "/10"));
      r1.appendChild(sc);
    }
    root.append(r1, titleLink(it.t, it.u));
    if (it.why) root.appendChild(why(it.why));
    if (it.sn) root.appendChild(abstract(it.sn));

    const foot = el("div", "foot");
    areaTags(foot, Object.keys(it.rel || {}).filter((k) => it.rel[k] >= 80)
      .sort((p, q) => it.rel[q] - it.rel[p]).slice(0, 3));
    const sg = it.sg || {}, bits = [];
    if (sg.up) bits.push("▲ " + fmtNum(sg.up) + " on HF");
    if (sg.hn) bits.push(fmtNum(sg.hn) + " HN points");
    if (sg.st) bits.push("★ " + fmtNum(sg.st));
    if (sg.men && sg.men.length) bits.push("in " + sg.men.length + " newsletter" + (sg.men.length > 1 ? "s" : ""));
    if (bits.length) { foot.appendChild(el("span", "spacer")); foot.appendChild(el("span", "sig", bits.join(" · "))); }
    if (foot.childNodes.length) root.appendChild(foot);
    return root;
  }

  function markCard(m) {
    const root = el("article", "card mark");
    const r1 = el("div", "row1");
    r1.appendChild(el("span", "badge gold", m.via === "breakthrough" ? "BREAKTHROUGH" : "HIGH IMPACT"));
    const where = m.via === "breakthrough" ? ((srcOf[m.s] || {}).name || "") : m.v;
    if (where) r1.appendChild(el("span", null, where));
    if (m.y) r1.append(el("span", null, "·"), el("span", null, String(m.y)));
    r1.appendChild(el("span", "spacer"));
    if (m.cit) r1.appendChild(el("span", "score", fmtNum(m.cit) + " citations"));
    else if (m.sig != null) r1.appendChild(el("span", "score", m.sig + "/10"));
    root.append(r1, titleLink(m.t, m.u));
    if (m.why) root.appendChild(why(m.why));
    if (m.sn) root.appendChild(abstract(m.sn));
    const foot = el("div", "foot");
    areaTags(foot, m.areas || []);
    if (foot.childNodes.length) root.appendChild(foot);
    return root;
  }

  // ---------- middle column ----------
  function empty(list, msg) { list.appendChild(el("div", "empty", msg)); }

  function renderImpact(list) {
    if (!marks.length) return empty(list, "High-impact papers appear after the first weekly refresh.");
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
      for (const m of all ? g.rows : g.rows.slice(0, IMPACT_SHOWN)) list.appendChild(markCard(m));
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
      if (!rows.length && !hits.length) return empty(list, s ? "No matches." : "Type to search the last 10 days and the High impact papers.");
      for (const x of rows) list.appendChild(card(x));
      for (const m of hits) list.appendChild(markCard(m));
      return;
    }
    if (!prefs.areas.length) return empty(list, "Pick at least one AI area under “Your interests” to see your digest.");
    const rows = tab === "today" ? rankToday(pool.items, prefs, now) : rankRising(pool.items, prefs, now);
    if (!rows.length) return empty(list, tab === "rising" ? "Nothing is rising yet." : "Nothing matched your interests today.");
    for (const x of rows) list.appendChild(card(x));
  }

  // ---------- right column ----------
  function renderRail() {
    const ol = $("mustList");
    ol.replaceChildren();
    const musts = prefs.areas.length ? rankToday(pool.items, prefs, Date.now()).filter((x) => x.must) : [];
    if (!musts.length) ol.appendChild(el("li", null, "No must reads for your interests today."));
    for (const x of musts) {
      const li = el("li");
      const a = el("a", null, x.it.t);
      a.href = safeUrl(x.it.u);
      a.target = "_blank";
      a.rel = "noopener noreferrer";
      li.append(a, el("small", null, ((srcOf[x.it.s] || {}).name || x.it.s) + (x.it.sig != null ? " · " + x.it.sig + "/10" : "")));
      ol.appendChild(li);
    }
    const stats = $("stats");
    stats.replaceChildren();
    const counts = pool.types.map((t) => ({ t, n: pool.items.filter((it) => it.k === t.id).length }));
    counts.push({ t: { id: "impact", label: "High impact" }, n: marks.length });
    const max = Math.max(1, ...counts.map((c) => c.n));
    for (const c of counts) {
      const row = el("div", "bar");
      const track = el("span", "track"), fill = el("i");
      fill.style.width = (100 * c.n / max) + "%";
      fill.style.background = c.t.id === "impact" ? "var(--gold)" : typeColor(c.t.id);
      track.appendChild(fill);
      row.append(el("span", null, c.t.label), track, el("span", "v", String(c.n)));
      stats.appendChild(row);
    }
  }

  function renderHeader() {
    const t = new Date(pool.generated);
    $("sub").textContent = "Updated " + t.toLocaleString([], { dateStyle: "medium", timeStyle: "short" }) + " · " +
      pool.items.length + " items from the last 10 days · " + marks.length + " high-impact papers";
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
    $("themeBtn").textContent = { auto: "◐ Auto", light: "☀ Light", dark: "☾ Dark" }[t];
  }

  function renderAll() {
    renderPrefs();
    renderList();
    renderRail();
    document.querySelectorAll(".tab").forEach((t) =>
      t.setAttribute("aria-selected", t.dataset.tab === tab ? "true" : "false"));
  }

  function init() {
    prefs = loadPrefs();
    renderHeader();
    applyTheme(theme());
    $("themeBtn").addEventListener("click", () => {
      const next = { auto: "light", light: "dark", dark: "auto" }[theme()];
      try { localStorage.setItem(THEME_KEY, next); } catch (e) { /* ignore */ }
      applyTheme(next);
    });
    $("filtersBtn").addEventListener("click", () => {
      const open = $("side").classList.toggle("open");
      $("filtersBtn").setAttribute("aria-expanded", open ? "true" : "false");
    });
    $("areasAll").addEventListener("click", () => { prefs.areas = pool.areas.map((a) => a.id); changed(); });
    $("areasNone").addEventListener("click", () => { prefs.areas = []; changed(); });
    $("srcAll").addEventListener("click", () => { prefs.sources = pool.sources.map((s) => s.id); changed(); });
    $("srcNone").addEventListener("click", () => { prefs.sources = []; changed(); });
    const fromHash = () => { const h = location.hash.slice(1); if (INTRO[h]) tab = h; };
    fromHash();
    window.addEventListener("hashchange", () => { fromHash(); renderAll(); });
    document.querySelectorAll(".tab").forEach((t) =>
      t.addEventListener("click", () => { tab = t.dataset.tab; history.replaceState(null, "", "#" + tab); renderAll(); }));
    $("q").addEventListener("input", renderList);
    renderAll();
  }
  init();
})(typeof window !== "undefined" ? window : this);
