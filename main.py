#!/usr/bin/env python3
"""
Entertainment Automation System
Main orchestrator for Nepali entertainment content scraping and posting
"""

import logging
import sys
import os
import time
from datetime import datetime
from typing import List, Dict, Any

# Add project root to path
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from utils.config_manager import ConfigManager
from utils.content_logger import ContentLogger
from utils.spread_algorithm import SpreadAlgorithm
from scrapers.news_scraper import NewsScraperFactory
from scrapers.video_scraper import VideoScraperFactory
from ai_processors.image_processor import ImageProcessor
from ai_processors.content_processor import ContentProcessor
from api_integration.cognito_client import CognitoClient
from api_integration.pmst_api import PMSTAPIClient, ArticleMapper

class EntertainmentAutomation:
    """Main automation orchestrator"""
    
    def __init__(self):
        self.setup_logging()
        self.logger = logging.getLogger(__name__)
        
        # Initialize components
        self.config_manager = ConfigManager()
        self.content_logger = ContentLogger()
        self.spread_algorithm = SpreadAlgorithm(self.config_manager.config['velocity_threshold'])
        
        # Initialize AI processors
        self.image_processor = ImageProcessor(self.config_manager.config['openai_api_key'])
        self.content_processor = ContentProcessor(self.config_manager.config['openai_api_key'])
        
        # Initialize API clients
        self.cognito_client = CognitoClient(
            pool_id=self.config_manager.config['cognito_pool_id'],
            client_id=self.config_manager.config['cognito_client_id']
        )
        self.pmst_api = PMSTAPIClient(
            base_url=self.config_manager.config['api_base_url'],
            cognito_client=self.cognito_client
        )
        
        self.logger.info("Entertainment Automation System initialized")
    
    def setup_logging(self):
        """Setup logging configuration"""
        logging.basicConfig(
            level=logging.INFO,
            format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
            handlers=[
                logging.FileHandler('entertainment_automation.log'),
                logging.StreamHandler()
            ]
        )
    
    def run(self) -> bool:
        """Main execution method"""
        try:
            self.logger.info("Starting entertainment automation run")
            
            # Authenticate with Cognito
            if not self.authenticate():
                return False
            
            # Scrape content
            news_content = self.scrape_news_content()
            video_content = self.scrape_video_content()
            
            # Process content with AI
            processed_news = self.process_news_content(news_content)
            processed_videos = self.process_video_content(video_content)
            
            # Post content to API
            self.post_content(processed_news, processed_videos)
            
            self.logger.info("Entertainment automation run completed successfully")
            return True
            
        except Exception as e:
            self.logger.error(f"Automation run failed: {e}")
            return False
    
    def authenticate(self) -> bool:
        """Authenticate with Amazon Cognito"""
        try:
            username = self.config_manager.config['cognito_username']
            password = self.config_manager.config['cognito_password']
            
            if not username or not password:
                self.logger.error("Cognito credentials not configured")
                return False
            
            return self.cognito_client.authenticate(username, password)
            
        except Exception as e:
            self.logger.error(f"Authentication failed: {e}")
            return False
    
    def scrape_news_content(self) -> List:
        """Scrape news content from configured sources"""
        all_news = []
        
        for source_config in self.config_manager.get_news_sources():
            try:
                self.logger.info(f"Scraping news from {source_config['name']}")
                
                scraper = NewsScraperFactory.create_scraper(
                    source_config['name'], 
                    source_config, 
                    self.logger
                )
                
                news_items = scraper.scrape_content(
                    max_items=self.config_manager.config['max_news_articles']
                )
                
                # Filter out already processed content
                unprocessed_news = [
                    news for news in news_items 
                    if not self.content_logger.is_content_processed(news.content_id, 'news')
                ]
                
                all_news.extend(unprocessed_news)
                self.logger.info(f"Found {len(unprocessed_news)} new articles from {source_config['name']}")
                
            except Exception as e:
                self.logger.error(f"Failed to scrape news from {source_config['name']}: {e}")
                continue
        
        return all_news
    
    def scrape_video_content(self) -> List:
        """Scrape video content from configured sources with specialized filtering"""
        all_videos = []
        
        if not self.config_manager.config['enable_video_processing']:
            self.logger.info("Video processing is disabled")
            return all_videos
        
        # Get video filters configuration from first video source
        video_sources = self.config_manager.get_video_sources()
        video_filters = video_sources[0].get('video_filters', {}) if video_sources else {}
        
        for source_config in video_sources:
            try:
                self.logger.info(f"Scraping videos from {source_config['name']}")
                
                scraper = VideoScraperFactory.create_scraper(
                    source_config['name'],
                    source_config,
                    self.logger,
                    self.config_manager.config['youtube_api_key']
                )
                
                video_items = scraper.scrape_content(
                    max_items=self.config_manager.config['max_videos'] * 3  # Fetch more for filtering
                )
                
                # Filter out already processed content
                unprocessed_videos = [
                    video for video in video_items 
                    if not self.content_logger.is_content_processed(video.content_id, 'video')
                ]
                
                all_videos.extend(unprocessed_videos)
                self.logger.info(f"Found {len(unprocessed_videos)} new videos from {source_config['name']}")
                
            except Exception as e:
                self.logger.error(f"Failed to scrape videos from {source_config['name']}: {e}")
                continue
        
        # Separate videos by type for specialized filtering
        trailers = [v for v in all_videos if v.video_type == 'trailer']
        music_videos = [v for v in all_videos if v.video_type == 'music_video']
        other_videos = [v for v in all_videos if v.video_type == 'other']
        
        self.logger.info(f"Video breakdown: {len(trailers)} trailers, {len(music_videos)} music videos, {len(other_videos)} other")
        
        # Apply specialized filtering
        filtered_trailers = self.spread_algorithm.filter_and_rank_trailers(
            trailers,
            max_items=5,
            video_filters=video_filters
        )
        
        filtered_music = self.spread_algorithm.filter_music_videos(
            music_videos,
            max_items=self.config_manager.config['max_videos']
        )
        
        # Apply standard trending filter to other videos
        filtered_other = self.spread_algorithm.filter_trending_content(
            other_videos,
            max_items=self.config_manager.config['max_videos']
        )
        
        # Combine results: prioritize trailers, then music, then other
        final_videos = filtered_trailers + filtered_music + filtered_other
        
        # Limit to max_videos total
        max_total = self.config_manager.config['max_videos']
        if len(final_videos) > max_total:
            final_videos = final_videos[:max_total]
        
        self.logger.info(f"Selected {len(final_videos)} videos total ({len(filtered_trailers)} trailers, {len(filtered_music)} music, {len(filtered_other)} other)")
        return final_videos
    
    def process_news_content(self, news_items: List) -> List:
        """Process news content with AI"""
        processed_news = []
        
        # Filter trending content
        trending_news = self.spread_algorithm.filter_trending_content(
            news_items, 
            max_items=self.config_manager.config['max_news_articles']
        )
        
        for news in trending_news:
            try:
                self.logger.info(f"Processing news article: {news.title}")
                
                # Extract trending keywords
                keywords = self.content_processor.extract_trending_keywords(
                    news.title, 
                    news.raw_content
                )
                
                # Optimize title
                optimized_title = self.content_processor.optimize_title(
                    news.title,
                    spread_keywords=keywords
                )
                
                # Enhance content
                enhanced_content = self.content_processor.enhance_description(
                    news.raw_content,
                    optimized_title
                )
                
                # Generate SEO metadata
                seo_metadata = self.content_processor.generate_seo_metadata(
                    optimized_title,
                    enhanced_content
                )
                
                # Recreate image if enabled
                recreated_image = None
                if self.config_manager.config['ai_image_generation'] and news.images:
                    recreated_image = self.image_processor.recreate_image(
                        news.images[0],
                        optimized_title,
                        'news'
                    )
                
                # Store processed data
                news.processed_data = {
                    'optimized_title': optimized_title,
                    'enhanced_content': enhanced_content,
                    'seo_title': seo_metadata['seo_title'],
                    'seo_description': seo_metadata['seo_description'],
                    'seo_keywords': seo_metadata['focus_keywords'],
                    'recreated_image': recreated_image,
                    'optimized_excerpt': self.content_processor.create_excerpt(enhanced_content)
                }
                
                processed_news.append(news)
                self.logger.info(f"Successfully processed news: {optimized_title}")
                
            except Exception as e:
                self.logger.error(f"Failed to process news {news.title}: {e}")
                continue
        
        return processed_news
    
    def process_video_content(self, video_items: List) -> List:
        """Process video content with AI"""
        processed_videos = []
        
        # Filter trending content
        trending_videos = self.spread_algorithm.filter_trending_content(
            video_items,
            max_items=self.config_manager.config['max_videos']
        )
        
        for video in trending_videos:
            try:
                self.logger.info(f"Processing video: {video.title}")
                
                # Extract keywords from title and description
                keywords = self.content_processor.extract_trending_keywords(
                    video.title,
                    video.description
                )
                
                # Optimize title
                optimized_title = self.content_processor.optimize_title(
                    video.title,
                    content_type='video',
                    spread_keywords=keywords
                )
                
                # Enhance description
                enhanced_content = self.content_processor.enhance_description(
                    video.description,
                    optimized_title,
                    'video'
                )
                
                # Generate SEO metadata
                seo_metadata = self.content_processor.generate_seo_metadata(
                    optimized_title,
                    enhanced_content,
                    'video'
                )
                
                # Recreate thumbnail if enabled
                recreated_image = None
                if self.config_manager.config['ai_image_generation']:
                    recreated_image = self.image_processor.recreate_image(
                        video.thumbnail_url,
                        optimized_title,
                        'video'
                    )
                
                # Store processed data
                video.processed_data = {
                    'optimized_title': optimized_title,
                    'enhanced_content': enhanced_content,
                    'seo_title': seo_metadata['seo_title'],
                    'seo_description': seo_metadata['seo_description'],
                    'seo_keywords': seo_metadata['focus_keywords'],
                    'recreated_image': recreated_image,
                    'optimized_excerpt': self.content_processor.create_excerpt(enhanced_content)
                }
                
                processed_videos.append(video)
                self.logger.info(f"Successfully processed video: {optimized_title}")
                
            except Exception as e:
                self.logger.error(f"Failed to process video {video.title}: {e}")
                continue
        
        return processed_videos
    
    def post_content(self, news_items: List, video_items: List):
        """Post processed content to PMST API"""
        # Post news articles
        for news in news_items:
            try:
                self.logger.info(f"Posting news article: {news.processed_data['optimized_title']}")
                
                # Map to article format
                article_data = ArticleMapper.map_news_to_article(
                    news, 
                    news.processed_data
                )
                
                # Check if article already exists
                if self.pmst_api.check_article_exists(article_data['slug']):
                    self.logger.info(f"Article already exists: {article_data['slug']}")
                    continue
                
                # Create article
                result = self.pmst_api.create_article(article_data)
                
                if result:
                    article_id = result.get('id')
                    self.content_logger.log_content(
                        news.content_id,
                        'news',
                        news.title,
                        news.source,
                        'posted',
                        article_id
                    )
                    self.logger.info(f"Successfully posted news article: {article_id}")
                else:
                    self.content_logger.log_content(
                        news.content_id,
                        'news',
                        news.title,
                        news.source,
                        'failed',
                        error_message='API call failed'
                    )
                
            except Exception as e:
                self.logger.error(f"Failed to post news article {news.title}: {e}")
                self.content_logger.log_content(
                    news.content_id,
                    'news',
                    news.title,
                    news.source,
                    'failed',
                    error_message=str(e)
                )
        
        # Post video articles
        for video in video_items:
            try:
                self.logger.info(f"Posting video article: {video.processed_data['optimized_title']}")
                
                # Map to article format
                article_data = ArticleMapper.map_video_to_article(
                    video,
                    video.processed_data
                )
                
                # Check if article already exists
                if self.pmst_api.check_article_exists(article_data['slug']):
                    self.logger.info(f"Article already exists: {article_data['slug']}")
                    continue
                
                # Create article
                result = self.pmst_api.create_article(article_data)
                
                if result:
                    article_id = result.get('id')
                    self.content_logger.log_content(
                        video.content_id,
                        'video',
                        video.title,
                        video.source,
                        'posted',
                        article_id
                    )
                    self.logger.info(f"Successfully posted video article: {article_id}")
                else:
                    self.content_logger.log_content(
                        video.content_id,
                        'video',
                        video.title,
                        video.source,
                        'failed',
                        error_message='API call failed'
                    )
                
            except Exception as e:
                self.logger.error(f"Failed to post video article {video.title}: {e}")
                self.content_logger.log_content(
                    video.content_id,
                    'video',
                    video.title,
                    video.source,
                    'failed',
                    error_message=str(e)
                )
    
    def get_statistics(self) -> Dict[str, Any]:
        """Get system statistics"""
        return self.content_logger.get_statistics()

def main():
    """Main entry point"""
    automation = EntertainmentAutomation()
    
    try:
        success = automation.run()
        
        # Print statistics
        stats = automation.get_statistics()
        print(f"\n=== Automation Statistics ===")
        print(f"Total processed: {stats['total_processed']}")
        print(f"Successfully posted: {stats['successfully_posted']}")
        print(f"Failed: {stats['failed']}")
        print(f"Success rate: {stats['success_rate']:.1f}%")
        
        sys.exit(0 if success else 1)
        
    except KeyboardInterrupt:
        print("\nAutomation interrupted by user")
        sys.exit(1)
    except Exception as e:
        print(f"Fatal error: {e}")
        sys.exit(1)

if __name__ == "__main__":
    main()
