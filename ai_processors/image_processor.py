import openai
import logging
import requests
from typing import Optional, Dict, Any
from PIL import Image
import io
import base64

class ImageProcessor:
    """AI-powered image processing for content enhancement"""
    
    def __init__(self, api_key: str):
        self.client = openai.OpenAI(api_key=api_key)
        self.logger = logging.getLogger(__name__)
    
    def recreate_image(self, original_image_url: str, title: str, content_type: str = 'entertainment') -> Optional[str]:
        """Recreate image using DALL-E 3 to avoid duplicate violations"""
        try:
            # Generate prompt based on title and content type
            prompt = self._generate_image_prompt(title, content_type)
            
            # Generate new image
            response = self.client.images.generate(
                model="dall-e-3",
                prompt=prompt,
                size="1024x1024",
                quality="standard",
                n=1,
                style="vivid"
            )
            
            image_url = response.data[0].url
            self.logger.info(f"Successfully generated new image for: {title}")
            
            return image_url
            
        except Exception as e:
            self.logger.error(f"Failed to recreate image: {e}")
            return original_image_url  # Fallback to original
    
    def _generate_image_prompt(self, title: str, content_type: str) -> str:
        """Generate descriptive prompt for image creation"""
        # Extract key themes from title
        title_lower = title.lower()
        
        # Base prompt for entertainment content
        base_prompt = "Create a vibrant, eye-catching entertainment image for Nepali media. "
        
        # Add specific elements based on title keywords
        if any(word in title_lower for word in ['music', 'song', 'गीत', 'संगीत']):
            base_prompt += "Features musical elements, instruments, or performance scene. "
        elif any(word in title_lower for word in ['movie', 'film', 'चलचित्र', 'सिनेमा']):
            base_prompt += "Cinematic scene with dramatic lighting and film elements. "
        elif any(word in title_lower for word in ['celebrity', 'star', 'कलाकार', 'स्टार']):
            base_prompt += "Stylish portrait or red carpet scene. "
        elif any(word in title_lower for word in ['dance', 'नाच', 'performance']):
            base_prompt += "Dynamic dance movement or performance scene. "
        else:
            base_prompt += "General entertainment theme with colorful, engaging visuals. "
        
        # Add style and quality instructions
        base_prompt += (
            "Modern digital art style, bright colors, professional quality, "
            "suitable for social media and news websites. No text or watermarks. "
            f"Inspired by: {title[:100]}"  # Limit title length
        )
        
        return base_prompt
    
    def enhance_image_quality(self, image_url: str) -> Optional[str]:
        """Enhance image quality using AI (placeholder for future implementation)"""
        # This could integrate with image enhancement APIs
        # For now, return the original URL
        return image_url
    
    def download_and_resize_image(self, image_url: str, max_size: tuple = (1200, 800)) -> Optional[bytes]:
        """Download and resize image for optimal web performance"""
        try:
            response = requests.get(image_url, timeout=30)
            response.raise_for_status()
            
            # Open image and resize
            image = Image.open(io.BytesIO(response.content))
            
            # Convert to RGB if necessary
            if image.mode != 'RGB':
                image = image.convert('RGB')
            
            # Resize while maintaining aspect ratio
            image.thumbnail(max_size, Image.Resampling.LANCZOS)
            
            # Convert to bytes
            img_byte_arr = io.BytesIO()
            image.save(img_byte_arr, format='JPEG', quality=85)
            img_byte_arr.seek(0)
            
            return img_byte_arr.getvalue()
            
        except Exception as e:
            self.logger.error(f"Failed to process image: {e}")
            return None
    
    def create_image_variations(self, image_url: str, n_variations: int = 3) -> list:
        """Create variations of an image (for future enhancement)"""
        # This could use DALL-E 2 image variations or other services
        # For now, return empty list
        return []

class ImageAnalyzer:
    """Analyze images for content and appropriateness"""
    
    def __init__(self, api_key: str):
        self.client = openai.OpenAI(api_key=api_key)
        self.logger = logging.getLogger(__name__)
    
    def analyze_image_content(self, image_url: str) -> Dict[str, Any]:
        """Analyze image content using GPT-4 Vision"""
        try:
            response = self.client.chat.completions.create(
                model="gpt-4-vision-preview",
                messages=[
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "text",
                                "text": "Analyze this image for entertainment content. Describe what you see and assess if it's appropriate for a general audience news website."
                            },
                            {
                                "type": "image_url",
                                "image_url": {
                                    "url": image_url
                                }
                            }
                        ]
                    }
                ],
                max_tokens=300
            )
            
            analysis = response.choices[0].message.content
            
            return {
                'analysis': analysis,
                'appropriate': self._assess_appropriateness(analysis),
                'description': self._extract_description(analysis)
            }
            
        except Exception as e:
            self.logger.error(f"Failed to analyze image: {e}")
            return {
                'analysis': 'Analysis failed',
                'appropriate': True,  # Default to appropriate on failure
                'description': 'Entertainment content image'
            }
    
    def _assess_appropriateness(self, analysis: str) -> bool:
        """Assess if image content is appropriate"""
        inappropriate_keywords = [
            'violent', 'inappropriate', 'offensive', 'explicit', 
            'adult content', 'nsfw', 'graphic', 'disturbing'
        ]
        
        analysis_lower = analysis.lower()
        for keyword in inappropriate_keywords:
            if keyword in analysis_lower:
                return False
        
        return True
    
    def _extract_description(self, analysis: str) -> str:
        """Extract clean description from analysis"""
        # Take first sentence or up to 100 characters
        sentences = analysis.split('.')
        if sentences:
            description = sentences[0].strip()
            if len(description) > 100:
                description = description[:97] + "..."
            return description
        
        return analysis[:100] + "..." if len(analysis) > 100 else analysis
