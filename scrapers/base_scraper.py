from abc import ABC, abstractmethod
from typing import List, Dict, Any, Optional
from datetime import datetime, timedelta
import requests
from bs4 import BeautifulSoup
import time
import logging

class BaseContent(ABC):
    """Base class for content items"""
    def __init__(self, content_id: str, title: str, source: str):
        self.content_id = content_id
        self.title = title
        self.source = source
        self.published_at: Optional[datetime] = None
        self.engagement_metrics = {}
        self.raw_content = ""
        self.images = []
        self.processed_data = {}

class NewsContent(BaseContent):
    """News article content"""
    def __init__(self, content_id: str, title: str, source: str, url: str):
        super().__init__(content_id, title, source)
        self.url = url
        self.excerpt = ""
        self.author = ""
        self.category = "entertainment"

class VideoContent(BaseContent):
    """Video content"""
    def __init__(self, content_id: str, title: str, source: str, video_id: str):
        super().__init__(content_id, title, source)
        self.video_id = video_id
        self.video_url = f"https://www.youtube.com/watch?v={video_id}"
        self.thumbnail_url = ""
        self.description = ""
        self.channel_name = ""
        self.duration = ""
        self.video_type = "other"  # 'trailer', 'music_video', 'other'
        self.language_tags = []    # From YouTube metadata
        self.country = ""          # From YouTube region

class BaseScraper(ABC):
    """Base scraper class with common functionality"""
    
    def __init__(self, config: Dict[str, Any], logger: logging.Logger):
        self.config = config
        self.logger = logger
        self.session = requests.Session()
        self.session.headers.update({
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36'
        })
        self.rate_limit_delay = config.get('rate_limit_delay', 1)
    
    def _make_request(self, url: str, retries: int = 3) -> Optional[requests.Response]:
        """Make HTTP request with retry logic"""
        for attempt in range(retries):
            try:
                response = self.session.get(url, timeout=30)
                response.raise_for_status()
                return response
            except requests.RequestException as e:
                self.logger.warning(f"Request failed for {url} (attempt {attempt + 1}): {e}")
                if attempt < retries - 1:
                    time.sleep(self.rate_limit_delay * (attempt + 1))
                else:
                    self.logger.error(f"Failed to fetch {url} after {retries} attempts")
                    return None
    
    def _parse_date(self, date_str: str) -> Optional[datetime]:
        """Parse date string to datetime object"""
        if not date_str:
            return None
        
        # Common date formats for Nepali news sites
        date_formats = [
            "%Y-%m-%d %H:%M:%S",
            "%Y-%m-%d",
            "%d %m %Y %H:%M:%S",
            "%d %b %Y",
            "%B %d, %Y",
            "%Y/%m/%d",
            "%d/%m/%Y"
        ]
        
        for fmt in date_formats:
            try:
                return datetime.strptime(date_str.strip(), fmt)
            except ValueError:
                continue
        
        self.logger.warning(f"Could not parse date: {date_str}")
        return None
    
    def _is_within_24_hours(self, published_at: datetime) -> bool:
        """Check if content is within 24 hours"""
        if not published_at:
            return True  # Assume recent if date is unknown
        return datetime.now() - published_at <= timedelta(hours=24)
    
    def _clean_text(self, text: str) -> str:
        """Clean and normalize text content"""
        if not text:
            return ""
        
        # Remove extra whitespace and normalize
        text = ' '.join(text.split())
        # Remove common HTML entities
        text = text.replace('&nbsp;', ' ').replace('&amp;', '&').replace('&lt;', '<').replace('&gt;', '>')
        
        return text.strip()
    
    @abstractmethod
    def scrape_content(self, max_items: int = 10) -> List[BaseContent]:
        """Scrape content from source"""
        pass
    
    @abstractmethod
    def _extract_content_details(self, item: Any) -> Optional[BaseContent]:
        """Extract details from a single content item"""
        pass

class BaseNewsScraper(BaseScraper):
    """Base class for news scrapers"""
    
    def __init__(self, source_config: Dict[str, Any], logger: logging.Logger):
        super().__init__(source_config, logger)
        self.source_config = source_config
        self.base_url = source_config['base_url']
        self.entertainment_url = source_config['entertainment_url']
    
    def scrape_content(self, max_items: int = 10) -> List[NewsContent]:
        """Scrape news articles"""
        self.logger.info(f"Scraping news from {self.source_config['name']}")
        
        response = self._make_request(self.entertainment_url)
        if not response:
            return []
        
        soup = BeautifulSoup(response.content, 'html.parser')
        articles = []
        
        # Find article elements based on selector
        article_elements = soup.select(self.source_config['selector'])
        
        for i, element in enumerate(article_elements[:max_items]):
            try:
                article = self._extract_content_details(element)
                if article and self._is_within_24_hours(article.published_at):
                    articles.append(article)
                    self.logger.debug(f"Extracted article: {article.title}")
                
                # Rate limiting
                if i < len(article_elements) - 1:
                    time.sleep(self.rate_limit_delay)
                    
            except Exception as e:
                self.logger.error(f"Error extracting article: {e}")
                continue
        
        self.logger.info(f"Found {len(articles)} recent articles from {self.source_config['name']}")
        return articles
    
    def _get_full_article_content(self, url: str) -> str:
        """Fetch full article content from URL"""
        response = self._make_request(url)
        if not response:
            return ""
        
        soup = BeautifulSoup(response.content, 'html.parser')
        
        # Try to find main content using common selectors
        content_selectors = [
            'article .content',
            '.article-content',
            '.post-content',
            '.entry-content',
            '.news-content',
            'div[class*="content"]'
        ]
        
        for selector in content_selectors:
            content_element = soup.select_one(selector)
            if content_element:
                paragraphs = content_element.find_all('p')
                if paragraphs:
                    return '\n\n'.join([p.get_text(strip=True) for p in paragraphs])
        
        # Fallback: get all paragraphs
        paragraphs = soup.find_all('p')
        return '\n\n'.join([p.get_text(strip=True) for p in paragraphs])

class BaseVideoScraper(BaseScraper):
    """Base class for video scrapers"""
    
    def __init__(self, source_config: Dict[str, Any], logger: logging.Logger):
        super().__init__(source_config, logger)
        self.source_config = source_config
    
    @abstractmethod
    def scrape_content(self, max_items: int = 10) -> List[VideoContent]:
        """Scrape video content"""
        pass
    
    def _calculate_engagement_metrics(self, view_count: int, like_count: int, comment_count: int, published_at: datetime) -> Dict[str, float]:
        """Calculate engagement metrics and velocity score"""
        if not published_at:
            return {'velocity_score': 0.0, 'engagement_rate': 0.0}
        
        # Time since publication in hours
        hours_since_publish = (datetime.now() - published_at).total_seconds() / 3600
        
        if hours_since_publish <= 0:
            return {'velocity_score': 0.0, 'engagement_rate': 0.0}
        
        # Velocity score: views per hour
        velocity_score = view_count / hours_since_publish
        
        # Engagement rate: (likes + comments) / views
        total_engagement = like_count + comment_count
        engagement_rate = total_engagement / view_count if view_count > 0 else 0
        
        return {
            'velocity_score': velocity_score,
            'engagement_rate': engagement_rate,
            'views_per_hour': velocity_score,
            'total_engagement': total_engagement
        }
