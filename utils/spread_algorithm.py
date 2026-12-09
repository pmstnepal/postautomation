import logging
from typing import List, Dict, Any
from datetime import datetime, timedelta
from ..scrapers.base_scraper import BaseContent, NewsContent, VideoContent

class SpreadAlgorithm:
    """Algorithm to calculate content spread and trending potential"""
    
    def __init__(self, velocity_threshold: float = 100.0):
        self.velocity_threshold = velocity_threshold
        self.logger = logging.getLogger(__name__)
    
    def calculate_spread_score(self, content: BaseContent) -> Dict[str, float]:
        """Calculate comprehensive spread score for content"""
        if isinstance(content, NewsContent):
            return self._calculate_news_spread_score(content)
        elif isinstance(content, VideoContent):
            return self._calculate_video_spread_score(content)
        else:
            return {'spread_score': 0.0, 'velocity_score': 0.0, 'engagement_rate': 0.0}
    
    def _calculate_news_spread_score(self, news: NewsContent) -> Dict[str, float]:
        """Calculate spread score for news content"""
        # For news, we'll use proxy metrics since we don't have direct engagement data
        # These can be enhanced with social media API integration later
        
        base_score = 50.0  # Base score for entertainment content
        
        # Time-based scoring (more recent = higher score)
        time_score = self._calculate_time_score(news.published_at)
        
        # Title-based scoring (certain keywords indicate higher viral potential)
        title_score = self._calculate_title_score(news.title)
        
        # Content length scoring (optimal length performs better)
        content_score = self._calculate_content_score(news.raw_content)
        
        # Image presence score
        image_score = 20.0 if news.images else 0.0
        
        # Calculate final spread score
        spread_score = base_score + time_score + title_score + content_score + image_score
        
        # Calculate velocity (simulated for news)
        velocity_score = spread_score * 1.5 if time_score > 30 else spread_score * 0.8
        
        # Engagement rate (estimated)
        engagement_rate = min(spread_score / 100, 1.0)
        
        return {
            'spread_score': spread_score,
            'velocity_score': velocity_score,
            'engagement_rate': engagement_rate,
            'time_score': time_score,
            'title_score': title_score,
            'content_score': content_score,
            'image_score': image_score
        }
    
    def _calculate_video_spread_score(self, video: VideoContent) -> Dict[str, float]:
        """Calculate spread score for video content"""
        if not video.engagement_metrics:
            return self._calculate_news_spread_score(video)  # Fallback to news scoring
        
        view_count = video.engagement_metrics.get('view_count', 0)
        like_count = video.engagement_metrics.get('like_count', 0)
        comment_count = video.engagement_metrics.get('comment_count', 0)
        
        # Calculate velocity score (views per hour)
        velocity_score = self._calculate_velocity_score(view_count, video.published_at)
        
        # Calculate engagement rate
        total_engagement = like_count + comment_count
        engagement_rate = total_engagement / view_count if view_count > 0 else 0
        
        # Time-based scoring
        time_score = self._calculate_time_score(video.published_at)
        
        # View count scoring (logarithmic scale)
        view_score = self._calculate_view_score(view_count)
        
        # Engagement quality score
        engagement_quality_score = self._calculate_engagement_quality_score(like_count, comment_count, view_count)
        
        # Duration score (optimal duration performs better)
        duration_score = self._calculate_duration_score(video.duration)
        
        # Calculate final spread score
        spread_score = (
            velocity_score * 0.3 +
            engagement_rate * 100 * 0.25 +
            time_score * 0.2 +
            view_score * 0.15 +
            engagement_quality_score * 0.1
        )
        
        return {
            'spread_score': spread_score,
            'velocity_score': velocity_score,
            'engagement_rate': engagement_rate,
            'time_score': time_score,
            'view_score': view_score,
            'engagement_quality_score': engagement_quality_score,
            'duration_score': duration_score
        }
    
    def _calculate_time_score(self, published_at: datetime) -> float:
        """Calculate time-based score (more recent = higher score)"""
        if not published_at:
            return 10.0  # Low score for unknown time
        
        hours_ago = (datetime.now() - published_at).total_seconds() / 3600
        
        if hours_ago <= 1:
            return 50.0  # Very recent
        elif hours_ago <= 6:
            return 40.0  # Recent
        elif hours_ago <= 12:
            return 30.0  # Somewhat recent
        elif hours_ago <= 24:
            return 20.0  # Within 24 hours
        else:
            return 5.0   # Old
    
    def _calculate_title_score(self, title: str) -> float:
        """Calculate title-based score based on viral keywords"""
        if not title:
            return 0.0
        
        title_lower = title.lower()
        
        # Viral keywords for Nepali entertainment
        viral_keywords = [
            'viral', 'trending', 'breaking', 'exclusive', 'shocking',
            'amazing', 'incredible', 'unbelievable', 'must watch',
            'leaked', 'revealed', 'exposed', 'scandal', 'controversy',
            'celebrity', 'star', 'famous', 'popular', 'hit', 'superstar'
        ]
        
        # Nepali-specific keywords
        nepali_keywords = [
            'नेपाली', 'चलचित्र', 'गीत', 'नाच', 'कलाकार', 'गायक', 'अभिनेता',
            'अभिनेत्री', 'मनोरञ्जन', 'हिट', 'सुपरहिट', 'भाइरल'
        ]
        
        score = 0.0
        
        # Count viral keywords
        for keyword in viral_keywords:
            if keyword in title_lower:
                score += 5.0
        
        # Count Nepali keywords
        for keyword in nepali_keywords:
            if keyword in title_lower:
                score += 3.0
        
        # Title length bonus
        title_length = len(title)
        if 20 <= title_length <= 80:  # Optimal length
            score += 5.0
        elif title_length > 80:
            score -= 2.0  # Too long
        
        # Question or exclamation bonus
        if title.endswith('?') or title.endswith('!'):
            score += 3.0
        
        return min(score, 25.0)  # Cap at 25 points
    
    def _calculate_content_score(self, content: str) -> float:
        """Calculate content-based score"""
        if not content:
            return 0.0
        
        content_length = len(content)
        
        # Optimal content length for engagement
        if 200 <= content_length <= 1000:
            return 10.0
        elif 1000 < content_length <= 2000:
            return 8.0
        elif content_length > 2000:
            return 5.0
        else:
            return 3.0
    
    def _calculate_velocity_score(self, view_count: int, published_at: datetime) -> float:
        """Calculate velocity score (views per hour)"""
        if not published_at or view_count == 0:
            return 0.0
        
        hours_ago = (datetime.now() - published_at).total_seconds() / 3600
        if hours_ago <= 0:
            return 0.0
        
        velocity = view_count / hours_ago
        
        # Scale velocity score
        if velocity >= 1000:
            return 100.0
        elif velocity >= 500:
            return 80.0
        elif velocity >= 100:
            return 60.0
        elif velocity >= 50:
            return 40.0
        elif velocity >= 10:
            return 20.0
        else:
            return 10.0
    
    def _calculate_view_score(self, view_count: int) -> float:
        """Calculate view count score (logarithmic scale)"""
        if view_count == 0:
            return 0.0
        
        # Logarithmic scaling
        import math
        score = math.log10(view_count) * 10
        
        # Cap at 50 points
        return min(score, 50.0)
    
    def _calculate_engagement_quality_score(self, likes: int, comments: int, views: int) -> float:
        """Calculate engagement quality score"""
        if views == 0:
            return 0.0
        
        # Comments are more valuable than likes
        weighted_engagement = (likes * 1) + (comments * 5)
        engagement_ratio = weighted_engagement / views
        
        # Scale to 0-100
        score = min(engagement_ratio * 1000, 100.0)
        
        return score
    
    def _calculate_duration_score(self, duration: str) -> float:
        """Calculate duration score for videos"""
        if not duration:
            return 10.0  # Default score
        
        try:
            # Parse ISO 8601 duration (PT4M13S format)
            import re
            match = re.match(r'PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?', duration)
            if match:
                hours = int(match.group(1) or 0)
                minutes = int(match.group(2) or 0)
                seconds = int(match.group(3) or 0)
                total_seconds = hours * 3600 + minutes * 60 + seconds
                
                # Optimal duration: 2-10 minutes
                if 120 <= total_seconds <= 600:
                    return 15.0
                elif 60 <= total_seconds <= 120:
                    return 12.0
                elif 600 < total_seconds <= 1200:
                    return 10.0
                else:
                    return 5.0
        except:
            pass
        
        return 10.0
    
    def filter_trending_content(self, content_list: List[BaseContent], max_items: int = 5) -> List[BaseContent]:
        """Filter and sort content by trending potential"""
        scored_content = []
        
        for content in content_list:
            scores = self.calculate_spread_score(content)
            content.processed_data = scores
            scored_content.append((content, scores['spread_score']))
        
        # Sort by spread score (descending)
        scored_content.sort(key=lambda x: x[1], reverse=True)
        
        # Filter by velocity threshold
        trending_content = []
        for content, score in scored_content:
            if content.processed_data.get('velocity_score', 0) >= self.velocity_threshold:
                trending_content.append(content)
            
            if len(trending_content) >= max_items:
                break
        
        # If not enough content meets threshold, take top scoring items
        if len(trending_content) < max_items:
            additional_needed = max_items - len(trending_content)
            for content, score in scored_content:
                if content not in trending_content:
                    trending_content.append(content)
                    additional_needed -= 1
                    if additional_needed <= 0:
                        break
        
        self.logger.info(f"Selected {len(trending_content)} trending content items")
        return trending_content[:max_items]
    
    def filter_and_rank_trailers(self, videos: List[VideoContent], max_items: int = 5, video_filters: Dict[str, Any] = None) -> List[VideoContent]:
        """
        Filter and rank trailers with special logic:
        - First 3: Popular trailers within 3 months (by combined score)
        - Last 2: Highest view trailers within 1 year
        """
        if not videos:
            return []
        
        if video_filters is None:
            video_filters = {}
        
        # Get trailer ranking configuration
        trailer_config = video_filters.get('video_types', {}).get('trailer', {})
        ranking_config = trailer_config.get('ranking', {})
        
        recent_popular_count = ranking_config.get('recent_popular_count', 3)
        recent_window_months = ranking_config.get('recent_window_months', 3)
        highest_view_count = ranking_config.get('highest_view_count', 2)
        highest_view_window_months = ranking_config.get('highest_view_window_months', 12)
        
        now = datetime.now()
        recent_cutoff = now - timedelta(days=recent_window_months * 30)
        year_cutoff = now - timedelta(days=highest_view_window_months * 30)
        
        # Filter trailers published within the year window
        year_trailers = [v for v in videos if v.published_at and v.published_at >= year_cutoff]
        
        # Separate into recent (3 months) and older (3-12 months)
        recent_trailers = [v for v in year_trailers if v.published_at >= recent_cutoff]
        older_trailers = [v for v in year_trailers if recent_cutoff > v.published_at >= year_cutoff]
        
        # Calculate scores for recent trailers (velocity + engagement)
        scored_recent = []
        for video in recent_trailers:
            scores = self.calculate_spread_score(video)
            combined_score = scores['velocity_score'] + (scores['engagement_rate'] * 100)
            scored_recent.append((video, combined_score))
        
        # Sort by combined score and take top recent_popular_count
        scored_recent.sort(key=lambda x: x[1], reverse=True)
        selected_recent = [v for v, s in scored_recent[:recent_popular_count]]
        
        # Sort older trailers by view count only
        scored_older = []
        for video in older_trailers:
            view_count = video.engagement_metrics.get('view_count', 0)
            scored_older.append((video, view_count))
        
        # Sort by view count and take top highest_view_count
        scored_older.sort(key=lambda x: x[1], reverse=True)
        selected_older = [v for v, s in scored_older[:highest_view_count]]
        
        # Combine: recent popular first, then highest view from older
        result = selected_recent + selected_older
        
        self.logger.info(f"Selected {len(selected_recent)} recent popular and {len(selected_older)} highest view trailers")
        return result[:max_items]
    
    def filter_music_videos(self, videos: List[VideoContent], max_items: int = 5) -> List[VideoContent]:
        """Filter and rank music videos by spread score"""
        if not videos:
            return []
        
        # Calculate spread scores for all music videos
        scored_videos = []
        for video in videos:
            scores = self.calculate_spread_score(video)
            scored_videos.append((video, scores['spread_score']))
        
        # Sort by spread score (descending)
        scored_videos.sort(key=lambda x: x[1], reverse=True)
        
        # Return top max_items
        result = [v for v, s in scored_videos[:max_items]]
        self.logger.info(f"Selected {len(result)} music videos")
        return result
