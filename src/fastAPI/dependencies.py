"""
FastAPI Dependency Providers
============================
Shared dependency functions for API routers.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Generator, Optional

from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from src.controller import AuthService, ExtractionService, LoggerService, SubmissionService
from src.controller.cleanup_service import CleanupService
from src.model.base import get_session


def get_db_session(request: Request) -> Generator[Session, None, None]:
    """Yield a transactional SQLAlchemy session per request."""
    engine = request.app.state.db_engine
    session = get_session(engine)
    try:
        yield session
    finally:
        session.close()


def _get_current_user_id(request: Request, session: Session) -> Optional[int]:
    """Extract the current user's ID from the session cookie.
    
    Returns None if no valid session exists.
    """
    from src.controller import UserAuthService
    
    session_token = request.cookies.get("session_token")
    if not session_token:
        return None
    
    user_auth_service = UserAuthService(session)
    user = user_auth_service.validate_session(session_token)
    
    if user:
        return user.id
    return None


@lru_cache(maxsize=1)
def _get_extraction_service_instance() -> ExtractionService:
    return ExtractionService()


def get_extraction_service() -> ExtractionService:
    return _get_extraction_service_instance()


@lru_cache(maxsize=1)
def _get_submission_service_instance() -> SubmissionService:
    return SubmissionService()


def get_submission_service() -> SubmissionService:
    return _get_submission_service_instance()


@lru_cache(maxsize=1)
def _get_logger_service_instance() -> LoggerService:
    return LoggerService()


def get_logger_service() -> LoggerService:
    return _get_logger_service_instance()


def get_auth_service(
    request: Request,
    session: Session = Depends(get_db_session),
) -> AuthService:
    """Provide a user-scoped AuthService.
    
    Extracts the current user from the session cookie so that
    all token operations are scoped to the authenticated user,
    preventing cross-user token leakage.
    """
    user_id = _get_current_user_id(request, session)
    return AuthService(session, user_id=user_id)


def get_auth_service_required(
    request: Request,
    session: Session = Depends(get_db_session),
) -> AuthService:
    """Provide a user-scoped AuthService, requiring authentication.
    
    Raises 401 if no valid session exists.
    """
    user_id = _get_current_user_id(request, session)
    if not user_id:
        raise HTTPException(status_code=401, detail="Authentication required")
    return AuthService(session, user_id=user_id)


@lru_cache(maxsize=1)
def _get_cleanup_service_instance() -> CleanupService:
    return CleanupService()


def get_cleanup_service() -> CleanupService:
    return _get_cleanup_service_instance()
