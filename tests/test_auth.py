"""
Test Authentication Service
===========================
Tests for OAuth 2.0 authentication functionality.

Version: 1.0
Created: January 14, 2026
"""

import pytest
from datetime import datetime, timedelta

from src.controller.auth_service import AuthService, AuthenticationError


class TestAuthService:
    """Tests for AuthService."""
    
    def test_get_or_create_user(self, db_session):
        """Test user creation."""
        service = AuthService(db_session)
        
        # Create new user
        user = service.get_or_create_user("test_user")
        assert user is not None
        assert user.username == "test_user"
        assert user.is_active is True
        
        # Get existing user
        user2 = service.get_or_create_user("test_user")
        assert user2.id == user.id
    
    def test_save_qb_credentials(self, db_session):
        """Test saving QuickBooks credentials."""
        service = AuthService(db_session)
        user = service.get_or_create_user("cred_test_user")
        
        creds = service.save_qb_credentials(
            user_id=user.id,
            client_id="test_client_id",
            client_secret="test_client_secret",
            redirect_uri="http://localhost:5000/callback",
            environment="sandbox",
        )
        
        assert creds is not None
        assert creds.client_id == "test_client_id"
        assert creds.is_configured is True
        # Secret should be encrypted or stored
        assert creds.client_secret is not None
    
    def test_generate_oauth_state(self, db_session):
        """Test OAuth state generation."""
        service = AuthService(db_session)
        user = service.get_or_create_user("state_test_user")
        
        state = service.generate_oauth_state(user.id)
        
        assert state is not None
        assert len(state) > 20  # Should be a secure token
    
    def test_validate_oauth_state(self, db_session):
        """Test OAuth state validation."""
        service = AuthService(db_session)
        user = service.get_or_create_user("validate_test_user")
        
        # Generate state
        state = service.generate_oauth_state(user.id)
        
        # Validate state
        oauth_state = service.validate_oauth_state(state)
        assert oauth_state is not None
        assert oauth_state.is_used is True
        
        # Should not validate same state twice
        oauth_state2 = service.validate_oauth_state(state)
        assert oauth_state2 is None
    
    def test_validate_invalid_state(self, db_session):
        """Test validation of invalid state."""
        service = AuthService(db_session)
        
        result = service.validate_oauth_state("invalid_state")
        assert result is None
    
    def test_is_token_expiring_soon(self, db_session):
        """Test token expiration check."""
        from src.model.base import AuthToken
        
        service = AuthService(db_session)
        user = service.get_or_create_user("expiry_test_user")
        
        # Token expiring in 10 minutes (outside buffer)
        token1 = AuthToken(
            user_id=user.id,
            access_token="test",
            refresh_token="test",
            expires_at=datetime.utcnow() + timedelta(minutes=10),
            realm_id="123",
        )
        assert service.is_token_expiring_soon(token1) is False
        
        # Token expiring in 3 minutes (inside buffer)
        token2 = AuthToken(
            user_id=user.id,
            access_token="test",
            refresh_token="test",
            expires_at=datetime.utcnow() + timedelta(minutes=3),
            realm_id="123",
        )
        assert service.is_token_expiring_soon(token2) is True
    
    def test_connection_status_not_connected(self, db_session):
        """Test connection status when not connected."""
        service = AuthService(db_session)
        user = service.get_or_create_user("status_test_user")
        
        status = service.get_connection_status(user.id)
        
        assert status["is_connected"] is False
        assert status["is_configured"] is False
    
    def test_connection_status_connected(self, db_session, mock_auth_token):
        """Test connection status when connected."""
        service = AuthService(db_session)
        
        status = service.get_connection_status(mock_auth_token.user_id)
        
        assert status["is_connected"] is True
        assert status["realm_id"] == "1234567890"


class TestEncryption:
    """Tests for token encryption."""
    
    def test_encrypt_decrypt_token(self, db_session):
        """Test token encryption and decryption."""
        service = AuthService(db_session)
        
        original = "my_secret_token_12345"
        encrypted = service.encrypt_token(original)
        decrypted = service.decrypt_token(encrypted)
        
        # If encryption is configured
        if service.fernet:
            assert encrypted != original
            assert decrypted == original
        else:
            # If no encryption key, should return as-is
            assert encrypted == original
