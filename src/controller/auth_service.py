"""
Auth Service
============
Manages QuickBooks OAuth2 workflow and credential storage.

Implements: FR-014 to FR-019, LLR-011 to LLR-017, NFR-012.
"""

from __future__ import annotations

import secrets
import uuid
from datetime import datetime, timedelta
from typing import Dict, List, Optional

from sqlalchemy.orm import Session

from src.config import Config
from src.controller.logger_service import LoggerService
from src.model import AuthToken, OAuthState, User

try:
    from intuitlib.client import AuthClient
    from intuitlib.enums import Scopes
except ImportError:  # pragma: no cover - intuitlib provided via dependency at runtime
    AuthClient = None
    Scopes = None


class AuthService:
    """QuickBooks OAuth2 management and token persistence."""

    DEFAULT_SCOPES = ["com.intuit.quickbooks.accounting"]
    
    @staticmethod
    def _get_scopes_enum():
        """Get Scopes enum list for intuitlib."""
        if Scopes:
            return [Scopes.ACCOUNTING]
        return None

    def __init__(self, session: Session, user_id: Optional[int] = None) -> None:
        self.session = session
        self.user_id = user_id
        self._logger = LoggerService()
        
        try:
            self._fernet = Config.get_fernet()
            if self._fernet:
                self._logger.info("Encryption enabled for token storage")
            else:
                self._logger.warning("No encryption key configured. Tokens will be stored in plain text.")
        except Exception as e:
            self._logger.error(f"Failed to initialize encryption: {e}. Tokens will be stored unencrypted.")
            self._fernet = None

    # ------------------------------------------------------------------#
    # Public API
    # ------------------------------------------------------------------#
    def generate_authorization_url(
        self,
        *,
        scopes: Optional[List[str]] = None,
        redirect_url: Optional[str] = None,
        user_id: Optional[int] = None,
    ) -> Dict[str, str]:
        """Build QuickBooks authorization URL and persist state."""
        scopes = scopes or self.DEFAULT_SCOPES

        if self._can_call_quickbooks():
            auth_client = self._build_auth_client()
            # Use Scopes enum for intuitlib
            scopes_enum = self._get_scopes_enum()
            # Get the authorization URL from intuitlib (it generates its own state)
            authorization_url = auth_client.get_authorization_url(scopes=scopes_enum)
            
            # Extract the state from the generated URL
            from urllib.parse import urlparse, parse_qs
            parsed = urlparse(authorization_url)
            query_params = parse_qs(parsed.query)
            intuitlib_state = query_params.get('state', [None])[0]
            
            if not intuitlib_state:
                raise ValueError("Failed to extract state from authorization URL")
            
            # Store the intuitlib-generated state in our database
            state_record = self._create_state_with_value(
                state_value=intuitlib_state,
                user_id=user_id,
                redirect_url=redirect_url
            )
        else:
            # For mock mode, create our own state
            state_record = self._create_state(user_id=user_id, redirect_url=redirect_url)
            authorization_url = (
                f"{Config.QB_REDIRECT_URI}?mock=true&state={state_record.state}"
            )

        return {
            "authorization_url": authorization_url,
            "state": state_record.state,
            "expires_at": state_record.expires_at.isoformat(),
        }

    def handle_callback(
        self,
        *,
        code: str,
        state: str,
        realm_id: str,
        user_id: Optional[int] = None,
    ) -> AuthToken:
        """Persist tokens returned from QuickBooks callback."""
        state_record = self._validate_state(state)
        owner_id = user_id or state_record.user_id or self._get_or_create_default_user().id

        if self._can_call_quickbooks():
            try:
                self._logger.info(f"=== Token Exchange Debug ===")
                self._logger.info(f"Code: {code[:15]}... (length: {len(code)})")
                self._logger.info(f"Realm ID: {realm_id}")
                self._logger.info(f"Redirect URI: {Config.QB_REDIRECT_URI}")
                self._logger.info(f"Client ID: {Config.QB_CLIENT_ID[:15]}...")
                self._logger.info(f"Environment: {Config.QB_ENVIRONMENT}")
                
                # Use intuitlib - it sets attributes on auth_client instead of returning a dict
                auth_client = self._build_auth_client()
                self._logger.info(f"Calling intuitlib.get_bearer_token()...")
                
                # get_bearer_token() doesn't return anything - it sets attributes on auth_client
                auth_client.get_bearer_token(code, realm_id=realm_id)
                
                # Read tokens from auth_client attributes
                access_token = getattr(auth_client, 'access_token', None)
                refresh_token = getattr(auth_client, 'refresh_token', None)
                expires_in = int(getattr(auth_client, 'expires_in', 3600))
                scope = getattr(auth_client, 'scope', None)
                
                self._logger.info(f"Token exchange successful!")
                self._logger.info(f"Access token: {access_token[:20] if access_token else 'None'}...")
                self._logger.info(f"Refresh token: {refresh_token[:20] if refresh_token else 'None'}...")
                self._logger.info(f"Expires in: {expires_in}")
                self._logger.info(f"Scope: {scope}")
                
                if not access_token or not refresh_token:
                    raise ValueError("Missing tokens: access_token or refresh_token not set by intuitlib")
                
                self._logger.info(f"Successfully obtained tokens")
                    
            except Exception as e:
                self._logger.error(f"Token exchange error: {str(e)}")
                import traceback
                self._logger.error(f"Traceback:\n{traceback.format_exc()}")
                raise
        else:
            access_token = f"mock-access-{uuid.uuid4().hex}"
            refresh_token = f"mock-refresh-{uuid.uuid4().hex}"
            expires_in = 3600
            scope = "com.intuit.quickbooks.accounting"

        token = self._store_tokens(
            user_id=owner_id,
            realm_id=realm_id,
            access_token=access_token,
            refresh_token=refresh_token,
            expires_in=expires_in,
            scope=scope,
        )

        self._logger.info("QuickBooks tokens stored", user_id=owner_id, realm_id=realm_id)
        return token

    def refresh_active_token(self, user_id: Optional[int] = None) -> Optional[AuthToken]:
        """Refresh the most recent active token for the given user."""
        token = self.get_active_token(user_id=user_id)
        if not token:
            return None

        if self._can_call_quickbooks():
            auth_client = self._build_auth_client()
            token_response = auth_client.refresh_token(self._decrypt(token.refresh_token))
            token.access_token = self._encrypt(token_response["access_token"])
            token.refresh_token = self._encrypt(token_response["refresh_token"])
            token.expires_at = datetime.utcnow() + timedelta(
                seconds=int(token_response.get("expires_in", 3600))
            )
        else:
            token.access_token = self._encrypt(f"mock-access-{uuid.uuid4().hex}")
            token.refresh_token = self._encrypt(f"mock-refresh-{uuid.uuid4().hex}")
            token.expires_at = datetime.utcnow() + timedelta(minutes=55)
            token.refresh_count = (token.refresh_count or 0) + 1

        self.session.commit()
        self._logger.info("QuickBooks token refreshed", token_id=token.id)
        return token

    def get_active_token(self, user_id: Optional[int] = None) -> Optional[AuthToken]:
        """Return the most recent active token for the specified user.
        
        Uses user_id parameter first, falls back to self.user_id.
        This ensures each user gets only their own token.
        """
        effective_user_id = user_id or self.user_id
        
        query = (
            self.session.query(AuthToken)
            .filter(AuthToken.is_active == True)  # noqa: E712
        )
        
        # CRITICAL: Filter by user_id to prevent cross-user token leakage
        if effective_user_id:
            query = query.filter(AuthToken.user_id == effective_user_id)
            self._logger.info(f"Querying active token for user_id={effective_user_id}")
        else:
            self._logger.warning("get_active_token called without user_id - this may return wrong user's token")
        
        token = query.order_by(AuthToken.expires_at.desc()).first()
        
        if token:
            self._logger.info(f"Found active token: user_id={token.user_id}, realm_id={token.realm_id}, expires_at={token.expires_at}")
        else:
            # Check if there are any tokens at all
            total_tokens = self.session.query(AuthToken).count()
            active_count = self.session.query(AuthToken).filter(AuthToken.is_active == True).count()
            self._logger.warning(f"No active token found for user_id={effective_user_id}. Total tokens: {total_tokens}, Active: {active_count}")
        
        return token
    
    def get_decrypted_access_token(self, user_id: Optional[int] = None) -> Optional[str]:
        """Return the decrypted access token for API calls (user-scoped)."""
        token = self.get_active_token(user_id=user_id)
        if not token:
            return None
        decrypted = self._decrypt(token.access_token)
        if decrypted:
            self._logger.info(f"Successfully retrieved access token for user_id={token.user_id} (length: {len(decrypted)})")
        return decrypted
    
    def get_decrypted_refresh_token(self, user_id: Optional[int] = None) -> Optional[str]:
        """Return the decrypted refresh token for token refresh (user-scoped)."""
        token = self.get_active_token(user_id=user_id)
        if not token:
            return None
        return self._decrypt(token.refresh_token)

    def deactivate_all_tokens(self, user_id: Optional[int] = None) -> int:
        """Deactivate QuickBooks tokens for the specified user only."""
        effective_user_id = user_id or self.user_id
        
        query = (
            self.session.query(AuthToken)
            .filter(AuthToken.is_active == True)  # noqa: E712
        )
        
        # CRITICAL: Only deactivate the current user's tokens, not all users'
        if effective_user_id:
            query = query.filter(AuthToken.user_id == effective_user_id)
            self._logger.info(f"Deactivating tokens for user_id={effective_user_id}")
        else:
            self._logger.warning("deactivate_all_tokens called without user_id - deactivating ALL tokens")
        
        count = query.update({"is_active": False})
        self.session.commit()
        self._logger.info(f"Deactivated {count} QuickBooks token(s) for user_id={effective_user_id}")
        return count
    
    def cleanup_and_encrypt_tokens(self, user_id: Optional[int] = None) -> dict:
        """Remove all tokens except the last one for the user, and re-encrypt it if needed."""
        effective_user_id = user_id or self.user_id
        
        # Get tokens ordered by creation date, scoped to user if available
        query = self.session.query(AuthToken)
        if effective_user_id:
            query = query.filter(AuthToken.user_id == effective_user_id)
        all_tokens = query.order_by(AuthToken.created_at.desc()).all()
        
        if not all_tokens:
            self._logger.info("No tokens found to cleanup")
            return {"deleted": 0, "encrypted": False, "message": "No tokens found"}
        
        # Keep the last (most recent) token
        last_token = all_tokens[0]
        tokens_to_delete = all_tokens[1:]
        
        # Delete old tokens
        deleted_count = 0
        for token in tokens_to_delete:
            self._logger.info(f"Deleting old token: id={token.id}, realm_id={token.realm_id}")
            self.session.delete(token)
            deleted_count += 1
        
        # Check if the last token needs encryption
        encrypted = False
        if self._fernet:
            try:
                # Try to decrypt - if it fails, it's unencrypted
                self._fernet.decrypt(last_token.access_token.encode())
                self._logger.info(f"Last token (id={last_token.id}) is already encrypted")
            except Exception:
                # Token is not encrypted, encrypt it now
                self._logger.info(f"Encrypting last token (id={last_token.id})")
                access_token_plain = last_token.access_token
                refresh_token_plain = last_token.refresh_token
                
                last_token.access_token = self._encrypt(access_token_plain)
                last_token.refresh_token = self._encrypt(refresh_token_plain)
                encrypted = True
                self._logger.info(f"Successfully encrypted last token")
        else:
            self._logger.warning("No encryption key available, token remains unencrypted")
        
        self.session.commit()
        
        result = {
            "deleted": deleted_count,
            "encrypted": encrypted,
            "remaining_token_id": last_token.id,
            "message": f"Deleted {deleted_count} old token(s), kept token id={last_token.id}"
        }
        self._logger.info(f"Cleanup complete: {result}")
        return result

    # ------------------------------------------------------------------#
    # Internal helpers
    # ------------------------------------------------------------------#
    def _create_state(
        self,
        *,
        user_id: Optional[int],
        redirect_url: Optional[str],
    ) -> OAuthState:
        """Persist OAuth state for CSRF protection."""
        state_value = secrets.token_urlsafe(32)
        return self._create_state_with_value(
            state_value=state_value,
            user_id=user_id,
            redirect_url=redirect_url
        )
    
    def _create_state_with_value(
        self,
        *,
        state_value: str,
        user_id: Optional[int],
        redirect_url: Optional[str],
    ) -> OAuthState:
        """Store a specific state value (e.g., from intuitlib)."""
        record = OAuthState(
            user_id=user_id,
            state=state_value,
            expires_at=datetime.utcnow() + timedelta(minutes=15),
            redirect_url=redirect_url,
        )
        self.session.add(record)
        self.session.flush()  # Ensure the record is written to the database
        self.session.commit()
        self._logger.info(f"Stored OAuth state: {state_value} (expires: {record.expires_at})")
        return record

    def _validate_state(self, state: str) -> OAuthState:
        self._logger.info(f"Validating state: {state}")
        record = (
            self.session.query(OAuthState)
            .filter(OAuthState.state == state, OAuthState.is_used == False)  # noqa: E712
            .first()
        )
        if not record:
            # Log all states to debug
            all_states = self.session.query(OAuthState).filter(OAuthState.is_used == False).all()
            self._logger.error(f"State not found: {state}. Available unused states: {[s.state[:10] for s in all_states]}")
            raise ValueError("Invalid or expired OAuth state.")
        if record.expires_at and record.expires_at < datetime.utcnow():
            self._logger.error(f"State expired: {state} (expired at: {record.expires_at})")
            raise ValueError("OAuth state expired.")

        record.is_used = True
        record.used_at = datetime.utcnow()
        self.session.commit()
        self._logger.info(f"State validated successfully: {state}")
        return record

    def _store_tokens(
        self,
        *,
        user_id: int,
        realm_id: str,
        access_token: str,
        refresh_token: str,
        expires_in: int,
        scope: Optional[str],
    ) -> AuthToken:
        """Persist a new token row and deactivate previous ones."""
        self.session.query(AuthToken).filter(AuthToken.user_id == user_id).update(
            {"is_active": False}
        )

        token = AuthToken(
            user_id=user_id,
            access_token=self._encrypt(access_token),
            refresh_token=self._encrypt(refresh_token),
            token_type="Bearer",
            expires_at=datetime.utcnow() + timedelta(seconds=expires_in),
            realm_id=realm_id,
            company_name=None,
            scope=scope,
            is_active=True,
            last_used_at=datetime.utcnow(),
        )
        self.session.add(token)
        self.session.commit()
        return token

    def _get_or_create_default_user(self) -> User:
        """Ensure a default automation user exists (single-user scope)."""
        user = self.session.query(User).first()
        if user:
            return user

        user = User(
            username="automation-user",
            email="automation@example.com",
            password_hash="!",
            is_active=True,
        )
        self.session.add(user)
        self.session.commit()
        return user

    def _build_auth_client(self):
        if not AuthClient:
            raise RuntimeError("intuitlib is not available. Install intuit-oauth.")
        return AuthClient(
            client_id=Config.QB_CLIENT_ID,
            client_secret=Config.QB_CLIENT_SECRET,
            redirect_uri=Config.QB_REDIRECT_URI,
            environment=Config.QB_ENVIRONMENT,
        )

    def _can_call_quickbooks(self) -> bool:
        return bool(Config.QB_CLIENT_ID and Config.QB_CLIENT_SECRET)

    def _encrypt(self, value: Optional[str]) -> Optional[str]:
        """Encrypt a value using Fernet symmetric encryption."""
        if not value:
            return value
        if not self._fernet:
            self._logger.warning("No encryption key configured, storing token in plain text")
            return value
        try:
            encrypted = self._fernet.encrypt(value.encode()).decode()
            self._logger.info(f"Encrypted token: original length={len(value)}, encrypted length={len(encrypted)}")
            return encrypted
        except Exception as e:
            self._logger.error(f"Encryption failed: {e}")
            return value

    def _decrypt(self, value: Optional[str]) -> Optional[str]:
        """Decrypt a value using Fernet symmetric encryption."""
        if not value:
            return value
        if not self._fernet:
            self._logger.info("No encryption key configured, using token as-is")
            return value
        
        # Try to decrypt
        try:
            decrypted = self._fernet.decrypt(value.encode()).decode()
            self._logger.info(f"Successfully decrypted token (length: {len(decrypted)})")
            return decrypted
        except Exception as e:
            # If decryption fails, the token might be plain text (not encrypted)
            # This handles migration from unencrypted to encrypted tokens
            self._logger.info(f"Token appears to be unencrypted, using as-is (length: {len(value)})")
            return value
