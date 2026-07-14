import json
import os
from datetime import datetime
from typing import Dict, List, Any, Optional

class ContentLogger:
    def __init__(self, log_file: str = None):
        self.base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        self.log_file = log_file or os.path.join(self.base_dir, 'entertainment_log.json')
        self._logs = None
    
    @property
    def logs(self) -> List[Dict[str, Any]]:
        if self._logs is None:
            self._logs = self._load_logs()
        return self._logs
    
    def _load_logs(self) -> List[Dict[str, Any]]:
        if not os.path.exists(self.log_file):
            return []
        
        try:
            with open(self.log_file, 'r', encoding='utf-8') as f:
                return json.load(f)
        except (json.JSONDecodeError, FileNotFoundError):
            return []
    
    def _save_logs(self) -> None:
        with open(self.log_file, 'w', encoding='utf-8') as f:
            json.dump(self.logs, f, indent=4, ensure_ascii=False)
    
    def is_content_processed(self, content_id: str, content_type: str) -> bool:
        """Check if content has already been processed"""
        for log_entry in self.logs:
            if log_entry.get('content_id') == content_id and log_entry.get('type') == content_type:
                return True
        return False
    
    def log_content(self, 
                   content_id: str, 
                   content_type: str, 
                   title: str, 
                   source: str, 
                   status: str = 'processed',
                   article_id: str = None,
                   error_message: str = None) -> None:
        """Log processed content"""
        log_entry = {
            'content_id': content_id,
            'type': content_type,  # 'news' or 'video'
            'title': title,
            'source': source,
            'status': status,  # 'processed', 'posted', 'failed'
            'article_id': article_id,
            'error_message': error_message,
            'processed_at': datetime.now().isoformat()
        }
        
        self.logs.append(log_entry)
        self._save_logs()
    
    def update_content_status(self, content_id: str, status: str, article_id: str = None, error_message: str = None) -> None:
        """Update status of existing log entry"""
        for log_entry in self.logs:
            if log_entry.get('content_id') == content_id:
                log_entry['status'] = status
                log_entry['updated_at'] = datetime.now().isoformat()
                if article_id:
                    log_entry['article_id'] = article_id
                if error_message:
                    log_entry['error_message'] = error_message
                break
        
        self._save_logs()
    
    def get_processed_content_by_type(self, content_type: str) -> List[Dict[str, Any]]:
        """Get all processed content of a specific type"""
        return [log for log in self.logs if log.get('type') == content_type]
    
    def get_failed_content(self) -> List[Dict[str, Any]]:
        """Get all failed content entries"""
        return [log for log in self.logs if log.get('status') == 'failed']
    
    def get_content_by_source(self, source: str) -> List[Dict[str, Any]]:
        """Get all content from a specific source"""
        return [log for log in self.logs if log.get('source') == source]
    
    def cleanup_old_logs(self, days: int = 30) -> None:
        """Remove log entries older than specified days"""
        cutoff_date = datetime.now().timestamp() - (days * 24 * 60 * 60)
        
        self.logs = [
            log for log in self.logs 
            if datetime.fromisoformat(log['processed_at']).timestamp() > cutoff_date
        ]
        
        self._save_logs()
    
    def get_statistics(self) -> Dict[str, Any]:
        """Get processing statistics"""
        total = len(self.logs)
        processed = len([log for log in self.logs if log['status'] == 'processed'])
        posted = len([log for log in self.logs if log['status'] == 'posted'])
        failed = len([log for log in self.logs if log['status'] == 'failed'])
        
        news_count = len([log for log in self.logs if log['type'] == 'news'])
        video_count = len([log for log in self.logs if log['type'] == 'video'])
        
        return {
            'total_processed': total,
            'successfully_posted': posted,
            'failed': failed,
            'pending': processed - posted,
            'news_articles': news_count,
            'videos': video_count,
            'success_rate': (posted / total * 100) if total > 0 else 0
        }
