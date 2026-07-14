import json
import os
from typing import Dict, Any
from dotenv import load_dotenv

load_dotenv()

class ConfigManager:
    def __init__(self, config_path: str = None, sources_path: str = None):
        self.base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        self.config_path = config_path or os.path.join(self.base_dir, 'config', 'config.json')
        self.sources_path = sources_path or os.path.join(self.base_dir, 'config', 'sources.json')
        
        self._config = None
        self._sources = None
    
    @property
    def config(self) -> Dict[str, Any]:
        if self._config is None:
            self._config = self._load_config()
        return self._config
    
    @property
    def sources(self) -> Dict[str, Any]:
        if self._sources is None:
            self._sources = self._load_sources()
        return self._sources
    
    def _load_config(self) -> Dict[str, Any]:
        try:
            with open(self.config_path, 'r', encoding='utf-8') as f:
                config = json.load(f)
            
            # Override with environment variables if available
            config.update({
                'openai_api_key': os.getenv('OPENAI_API_KEY') or config.get('openai_api_key'),
                'youtube_api_key': os.getenv('YOUTUBE_API_KEY') or config.get('youtube_api_key'),
                'cognito_pool_id': os.getenv('COGNITO_POOL_ID') or config.get('cognito_pool_id'),
                'cognito_client_id': os.getenv('COGNITO_CLIENT_ID') or config.get('cognito_client_id'),
                'api_base_url': os.getenv('API_BASE_URL') or config.get('api_base_url'),
                'cognito_username': os.getenv('COGNITO_USERNAME'),
                'cognito_password': os.getenv('COGNITO_PASSWORD')
            })
            
            return config
        except FileNotFoundError:
            raise FileNotFoundError(f"Config file not found at {self.config_path}")
        except json.JSONDecodeError as e:
            raise ValueError(f"Invalid JSON in config file: {e}")
    
    def _load_sources(self) -> Dict[str, Any]:
        try:
            with open(self.sources_path, 'r', encoding='utf-8') as f:
                return json.load(f)
        except FileNotFoundError:
            raise FileNotFoundError(f"Sources file not found at {self.sources_path}")
        except json.JSONDecodeError as e:
            raise ValueError(f"Invalid JSON in sources file: {e}")
    
    def update_config(self, updates: Dict[str, Any]) -> None:
        """Update configuration and save to file"""
        self.config.update(updates)
        self._save_config()
    
    def _save_config(self) -> None:
        """Save current configuration to file"""
        with open(self.config_path, 'w', encoding='utf-8') as f:
            json.dump(self.config, f, indent=4, ensure_ascii=False)
    
    def get_news_sources(self) -> list:
        """Get list of configured news sources"""
        return self.sources.get('news_sources', [])
    
    def get_video_sources(self) -> list:
        """Get list of configured video sources"""
        return self.sources.get('video_sources', [])
    
    def get_news_source_by_name(self, name: str) -> Dict[str, Any]:
        """Get specific news source configuration by name"""
        sources = self.get_news_sources()
        return next((source for source in sources if source['name'] == name), None)
    
    def get_video_source_by_name(self, name: str) -> Dict[str, Any]:
        """Get specific video source configuration by name"""
        sources = self.get_video_sources()
        return next((source for source in sources if source['name'] == name), None)
