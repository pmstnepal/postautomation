# Entertainment Content Automation Plan

~~> **Status 2026-11-21:** v2 pipeline (Anthropic) exists only uncommitted in the working tree; never run end-to-end; nothing scheduled. Plan: roadmap P0–P4 in `D:/pmstmigrate/src/doc/pmst-roadmap.md` §3.~~ **Corrected 2026-12-06:** v2 is committed and pushed on `feature/postautomation` (`72e5ad6`, `694791c`, `f05dd1c`); dry runs only, 0 drafts; no live post; nothing scheduled. Current status: "Status 2026-12-06" at the end of this file and handbook §13.3 (reason: committed and pushed).

## Overview

This document outlines the complete automation strategy for the Nepali Entertainment Content Automation System. The system scrapes news and video content from various sources, processes it with AI, and publishes to multiple platforms.

---

## System Architecture

### Core Components

| Component | Purpose | File |
|-----------|---------|------|
| **Orchestrator** | Main execution controller | `main.py` |
| **Config Manager** | Configuration and settings management | `utils/config_manager.py` |
| **Content Logger** | Tracks processed content to prevent duplicates | `utils/content_logger.py` |
| **Spread Algorithm** | Filters trending content based on velocity | `utils/spread_algorithm.py` |
| **News Scrapers** | Extracts news from configured sources | `scrapers/news_scraper.py` |
| **Video Scrapers** | Extracts video content from YouTube | `scrapers/video_scraper.py` |
| **Image Processor** | AI-powered image recreation | `ai_processors/image_processor.py` |
| **Content Processor** | AI content enhancement and SEO | `ai_processors/content_processor.py` |
| **Cognito Client** | AWS Cognito authentication | `api_integration/cognito_client.py` |
| **PMST API Client** | Posts content to PMST platform | `api_integration/pmst_api.py` |
| ~~**Blogger Poster**~~ | ~~Posts to Blogger platform~~ (removed 2026-12-09: owner does not use Blogger, out of scope) | ~~`blogger_news_poster.py`~~ |

---

## Automation Workflow

### Phase 1: Authentication
1. Authenticate with AWS Cognito using configured credentials
2. Obtain tokens for PMST API access
3. ~~Validate Blogger OAuth credentials (if enabled)~~ (Blogger removed 2026-12-09)

### Phase 2: Content Discovery
1. Scrape news from configured Nepali entertainment sources
2. Scrape trending videos from YouTube (if enabled)
3. Filter out already processed content using content_id
4. Limit to `max_news_articles` and `max_videos` per run

### Phase 3: Trending Analysis
1. Apply spread algorithm to filter viral/trending content
2. Calculate velocity scores based on engagement metrics
3. Rank content by trending potential
4. Select top N items based on velocity_threshold

### Phase 4: AI Processing
#### News Articles:
1. Extract trending keywords from title and content
2. Optimize title for SEO and engagement
3. Enhance content with better formatting
4. Generate SEO metadata (title, description, keywords)
5. Recreate featured image using AI (if enabled)
6. Create optimized excerpt

#### Videos:
1. Extract keywords from title and description
2. Optimize video title
3. Enhance video description
4. Generate video SEO metadata
5. Recreate thumbnail using AI (if enabled)

### Phase 5: Content Publishing
1. Check for duplicate articles by slug
2. Map processed content to API article format
3. Post to PMST API with all metadata
4. Log successful/failed posts
5. Update content logger to prevent reprocessing

---

## Configuration

### Main Config (`config/config.json`)

```json
{
    "run_frequency_minutes": 60,
    "max_news_articles": 5,
    "max_videos": 5,
    "velocity_threshold": 100,
    "ai_image_generation": true,
    "enable_video_processing": true,
    "cognito_pool_id": "your-pool-id",
    "cognito_client_id": "your-client-id",
    "api_base_url": "https://your-api-domain.com",
    "openai_api_key": "your-openai-key",
    "youtube_api_key": "your-youtube-key"
}
```

### Source Configuration (`config/sources.json`)

Define news and video sources with:
- Source name and URL
- Scraping selectors
- Category mappings
- Content filters

