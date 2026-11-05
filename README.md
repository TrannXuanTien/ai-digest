# AI Reading Digest (v2)

A private daily page of the AI papers and posts most relevant to you. Every morning it:

1. **Finds** new items: all new arXiv papers in the chosen categories (windowed, paginated), Hugging Face Daily Papers, Hacker News, and RSS feeds from blogs, newsletters and magazines. Feeds and public APIs only: no page scraping, no PDF downloads.
2. **Reads** the title and abstract of each new item and turns it into an embedding (FPT `multilingual-e5-large`), then scores it against each AI area (LLM, Agents, RAG, ...) as a 0-100 percentile.
3. **Measures hotness** from community signals: Hugging Face upvotes, Hacker News points, mentions in newsletters, GitHub stars. Items stay in the pool for 10 days and are re-scored daily, so a paper that takes off on day 3 shows up under **Rising**.
4. **Asks the LLM once per item** (FPT `Llama-3.3-70B-Instruct`, batches of 12, at most 60 items a day) for a significance score 0-10, a one-line reason, and a MUST READ flag (rare, needs 9+).
5. **Keeps a High impact list** (weekly): for each area, the most-cited papers of the last 3 years from Semantic Scholar (searches under `landmarks` in `areas.json`), plus every MUST READ that the community confirms (hotness 50+). Nothing in this list is ever removed.
6. **Publishes** a static page. Each reader picks their AI areas, post types and sources in the page; the ranking happens in their browser from the scores computed above. Everything links to the original site.

If the embedding service is down it falls back to keyword matching; if the LLM is down it publishes without MUST READ tags. The page says so in a banner.

## Files

| File | Purpose |
|---|---|
| `feeds.json` | Sources, their post type, and how many items to keep from each. |
| `areas.json` | The AI areas (each is described by a few sentences that get embedded). The page buttons follow this file. |
| `build.py` | The daily pipeline. `python build.py --selftest` checks your FPT key and model names. |
| `digest/` | Fetchers, FPT client, ranking, page writer, and the web page (`digest/web/`). |
| `data/state.json` | Memory of what was already seen and scored (created automatically). |
| `.github/workflows/daily.yml` | Runs everything at 07:00 Vietnam time and deploys to Cloudflare (Workers static assets, see `wrangler.jsonc`). |
| `tests/` | Offline tests with a fake FPT server: `python tests/test_pipeline.py`. |

## Setup

### 1. Check your FPT key (on your own computer)
```bash
export FPT_API_KEY="your-key"        # Windows PowerShell:  $env:FPT_API_KEY="your-key"
python build.py --selftest
```
You want to see `embeddings OK ... dims=1024` and `chat OK`. If it fails, the error says whether the path or model name is wrong; override with `FPT_API_PREFIX`, `FPT_CHAT_MODEL`, `FPT_EMBED_MODEL` (defaults: `/v1`, `Llama-3.3-70B-Instruct`, `multilingual-e5-large`). Never paste the key into code, chat or a commit.

### 2. Try it locally
```bash
python build.py                 # first run takes a few minutes (arXiv asks for one request per 3 s)
python -m http.server -d docs    # open http://localhost:8000
```

### 3. GitHub
Create a **private** repo and push this folder. Then **Settings -> Secrets and variables -> Actions**:
- Secret `FPT_API_KEY`
- Secret `CLOUDFLARE_API_TOKEN` (Cloudflare dashboard -> My Profile -> API Tokens -> Create Token -> template *Edit Cloudflare Workers*)
- Secret `CLOUDFLARE_ACCOUNT_ID` (shown in the Cloudflare dashboard)

### 4. First deploy (once)
Cloudflare Pages is now part of Workers. From a terminal: `npx wrangler login`, then `python build.py` and `npx wrangler deploy`. The first deploy asks you to register a workers.dev subdomain; the site is then at `ai-digest.<subdomain>.workers.dev`.

### 5. Make it private for you and your friends (Cloudflare Access)
Dashboard -> Zero Trust -> Access -> Applications -> *Add an application* -> Self-hosted:
- Easiest: Workers & Pages -> *ai-digest* -> Settings -> Domains & Routes -> `workers.dev` -> **Enable Cloudflare Access**, then edit the policy it creates. Also turn **Preview URLs** off on the same page so older versions are not public.
- Policy: **Allow**, include **Emails** and list you and your friends.
- Login method: One-time PIN (a code is emailed) or Google.

Cloudflare changes menu names and free-plan limits from time to time; check the current Access page for the number of free users and whether a payment method is required.

### 6. Run it
GitHub -> Actions -> *Daily AI digest* -> **Run workflow**. After that it runs every morning by itself.

## Tuning
- **Too noisy / too quiet:** change `keep_top` and `min_rel` per source in `feeds.json`, or the thresholds `REL_MIN`, `TOP_N`, `MUST_CAP` at the top of `digest/web/app.js`.
- **Weights:** `W` in `app.js` (relevance 0.45, significance 0.35, hotness 0.20). Start there if results feel off after a week.
- **New AI area:** add an entry with 2-3 descriptive sentences in `areas.json`. New papers are scored against it from the next run (older items will not have a score for it).
- **New source:** add a line to `feeds.json` (`reader: rss` plus a URL). For journal feeds without dates or that list papers late, add `"dated": "seen"`.
- **High impact:** edit the `landmarks` searches of an area in `areas.json` (Semantic Scholar syntax: `"quoted phrase"`, `|` for OR). `YEARS`, `PER_QUERY`, `MIN_CITES` and `BREAKTHROUGH_HOT` are at the top of `digest/landmarks.py`. An optional `S2_API_KEY` secret avoids Semantic Scholar's shared rate limit.

## Cost
Embeddings: roughly 1,000-2,000 abstracts a day, about 0.4-0.7 million tokens. At the listed price of $0.022 (if that is per million tokens, please confirm on FPT) this is about a cent a day. The LLM reads at most 60 items (about 25,000 input tokens) a day. Cloudflare Workers static assets and GitHub Actions stay within free limits for this size.
