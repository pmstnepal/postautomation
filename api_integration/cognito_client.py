import boto3
import json
import logging
from typing import Dict, Any, Optional
from datetime import datetime, timedelta

class CognitoClient:
    """Amazon Cognito authentication client"""
    
    def __init__(self, pool_id: str, client_id: str, region: str = 'us-east-1'):
        self.pool_id = pool_id
        self.client_id = client_id
        self.region = region
        self.client = boto3.client('cognito-idp', region_name=region)
        self.logger = logging.getLogger(__name__)
        self._access_token = None
        self._id_token = None
        self._refresh_token = None
        self._token_expires_at = None
    
    def authenticate(self, username: str, password: str) -> bool:
        """Authenticate user and obtain tokens"""
        try:
            response = self.client.initiate_auth(
                ClientId=self.client_id,
                AuthFlow='USER_PASSWORD_AUTH',
                AuthParameters={
                    'USERNAME': username,
                    'PASSWORD': password
                }
            )
            
            authentication_result = response.get('AuthenticationResult')
            if authentication_result:
                self._access_token = authentication_result['AccessToken']
                self._id_token = authentication_result['IdToken']
                self._refresh_token = authentication_result.get('RefreshToken')
                
                # Set token expiration (default 1 hour)
                expires_in = authentication_result.get('ExpiresIn', 3600)
                self._token_expires_at = datetime.now() + timedelta(seconds=expires_in - 300)  # Refresh 5 minutes early
                
                self.logger.info("Successfully authenticated with Amazon Cognito")
                return True
            else:
                self.logger.error("No authentication result received")
                return False
                
        except Exception as e:
            self.logger.error(f"Authentication failed: {e}")
            return False
    
    def refresh_tokens(self) -> bool:
        """Refresh access token using refresh token"""
        if not self._refresh_token:
            self.logger.error("No refresh token available")
            return False
        
        try:
            response = self.client.initiate_auth(
                ClientId=self.client_id,
                AuthFlow='REFRESH_TOKEN_AUTH',
                AuthParameters={
                    'REFRESH_TOKEN': self._refresh_token
                }
            )
            
            authentication_result = response.get('AuthenticationResult')
            if authentication_result:
                self._access_token = authentication_result['AccessToken']
                self._id_token = authentication_result['IdToken']
                
                expires_in = authentication_result.get('ExpiresIn', 3600)
                self._token_expires_at = datetime.now() + timedelta(seconds=expires_in - 300)
                
                self.logger.info("Successfully refreshed tokens")
                return True
            else:
                self.logger.error("No authentication result received during refresh")
                return False
                
        except Exception as e:
            self.logger.error(f"Token refresh failed: {e}")
            return False
    
    def is_token_valid(self) -> bool:
        """Check if current access token is valid"""
        if not self._access_token or not self._token_expires_at:
            return False
        
        return datetime.now() < self._token_expires_at
    
    def get_access_token(self) -> Optional[str]:
        """Get valid access token, refreshing if necessary"""
        if not self.is_token_valid():
            if not self.refresh_tokens():
                return None
        
        return self._access_token
    
    def get_id_token(self) -> Optional[str]:
        """Get valid ID token, refreshing if necessary"""
        if not self.is_token_valid():
            if not self.refresh_tokens():
                return None
        
        return self._id_token
    
    def get_auth_headers(self) -> Dict[str, str]:
        """Get authorization headers for API requests"""
        access_token = self.get_access_token()
        if not access_token:
            raise Exception("No valid access token available")
        
        return {
            'Authorization': f'Bearer {access_token}',
            'Content-Type': 'application/json'
        }
    
    def get_user_info(self) -> Optional[Dict[str, Any]]:
        """Get user information from ID token"""
        id_token = self.get_id_token()
        if not id_token:
            return None
        
        try:
            # Decode JWT payload (simplified - in production, use proper JWT library)
            import base64
            import json
            
            # Split token and decode payload
            parts = id_token.split('.')
            if len(parts) >= 2:
                payload = parts[1]
                # Add padding if needed
                payload += '=' * (4 - len(payload) % 4)
                decoded = base64.b64decode(payload)
                return json.loads(decoded)
            
            return None
            
        except Exception as e:
            self.logger.error(f"Error decoding ID token: {e}")
            return None
    
    def logout(self) -> bool:
        """Logout and invalidate tokens"""
        try:
            if self._access_token:
                self.client.global_sign_out(
                    AccessToken=self._access_token
                )
            
            # Clear stored tokens
            self._access_token = None
            self._id_token = None
            self._refresh_token = None
            self._token_expires_at = None
            
            self.logger.info("Successfully logged out")
            return True
            
        except Exception as e:
            self.logger.error(f"Logout failed: {e}")
            return False