---

## Execution Schedule

### Recommended Schedule

| Task | Frequency | Trigger |
|------|-----------|---------|
| News Scraping | Every 3 hours | Local Task Scheduler (`run_pipeline.bat`) |
| Video Processing | Every 3 hours | Local Task Scheduler (`run_pipeline.bat`) |
| Trending Analysis | Real-time during run | Automatic |
| AI Processing | Real-time during run | Automatic |
| Publishing | Real-time during run | Automatic |
| Statistics Report | Daily | Email/Slack notification |

### Scheduling

Runs locally via `run_pipeline.bat` + Windows Task Scheduler; credentials local only. No GitHub Actions scheduling.

---

## Monitoring & Logging

### Log Files
- `entertainment_automation.log` - Main execution logs
- ~~`news_log.json` - Processed content tracking~~ (Blogger log, removed 2026-12-09)

### Statistics
The system tracks:
- Total content processed
- Successfully posted articles
- Failed posts with error details
- Success rate percentage
- Source-wise breakdown

### Health Checks
- Authentication status
- API connectivity
- Source availability
- Rate limiting compliance

---

## Error Handling

### Retry Strategy
- Network errors: 3 retries with exponential backoff
- API rate limits: Wait and retry after delay
- Authentication failures: Alert and halt

### Failure Escalation
1. Log error with full context
2. Mark content as failed in logger
3. Continue with next item
4. Report statistics at end of run

---

## Content Deduplication

### Methods
1. **Content ID Hashing** - MD5 hash of normalized content
2. **URL Tracking** - ~~Store processed URLs in `news_log.json`~~ (removed 2026-12-09; the pipeline uses runs/content_history.json)
3. **Slug Checking** - Verify article doesn't exist in PMST API
4. **Title Similarity** - Fuzzy matching for near-duplicates

---

## Platform Integrations

### PMST API
- RESTful API for article creation
- Cognito authentication (JWT tokens)
- Image upload support
- Category and tag management

### ~~Blogger~~ (removed 2026-12-09, out of scope)
- OAuth 2.0 authentication
- HTML content posting
- Image embedding
- Scheduled publishing support

---

## AI Processing Details

### OpenAI Integration
- **Model**: GPT-4 for content enhancement
- **Image**: DALL-E for image recreation
- **Cost Optimization**: Token usage tracking
- **Prompt Templates**: Configurable for Nepali entertainment

### SEO Optimization
- Focus keyword extraction
- Meta title generation (50-60 chars)
- Meta description (150-160 chars)
- Heading structure optimization
- Internal linking suggestions

---

## Deployment

### Local Development
```bash
pip install -r requirements.txt
python main.py
```

### Docker
```bash
docker-compose up -d
```

### Production
- Environment variables for secrets
- Volume mounts for logs
- Health check endpoints
- Resource limits

---

## Future Enhancements

### Planned Features
1. **Multi-language Support** - English/Nepali content
2. **Sentiment Analysis** - Filter negative news
3. **Image Recognition** - Auto-tag content
4. **Comment Monitoring** - Track engagement
5. **Analytics Dashboard** - Visual statistics
6. **Auto-scheduling** - Best time posting
7. **Content Curation** - Editor approval workflow

### API Integrations
- Facebook Instant Articles
- Twitter/X auto-posting
- Instagram image generation
- TikTok video compilation

---

## Security Considerations

1. **API Keys** - Store in environment variables only
2. **Credentials** - Use AWS Secrets Manager or GitHub Secrets
3. **Rate Limiting** - Respect source website limits
4. **User Agent** - Identify bot traffic properly
5. **Data Retention** - Clear logs after 30 days

---

## Maintenance

### Daily
- Check failed posts and retry
- Monitor API quota usage
- Verify source accessibility

### Weekly
- Review trending algorithm performance
- Update source configurations
- Clean up old log files

### Monthly
- Rotate API keys
- Update dependencies
- Review and optimize costs

---

## Support

For issues or questions:
1. Check logs in `entertainment_automation.log`
2. Verify configuration in `config/config.json`
3. Test API connectivity manually


