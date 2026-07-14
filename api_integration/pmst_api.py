import requests
import json
import logging
from typing import Dict, Any, Optional, List
from datetime import datetime
from .cognito_client import CognitoClient

class PMSTAPIClient:
    """Client for PMST API service integration"""
    
    def __init__(self, base_url: str, cognito_client: CognitoClient):
        self.base_url = base_url.rstrip('/')
        self.cognito_client = cognito_client
        self.logger = logging.getLogger(__name__)
        self.session = requests.Session()
    
    def create_article(self, article_data: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Create a new article"""
        try:
            headers = self.cognito_client.get_auth_headers()
            url = f"{self.base_url}/articles"
            
            response = self.session.post(url, json=article_data, headers=headers)
            response.raise_for_status()
            
            result = response.json()
            self.logger.info(f"Successfully created article: {result.get('id')}")
            return result
            
        except requests.exceptions.RequestException as e:
            self.logger.error(f"Failed to create article: {e}")
            if hasattr(e, 'response') and e.response is not None:
                self.logger.error(f"Response content: {e.response.text}")
            return None
    
    def update_article(self, article_id: str, article_data: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Update an existing article"""
        try:
            headers = self.cognito_client.get_auth_headers()
            url = f"{self.base_url}/articles/{article_id}"
            
            response = self.session.put(url, json=article_data, headers=headers)
            response.raise_for_status()
            
            result = response.json()
            self.logger.info(f"Successfully updated article: {article_id}")
            return result
            
        except requests.exceptions.RequestException as e:
            self.logger.error(f"Failed to update article {article_id}: {e}")
            if hasattr(e, 'response') and e.response is not None:
                self.logger.error(f"Response content: {e.response.text}")
            return None
    
    def get_article_by_slug(self, slug: str) -> Optional[Dict[str, Any]]:
        """Get article by slug"""
        try:
            headers = self.cognito_client.get_auth_headers()
            url = f"{self.base_url}/articles/{slug}"
            
            response = self.session.get(url, headers=headers)
            response.raise_for_status()
            
            return response.json()
            
        except requests.exceptions.RequestException as e:
            self.logger.error(f"Failed to get article {slug}: {e}")
            return None
    
    def check_article_exists(self, slug: str) -> bool:
        """Check if article with slug already exists"""
        article = self.get_article_by_slug(slug)
        return article is not None

class ArticleMapper:
    """Maps scraped content to PMST article format"""
    
    @staticmethod
    def map_news_to_article(news_content, processed_data: Dict[str, Any] = None) -> Dict[str, Any]:
        """Map news content to article format"""
        from ..scrapers.base_scraper import NewsContent
        
        if not isinstance(news_content, NewsContent):
            raise ValueError("news_content must be a NewsContent instance")
        
        # Generate slug from title
        slug = ArticleMapper._generate_slug(news_content.title)
        
        # Use processed data if available, otherwise use raw data
        title = processed_data.get('optimized_title', news_content.title) if processed_data else news_content.title
        content = processed_data.get('enhanced_content', news_content.raw_content) if processed_data else news_content.raw_content
        excerpt = processed_data.get('optimized_excerpt', news_content.excerpt) if processed_data else news_content.excerpt
        featured_image = processed_data.get('recreated_image', news_content.images[0] if news_content.images else None) if processed_data else (news_content.images[0] if news_content.images else None)
        
        article = {
            'title': title,
            'slug': slug,
            'excerpt': excerpt or ArticleMapper._generate_excerpt(content),
            'content': content,
            'featuredImage': featured_image,
            'category': 'entertainment',
            'status': 'published',
            'publishedAt': datetime.now().isoformat(),
            'seoTitle': processed_data.get('seo_title', title) if processed_data else title,
            'seoDescription': processed_data.get('seo_description', excerpt) if processed_data else excerpt,
            'seoFocusKeyword': processed_data.get('seo_keywords', 'entertainment,nepali') if processed_data else 'entertainment,nepali'
        }
        
        # Add gallery images if available
        if len(news_content.images) > 1:
            gallery_images = news_content.images[1:]  # Exclude featured image
            article['galleryImages'] = json.dumps(gallery_images)
        
        return article
    
    @staticmethod
    def map_video_to_article(video_content, processed_data: Dict[str, Any] = None) -> Dict[str, Any]:
        """Map video content to article format"""
        from ..scrapers.base_scraper import VideoContent
        
        if not isinstance(video_content, VideoContent):
            raise ValueError("video_content must be a VideoContent instance")
        
        # Generate slug from title
        slug = ArticleMapper._generate_slug(video_content.title)
        
        # Use processed data if available, otherwise use raw data
        title = processed_data.get('optimized_title', video_content.title) if processed_data else video_content.title
        content = processed_data.get('enhanced_content', video_content.description) if processed_data else video_content.description
        excerpt = processed_data.get('optimized_excerpt', video_content.description[:200]) if processed_data else video_content.description[:200]
        featured_image = processed_data.get('recreated_image', video_content.thumbnail_url) if processed_data else video_content.thumbnail_url
        
        article = {
            'title': title,
            'slug': slug,
            'excerpt': excerpt,
            'content': content,
            'featuredImage': featured_image,
            'youtubeLink': video_content.video_url,
            'category': 'entertainment',
            'status': 'published',
            'publishedAt': datetime.now().isoformat(),
            'seoTitle': processed_data.get('seo_title', title) if processed_data else title,
            'seoDescription': processed_data.get('seo_description', excerpt) if processed_data else excerpt,
            'seoFocusKeyword': processed_data.get('seo_keywords', 'entertainment,nepali,youtube') if processed_data else 'entertainment,nepali,youtube'
        }
        
        return article
    
    @staticmethod
    def _generate_slug(title: str) -> str:
        """Generate URL-friendly slug from title"""
        import re
        
        # Convert to lowercase and replace spaces with hyphens
        slug = title.lower()
        slug = re.sub(r'[^\w\s-]', '', slug)  # Remove special characters
        slug = re.sub(r'[-\s]+', '-', slug)   # Replace spaces and multiple hyphens with single hyphen
        slug = slug.strip('-')                # Remove leading/trailing hyphens
        
        # Add timestamp to ensure uniqueness
        timestamp = int(datetime.now().timestamp())
        return f"{slug}-{timestamp}"
    
    @staticmethod
    def _generate_excerpt(content: str, max_length: int = 200) -> str:
        """Generate excerpt from content"""
        if not content:
            return ""
        
        # Remove extra whitespace
        content = ' '.join(content.split())
        
        # Truncate to max length
        if len(content) <= max_length:
            return content
        
        # Find the last complete sentence within limit
        truncated = content[:max_length]
        last_period = truncated.rfind('.')
        last_exclamation = truncated.rfind('!')
        last_question = truncated.rfind('?')
        
        last_sentence_end = max(last_period, last_exclamation, last_question)
        
        if last_sentence_end > max_length * 0.7:  # If we have a good sentence ending
            return truncated[:last_sentence_end + 1]
        else:
            return truncated + "..."
