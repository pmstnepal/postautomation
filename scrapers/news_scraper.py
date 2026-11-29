import hashlib
from typing import List, Dict, Any
import logging
from urllib.parse import urljoin, urlparse
from .base_scraper import BaseNewsScraper, NewsContent

class OnlineKhabarScraper(BaseNewsScraper):
    """Scraper for OnlineKhabar entertainment news"""
    
    def __init__(self, source_config: Dict[str, Any], logger: logging.Logger):
        super().__init__(source_config, logger)
    
    def _extract_content_details(self, element) -> NewsContent:
        """Extract article details from OnlineKhabar element"""
        try:
            # Extract title and link
            title_element = element.select_one(self.source_config['title_selector'])
            if not title_element:
                return None
            
            title = self._clean_text(title_element.get_text())
            link = title_element.get('href')
            
            if not link:
                return None
            
            # Make URL absolute
            if not link.startswith('http'):
                link = urljoin(self.base_url, link)
            
            # Generate content ID from URL
            content_id = self._generate_content_id(link)
            
            # Extract image
            image_element = element.select_one(self.source_config['image_selector'])
            image_url = image_element.get('src') if image_element else None
            if image_url and not image_url.startswith('http'):
                image_url = urljoin(self.base_url, image_url)
            
            # Extract date
            date_element = element.select_one(self.source_config['date_selector'])
            published_at = None
            if date_element:
                date_text = self._clean_text(date_element.get_text())
                published_at = self._parse_date(date_text)
            
            # Extract excerpt
            excerpt_element = element.select_one(self.source_config['content_selector'])
            excerpt = self._clean_text(excerpt_element.get_text()) if excerpt_element else ""
            
            # Create content object
            article = NewsContent(content_id, title, self.source_config['name'], link)
            article.excerpt = excerpt
            article.published_at = published_at
            article.images = [image_url] if image_url else []
            
            # Fetch full content
            full_content = self._get_full_article_content(link)
            article.raw_content = full_content
            
            return article
            
        except Exception as e:
            self.logger.error(f"Error extracting article details: {e}")
            return None
    
    def _generate_content_id(self, url: str) -> str:
        """Generate unique content ID from URL"""
        # Extract path and create hash
        parsed = urlparse(url)
        return f"onlinekhabar_{hashlib.sha256(parsed.path.encode('utf-8')).hexdigest()[:16]}"

class EkantipurScraper(BaseNewsScraper):
    """Scraper for Ekantipur entertainment news"""
    
    def __init__(self, source_config: Dict[str, Any], logger: logging.Logger):
        super().__init__(source_config, logger)
    
    def _extract_content_details(self, element) -> NewsContent:
        """Extract article details from Ekantipur element"""
        try:
            # Extract title and link
            title_element = element.select_one(self.source_config['title_selector'])
            if not title_element:
                return None
            
            title = self._clean_text(title_element.get_text())
            link = title_element.get('href')
            
            if not link:
                return None
            
            # Make URL absolute
            if not link.startswith('http'):
                link = urljoin(self.base_url, link)
            
            # Generate content ID
            content_id = self._generate_content_id(link)
            
            # Extract image
            image_element = element.select_one(self.source_config['image_selector'])
            image_url = image_element.get('src') if image_element else None
            if image_url and not image_url.startswith('http'):
                image_url = urljoin(self.base_url, image_url)
            
            # Extract date
            date_element = element.select_one(self.source_config['date_selector'])
            published_at = None
            if date_element:
                date_text = self._clean_text(date_element.get_text())
                published_at = self._parse_date(date_text)
            
            # Extract excerpt
            excerpt_element = element.select_one(self.source_config['content_selector'])
            excerpt = self._clean_text(excerpt_element.get_text()) if excerpt_element else ""
            
            # Create content object
            article = NewsContent(content_id, title, self.source_config['name'], link)
            article.excerpt = excerpt
            article.published_at = published_at
            article.images = [image_url] if image_url else []
            
            # Fetch full content
            full_content = self._get_full_article_content(link)
            article.raw_content = full_content
            
            return article
            
        except Exception as e:
            self.logger.error(f"Error extracting article details: {e}")
            return None
    
    def _generate_content_id(self, url: str) -> str:
        """Generate unique content ID from URL"""
        parsed = urlparse(url)
        return f"ekantipur_{hashlib.sha256(parsed.path.encode('utf-8')).hexdigest()[:16]}"

class NewsScraperFactory:
    """Factory class to create appropriate news scraper"""
    
    @staticmethod
    def create_scraper(source_name: str, source_config: Dict[str, Any], logger: logging.Logger) -> BaseNewsScraper:
        """Create scraper instance based on source name"""
        scrapers = {
            'onlinekhabar': OnlineKhabarScraper,
            'ekantipur': EkantipurScraper,
            # Add more scrapers as needed
        }
        
        scraper_class = scrapers.get(source_name.lower())
        if not scraper_class:
            raise ValueError(f"No scraper available for source: {source_name}")
        
        return scraper_class(source_config, logger)
