import base64
import hashlib
import hmac
import os
import boto3
import json
import logging
from typing import Dict, Any, Optional
from datetime import datetime, timedelta

class CognitoClient:
    """Amazon Cognito authentication client"""
    
    def __init__(self, pool_id: str, client_id: str, region: str = None, client_secret: str = None,
                 endpoint_url: str = None, use_env_secret: bool = True):
        region = region or os.getenv('COGNITO_REGION') or 'us-east-1'
        self.pool_id = pool_id
        self.client_id = client_id
        self.client_secret = client_secret or (os.getenv('COGNITO_CLIENT_SECRET') if use_env_secret else None) or None
        self.region = region
        kw = {'endpoint_url': endpoint_url} if endpoint_url else {}  # cognito-local emulator for the local target
        self.client = boto3.client('cognito-idp', region_name=region, **kw)
        self.logger = logging.getLogger(__name__)
        self._access_token = None
        self._id_token = None
        self._refresh_token = None
        self._token_expires_at = None
    
    def _secret_hash(self, username: str) -> str:
        digest = hmac.new(self.client_secret.encode('utf-8'),
                          (username + self.client_id).encode('utf-8'), hashlib.sha256).digest()
        return base64.b64encode(digest).decode()

    def _sub_from_id_token(self) -> Optional[str]:
        """Read the `sub` claim from the (already trusted, Cognito-issued) ID token without verifying it."""
        try:
            payload = (self._id_token or '').split('.')[1]
            payload += '=' * (-len(payload) % 4)
            return json.loads(base64.urlsafe_b64decode(payload)).get('sub')
        except Exception:
            return None

    def authenticate(self, username: str, password: str) -> bool:
        """Authenticate user and obtain tokens"""
        try:
            params = {'USERNAME': username, 'PASSWORD': password}
            if self.client_secret:
                params['SECRET_HASH'] = self._secret_hash(username)
            self._username = username
            response = self.client.initiate_auth(
                ClientId=self.client_id,
                AuthFlow='USER_PASSWORD_AUTH',
                AuthParameters=params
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
            params = {'REFRESH_TOKEN': self._refresh_token}
            if self.client_secret:
                # For refresh, SECRET_HASH must be computed from the user's `sub` (ID token claim), not the email
                sub = self._sub_from_id_token()
                if not sub:
                    self.logger.error("Cannot refresh: no 'sub' claim available for SECRET_HASH")
                    return False
                params['SECRET_HASH'] = self._secret_hash(sub)
            response = self.client.initiate_auth(
                ClientId=self.client_id,
                AuthFlow='REFRESH_TOKEN_AUTH',
                AuthParameters=params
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
        # API Gateway's COGNITO_USER_POOLS authorizer has no OAuth scopes
        # configured, so it only accepts the ID token (same as the Angular
        # auth.interceptor). An access token is rejected with 401.
        id_token = self.get_id_token()
        if not id_token:
            raise Exception("No valid ID token available")

        return {
            'Authorization': f'Bearer {id_token}',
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
