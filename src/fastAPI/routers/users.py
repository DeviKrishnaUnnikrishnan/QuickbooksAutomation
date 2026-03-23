"""
Users Router
=============
User authentication and session management endpoints.

Version: 1.0
Created: January 19, 2026
"""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel, Field, EmailStr
from sqlalchemy.orm import Session

from src.config import Config
from src.controller import LoggerService, UserAuthService
from src.controller.cleanup_service import CleanupService
from src.fastAPI.dependencies import get_db_session, get_logger_service, get_cleanup_service

router = APIRouter(prefix="/users", tags=["Users"])


# =============================================================================
# PYDANTIC MODELS
# =============================================================================

class RegisterRequest(BaseModel):
    """Request model for user registration."""
    username: str = Field(..., min_length=3, max_length=100, description="Username")
    email: EmailStr = Field(..., description="Email address")
    password: str = Field(..., min_length=6, description="Password (min 6 characters)")


class LoginRequest(BaseModel):
    """Request model for user login."""
    username: str = Field(..., description="Username")
    password: str = Field(..., description="Password")
    eula_accepted: bool = Field(default=False, description="End User License Agreement acceptance")


class UserResponse(BaseModel):
    """Response model for user data."""
    id: int
    username: str
    email: str
    is_active: bool
    last_login_at: Optional[datetime]
    eula_accepted: bool = False


class LoginResponse(BaseModel):
    """Response model for login."""
    success: bool
    message: str
    session_token: Optional[str] = None
    user: Optional[UserResponse] = None
    expires_at: Optional[str] = None


class SessionResponse(BaseModel):
    """Response model for session validation."""
    valid: bool
    user: Optional[UserResponse] = None


class MessageResponse(BaseModel):
    """Generic message response."""
    success: bool
    message: str


class EulaStatusRequest(BaseModel):
    """Request model for checking EULA status."""
    username: str = Field(..., description="Username to check EULA status for")


class EulaStatusResponse(BaseModel):
    """Response model for EULA status check."""
    exists: bool
    eula_accepted: bool = False


# =============================================================================
# DEPENDENCY HELPERS
# =============================================================================

def get_user_auth_service(session: Session = Depends(get_db_session)) -> UserAuthService:
    """Get UserAuthService instance."""
    return UserAuthService(session)


def get_current_user_from_cookie(
    request: Request,
    session: Session = Depends(get_db_session),
) -> Optional[dict]:
    """Extract current user from session cookie."""
    session_token = request.cookies.get("session_token")
    if not session_token:
        return None
    
    auth_service = UserAuthService(session)
    user = auth_service.validate_session(session_token)
    
    if user:
        return {
            "id": user.id,
            "username": user.username,
            "email": user.email,
            "is_active": user.is_active,
        }
    return None


# =============================================================================
# ENDPOINTS
# =============================================================================

@router.post("/register", response_model=MessageResponse)
def register(
    request_data: RegisterRequest,
    auth_service: UserAuthService = Depends(get_user_auth_service),
    logger: LoggerService = Depends(get_logger_service),
) -> MessageResponse:
    """Register a new user."""
    try:
        success, message, user = auth_service.create_user(
            username=request_data.username,
            email=request_data.email,
            password=request_data.password,
        )
        
        if not success:
            raise HTTPException(status_code=400, detail=message)
        
        logger.info(f"New user registered: {request_data.username}")
        return MessageResponse(success=True, message=message)
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Registration error: {str(e)}")
        raise HTTPException(status_code=500, detail="Registration failed")


@router.post("/check-eula-status", response_model=EulaStatusResponse)
def check_eula_status(
    request_data: EulaStatusRequest,
    auth_service: UserAuthService = Depends(get_user_auth_service),
    logger: LoggerService = Depends(get_logger_service),
) -> EulaStatusResponse:
    """Check if a user has already accepted the EULA (by username)."""
    try:
        eula_status = auth_service.get_eula_status_by_username(request_data.username)
        
        if eula_status is None:
            # User not found
            return EulaStatusResponse(exists=False, eula_accepted=False)
        
        return EulaStatusResponse(exists=True, eula_accepted=eula_status)
        
    except Exception as e:
        logger.error(f"EULA status check error: {str(e)}")
        return EulaStatusResponse(exists=False, eula_accepted=False)


@router.post("/login", response_model=LoginResponse)
def login(
    request_data: LoginRequest,
    request: Request,
    auth_service: UserAuthService = Depends(get_user_auth_service),
    logger: LoggerService = Depends(get_logger_service),
) -> Response:
    """Login and create a session."""
    try:
        # Get client info
        ip_address = request.client.host if request.client else None
        user_agent = request.headers.get("user-agent")
        
        success, message, session_data = auth_service.authenticate_user(
            username=request_data.username,
            password=request_data.password,
            ip_address=ip_address,
            user_agent=user_agent,
            eula_accepted=request_data.eula_accepted,
        )
        
        if not success:
            raise HTTPException(status_code=401, detail=message)
        
        # Get the user to fetch the actual last_login_at
        user = auth_service.get_user_by_id(session_data["user_id"])
        
        # Create response with session cookie
        response_data = LoginResponse(
            success=True,
            message=message,
            session_token=session_data["session_token"],
            user=UserResponse(
                id=session_data["user_id"],
                username=session_data["username"],
                email=session_data["email"],
                is_active=True,
                last_login_at=user.last_login_at if user else None,
                eula_accepted=session_data.get("eula_accepted", False),
            ),
            expires_at=session_data["expires_at"],
        )
        
        # Use jsonable_encoder to properly serialize datetime objects
        response = JSONResponse(content=jsonable_encoder(response_data.model_dump()))
        
        # Set session cookie (HTTP-only for security) - secure flag based on environment
        is_production = Config.APP_ENV == "production"
        response.set_cookie(
            key="session_token",
            value=session_data["session_token"],
            httponly=True,
            max_age=24 * 60 * 60,  # 24 hours
            samesite="none" if is_production else "lax",  # 'none' required for cross-site in production
            secure=is_production,  # True in production with HTTPS
        )
        
        logger.info(f"User logged in: {request_data.username}")
        return response
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Login error: {str(e)}")
        raise HTTPException(status_code=500, detail="Login failed")