---

## Status (news pipeline v2)

~~Built (Phase 1 + 2, uncommitted on branch `feature/postautomation`):~~ **Corrected 2026-12-06:** committed and pushed on `feature/postautomation` (reason: committed and pushed). Built:
- `pipeline/` package: config layering, trend scout (Trends RSS, News RSS, YouTube; one Haiku scoring call), source gatherer
  (allowlist + trust_tier, trafilatura, SSRF guard), writer (Sonnet) + verifier (Haiku), media (og:image + credit, optional
  Pillow brand layout, `/media/upload`), publisher (sha256 external_id, deterministic slug, bleach, one compact `pmst-sources` line (publisher names; AI transparency lives on the site Editorial Policy page, owner decision 2026-12-06),
  pending-by-default, auto-publish gate, 409 = already posted).
- Legacy fixes: absolute imports and deterministic slug in `pmst_api.py`, sha256 dedup in `news_scraper.py`, `video_filters` key,
  Cognito region env + `SECRET_HASH`, DALL-E removed from `main.py` (`ContentProcessor` still uses OpenAI; not migrated).
- Scheduling: `run_pipeline.bat` (manual, local only, see README). **Not scheduled:** no Task Scheduler entry is verified, and the owner has not approved a live schedule.
- Tests: `tests/` (pytest).

Not done / unverified: end-to-end run against a live API and live LLM; Google News RSS link resolution (redirect wrappers) is
best-effort; Phase 3 (structured sources in API, ~~V9 migration~~ — **Corrected 2026-11-21:** V10 or later (reason: V9 is taken by V9__codify_user_profile_detail_columns.sql)); Message Batches API; Nepali (`ne`) output quality review;
`main.py` legacy path still posts `status: published`.

### Status 2026-12-06 (mandatory flow, gates, freshness; commit `f05dd1c`)

- **Mandatory 7-stage flow** (`pipeline/flow.py` `STAGES`): scout, gather, freshness, write, verify, media, publish. No stage is skippable, dry runs included. `--stage` resume requires valid earlier stage files. `summary.json` records `flow` and `gate_refusals`.
- **Publisher gates:** freshness verdict NEW or FOLLOW_UP; an allowlisted source with at least `min_sources` independent syndication groups (republished AP, Reuters or AFP copies count as one, `pipeline/syndication.py`); verifier passed; Sources footer and AI disclosure; status `pending`.
- **Freshness stage:** `runs/content_history.json` (90 days; dry-run entries are flagged and never block a real post), live site search, and the bot's own pending posts. DUPLICATE is skipped. FOLLOW_UP only with new facts and a newer source ("Update:" title, linking to the earlier article's own slug).
- **Sources:** trust comes only from `config/campaign.yaml` `source_allowlist` (owner list 2026-12-06). `config/sources.json` holds scraper selectors only and grants no trust. onlinekhabar.com (www), ekantipur, setopati and ratopati are not trusted.
- **Google News:** searched in US and Nepal English editions. Decoder: googlenewsdecoder 0.2.x returns `success` (the code checked `status`); calls are rate-limited. The run summary records `rejected_domains`, decoder failures and per-feed `candidate_counts`. Not yet proven on a live run.
- **Dry runs:** `20261206T191329Z` ($0.0037) and `20261206T191831Z` ($0.0026) produced 0 drafts (candidate sources not allowlisted; decoder bug, now fixed). Google Trends US and NP: 20 items, all removed by the Nepal/Nepali include filter (owner decision: keep the filter).
- **Tests:** 150 pass (owner report 2026-12-06; not re-run during this doc sync).
- **Uncommitted (not reviewed by this sync):** `config/campaign.yaml` (per-stage `models.effort`; `prices` changed to 2026-12-06 Anthropic pricing), `pipeline/llm.py`, `pipeline/verifier.py`, `pipeline/writer.py`, `pipeline/trend_scout.py`, `pipeline/freshness.py`, three tests, and untracked `tests/test_structured_output.py`. Commit or revert is the owner's decision.
- **Not done:** dry run 3 (owner-approved, not run); one live pending post with `--max-posts 1` (owner approval); reviewer Phase 2 (advisory first). Handbook: `D:/pmstmigrate/src/doc/PMST-HANDBOOK.md` §13.3.

