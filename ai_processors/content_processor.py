import openai
import logging
from typing import Dict, Any, Optional
import re

class ContentProcessor:
    """AI-powered content processing and optimization"""
    
    def __init__(self, api_key: str):
        self.client = openai.OpenAI(api_key=api_key)
        self.logger = logging.getLogger(__name__)
    
    def optimize_title(self, original_title: str, content_type: str = 'entertainment', spread_keywords: list = None) -> str:
        """Optimize title for engagement and SEO"""
        try:
            keywords_text = ", ".join(spread_keywords[:5]) if spread_keywords else "trending, viral, entertainment"
            
            prompt = f"""
            Optimize this title for maximum engagement and SEO while maintaining accuracy:

            Original Title: {original_title}
            Content Type: {content_type}
            Target Keywords: {keywords_text}

            Guidelines:
            - Keep it under 60 characters for SEO
            - Include trending keywords naturally
            - Make it engaging and click-worthy but not clickbait
            - Use English language
            - Maintain the core meaning
            - Add emotional appeal if appropriate

            Return only the optimized title, nothing else.
            """
            
            response = self.client.chat.completions.create(
                model="gpt-4-turbo-preview",
                messages=[
                    {"role": "system", "content": "You are an expert content optimizer specializing in entertainment news and viral content."},
                    {"role": "user", "content": prompt}
                ],
                max_tokens=100,
                temperature=0.7
            )
            
            optimized_title = response.choices[0].message.content.strip()
            
            # Clean up any extra quotes or formatting
            optimized_title = optimized_title.strip('"\'')
            
            self.logger.info(f"Optimized title: '{original_title}' -> '{optimized_title}'")
            return optimized_title
            
        except Exception as e:
            self.logger.error(f"Failed to optimize title: {e}")
            return original_title
    
    def enhance_description(self, original_content: str, title: str, content_type: str = 'entertainment') -> str:
        """Enhance and optimize content description"""
        try:
            # Truncate very long content
            content_preview = original_content[:1000] if len(original_content) > 1000 else original_content
            
            prompt = f"""
            Create an engaging, SEO-optimized description for this entertainment content:

            Title: {title}
            Original Content: {content_preview}
            Content Type: {content_type}

            Requirements:
            - 150-300 words
            - Include relevant keywords naturally
            - Make it engaging and informative
            - Use proper paragraphs and formatting
            - Focus on entertainment value
            - Use English language
            - Include a call-to-action or hook

            Return only the enhanced description.
            """
            
            response = self.client.chat.completions.create(
                model="gpt-4-turbo-preview",
                messages=[
                    {"role": "system", "content": "You are an expert entertainment content writer and SEO specialist."},
                    {"role": "user", "content": prompt}
                ],
                max_tokens=500,
                temperature=0.8
            )
            
            enhanced_description = response.choices[0].message.content.strip()
            
            self.logger.info(f"Enhanced description for: {title[:50]}...")
            return enhanced_description
            
        except Exception as e:
            self.logger.error(f"Failed to enhance description: {e}")
            return original_content[:500] if len(original_content) > 500 else original_content
    
    def generate_seo_metadata(self, title: str, content: str, content_type: str = 'entertainment') -> Dict[str, str]:
        """Generate SEO metadata"""
        try:
            content_preview = content[:800] if len(content) > 800 else content
            
            prompt = f"""
            Generate SEO metadata for this entertainment content:

            Title: {title}
            Content: {content_preview}
            Content Type: {content_type}

            Provide the following in JSON format:
            {{
                "seo_title": "SEO-optimized title (under 60 characters)",
                "seo_description": "Meta description (under 160 characters)",
                "focus_keywords": "keyword1,keyword2,keyword3",
                "tags": "tag1,tag2,tag3,tag4,tag5"
            }}

            Focus on entertainment, Nepali context, and trending topics.
            """
            
            response = self.client.chat.completions.create(
                model="gpt-4-turbo-preview",
                messages=[
                    {"role": "system", "content": "You are an SEO expert specializing in entertainment content."},
                    {"role": "user", "content": prompt}
                ],
                max_tokens=200,
                temperature=0.3
            )
            
            import json
            seo_data = json.loads(response.choices[0].message.content.strip())
            
            return seo_data
            
        except Exception as e:
            self.logger.error(f"Failed to generate SEO metadata: {e}")
            return {
                'seo_title': title[:60],
                'seo_description': content[:157] + "..." if len(content) > 160 else content,
                'focus_keywords': 'entertainment,nepali',
                'tags': 'entertainment,nepali,news'
            }
    
    def extract_trending_keywords(self, title: str, content: str) -> list:
        """Extract trending keywords from content"""
        try:
            content_preview = content[:1000] if len(content) > 1000 else content
            
            prompt = f"""
            Extract 10 trending keywords from this entertainment content:

            Title: {title}
            Content: {content_preview}

            Return only a comma-separated list of keywords, nothing else.
            Focus on: entertainment topics, celebrity names, trends, viral elements.
            """
            
            response = self.client.chat.completions.create(
                model="gpt-4-turbo-preview",
                messages=[
                    {"role": "system", "content": "You are an expert at identifying trending keywords in entertainment content."},
                    {"role": "user", "content": prompt}
                ],
                max_tokens=100,
                temperature=0.5
            )
            
            keywords_text = response.choices[0].message.content.strip()
            keywords = [kw.strip() for kw in keywords_text.split(',') if kw.strip()]
            
            return keywords[:10]  # Return max 10 keywords
            
        except Exception as e:
            self.logger.error(f"Failed to extract keywords: {e}")
            return ['entertainment', 'nepali']
    
    def create_excerpt(self, content: str, max_length: int = 200) -> str:
        """Create compelling excerpt from content"""
        try:
            content_preview = content[:1500] if len(content) > 1500 else content
            
            prompt = f"""
            Create a compelling excerpt from this content:

            Content: {content_preview}
            Maximum length: {max_length} characters

            Requirements:
            - Hook the reader immediately
            - Include the most interesting part
            - End with an ellipsis if incomplete
            - Maintain readability
            - Use English language

            Return only the excerpt, nothing else.
            """
            
            response = self.client.chat.completions.create(
                model="gpt-4-turbo-preview",
                messages=[
                    {"role": "system", "content": "You are an expert at creating compelling content excerpts."},
                    {"role": "user", "content": prompt}
                ],
                max_tokens=100,
                temperature=0.6
            )
            
            excerpt = response.choices[0].message.content.strip()
            
            # Ensure length limit
            if len(excerpt) > max_length:
                excerpt = excerpt[:max_length-3] + "..."
            
            return excerpt
            
        except Exception as e:
            self.logger.error(f"Failed to create excerpt: {e}")
            # Fallback: simple truncation
            if len(content) <= max_length:
                return content
            else:
                return content[:max_length-3] + "..."
    
    def assess_content_quality(self, title: str, content: str) -> Dict[str, Any]:
        """Assess content quality and provide suggestions"""
        try:
            content_preview = content[:1000] if len(content) > 1000 else content
            
            prompt = f"""
            Assess this entertainment content for quality and engagement potential:

            Title: {title}
            Content: {content_preview}

            Rate the following on a scale of 1-10 and provide brief feedback:
            - Title engagement
            - Content quality
            - Viral potential
            - SEO friendliness
            - Overall appeal

            Return your assessment in JSON format:
            {{
                "title_engagement": {"score": 8, "feedback": "Strong hook"},
                "content_quality": {"score": 7, "feedback": "Well-written"},
                "viral_potential": {"score": 6, "feedback": "Good shareability"},
                "seo_friendliness": {"score": 7, "feedback": "Good keywords"},
                "overall_appeal": {"score": 7, "feedback": "Solid entertainment content"}
            }}
            """
            
            response = self.client.chat.completions.create(
                model="gpt-4-turbo-preview",
                messages=[
                    {"role": "system", "content": "You are an expert content quality assessor for entertainment media."},
                    {"role": "user", "content": prompt}
                ],
                max_tokens=300,
                temperature=0.3
            )
            
            import json
            assessment = json.loads(response.choices[0].message.content.strip())
            
            return assessment
            
        except Exception as e:
            self.logger.error(f"Failed to assess content quality: {e}")
            return {
                'title_engagement': {'score': 5, 'feedback': 'Assessment failed'},
                'content_quality': {'score': 5, 'feedback': 'Assessment failed'},
                'viral_potential': {'score': 5, 'feedback': 'Assessment failed'},
                'seo_friendliness': {'score': 5, 'feedback': 'Assessment failed'},
                'overall_appeal': {'score': 5, 'feedback': 'Assessment failed'}
            }
