import requests
import json
import logging
from urllib.parse import urlparse
from typing import Dict, Any, Optional, List
from datetime import datetime
from api_integration.cognito_client import CognitoClient

class ArticleApiError(Exception):
    """Base for review-API failures. Carries status_code and response body text."""

    def __init__(self, message: str, status_code: Optional[int] = None, body: str = ""):
        super().__init__(message)
        self.status_code = status_code
        self.body = body


class ArticleBadRequest(ArticleApiError):
    """HTTP 400."""


class ArticleForbidden(ArticleApiError):
    """HTTP 403."""


class ArticleNotFound(ArticleApiError):
    """HTTP 404."""


class ContentChangedError(ArticleApiError):
    """HTTP 409 with code CONTENT_CHANGED: reviewHash no longer matches the article."""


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
    
    def get_article_by_slug_quiet(self, slug: str) -> Optional[Dict[str, Any]]:
        """GET /articles/{slug}; None on 404, raises on other errors."""
        headers = self.cognito_client.get_auth_headers()
        response = self.session.get(f"{self.base_url}/articles/{slug}", headers=headers, timeout=30)
        if response.status_code == 404:
            return None
        response.raise_for_status()
        return response.json()

    def upload_media(self, filename: str, content_type: str, data: bytes) -> Optional[str]:
        """Upload bytes via POST /media/upload (presigned PUT). Returns objectKey (imageKey).

        API response fields: presignedUrl, objectKey. Request: filename, contentType, fileSizeBytes (string ok).
        """
        headers = self.cognito_client.get_auth_headers()
        resp = self.session.post(
            f"{self.base_url}/media/upload",
            json={'filename': filename, 'contentType': content_type, 'fileSizeBytes': str(len(data))},
            headers=headers, timeout=30)
        resp.raise_for_status()
        info = resp.json()
        url = info['presignedUrl']
        parsed = urlparse(url)
        host = (parsed.hostname or '').lower()
        if parsed.scheme != 'https' or not host.endswith('.amazonaws.com'):
            raise ValueError(f"refusing presigned upload to non-S3 URL (scheme={parsed.scheme!r}, host={host!r})")
        put = requests.put(url, data=data, allow_redirects=False,
                           headers={'Content-Type': content_type, 'Content-Length': str(len(data))}, timeout=120)
        put.raise_for_status()
        return info['objectKey']

    @staticmethod
    def _raise_for_review_error(resp) -> None:
        code = resp.status_code
        if code < 400:
            return
        body = resp.text or ""
        if code == 400:
            raise ArticleBadRequest("Bad request", code, body)
        if code == 403:
            raise ArticleForbidden("Forbidden", code, body)
        if code == 404:
            raise ArticleNotFound("Article not found", code, body)
        if code == 409 and "CONTENT_CHANGED" in body:
            raise ContentChangedError("Article content changed since review", code, body)
        raise ArticleApiError(f"Unexpected HTTP {code}", code, body)

    def get_article_by_id(self, article_id) -> Dict[str, Any]:
        """GET /articles/id/{id}. Returns parsed JSON (incl. reviewHash); raises ArticleApiError subclasses.

        Reviewer-only. NOT used by the poster.
        """
        headers = self.cognito_client.get_auth_headers()
        resp = self.session.get(f"{self.base_url}/articles/id/{article_id}", headers=headers, timeout=30)
        self._raise_for_review_error(resp)
        return resp.json()

    def list_articles_admin(self, status: str = "pending", page: int = 0, size: int = 100) -> Dict[str, Any]:
        """GET /articles/all?status=&page=&size= (admin/moderator only), newest first. Returns the Spring page JSON."""
        headers = self.cognito_client.get_auth_headers()
        resp = self.session.get(f"{self.base_url}/articles/all", headers=headers, timeout=30,
                                params={"status": status, "page": page, "size": size})
        self._raise_for_review_error(resp)
        return resp.json()

    def put_article(self, article_id, body: Dict[str, Any]) -> Dict[str, Any]:
        """PUT /articles/{id} (strict: raises ArticleApiError subclasses, unlike update_article). Reviewer-only.

        The API requires title, slug and content on every PUT; optional fields that are omitted (or null) are
        preserved server-side, and so is the status when `status` is omitted."""
        headers = self.cognito_client.get_auth_headers()
        resp = self.session.put(f"{self.base_url}/articles/{article_id}", json=body, headers=headers, timeout=30)
        self._raise_for_review_error(resp)
        return resp.json() if resp.content else {}

    def update_status(self, article_id, status: str, review_hash: str,
                      note: Optional[str] = None) -> Dict[str, Any]:
        """PATCH /articles/{id}/status {status, reviewHash[, note]}. Reviewer-only; NOT used by the poster.

        409 CONTENT_CHANGED -> ContentChangedError (re-GET, re-review, retry).
        """
        body: Dict[str, Any] = {"status": status, "reviewHash": review_hash}
        if note is not None:
            body["note"] = note
        headers = self.cognito_client.get_auth_headers()
        resp = self.session.patch(f"{self.base_url}/articles/{article_id}/status",
                                  json=body, headers=headers, timeout=30)
        self._raise_for_review_error(resp)
        # The API answers a successful status change with 204 No Content.
        if resp.status_code == 204 or not resp.content:
            return {}
        return resp.json()

    def check_article_exists(self, slug: str) -> bool:
        """Check if article with slug already exists"""
        article = self.get_article_by_slug(slug)
        return article is not None

class ArticleMapper:
    """Maps scraped content to PMST article format"""
    
    @staticmethod
    def map_news_to_article(news_content, processed_data: Dict[str, Any] = None) -> Dict[str, Any]:
        """Map news content to article format"""
        from scrapers.base_scraper import NewsContent
        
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
        from scrapers.base_scraper import VideoContent
        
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
        
        # Deterministic suffix (no timestamp) so the existence check can match
        import hashlib
        return f"{slug}-{hashlib.sha256(title.encode('utf-8')).hexdigest()[:6]}"
    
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