## Flow v3 (2026-12-11)

Owner-approved redesign after 9 live runs (30 requested, 8 posted: 36 "fact check failed", 32 Google News 429/cooldown). Same 7 mandatory stages; changes inside them:

- **Source-first discovery.** The topic is an actual trusted feed/portal article already in hand. `pipeline/source_first.py` orders feed items trusted-first, then by the closest high-rank keyword of `config/keyword_map.yaml` (earlier term in a category list = higher rank), then newest first inside `recency_hours`; the scout sees `[keyword_rank=..]` and prefers high rank + newest. Google News is optional corroboration only (`optional_corroboration`, default true): a 429/cooldown/budget error is recorded in `diag.corroboration` and never drops a topic that already has its required source(s).
- **Source policy.** At least ONE allowlisted source for every category (`min_sources: 1`, hard news min 1). Hard news is still hard (`is_hard`) and the reviewer always routes it to awaiting_owner; it is never auto-published.
- **Writer.** Retell only what the sources say, strict third person, no own voice/opinion, no added dates/weekdays/BS-AD conversions/amounts/names/background (writer.md, last section).
- **Verifier repair-or-remove.** No more "single source + any unclaimed name/number = fail". Unclaimed names/numbers go through the sentence check (supported keep, unsupported remove, contradicted refuse); a spelling variant is fixed to the source spelling; unsourced/mismatched dates in the BODY are dropped (phrase, else sentence); unsupported claims in body sentences are removed for bot posts too. Title, excerpt, lead and any contradiction still block. Contested statements keep the existing attribution repair.
- **Replacement cap.** At most one replacement per category and it must be a different story (`verifier.same_story`: no shared entity, headline similarity < 0.5).
- **Images (never block).** Gallery dedupe by URL (query ignored) AND perceptual fingerprint (dHash + average hash, `gallery.same_picture`) against each other and the featured image. Reviewer: `image_duplicates` gate (warn only); bot posts get duplicate gallery keys removed in the optional image PUT; users' posts only noted.
- **Reviewer always runs after a live run** (also with 0 posts or after a failing run): this run's ids first, then the whole pending queue (bot + users, single flow). Only dry runs skip it. `--no-review` and `auto_review_after_post` are removed.
- Not done: an AD equivalent for BS dates from the converter in code (not required now); perceptual duplicate check in the reviewer for already-published galleries (key-level only).

## YouTube link (`youtubeLink`, owner request 2026-12-11)
`pipeline/yt_link.py`. (1) Source links first, no key: video embeds/links inside the source article's main content (iframe embed / watch / youtu.be / shorts / nocookie; nav, footer, aside, related/sidebar and subscribe links ignored) are kept on the source record (`yt_links`), checked via YouTube oEmbed (available; title/channel shares the story's entities or it is an iframe embed) and ranked trailer/teaser/song/official first. (2) Fallback for trailer/teaser/song/release stories (and entertainment): `yt_embed.find_official` (official channels, needs `youtube.env`; missing key -> skipped, logged once). (3) Else the field stays empty. An official-channel video may feed the official-thumbnail image step (image order unchanged). Reviewer: bot post with empty link -> same picker, PUT as a fix; unavailable/private link -> cleared; users' posts only get an advisory `youtube_note`. Never a hold; every error leaves the field as is.

## Gallery relevance (2026-12-12)

Extra images (gallery, body figures) other than the first source's featured image must relate to the story: `pipeline/image_relevance.py` pre-filter (ad/sponsor containers, ad URLs, sponsor alt text, banner/ad sizes) + one batched Haiku vision call per post (`models.image_check`, default reviewer model; <=8 images at <=768px; ~$0.0003-0.0008/post). Fail closed for extras on any error; never blocks. Reviewer removes bot extras, and users' extras only when clearly ads. Records in media.json `gallery.images` and review.json `image_relevance`.