@router.post("/logout", response_model=MessageResponse)
def logout(
    request: Request,
    auth_service: UserAuthService = Depends(get_user_auth_service),
    logger: LoggerService = Depends(get_logger_service),
    cleanup_service: CleanupService = Depends(get_cleanup_service),
) -> Response:
    """Logout and invalidate session."""
    try:
        session_token = request.cookies.get("session_token")
        
        if session_token:
            auth_service.logout(session_token)
        
        # Clear upload folders to free up space
        cleanup_result = cleanup_service.clear_all_uploads()
        logger.info(f"Upload folders cleaned: {cleanup_result['total_items_deleted']} items deleted")
        
        response = JSONResponse(content={"success": True, "message": "Logged out successfully"})
        response.delete_cookie("session_token")
        
        logger.info("User logged out")
        return response
        
    except Exception as e:
        logger.error(f"Logout error: {str(e)}")
        raise HTTPException(status_code=500, detail="Logout failed")


@router.get("/session", response_model=SessionResponse)
def check_session(
    request: Request,
    auth_service: UserAuthService = Depends(get_user_auth_service),
    logger: LoggerService = Depends(get_logger_service),
) -> SessionResponse:
    """Check if current session is valid."""
    try:
        session_token = request.cookies.get("session_token")
        
        if not session_token:
            return SessionResponse(valid=False)
        
        user = auth_service.validate_session(session_token)
        
        if not user:
            return SessionResponse(valid=False)
        
        return SessionResponse(
            valid=True,
            user=UserResponse(
                id=user.id,
                username=user.username,
                email=user.email,
                is_active=user.is_active,
                last_login_at=user.last_login_at,
                eula_accepted=user.eula_accepted,
            ),
        )
        
    except Exception as e:
        logger.error(f"Session check error: {str(e)}")
        return SessionResponse(valid=False)


@router.get("/me", response_model=UserResponse)
def get_current_user(
    request: Request,
    auth_service: UserAuthService = Depends(get_user_auth_service),
    logger: LoggerService = Depends(get_logger_service),
) -> UserResponse:
    """Get current authenticated user."""
    try:
        session_token = request.cookies.get("session_token")
        
        if not session_token:
            raise HTTPException(status_code=401, detail="Not authenticated")
        
        user = auth_service.validate_session(session_token)
        
        if not user:
            raise HTTPException(status_code=401, detail="Session expired")
        
        return UserResponse(
            id=user.id,
            username=user.username,
            email=user.email,
            is_active=user.is_active,
            last_login_at=user.last_login_at,
            eula_accepted=user.eula_accepted,
        )
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Get current user error: {str(e)}")
        raise HTTPException(status_code=500, detail="Failed to get user")


@router.post("/cleanup-uploads", response_model=MessageResponse)
def cleanup_uploads(
    request: Request,
    auth_service: UserAuthService = Depends(get_user_auth_service),
    cleanup_service: CleanupService = Depends(get_cleanup_service),
    logger: LoggerService = Depends(get_logger_service),
) -> Response:
    """Manually trigger cleanup of upload folders (authenticated users only)."""
    try:
        # Check if user is authenticated
        session_token = request.cookies.get("session_token")
        
        if not session_token:
            raise HTTPException(status_code=401, detail="Not authenticated")
        
        user = auth_service.validate_session(session_token)
        
        if not user:
            raise HTTPException(status_code=401, detail="Session expired")
        
        # Perform cleanup
        cleanup_result = cleanup_service.clear_all_uploads()
        
        logger.info(
            f"Manual cleanup triggered by user {user.id}: "
            f"{cleanup_result['total_items_deleted']} items deleted"
        )
        
        return JSONResponse(content={
            "success": True,
            "message": f"Cleanup completed: {cleanup_result['total_items_deleted']} items deleted",
            "details": cleanup_result
        })
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Cleanup error: {str(e)}")
        raise HTTPException(status_code=500, detail="Cleanup failed")


@router.get("/storage-info")
def get_storage_info(
    request: Request,
    auth_service: UserAuthService = Depends(get_user_auth_service),
    cleanup_service: CleanupService = Depends(get_cleanup_service),
    logger: LoggerService = Depends(get_logger_service),
) -> Response:
    """Get storage information for upload folders (authenticated users only)."""
    try:
        # Check if user is authenticated
        session_token = request.cookies.get("session_token")
        
        if not session_token:
            raise HTTPException(status_code=401, detail="Not authenticated")
        
        user = auth_service.validate_session(session_token)
        
        if not user:
            raise HTTPException(status_code=401, detail="Session expired")
        
        # Get folder sizes
        folder_stats = cleanup_service.get_folder_sizes()
        
        return JSONResponse(content={
            "success": True,
            "storage": folder_stats
        })
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Storage info error: {str(e)}")
        raise HTTPException(status_code=500, detail="Failed to get storage info")
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Get current user error: {str(e)}")
        raise HTTPException(status_code=500, detail="Failed to get user info")
