# postautomation

## News pipeline (v2)

### Mandatory step flow (reference: `pipeline/flow.py`)

Every run executes these seven stages, in this order. None can be skipped by config, env or CLI.

1. **scout** - find candidate topics -> `scout.json`
2. **gather** - resolve and fetch allowlisted sources (>= `min_sources` syndication groups) -> `gather.json`
3. **freshness** - NEW / DUPLICATE / FOLLOW_UP per topic -> `freshness.json`
4. **write** - draft articles; refuses topics without a NEW/FOLLOW_UP verdict; runs the publisher's deterministic SEO check on each draft and makes ONE retry call with the failing rule(s) if it fails (`seo_retry: none|fixed|failed` in `write.json` and counts in `summary.json`; a still-failing draft is kept and the publish gate refuses it) -> `write.json`
5. **verify** - **core facts check** (`pipeline/core_facts.py`, owner rule 2026-12-07; one implementation for writer, verifier, publish gate and reviewer): every name, place (gazetteer `config/places.yaml`), number, quote, date and time in the title, excerpt, body, SEO fields and image captions must match the sources (or, for original stories, the owner's notes + brief links): numbers exactly (1,000 = 1000 = one thousand), quotes verbatim, times equal a source time or the code's zoneinfo conversion (NPT <-> ET/PT/CT/UTC, DST-aware, e.g. `7:00 pm NPT (8:15 am ET)`), a place absent from the sources is refused, a spelling variant of a name/place is repaired to the source spelling by the verifier (recorded in `fact_findings`, also in `summary.json`). **Money (amount + currency, owner rule 2026-12-09; `pipeline/money.py`, inside the core facts check).** Every amount in the title, excerpt, body, SEO fields, captions and image-band title is normalised to (currency, exact Decimal value) - Rs/NPR/ने.रु./रु/रुपैयाँ, INR/₹, $/USD, EUR, GBP, AUD, CAD, JPY, CNY; thousand/lakh/crore/arba/kharab/million/billion and Nepali words; Devanagari digits; Indian and western grouping; compound forms - and must equal a source amount in the SAME currency ("Rs" = NPR, INR in an Indian source or with the rupee sign). Rounding only with over/more than/nearly/about/around/approximately/almost in a consistent direction ("about" within +-5%). No model-made conversions or totals: a conversion is allowed only if the source states it or code computed it from a dated `fx_rates` entry (campaign.yaml, default empty = refused) and the sentence carries the rate date. Bot: same value+currency in another notation -> rewritten to the source form; wrong value/currency in a non-core body sentence -> that sentence removed (cap `max_money_removals`); in title/excerpt/SEO/lead/caption -> hold. Users' posts: never edited, flagged with found vs expected (amount + currency). Recorded as `money_checks` (verify.json, summary.json, review.json). The writer gets a code-built FACTS TABLE and never converts dates or times itself; fact-check claims and score quality; deterministic Bikram Sambat date check (`pipeline/nepali_dates.py`: every date in title/excerpt/body/SEO fields must be in or derivable from the cited sources, every BS<->AD pair must match the converter exactly, no BS-range year used as AD; findings in `date_findings`/`date_problems`, any problem fails verification) -> `verify.json`
6. **media** - source article image (or YouTube thumbnail, Codex illustration, theme graphic) -> `media.json`; plus an OPTIONAL gallery when >= 2 good extra images are already available
7. **publish** - gated POST as `pending` -> `publish.json`

`--stage N` (1-7) redoes only stage N and requires valid files for stages 1..N-1, otherwise exit 1 with a message.
Publish refuses (listed in `summary.json` `gate_refusals` with the reason) any draft lacking: a freshness verdict
(NEW/FOLLOW_UP), >= `min_sources` syndication groups from allowlisted domains, a passed verifier result, the sources
the compact `pmst-sources` line with >= `min_sources` independent allowlisted links (plus the photo credit when the image needs one; an old-style AI-disclosure footer is refused), status `pending`, or complete SEO (SEO title <= 60, description 120-160, focus keyword in headline/excerpt and first paragraph, 5-8 tags of 2-50 chars, excerpt; deterministic, produced in `write`, checked in `publish`; canonical terms in `config/keyword_map.yaml`), or verified core facts (`facts: ...` refusal: wrong number, unsourced place/name, altered quote, wrong time conversion), or correct dates (`date: ...` refusal: wrong BS<->AD pair, BS year used as AD, date not in the sources). `summary.json` `flow` lists `{stage, status, started, ended}` per stage.
Trust: `config/campaign.yaml` `source_allowlist` (+ profile overrides) is the only trust source; `config/sources.json`
is legacy-scraper selectors only.

Design and status: `docs/plan-automation.md`.

### Source policy per category (owner decision 2026-12-07; `source_policy` in campaign.yaml, `pipeline/source_policy.py`)

| category | sources needed | what counts |
|---|---|---|
| entertainment | 1 | any trusted source (tier <= 2) OR the entertainment-only tier 3 (`entertainment_sources`: onlinekhabar.com entertainment/kala paths, ratopati.com, setopati.com kala/entertainment, plus the whole-host Nepali film portals thuloparda, artistkhabar, abfilmy, cinepati, lensnepal, thefilmnepal, thecinemanepal, nepalfilminsider, filmykhabar, cinepatra, merofilm, cinemaghar - exact host, entertainment only; filmykhabar/cinepatra/merofilm/cinemaghar block automated fetch) |
| sports | 1 | a trusted source (tier <= 2) OR an official body/scorecard (`sports_official_sources`: icc-cricket.com, cricketnepal.org.np, the-anfa.com; owner edits the list) |
| nepal-news SOFT (scout `topic_class` community, culture, diaspora, events, official) | 1 if that source is tier 1 or official/primary (`official_primary_sources`: *.gov.np, uscis.gov, state.gov, np.usembassy.gov, mofa.gov.np), else 2 | trusted tier <= 2 |
| nepal-news HARD (politics, crime, disaster, accident, health, deaths, a never-auto term, or an unknown class) | 2 independent | trusted tier <= 2; always awaiting_owner |
| any other category | `min_sources` (2) | trusted tier <= 2 |

HARD news is decided for EVERY category (a sports avalanche, a celebrity death, a cricketer's arrest): a hard `topic_class` from the scout (scout classifies every topic, no blanket "other"), or any `review.never_auto_terms` hit (now incl. flood, avalanche, landslide, earthquake/quake, missing, detained, fire, collapse, rescue, storm, drown and Devanagari बाढी, पहिरो, भूकम्प, हिमपहिरो, बेपत्ता, आगलागी, उद्धार, हिरासत) means 2 independent sources AND the reviewer never auto-publishes it (the pipeline's `hard_news` flag in content_history.json is a never-auto gate; reviewer topic_class has disaster/accident). Category-only source lists match the EXACT host (no other subdomains) and whole path segments on the decoded, normalised path (`/kala` does not match `/kalakar-politics/x`). Wire copies still count once. Tier 3 and the official sports bodies never count outside their category. The same function (`source_policy.required/evidence_tier`) runs in gather (top-up included), the publish gate (footer links too), the verifier (a single-source post must have every number/name claimed) and the reviewer (bot sources gate and human corroboration); `summary.json` `source_policy_applied` records the rule per topic. Single-source posts attribute everything ("according to reports", "the makers announced") and add nothing beyond the source. A Nepali-language source is translated faithfully: numbers (including Devanagari digits and हजार/लाख/करोड), places and dates are checked exactly against the Nepali text; transliterated names and translated quotes cannot be matched, so such a bot post is never auto-published (bucket `awaiting_owner`, "Needs your check").

### Topic discovery (discovery feeds vs trusted sources)

`discovery_feeds` (config/campaign.yaml: `{url, lang ne|en, categories nepal-news|sports|entertainment|mixed}`) are popular Nepali sites read ONLY to see what is happening: title, link, date, RSS category tags and a short summary go into the scout's single Haiku call (Nepali items come back as an English topic and English `search_query`; `discovered_via` per topic in `scout.json` and `summary.json`). Discovery is a signal, never evidence: gather still searches Google News (US + NP) for the English query and needs >= `min_sources` independent ALLOWLISTED sources. A discovery link is used as a source only when its own domain is already in `source_allowlist` (e.g. english.onlinekhabar.com, english.ratopati.com, nepalitimes.com, nepallivetoday.com); setopati, dcnepal, onlinekhabar.com, ratopati.com (Nepali), baahrakhari are discovery-only. A failing feed is logged in `summary.discovery.feed_errors` and never fails the run; feeds use the SSRF-guarded, retrying fetch (no page fetches).
Relevance and politeness (after the first discovery run): every topic must be about Nepal, Nepali people (incl. the diaspora) or Nepali works - the scout prompt says so and `nepal_relevance()` checks it deterministically (`nepal_relevance_terms`; Tamil/Bollywood/Hollywood headlines need the Nepal marker in the headline; discovery topics are Nepal by source). Bare "Kollywood" is also Tamil cinema, so the search term is "Nepali Kollywood". Discovery items bypass `include_keywords` (still `exclude_keywords` and recency), get two candidate slots per round, and items whose own link is already allowlisted come first (`[link already trusted]`: that link seeds source #1). All Google News requests (scout + gather) share one limiter: `google_news_min_interval_s` 1.5, one back-off retry on HTTP 429 (Retry-After up to `google_news_retry_after_cap_s` 10), request budgets `google_news_max_queries` 16 (scout; requested-category terms first, then shared keywords, US:en before NP:en) and `google_news_max_gather_queries` 40; counters in `summary.google_news`; when rate-limited the run leans on discovery and the shortfall says "rate-limited by Google News".

Add a feed: append `{url, lang, categories}` to `discovery_feeds` (switch all off with `discovery_enabled: false`; `discovery_max_items_per_feed` 6). Adding a TRUSTED source is a separate owner decision in `source_allowlist` (+ `publisher_names`).
`category_search_terms` (entertainment / sports / nepal-news) add Google News queries only for the categories requested in the run, at most `max_queries_per_category` (8) each, alongside `include_keywords`. `max_candidates` is 80. Expected cost change: about +$0.005 per run (a few thousand more Haiku input tokens, up to 3 x N topics returned).

Verification details (2026-12-07 replay fixes): names are normalised before matching (quote styles, trailing punctuation, job-title/organisation prefixes such as "QFX General Manager Tripti Giri" -> "Tripti Giri"); a name that matches the sources exactly is never an "unclaimed" defect. Audience-fit remarks are ADVISORY (`verification.advisory_notes`, never blocking; `shortfall` lists the blocking reason first). A contested statement presented as fact gets ONE repair pass (attribute with "according to reports"/"<person> said", or remove; the code rejects edits that add words or facts) and a re-check; only a still-unattributed one fails verification.

Verify: a sentence without a claim entry ("unclaimed") is NOT a failure by itself - numbers/names/quotes are checked directly against ALL sources by the core facts check (so only content absent from the sources fails), and the one repair pass judges such sentences against the sources (supported: nothing to do; unsupported: removed, then one re-verify; contradicted: refused). Headlines/SEO titles are never person-name checked (Title Case); only their numbers, dates, places and quotes. If every draft of a category fails verification, ONE replacement draft (next gathered candidate of that category) is written per run; its extra cost is logged in `write.json` `replacements`, `summary.replacements` and the shortfall (about $0.02-0.03 for the extra Sonnet write + verification). Publish-gate refusals are not replaced.

Dates with a weekday (`core_facts.weekday_findings`): "Sunday, December 5" is checked against the calendar (a year-less date takes the year nearest the article/source date; BS dates with Nepali weekdays are converted). A mismatch is a facts error; the pipeline drops the phrase (never guesses which half is wrong: "until ... on Sunday, December 5" becomes "in the latest weekly report", otherwise the sentence is removed) unless two sources state the same pair; a bot post that still has one is held, a human post is flagged (found vs the real weekday). Site boilerplate ("automatically translated by AI", "may contain inaccuracies") is stripped from extracted source text, such sources are recorded as `machine_translated` (gather topic, `summary.machine_translated`, `content_history.json`), and an AI/translation disclaimer in a post body is removed by the verifier/reviewer and refused by the publish gate.

Dates - every date from ANY source is double-checked, always (`pipeline/core_facts.py` + `pipeline/date_checks.py`, in the writer's facts table, verifier, publish gate and reviewer; findings in `verify.json`/`summary.json` `date_checks`): (1) weekday <-> date in all written forms ("Sunday, December 5", "Sunday 5 December", "Sun, Dec 5", "5th December (Sunday)", Nepali weekdays with BS dates); (2) BS <-> AD via the converter; (3) relative dates ("yesterday", "on Monday", "two days ago", "last week", हिजो/आज/भोलि/गत हप्ता) resolved against the SOURCE's publication date: the article keeps a relative phrase only if it is still true on the article date, otherwise it becomes the absolute date the source meant (weeks: refused); (4) plausibility: a date after the source date needs a scheduled/future sentence, a date over ~400 days old needs a historical cue, a year-less date means the most recent one; (5) cross-source agreement: sources that disagree on a date for the same event -> "Reports differ on the date" or no date (the pipeline drops the sentence, never picks one); (6) every date must be in, or derivable from, a source. Bot posts: repaired without guessing or held; human posts: only the weekday check applies against the post itself (a corroboration source is another article), flagged with the real weekday.

Source relevance (`pipeline/relevance.py`): a fetched source counts toward the source policy only if it actually covers the topic - the topic's entities (film/person/team names; generic words like nepal/film/cricket never identify a story) must appear in its title/text, plus a minimum share of the topic's other terms (`source_relevance_min_ratio` 0.5); digest pages (briefing, roundup, live updates, top stories) count only if they name the entity in full. Rejections are counted in `resolve_stats.rejected_irrelevant` and explained in the shortfall; brief links are exempt. The writer returns a structured `insufficient_sources` refusal instead of an article about missing coverage (a regex backstop catches "No source coverage..." meta articles); the refusal is a failed draft, never reaches the paid verifier, and triggers the replacement. With per-category counts, gather collects N+1 candidates per category; only N are written (duplicates skipped), the spare is written only if a draft fails.

General portals khabarhub, himalpress, nepalsamaya, nepalpress, annapurnapost and gorkhapatraonline are discovery feeds only (their story URLs carry no section path, so they are never tier 3); the film portals with a working feed (thuloparda, artistkhabar, abfilmy, cinepati) are also discovery feeds with an entertainment hint. 23 feeds are read round-robin (6 items each), the discovery share of the scout prompt is capped at 60% of `max_candidates` (100): about +1-2k Haiku input tokens (~$0.002) and roughly +15-25 s of feed fetching per run.

Reviewer date context: the independent reviewer model receives a `<date_context>` block computed by code (source publication dates, relative phrases resolved, the sources' own date problems and conflicts; `content_history.json` keeps the pipeline's `date_checks`), so a date the article derives from it is not judged contradicted. A "contradicted" sentence whose explanation is about dates is re-checked deterministically: numbers/names/places/quotes/times must still match exactly and its dates/weekday must pass the date checks - then it becomes a date note (supported); a wrong date with verified facts stays a hold marked "date wording only - facts verified" (awaiting_owner, quick to approve). When a source contradicts itself on a weekday/date the writer is told not to state it ("in its latest weekly report") and never to write filler like "on the cutoff day" (the verifier rephrases it).

### Writing style: attribution (owner rule 2026-12-07)

Bot body text does not name news outlets ("according to ABC News"). It attributes to the primary actor when the source names one ("officials said", "<Title> <Name> said", "the IOM said", quotes verbatim), otherwise neutrally ("according to reports", "local media reported"); conflicts read "Reports differ on <fact>: one said X, another said Y". Exception: one outlet's own exclusive/original reporting (interview, investigation, documents, poll) keeps its name. The footer `Sources:` line is the credit and is unchanged; claims still map to `source_idx` internally, and no gate/verifier/reviewer check requires an outlet name in the body. "My story" posts say "PMST US-Nepal" only for first-hand reporting. Human posts are never edited.

### Why nothing posted - triage

Start with `runs/<run_id>/summary.json`:
- `why_nothing_posted` (live runs with no post) is a one-line answer; `shortfall.<category>` = `{requested, posted, reasons:[{topic, stage, reason, detail}]}` in plain English (also printed as `SHORTFALL ...` lines at the end of the log).
- `gather.json` `dropped[].detail` has the facts behind a gather drop: `usable` trusted domains, `non_article` pages skipped, `fetch_failures` (domain, error, tries), `topup`, `not_allowlisted`. `resolve_stats` counts `skipped_non_article`, `topup_attempts`, `topup_successes`; `fetch_retries` = `{retries, recovered, gave_up[]}`.
- `scout.json` `excluded_low_fit` = topics kept out of a category because `category_fit` < `scout_min_category_fit`.

Common causes:
| symptom | cause | who |
|---|---|---|
| "only 1 trusted source" | the story was covered by one allowlisted publisher; other links were from sites not on the list | owner decision (allowlist / `min_sources` / syndication = one source are NOT changed by the pipeline) |
| "<domain> link was a video/gallery/live page" | non-article page; the publisher's own article is tried via its feed, else skipped | working as designed; add a pattern to `non_article_path_patterns` if a new page type appears |
| "<domain> connection failed after 3 tries" / "timed out" | transient network error survived 2 retries (1 s, 3 s backoff) | not a bug unless it repeats for one domain (then check that site / VPN) |
| "<domain> refused access (HTTP 403)" | publisher blocks the fetch; never retried | owner decision (drop the domain from the allowlist or accept) |
| "extra search ... added nothing" | the one top-up search (headline + allowlisted `site:` operators, US+NP) found no second trusted source | normal for niche stories |
| "category fit 0.2 is below 0.6" | the scout would have forced a weak topic into the category | by design; an unfilled category is fine; tune `scout_min_category_fit` |
| "the scout found only k topic(s)" | too few trending topics for that category | normal; widen `include_keywords`/`max_candidates` only if it repeats |
| "already covered ..." | freshness DUPLICATE | by design |
| `decoder.failures` / `call_budget_exhausted` | Google News decoder limits | bug-ish: raise `MAX_CALLS` only after looking at the log |

Replacement topics: with `--counts` the scout returns up to 3 x N candidates per category and gather walks them until N are gathered, so a dropped topic is replaced by the next candidate at no extra writing cost.

### Per-category counts (`--counts`)

`python -m pipeline.run --target prod --counts entertainment=2,nepal-news=1,sports=1 [--max-posts N] [--dry-run | --set dry_run=false]`
- keys from `entertainment, nepal-news, sports`, each 1..5, no duplicates, total <= 15; anything else exits 2.
- scout keeps only the selected categories and aims for 2x each category's own count; gather, media and publish cap every
  category at its count; `--max-posts` is still a hard global cap. A category with fewer qualified topics just produces
  fewer posts (see `per_category_counts`).
- exclusive with `--categories/--per-category` (legacy flags, converted to counts internally) and with `--brief`.
- `summary.json`: `requested: {counts, categories, per_category}` and `per_category_counts: {cat: {written, posted, refused}}`.
  The dashboard's per-category selection is the normal way to start a run.

### "My story" (brief) mode

The dashboard writes `briefs/<brief_id>/brief.json` (+ `images/img1..img5.(jpg|png|webp)`; `briefs/` is gitignored) and runs
`python -m pipeline.run --target prod --brief <brief_id> [--dry-run | --set dry_run=false]` (also via `run_pipeline.bat`).
`brief_id` matches `^[0-9]{8}T[0-9]{6}Z$`. `brief.json` keys (no others allowed): `id, created_at, category, basis, topic (5-200),
details (<= 8000), links (<= 10 http/https), language "en", images [{file, caption <= 300, credit <= 200, rights_confirmed}]`.
Images: <= 10 MB, must be real jpeg/png/webp (Pillow verify + bomb guard); only `rights_confirmed: true` images are used.
Brief text is untrusted data for the models (same delimiter/escaping as sources). One article per brief; same seven stages:
- **scout** builds the single topic from the brief. **freshness** unchanged (duplicate / follow-up rules apply).
- `basis: research` - Google News (US + NP) for the topic plus the brief links if allowlisted; normal allowlist/tier/syndication and
  `min_sources` rules (fewer -> refused as today). The notes are extra context only.
- `basis: original` - the owner is the first-hand source: sources = the notes (source 0, "PMST US-Nepal reporting") + readable brief
  links (they may support, not required); the writer writes ONLY from them (quotes only verbatim, no outside facts), the verifier
  removes whole sentences the notes/links do not support (more than a third, or a contradiction, fails the gate). The footer is
  `Source: PMST US-Nepal reporting[ · <brief link names>][ · Photos: <credits>]` inside the same `pmst-sources` section (accepted only
  for original stories; `publisher.sources_line(..., original=True)`).
- **media**: first photo = featured image (`imageKey media/u/<uuid>`), the others are uploaded and embedded as
  `<figure class="pmst-photo"><img src="<media_cdn>/media/u/<uuid>/card.webp" alt=caption><figcaption>caption - credit</figcaption></figure>`
  after the best-matching paragraph; credit defaults to `Photo: PMST US-Nepal`. The sanitizer keeps an `img` only with that CDN URL
  shape. No usable photo -> the normal chain (allowlisted og -> Commons -> title card).
- `content_history.json` and `summary.json` record `brief_id`, `basis`, `brief_hash`, `notes_hash`. The reviewer re-checks original
  posts against the stored notes (separate Haiku faithfulness check, hash must match), the footer shape, CDN-only captioned images,
  dates, facts, SEO and the never-auto floor: pass -> publish; fixable -> fix then publish; otherwise hold. Research-basis brief
  posts get the normal bot review.

    python -m pipeline.run --profile test --dry-run
    python -m pipeline.run --profile diaspora-us-2026w --set max_articles_per_run=2 --set dry_run=false
    python -m pipeline.run --run-id <id> --stage 3 --force     # redo one stage of an existing run

Exit codes: `0` ok, `1` input error (e.g. missing earlier stage file), `2` budget exceeded or run outside the profile's
`experiment_start..experiment_end` window (logged as an error, never a silent 0). `--stage N` / `--force` moves
the freshness/write/verify file being redone to `*.json.bak`. Each run also writes `runs/<run_id>/summary.json` (spend, Google News link-resolution
counts, fetch errors, per-topic write failures).

The `test` profile never posts: it forces `dry_run: true` (previews only) and caps spend at $0.25. The poster only ever
sends `status: pending`; `approval_mode: auto` logs a warning and still sends `pending` (auto-publish belongs to the
future reviewer). `--set` accepts comma-separated strings for list keys (`--set regions=US,NP`); unknown keys error.

Config layers (later wins): `config/campaign.yaml` -> `profiles/<name>.yaml` -> `PMST_<KEY>` env -> `--set k=v`.
Each run writes `runs/<run_id>/{config,scout,gather,write,media,publish,usage}.json` and, in dry-run,
`preview_<slug>.html`. Defaults are safe: `dry_run: true`, `approval_mode: manual` (articles are POSTed as `pending`).
Env: `AUTOMATION_ENABLED` (kill switch), `MAX_POSTS_PER_RUN`, `--target` (run_pipeline.bat; a persistent PMST_TARGET env var is ignored). Tests: `python -m pytest tests`.

### Targets, credentials and secrets

    python -m pipeline.run --target local --profile test --dry-run          # default target: local
    run_pipeline.bat --target prod --profile diaspora-us-2026w --set dry_run=false --max-posts 1   # first live test

`--target local|prod` selects `api.local` / `api.prod` in `config/campaign.yaml` (non-secret: base URL, Cognito pool and
client ids, region, media CDN). `local` = the docker stack (`http://localhost:8080`, cognito-local on `:9229`).
`--categories <csv of entertainment,nepal-news,sports>` and `--per-category N` (1..5) pick what a run covers (the local
dashboard sends them; it is the normal way to trigger a run): the scout keeps only those categories and aims for N topics each,
and gather/write/publish are capped at categories x N for that run (`--max-posts` still applies as a hard cap). An unknown
category exits 2. `summary.json` records `requested` and `per_category_counts` (written/posted/refused). Footer publisher
names come from `publisher_names:` in `config/campaign.yaml`.
`--max-posts N` overrides `max_articles_per_run`. Login is Cognito `USER_PASSWORD_AUTH` (no client secret) with the ID token.

**No passwords or API keys are read from env or the repo.** They live in owner-only `KEY=VALUE` files (UTF-8, `#` comments
ok) in `%USERPROFILE%\.pmst\`; the run logs the file path and username only, never values. A missing or incomplete file
stops the run with an error naming the path.

| File (default) | Override env var | Keys |
|---|---|---|
| `newsdesk.env` (poster bot, role user, server forces pending) | `PMST_POSTER_CREDENTIALS_FILE` | `COGNITO_USERNAME`, `COGNITO_PASSWORD` |
| `reviewbot.env` (reviewer, `pipeline.review`) | `PMST_REVIEWER_CREDENTIALS_FILE` | `COGNITO_USERNAME`, `COGNITO_PASSWORD` |
| `anthropic.env` | `PMST_ANTHROPIC_KEY_FILE` | `ANTHROPIC_API_KEY` |
| `youtube.env` (optional: absent = YouTube sources skipped) | `PMST_YOUTUBE_KEY_FILE` | `YOUTUBE_API_KEY` |

The owner creates `anthropic.env` and `youtube.env` themselves, one line each, placeholder shown:

    ANTHROPIC_API_KEY=sk-ant-REPLACE_ME
    YOUTUBE_API_KEY=REPLACE_ME

Env vars `ANTHROPIC_API_KEY` / `YOUTUBE_API_KEY` still override the files for development.

### Post images (owner plan 2026-12-08 night - the licensing policy was removed; the owner accepts the copyright risk)

Chain (`media.py`): (1) trailer / song / release topics: the official YouTube thumbnail, credit `Image: <channel> / YouTube`; (2) every other post: the SOURCE article's
main image (`source_images.py`: og / twitter image or the first large in-article image, primary source first, any publisher incl. agencies), fetched through the
SSRF-guarded download, re-hosted by the normal upload (never hotlinked, never `featuredImage`), technical guards only (decodable, >= 600 px, not blank / logo / placeholder),
credit `Photo: <photographer> / <publisher>` (caption, IPTC / EXIF, English + Nepali patterns) else `Photo: <publisher>`; (3) only when none exists: Codex illustration
(`codex_images.py`, local Codex CLI, soft news, credit "Illustration (AI-generated)"; the A-creative image is saved to `image_review_dir` for review only) -> Commons photo
(drugs / nudity / violence filter only) -> code-drawn theme graphic (`theme.py`, Lucide icons in `assets/icons`) -> plain card.
Published image = 1080x1080 square: picture on top (full height, sides trimmed, tall images on a blurred fill), no badge / logo / site text, dark band with the post
title (<= 3 lines) and the small credit line. The footer keeps the credit. The reviewer never holds a bot post for an image (any `Photo: ... / ...` credit is accepted; no image
-> the same chain attaches one). Config: `codex_images`, `codex_images_in_dry_run`, `codex_timeout_s`, `codex_max_posts_per_run`, `image_review_dir`, `image_chain`.
Details: `/news-image` skill.

### Scheduling on Windows (Task Scheduler)

Runs `run_pipeline.bat` every 3 hours. All arguments are passed to `pipeline.run` unchanged, so the profile is given
explicitly (`run_pipeline.bat --profile test --set dry_run=false`). Output is appended to
`runs\logs\pipeline_YYYYMMDD.log` and the exit code is Python's. The `test` profile never posts; to create pending
drafts use the campaign profile with `--set dry_run=false`:

    schtasks /Create /TN "PMST News Pipeline" /SC HOURLY /MO 3 /TR "\"D:\pmst-services\postautomation\run_pipeline.bat\" --profile test" /F

Remove with `schtasks /Delete /TN "PMST News Pipeline" /F`. Create the venv first:
`python -m venv .venv-pipeline && .venv-pipeline\Scripts\pip install -r requirements.txt`.

### Python and dependencies

**Supported Python: 3.11 to 3.14** (`googlenewsdecoder` requires >=3.11; the legacy 3.10 target no longer installs). `requirements.txt` is the human-edited source (compatible ranges). `requirements-lock.txt` is the hash-pinned full resolved set generated with `pip-compile --generate-hashes --allow-unsafe requirements.txt`; install reproducibly with `pip install --require-hashes -r requirements-lock.txt`. Regenerate after editing requirements.txt.

### Scheduling

Runs locally via `run_pipeline.bat` + Windows Task Scheduler (see above). No GitHub Actions workflow runs the pipeline; credentials stay local only. `runs/` is never committed.


### Bikram Sambat (BS) dates (`pipeline/nepali_dates.py`)

Owner rule 2026-12-06: no wrong date is ever published. LLMs never convert BS to AD. One deterministic converter
(`nepali-datetime`, BS 1975-2100; anchors tested: 1 Baisakh 2081 = 2024-04-13, 2082 = 2025-04-14, 2080 = 2023-04-14).
`detect_dates` finds BS and AD dates (Devanagari/Latin digits and month names; 4-digit years >= 2070 are BS unless marked AD).
- **writer** gets a code-built DATE TABLE from the sources and must copy BS exactly, use only table AD values, format
  `Mangsir 15, 2081 BS (November 30, 2024)`.
- **verifier + publish gate** refuse: a date not in/derivable from the cited sources, a BS<->AD pair that differs from the
  converter, a BS-range year used as AD.
- **reviewer**: bot post with a wrong AD value -> only that AD span is replaced with the converter value (reason recorded);
  human post -> hold with the found text and the expected value; the body is never edited.

## Reviewer (Phase 2, moderator bot)

Bot decision table (owner rule 2026-12-08: "for OUR posts the reviewer should fix and publish unless it is very critical; for other users never update, only flag"):
- FIXED then published (`fix_then_publish`; every fix is a PUT, then re-GET, then ALL gates again plus a model re-verification of the changed text): date/weekday wording problems (phrase dropped or rephrased, never guessed: "until ... on Sunday, December 5" becomes "in its latest weekly report", an adverbial "on Monday, December 9" is dropped, a date that is the object of its sentence is not repaired), a contradicted or unsupported sentence that is NOT core (removed whole; unsupported ones still need the pipeline record's agreement; `max_removed_fraction` applies), contested statements without attribution (the pipeline's repair pass), placeholder filler ("on the cutoff day"), dates not in any source, SEO fields/tags, footer, AI/translation disclaimer, name/place spelling variants and time conversions.
- CRITICAL (hold: `awaiting_owner` / `not_recommended`, never auto-fixed): hard news / never-auto topics; a contradicted or unsourced CORE sentence (the lead, anything overlapping the title/excerpt, the headline figure, a block quote); more than `max_removed_fraction` to remove; copying; agency/press image or missing credit; freshness duplicate; source-policy failure; any repair that fails re-verification.
Human posts are unchanged: never edited, published if qualified, otherwise flagged with the reasons.

### Chained review and the three owner buckets

After EVERY LIVE `pipeline.run` (Flow v3, owner 2026-12-11: unconditional - also when nothing was posted and after a failed run) `run.py` immediately reviews this run's posted ids first and then the rest of the pending queue, bot AND real users' posts (`pipeline.review.chain`: same `--target`, single flow, bot `min_age_minutes` 0, all gates, daily cap, `reviewHash`/409 rules unchanged; users' posts are flag-only). Only a dry run never chains. There is no `--no-review` flag and no `auto_review_after_post` switch; if `runs/review.lock` is busy the chain is recorded as `review deferred` and the posts stay pending for the normal review. `summary.json` gets `review: {chained, run_id, published[], awaiting_owner[], not_recommended[]}` and `outcome` ("posted 2: 1 published, 1 waiting for your approval - deaths topic"), also printed at the end of the log.

Bot posts end in one of three buckets (`bucket` + `owner_reason` per article in `runs/review_<id>/review.json`; nothing is deleted or rejected):
- `published` - all checks passed (including fix_then_publish).
- A BOT post on a never-auto topic (terms or topic class) is NOT short-circuited any more (owner decision 2026-12-07): it gets the full deterministic gates, core facts, dates, the independent Haiku sentence check (one extra Haiku call, inside `token_budget_usd_per_run`) and the usual fixes (agreed unsupported sentences, AD date span, SEO fields, footer) with the normal PUT + re-GET + hash rules - but it is NEVER published. If everything passes it is `awaiting_owner` with "Sensitive topic (...) - needs your approval. Independent check: 3/4 sentences supported, facts OK, fixed: ..." (also `check_summary` in review.json and `check` in awaiting_owner.json); if a hard gate fails it is `not_recommended` with the sensitive reason first. Human never-auto posts still short-circuit to hold.
- `awaiting_owner` - doubt but worth publishing: never-auto topic class/terms (deaths, politics, crime, health...), partial corroboration (a few unsupported sentences while sources still meet `min_sources`), daily cap / deferral, a technical stop. Stays pending with a one-line reason and what to check.
- `not_recommended` - failed a hard gate (unsourced core facts, wrong dates, footer/source rule, freshness duplicate, contradicted claims, SEO that cannot be fixed). Stays pending; edit or delete it on the site.
Human posts keep publish / flag_for_author / hold (`flagged_for_author`, `hold`; a hold for a never-auto topic is `awaiting_owner`).
`runs/awaiting_owner.json` is the rolling list the dashboard reads (`id, title, slug, created, bucket, reason, review_run_id`); entries are re-checked through the API at the next review run and dropped when the article is no longer pending.
Not implemented: a model-confidence bucket (the model returns no confidence) and "near the daily cap" (only a reached cap defers).



    run_review.bat --target prod [--ids <id,...>] [--ignore-lookback]
    python -m pipeline.review --target local|prod [--ids a,b] [--ignore-lookback] [--lookback-hours 48] [--max N]

ONE review mode (owner decision 2026-12-07). Our bot's posts are enforced: fix (unsourced sentences with pipeline-record
agreement, wrong AD date span, SEO/tags, footer) and publish, or hold. Real users' posts are advisory: content and SEO
fields are NEVER edited; the only writes are the flag (`[Needs update] ` title prefix + `Review: <reasons> — ` excerpt
prefix, status stays pending), restoring the author's excerpt after they cleared the marker, and publishing as written.
SEO-only weaknesses on human posts are report notes, not reasons to flag. Politics/crime/health/deaths on a human post
-> hold for the owner (no flag, no publish). 3rd flag -> hold. Troubleshooting: hidden `--report-only` writes the report
but never PUTs/PATCHes (`--advisory` is a deprecated alias; `--enforce` is a no-op).

Logs in as the review bot (`reviewbot.env`, role moderator; the newsdesk file is never read). `--target prod`
must be explicit; the default is `local`. Exit codes 0 ok, 1 input/login, 2 budget.
- **Scope:** `GET /articles/all?status=pending` created within `--lookback-hours` (`review.lookback_hours`, 48) and never
  reviewed before (`runs/review_history.json`; once reviewed = out forever, even if still pending or edited). `--ids` skips
  the lookback only (still pending, still never reviewed). Advisory runs record separately and never mark reviewed.
- **Per article:** `GET /articles/id/{id}` (keep `reviewHash`); bot = `authorId` in `review.bot_author_ids` (display name never used), else human.
  Deterministic gates for both: category in `review.site_categories`, no `exclude_keywords`, SEO contract (same
  `publisher.seo_check`), never-auto topics (politics, crime, health, deaths: `review.never_auto_categories/terms` + the
  model's `topic_class`), dates (above), freshness vs the live site (reuses `pipeline/freshness.py`).
  Bot: compact sources line with >= `min_sources` allowlisted independent sources that still load, image credit
  (an imageKey with no credit is accepted only as a branded card, flagged), Haiku re-checks every sentence against the
  re-fetched sources (`supported / supported_other_source / unsupported / contradicted`).
  Human: Haiku extracts key claims, Google News (both editions) is searched for independent allowlisted coverage, each claim is
  corroborated / uncorroborated / contradicted; copying (5-word shingle overlap >= `review.shingle_overlap_max` 0.6) and
  external-image credit are gates. Prompt: `pipeline/prompts/reviewer.md` (never the writer/verifier prompts).
- **Decisions:** bot = fix and publish (`publish` / `fix_then_publish`) or `hold`. Human = `publish` (as written), `flag_for_author` or `hold`. `flag_for_author` (human posts, author-fixable failures: claims, dates, copying, image credit, excluded terms) PUTs `[Needs update] ` + title and `Review: <reasons> — ` + excerpt (<= 280 chars, fixed templates + the specific finding; body/tags/SEO untouched; originals stored in `review_history.json` and the report). A flagged post is reviewed again only when its reviewHash changed AND the title marker was removed (within 30 days of the flag); the 3rd failure holds for a human moderator. Posts whose title starts `[Needs update]` or excerpt starts `Review:` are never published. Nothing is ever
  rejected or deleted. Contradicted, uncorroborated key claim, never-auto topic, any failed non-fixable gate or any error -> hold.
- **Allowed fixes (bot posts; `--report-only` lists them as proposed):** bot - remove ONLY whole sentences flagged unsupported by the reviewer AND confirmed by the pipeline's own verifier record in `content_history.json` (no record = hold; exact sentence, exactly once, <= `review.max_removed_fraction` of the body), replace a wrong AD date value, rewrite seoTitle/seoDescription/
  seoFocusKeyword/tags (headline only if needed for the focus-keyword rule); bot - an old-style footer (list + AI line) is rebuilt as the compact line from the SAME links/credit (`footer` fix); human - none (no content/SEO edits; only the flag, excerpt restore and publish). Every fix carries a reason. Applied with `PUT /articles/{id}` (status untouched, changed fields +
  title/slug/content), then re-GET (new hash), all gates again, re-GET + hash compare, `PATCH /articles/{id}/status`. A 409
  CONTENT_CHANGED or a hash drift stops that article (recorded, never retried).
- **Limits:** `review.max_publish_per_day` (5, UTC day), `review.min_age_minutes` (0, bot) / `min_age_minutes_human` (30), exclusive `runs/review.lock` (stale after 30 min), `--ids` still obeys the lookback unless `--ignore-lookback`. Human claims must each quote a body span and cover >= `review.human_min_claim_coverage` (0.7) of the factual sentences; an external image needs a credit line in the same or next block. Before every PUT the article is re-fetched and the write stops if its reviewHash changed since the review began (the API PUT has no hash precondition yet: server-side follow-up for pmst-api). Deferred (cap/age) and errored
  articles are not recorded as reviewed.
- **Reports:** `runs/review_<run_id>/{review.json,report.md,usage.json,config.json}` + one summary line per article on stdout.

## Optional photo gallery

**Optional gallery (owner 2026-12-09; `pipeline/gallery.py`).** The featured image is the default flow; a gallery is OPTIONAL and OPPORTUNISTIC: added only when `gallery_min_images` (2) good EXTRA images are ALREADY available from what the pipeline fetched for this post (other in-article/og images of the post's relevance-gated source pages, primary first; the official YouTube thumbnail if already found) - no new searches or page fetches, image downloads capped by `gallery_max_fetches_per_post` (8). Same guards as the featured image (SSRF-guarded fetch, size/bomb limits, decodable, >= `gallery_min_width` 600 px, low-information guard) + dHash de-dup vs each other and the featured image; max `gallery_max_images` (6). Each re-hosted via the normal upload and sent as `galleryImages` = a JSON-array STRING of `media/u/<uuid>` keys (ArticleRequest.galleryImages; the site shows max 6, skips the featured image, has no captions), credits as a compact deduplicated ` · Gallery: <credit>; <credit>` segment of the footer sources line. Never blocks: any problem -> no gallery + a note; `summary.json` item `gallery` = {count, credits, skipped, status}. The reviewer accepts gallery images/credits (keeps the Gallery segment on footer rebuilds), never holds/flags for them and never adds galleries itself. `python -m pipeline.reimage --target prod --ids <id> --gallery [--apply]` adds one to a published bot post (preview first; reviewHash check, verified PUT, never the status).
