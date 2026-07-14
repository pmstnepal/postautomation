# Entertainment Content Automation Plan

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
| **Blogger Poster** | Posts to Blogger platform | `blogger_news_poster.py` |

---

## Automation Workflow

### Phase 1: Authentication
1. Authenticate with AWS Cognito using configured credentials
2. Obtain tokens for PMST API access
3. Validate Blogger OAuth credentials (if enabled)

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
| News Scraping | Every 60 minutes | Cron job / GitHub Actions |
| Video Processing | Every 60 minutes | Cron job / GitHub Actions |
| Trending Analysis | Real-time during run | Automatic |
| AI Processing | Real-time during run | Automatic |
| Publishing | Real-time during run | Automatic |
| Statistics Report | Daily | Email/Slack notification |

### GitHub Actions Workflow

```yaml
name: Content Automation
on:
  schedule:
    - cron: '0 * * * *'  # Every hour
  workflow_dispatch:

jobs:
  automate:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v3
      - uses: actions/setup-python@v4
        with:
          python-version: '3.11'
      - run: pip install -r requirements.txt
      - run: python main.py
        env:
          COGNITO_USERNAME: ${{ secrets.COGNITO_USERNAME }}
          COGNITO_PASSWORD: ${{ secrets.COGNITO_PASSWORD }}
```

---

## Monitoring & Logging

### Log Files
- `entertainment_automation.log` - Main execution logs
- `news_log.json` - Processed content tracking
- GitHub Actions logs - CI/CD execution history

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
2. **URL Tracking** - Store processed URLs in `news_log.json`
3. **Slug Checking** - Verify article doesn't exist in PMST API
4. **Title Similarity** - Fuzzy matching for near-duplicates

---

## Platform Integrations

### PMST API
- RESTful API for article creation
- Cognito authentication (JWT tokens)
- Image upload support
- Category and tag management

### Blogger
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
4. Review GitHub Actions execution logs
