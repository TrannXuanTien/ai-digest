# AI Reading Digest (v2)

A public page of the AI papers and posts most relevant to you: a rolling **This week** list, rebuilt every Monday and Thursday at 07:00 Vietnam time. Each run:

1. **Finds** new items: published articles from journals (RSS, or [OpenAlex](https://openalex.org) by ISSN for journals without a usable feed), a search of every core journal in OpenAlex's AI subfields, Hacker News, GitHub, and RSS feeds from blogs, newsletters and magazines. arXiv and Hugging Face Daily Papers are switched off (`"enabled": false` in `feeds.json`): they are preprints. Feeds and public APIs only: no page scraping, no PDF downloads.
2. **Reads** the title and abstract of each new item and turns it into an embedding (FPT `multilingual-e5-large`), then scores it 0-100 against each area on a fixed scale: 9 AI topics (LLM, Agents, RAG, ...) and 10 application fields (Health, Manufacturing, Robotics, ...). A field only counts when the item is also about AI. Items below 60 are dropped.
3. **Marks hot items** that clear one high bar: 1,000+ GitHub stars on a new repo, 500+ Hacker News points, or links from 2+ newsletters. Hot items are always included in This week and fill the **Hot** tab.
4. **Asks the LLM once per item** (FPT `DeepSeek-V4.1-Flash`, batches of 12, at most 60 items per run) for a significance score 0-10, a one-line reason, and a MUST READ flag (rare, needs 9+).
5. **Finds fast-cited papers** (every run): journal articles from the last 3 months with 25+ citations (OpenAlex), shown in the Hot tab.
6. **Keeps a High impact list** (weekly): for each area, the most-cited core-journal articles of the last 3 years from OpenAlex (searches under `landmarks` in `areas.json`), plus every MUST READ that is also hot. Nothing in this list is ever removed.
7. **Publishes** a static page. Each reader picks their topics, fields, post types and sources in the page; the ranking (0.55 relevance + 0.45 significance, top 20, at most 5 MUST READs) happens in their browser. Items that arrived since the reader's last visit are marked NEW. Everything links to the original site.

If the embedding service is down it falls back to keyword matching; if the LLM is down it publishes without MUST READ tags. The page says so in a banner.

## Files

| File | Purpose |
|---|---|
| `feeds.json` | Sources, their post type, and how many items to keep from each. |
| `areas.json` | The AI areas (each is described by a few sentences that get embedded). The page buttons follow this file. |
| `build.py` | The pipeline. `python build.py --selftest` checks your FPT key and model names. |
| `digest/` | Fetchers, FPT client, ranking, page writer, and the web page (`digest/web/`). |
| `data/state.json` | Memory of what was already seen and scored (created automatically). |
| `.github/workflows/daily.yml` | Runs everything on Monday and Thursday at 07:00 Vietnam time and deploys to Cloudflare (Workers static assets, see `wrangler.jsonc`). |
| `tests/` | Offline tests with a fake FPT server: `python tests/test_pipeline.py`. |

## Setup

### 1. Check your FPT key (on your own computer)
```bash
export FPT_API_KEY="your-key"        # Windows PowerShell:  $env:FPT_API_KEY="your-key"
python build.py --selftest
```
You want to see `embeddings OK ... dims=1024` and `chat OK`. If it fails, the error says whether the path or model name is wrong; override with `FPT_API_PREFIX`, `FPT_CHAT_MODEL`, `FPT_EMBED_MODEL` (defaults: `/v1`, `DeepSeek-V4.1-Flash`, `multilingual-e5-large`). Never paste the key into code, chat or a commit.

### 2. Try it locally
```bash
python build.py                 # the first run embeds a few thousand journal articles: a few minutes
python -m http.server -d docs    # open http://localhost:8000
```

### 3. GitHub
Create a repo (private or public: no secrets live in it) and push this folder. Then **Settings -> Secrets and variables -> Actions**:
- Secret `FPT_API_KEY`
- Secret `OPENALEX_API_KEY`: free at https://openalex.org/settings/api. Without it, requests share a $0.10/day budget with everyone on the runner's IP address; the digest needs about $0.005/day.
- Secret `CLOUDFLARE_API_TOKEN` (Cloudflare dashboard -> My Profile -> API Tokens -> Create Token -> template *Edit Cloudflare Workers*)
- Secret `CLOUDFLARE_ACCOUNT_ID` (shown in the Cloudflare dashboard)

### 4. First deploy (once)
Cloudflare Pages is now part of Workers. From a terminal: `npx wrangler login`, then `python build.py` and `npx wrangler deploy`. The first deploy asks you to register a workers.dev subdomain; the site is then at `ai-digest.<subdomain>.workers.dev`.

### 5. Optional: put a login in front of it (Cloudflare Access)
The live site is **public**: anyone with the link can read it, and there is no login. That is deliberate: the page shows only public papers and posts with the LLM's notes, and no secrets. Preview URLs are off (`"preview_urls": false` in `wrangler.jsonc`), so older versions are not reachable.

To limit it to you and your friends instead, add Cloudflare Access. Dashboard -> Zero Trust -> Access -> Applications -> *Add an application* -> Self-hosted:
- Easiest: Workers & Pages -> *ai-digest* -> Settings -> Domains & Routes -> `workers.dev` -> **Enable Cloudflare Access**, then edit the policy it creates.
- Policy: **Allow**, include **Emails** and list you and your friends.
- Login method: One-time PIN (a code is emailed) or Google.

Cloudflare changes menu names and free-plan limits from time to time; check the current Access page for the number of free users and whether a payment method is required.

### 6. Run it
GitHub -> Actions -> *AI digest* -> **Run workflow**. After that it runs every Monday and Thursday by itself.

## Changing the page only
The page is `digest/web/` (template, script, fonts). To try a change without crawling or LLM calls:
`python build.py --page-only` rebuilds `docs/` from `data/state.json`, then `python -m http.server 8000 --bind 127.0.0.1 -d docs` and open http://127.0.0.1:8000.
To publish it: push, then GitHub -> Actions -> *AI digest* -> **Run workflow** with **Page only** ticked.

## Tuning
- **Too noisy / too quiet:** change `keep_top` and `min_rel` per source in `feeds.json`, or the thresholds `REL_MIN`, `TOP_N`, `MUST_CAP` at the top of `digest/web/app.js`.
- **Relevance scale:** `REL_LO`, `REL_HI` and `FIELD_GATE` at the top of `digest/rank.py`, calibrated on 774 real items (60 = cosine 0.840). Re-check them if you change the embedding model: they are specific to `multilingual-e5-large`.
- **Hot:** `HOT_STARS`, `HOT_HN`, `HOT_MENTIONS` in `digest/rank.py`; fast-cited `DAYS` and `MIN_CITES` in `digest/cited.py`.
- **Weights:** `W` in `app.js` (relevance 0.55, significance 0.45). Start there if results feel off after a week.
- **New area:** add an entry with `"group": "topic"` (an AI method) or `"field"` (where AI is applied) and 3-4 descriptive sentences in `areas.json`. New items are scored against it from the next run (older items will not have a score for it).
- **New source:** add a line to `feeds.json`: `reader: rss` plus a URL, or `reader: openalex` plus a journal's `issn`. For journal feeds without dates or that list papers late, add `"dated": "seen"`; `skip` drops titles matching a regex (journal front matter).
- **High impact:** edit the `landmarks` searches of an area in `areas.json` (OpenAlex title-and-abstract syntax: `"quoted phrase"`, `OR`, `AND`, parentheses, no commas). `YEARS`, `PER_QUERY` and `MIN_CITES` are at the top of `digest/landmarks.py`.

## Cost
Per week, with two runs (estimates):
- **Embeddings (FPT):** about 2,900 new items (about 2,000 of them from the core-journal search), about 1 million tokens. Items are embedded once, whatever the schedule; at the listed price of $0.022 per million tokens (please confirm on FPT) about 2 cents a week.
- **LLM (FPT):** at most 60 items per run, so 120 a week: about 16,000 input tokens (the shared system prompt is cached, 20x cheaper) and 4,000 output tokens. Reasoning is switched off (`FPT_CHAT_THINKING`), which cuts output by about 40%. Lower `LLM_MAX` in `build.py` to spend less.
- **OpenAlex:** about 45 requests per run plus about 85 searches a week for High impact, about $0.10 a week, inside the free key's $1 a day.
- Cloudflare Workers static assets and GitHub Actions stay within free limits for this size.
