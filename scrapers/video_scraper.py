from typing import List, Dict, Any
import logging
from datetime import datetime, timedelta
from googleapiclient.discovery import build
from .base_scraper import BaseVideoScraper, VideoContent

class YouTubeScraper(BaseVideoScraper):
    """Scraper for YouTube entertainment videos"""
    
    def __init__(self, source_config: Dict[str, Any], logger: logging.Logger, api_key: str):
        super().__init__(source_config, logger)
        self.api_key = api_key
        self.youtube = build('youtube', 'v3', developerKey=api_key)
    
    def scrape_content(self, max_items: int = 10) -> List[VideoContent]:
        """Scrape YouTube videos based on keywords and channels"""
        self.logger.info(f"Scraping YouTube videos from {self.source_config['name']}")
        
        videos = []
        
        # Search by keywords
        for keyword in self.source_config['keywords']:
            try:
                keyword_videos = self._search_videos_by_keyword(keyword, max_items // len(self.source_config['keywords']))
                videos.extend(keyword_videos)
            except Exception as e:
                self.logger.error(f"Error searching videos for keyword '{keyword}': {e}")
        
        # Search by channels
        for channel_id in self.source_config['channels']:
            try:
                channel_videos = self._get_videos_from_channel(channel_id, max_items // len(self.source_config['channels']))
                videos.extend(channel_videos)
            except Exception as e:
                self.logger.error(f"Error getting videos from channel {channel_id}: {e}")
        
        # Remove duplicates and filter by time
        unique_videos = {}
        for video in videos:
            if video.content_id not in unique_videos:
                unique_videos[video.content_id] = video
        
        # Filter by 24-hour window and engagement
        filtered_videos = []
        for video in unique_videos.values():
            if self._is_within_24_hours(video.published_at):
                # Calculate engagement metrics
                metrics = self._calculate_engagement_metrics(
                    video.engagement_metrics.get('view_count', 0),
                    video.engagement_metrics.get('like_count', 0),
                    video.engagement_metrics.get('comment_count', 0),
                    video.published_at
                )
                video.engagement_metrics.update(metrics)
                
                filtered_videos.append(video)
        
        # Filter to Nepali-only content
        video_filters = self.source_config.get('video_filters', {})
        nepali_videos = self._filter_nepali_videos(filtered_videos, video_filters)
        
        # Sort by velocity score
        nepali_videos.sort(key=lambda x: x.engagement_metrics.get('velocity_score', 0), reverse=True)
        
        self.logger.info(f"Found {len(nepali_videos)} Nepali videos from YouTube (filtered from {len(filtered_videos)} total)")
        return nepali_videos[:max_items]
    
    def _search_videos_by_keyword(self, keyword: str, max_results: int = 5) -> List[VideoContent]:
        """Search videos by keyword"""
        try:
            search_response = self.youtube.search().list(
                q=keyword,
                part='id,snippet',
                maxResults=max_results,
                type='video',
                order='relevance',
                publishedAfter=(datetime.now() - timedelta(days=1)).isoformat() + 'Z',
                regionCode=self.source_config.get('region', 'NP')
            ).execute()
            
            videos = []
            for item in search_response['items']:
                video = self._extract_video_details(item)
                if video:
                    videos.append(video)
            
            return videos
            
        except Exception as e:
            self.logger.error(f"Error searching YouTube videos by keyword: {e}")
            return []
    
    def _get_videos_from_channel(self, channel_id: str, max_results: int = 5) -> List[VideoContent]:
        """Get recent videos from a channel"""
        try:
            search_response = self.youtube.search().list(
                channelId=channel_id,
                part='id,snippet',
                maxResults=max_results,
                type='video',
                order='date',
                publishedAfter=(datetime.now() - timedelta(days=1)).isoformat() + 'Z'
            ).execute()
            
            videos = []
            for item in search_response['items']:
                video = self._extract_video_details(item)
                if video:
                    videos.append(video)
            
            return videos
            
        except Exception as e:
            self.logger.error(f"Error getting videos from channel: {e}")
            return []
    
    def _extract_video_details(self, search_item: Dict[str, Any]) -> VideoContent:
        """Extract video details from YouTube search result"""
        try:
            video_id = search_item['id']['videoId']
            snippet = search_item['snippet']
            
            title = snippet['title']
            channel_name = snippet['channelTitle']
            published_at_str = snippet['publishedAt']
            published_at = datetime.fromisoformat(published_at_str.replace('Z', '+00:00'))
            
            # Get detailed video statistics
            video_details = self._get_video_details(video_id)
            
            # Create content object
            video = VideoContent(
                content_id=f"youtube_{video_id}",
                title=title,
                source=self.source_config['name'],
                video_id=video_id
            )
            
            video.channel_name = channel_name
            video.published_at = published_at
            video.thumbnail_url = snippet['thumbnails']['high']['url'] if 'high' in snippet['thumbnails'] else snippet['thumbnails']['default']['url']
            video.description = snippet.get('description', '')
            
            # Set engagement metrics
            if video_details:
                video.engagement_metrics = {
                    'view_count': video_details.get('viewCount', 0),
                    'like_count': video_details.get('likeCount', 0),
                    'comment_count': video_details.get('commentCount', 0),
                    'duration': video_details.get('duration', '')
                }
                video.duration = video_details.get('duration', '')
                
                # Capture language metadata
                video.language_tags = []
                if video_details.get('defaultLanguage'):
                    video.language_tags.append(video_details['defaultLanguage'])
                if video_details.get('defaultAudioLanguage'):
                    video.language_tags.append(video_details['defaultAudioLanguage'])
                video.country = video_details.get('country', '')
            else:
                video.engagement_metrics = {
                    'view_count': 0,
                    'like_count': 0,
                    'comment_count': 0,
                    'duration': ''
                }
            
            # Classify video type
            video.video_type = self._classify_video_type(video, self.source_config.get('video_filters', {}))
            
            return video
            
        except Exception as e:
            self.logger.error(f"Error extracting video details: {e}")
            return None
    
    def _classify_video_type(self, video: VideoContent, video_filters: Dict[str, Any]) -> str:
        """Classify video as trailer, music_video, or other based on title keywords"""
        title_lower = video.title.lower()
        video_types = video_filters.get('video_types', {})
        
        # Check for trailer keywords
        trailer_config = video_types.get('trailer', {})
        trailer_keywords = trailer_config.get('keywords', ["trailer", "teaser", "official trailer"])
        for keyword in trailer_keywords:
            if keyword.lower() in title_lower:
                return 'trailer'
        
        # Check for music video keywords
        music_config = video_types.get('music_video', {})
        music_keywords = music_config.get('keywords', ["song", "music video", "lyrical video", "audio", "official video", "lyrics"])
        for keyword in music_keywords:
            if keyword.lower() in title_lower:
                return 'music_video'
        
        return 'other'
    
    def _filter_nepali_videos(self, videos: List[VideoContent], video_filters: Dict[str, Any]) -> List[VideoContent]:
        """Filter videos to only include Nepali content"""
        if not video_filters:
            return videos
        
        language_filter = video_filters.get('language_filter', {})
        priority_keywords = language_filter.get('priority_keywords', ["nepal", "nepali", "नेपाल", "नेपाली"])
        exclude_keywords = language_filter.get('exclude_keywords', ["hindi", "bhojpuri", "bollywood", "भोजपुरी", "हिन्दी"])
        check_country = language_filter.get('check_country', True)
        check_language_tag = language_filter.get('check_language_tag', True)
        
        nepali_videos = []
        
        for video in videos:
            is_nepali = False
            
            # Priority check: Country or language tags
            if check_country and video.country == 'NP':
                is_nepali = True
            elif check_language_tag and 'ne' in video.language_tags:
                is_nepali = True
            else:
                # Check title and channel for priority keywords (Nepali indicators)
                text_to_check = f"{video.title} {video.channel_name} {video.description}".lower()
                
                # Check if any priority keywords are present
                has_priority = any(keyword.lower() in text_to_check for keyword in priority_keywords)
                
                # Check if any exclude keywords are present (Hindi/Bhojpuri indicators)
                has_exclude = any(keyword.lower() in text_to_check for keyword in exclude_keywords)
                
                # Nepali if has priority keyword and no exclude keywords
                if has_priority and not has_exclude:
                    is_nepali = True
                elif not has_exclude:
                    # If no exclude keywords, consider as potentially Nepali
                    is_nepali = True
            
            if is_nepali:
                nepali_videos.append(video)
            else:
                self.logger.debug(f"Filtered out non-Nepali video: {video.title}")
        
        return nepali_videos
    
    def _get_video_details(self, video_id: str) -> Dict[str, Any]:
        """Get detailed video statistics"""
        try:
            video_response = self.youtube.videos().list(
                part='statistics,contentDetails,snippet',
                id=video_id
            ).execute()
            
            if video_response['items']:
                item = video_response['items'][0]
                statistics = item.get('statistics', {})
                content_details = item.get('contentDetails', {})
                snippet = item.get('snippet', {})
                
                return {
                    'viewCount': int(statistics.get('viewCount', 0)),
                    'likeCount': int(statistics.get('likeCount', 0)),
                    'commentCount': int(statistics.get('commentCount', 0)),
                    'duration': content_details.get('duration', ''),
                    'defaultLanguage': snippet.get('defaultLanguage', ''),
                    'defaultAudioLanguage': snippet.get('defaultAudioLanguage', ''),
                    'country': snippet.get('country', '')
                }
            
            return None
            
        except Exception as e:
            self.logger.error(f"Error getting video details for {video_id}: {e}")
            return None

class VideoScraperFactory:
    """Factory class to create appropriate video scraper"""
    
    @staticmethod
    def create_scraper(source_name: str, source_config: Dict[str, Any], logger: logging.Logger, api_key: str) -> BaseVideoScraper:
        """Create scraper instance based on source name"""
        scrapers = {
            'youtube_nepali_entertainment': YouTubeScraper,
            # Add more video scrapers as needed
        }
        
        scraper_class = scrapers.get(source_name.lower())
        if not scraper_class:
            raise ValueError(f"No video scraper available for source: {source_name}")
        
        if source_name.lower() == 'youtube_nepali_entertainment':
            return scraper_class(source_config, logger, api_key)
        else:
            return scraper_class(source_config, logger)
