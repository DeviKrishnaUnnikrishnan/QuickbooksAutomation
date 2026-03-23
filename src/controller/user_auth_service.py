"""
User Authentication Service
============================
Manages user registration, login, sessions, and password hashing.

Version: 1.0
Created: January 19, 2026
"""

from __future__ import annotations

import secrets
import hashlib
from datetime import datetime, timedelta
from typing import Optional, Dict, Tuple

from sqlalchemy.orm import Session

from src.config import Config
from src.controller.logger_service import LoggerService
from src.model import User, UserSession, UserQBCredentials


class UserAuthService:
    """User authentication and session management."""

    # Session token validity duration (hours)
    SESSION_DURATION_HOURS = 24

    def __init__(self, session: Session) -> None:
        self.session = session
        self._logger = LoggerService()

    # ------------------------------------------------------------------#
    # Password Hashing
    # ------------------------------------------------------------------#
    @staticmethod
    def hash_password(password: str) -> str:
        """Hash a password using SHA-256 with salt."""
        salt = secrets.token_hex(16)
        password_hash = hashlib.sha256((salt + password).encode()).hexdigest()
        return f"{salt}:{password_hash}"

    @staticmethod
    def verify_password(password: str, password_hash: str) -> bool:
        """Verify a password against its hash."""
        try:
            salt, stored_hash = password_hash.split(":")
            computed_hash = hashlib.sha256((salt + password).encode()).hexdigest()
            return computed_hash == stored_hash
        except (ValueError, AttributeError):
            return False

    # ------------------------------------------------------------------#
    # User Management
    # ------------------------------------------------------------------#
    def get_eula_status_by_username(self, username: str) -> Optional[bool]:
        """
        Check if a user has accepted the EULA by username.
        
        Returns:
            True if accepted, False if not accepted, None if user not found
        """
        try:
            user = self.session.query(User).filter(
                User.username == username
            ).first()
            
            if not user:
                return None
            
            return user.eula_accepted or False
        except Exception as e:
            self._logger.error(f"Error checking EULA status: {str(e)}")
            return None

    def create_user(
        self,
        username: str,
        email: str,
        password: str,
    ) -> Tuple[bool, str, Optional[User]]:
        """
        Create a new user.
        
        Returns:
            Tuple of (success, message, user)
        """
        try:
            # Check if username already exists
            existing_user = self.session.query(User).filter(
                User.username == username
            ).first()
            
            if existing_user:
                return False, "Username already exists", None

            # Check if email already exists
            existing_email = self.session.query(User).filter(
                User.email == email
            ).first()
            
            if existing_email:
                return False, "Email already registered", None

            # Create new user
            password_hash = self.hash_password(password)
            user = User(
                username=username,
                email=email,
                password_hash=password_hash,
                is_active=True,
            )
            
            self.session.add(user)
            self.session.commit()
            
            # Create empty QB credentials record for the user
            qb_creds = UserQBCredentials(
                user_id=user.id,
                is_configured=False,
            )
            self.session.add(qb_creds)
            self.session.commit()
            
            self._logger.info(f"Created new user: {username}")
            return True, "User created successfully", user

        except Exception as e:
            self.session.rollback()
            self._logger.error(f"Error creating user: {str(e)}")
            return False, f"Error creating user: {str(e)}", None

    def authenticate_user(
        self,
        username: str,
        password: str,
        ip_address: Optional[str] = None,
        user_agent: Optional[str] = None,
        eula_accepted: bool = False,
    ) -> Tuple[bool, str, Optional[Dict]]:
        """
        Authenticate a user and create a session.
        
        Returns:
            Tuple of (success, message, session_data)
        """
        try:
            # Find user by username
            user = self.session.query(User).filter(
                User.username == username
            ).first()

            if not user:
                self._logger.warning(f"Login attempt for non-existent user: {username}")
                return False, "Invalid username or password", None

            if not user.is_active:
                self._logger.warning(f"Login attempt for inactive user: {username}")
                return False, "User account is disabled", None

            # Verify password
            if not self.verify_password(password, user.password_hash or ""):
                self._logger.warning(f"Invalid password for user: {username}")
                return False, "Invalid username or password", None

            # Update last login
            user.last_login_at = datetime.utcnow()
            
            # Update EULA acceptance if user accepts it
            if eula_accepted and not user.eula_accepted:
                user.eula_accepted = True
                user.eula_accepted_at = datetime.utcnow()
                self._logger.info(f"User accepted EULA: {username}")
            
            # Create session
            session_token = secrets.token_urlsafe(32)
            expires_at = datetime.utcnow() + timedelta(hours=self.SESSION_DURATION_HOURS)
            
            user_session = UserSession(
                user_id=user.id,
                session_token=session_token,
                expires_at=expires_at,
                ip_address=ip_address,
                user_agent=user_agent,
                is_active=True,
                last_activity_at=datetime.utcnow(),
            )
            
            self.session.add(user_session)
            self.session.commit()
            
            self._logger.info(f"User logged in: {username}")
            
            return True, "Login successful", {
                "session_token": session_token,
                "user_id": user.id,
                "username": user.username,
                "email": user.email,
                "expires_at": expires_at.isoformat(),
                "eula_accepted": user.eula_accepted,
            }

        except Exception as e:
            self.session.rollback()
            self._logger.error(f"Error during authentication: {str(e)}")
            return False, f"Authentication error: {str(e)}", None

    def validate_session(self, session_token: str) -> Optional[User]:
        """
        Validate a session token and return the associated user.
        
        Returns:
            User if session is valid, None otherwise
        """
        try:
            user_session = self.session.query(UserSession).filter(
                UserSession.session_token == session_token,
                UserSession.is_active == True,
                UserSession.expires_at > datetime.utcnow(),
            ).first()

            if not user_session:
                return None

            # Update last activity
            user_session.last_activity_at = datetime.utcnow()
            self.session.commit()

            return user_session.user

        except Exception as e:
            self._logger.error(f"Error validating session: {str(e)}")
            return None

    def logout(self, session_token: str) -> Tuple[bool, str]:
        """
        Invalidate a session.
        
        Returns:
            Tuple of (success, message)
        """
        try:
            user_session = self.session.query(UserSession).filter(
                UserSession.session_token == session_token,
            ).first()

            if user_session:
                user_session.is_active = False
                self.session.commit()
                self._logger.info(f"User logged out: {user_session.user_id}")
                return True, "Logged out successfully"
            
            return False, "Session not found"

        except Exception as e:
            self.session.rollback()
            self._logger.error(f"Error during logout: {str(e)}")
            return False, f"Logout error: {str(e)}"

    def get_user_by_id(self, user_id: int) -> Optional[User]:
        """Get user by ID."""
        return self.session.query(User).filter(User.id == user_id).first()

    def get_user_qb_credentials(self, user_id: int) -> Optional[UserQBCredentials]:
        """Get user's QuickBooks credentials."""
        return self.session.query(UserQBCredentials).filter(
            UserQBCredentials.user_id == user_id
        ).first()

    def update_user_qb_credentials(
        self,
        user_id: int,
        qb_username: Optional[str] = None,
        qb_company_name: Optional[str] = None,
    ) -> Tuple[bool, str]:
        """
        Update user's QuickBooks credentials.
        
        Returns:
            Tuple of (success, message)
        """
        try:
            qb_creds = self.get_user_qb_credentials(user_id)
            
            if not qb_creds:
                # Create new credentials record
                qb_creds = UserQBCredentials(
                    user_id=user_id,
                    is_configured=False,
                )
                self.session.add(qb_creds)
            
            if qb_username:
                qb_creds.qb_username = qb_username
            if qb_company_name:
                qb_creds.qb_company_name = qb_company_name
            
            qb_creds.is_configured = True
            self.session.commit()
            
            self._logger.info(f"Updated QB credentials for user: {user_id}")
            return True, "QuickBooks credentials updated"

        except Exception as e:
            self.session.rollback()
            self._logger.error(f"Error updating QB credentials: {str(e)}")
            return False, f"Error: {str(e)}"

    def invalidate_all_user_sessions(self, user_id: int) -> int:
        """
        Invalidate all sessions for a user.
        
        Returns:
            Number of sessions invalidated
        """
        try:
            result = self.session.query(UserSession).filter(
                UserSession.user_id == user_id,
                UserSession.is_active == True,
            ).update({"is_active": False})
            
            self.session.commit()
            self._logger.info(f"Invalidated {result} sessions for user: {user_id}")
            return result

        except Exception as e:
            self.session.rollback()
            self._logger.error(f"Error invalidating sessions: {str(e)}")
            return 0
