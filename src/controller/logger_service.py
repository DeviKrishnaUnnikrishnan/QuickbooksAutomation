"""
QBAutomation Logger Service
===========================
Centralized logging service for API requests, errors, and audit trails.

Version: 1.0
Created: January 14, 2026
Implements: FR-030, FR-031, FR-032, FR-033, LLR-027, LLR-028, LLR-029
"""

import logging
import traceback
import json
import uuid
import sys
from datetime import datetime
from typing import Optional, Dict, Any
from pathlib import Path
from logging.handlers import RotatingFileHandler
from functools import wraps

from sqlalchemy.orm import Session

from src.model.base import APILog, ErrorLog, AuditTrail
from src.config import Config


class LoggerService:
    """
    Centralized logging service for the application.
    Implements: FR-030, FR-031, FR-032, FR-033, LLR-027, LLR-028, LLR-029
    """
    
    _instance = None
    _logger = None
    
    def __new__(cls):
        """Singleton pattern for logger service."""
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._initialize_logger()
        return cls._instance
    
    def _initialize_logger(self) -> None:
        """Initialize the Python logger with file and console handlers."""
        self._logger = logging.getLogger("QBAutomation")
        self._logger.setLevel(getattr(logging, Config.LOG_LEVEL.upper()))
        
        # Ensure log directory exists
        Config.LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        
        # File handler with rotation
        file_handler = RotatingFileHandler(
            Config.LOG_FILE,
            maxBytes=Config.LOG_MAX_SIZE_MB * 1024 * 1024,
            backupCount=Config.LOG_BACKUP_COUNT,
            encoding="utf-8",
        )
        file_handler.setLevel(logging.DEBUG)
        file_formatter = logging.Formatter(
            "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S"
        )
        file_handler.setFormatter(file_formatter)
        
        # Console handler (force UTF-8 to avoid Windows cp1252 issues)
        console_stream = sys.stdout
        try:
            if hasattr(sys.stdout, "buffer"):
                console_stream = sys.stdout.__class__(
                    sys.stdout.buffer,
                    encoding="utf-8",
                    errors="replace",
                    line_buffering=True,
                )
        except Exception:
            console_stream = sys.stdout

        console_handler = logging.StreamHandler(console_stream)
        console_handler.setLevel(logging.INFO)
        console_formatter = logging.Formatter(
            "%(asctime)s | %(levelname)-8s | %(message)s",
            datefmt="%H:%M:%S"
        )
        console_handler.setFormatter(console_formatter)
        
        # Add handlers
        if not self._logger.handlers:
            self._logger.addHandler(file_handler)
            self._logger.addHandler(console_handler)
    
    @property
    def logger(self) -> logging.Logger:
        """Get the underlying Python logger."""
        return self._logger
    
    def debug(self, message: str, **kwargs) -> None:
        """Log debug message."""
        self._logger.debug(message, extra=kwargs)
    
    def info(self, message: str, **kwargs) -> None:
        """Log info message."""
        self._logger.info(message, extra=kwargs)
    
    def warning(self, message: str, **kwargs) -> None:
        """Log warning message."""
        self._logger.warning(message, extra=kwargs)
    
    def error(self, message: str, **kwargs) -> None:
        """Log error message."""
        # Extract exc_info if present to avoid overwrite error
        exc_info = kwargs.pop('exc_info', False)
        self._logger.error(message, exc_info=exc_info, extra=kwargs if kwargs else None)
    
    def critical(self, message: str, **kwargs) -> None:
        """Log critical message."""
        self._logger.critical(message, extra=kwargs)
    
    @staticmethod
    def generate_request_id() -> str:
        """Generate a unique request ID."""
        return str(uuid.uuid4())
    
    @staticmethod
    def sanitize_request_body(body: Optional[Dict]) -> Optional[str]:
        """
        Sanitize request body by masking sensitive data.
        Implements: NFR-015 (no sensitive data in logs)
        """
        if not body:
            return None
        
        sensitive_keys = [
            "password", "access_token", "refresh_token", "client_secret",
            "token", "secret", "api_key", "authorization"
        ]
        
        sanitized = body.copy() if isinstance(body, dict) else body
        
        if isinstance(sanitized, dict):
            for key in sanitized.keys():
                if any(s in key.lower() for s in sensitive_keys):
                    sanitized[key] = "***MASKED***"
        
        try:
            return json.dumps(sanitized, default=str)
        except:
            return str(sanitized)
    
    @staticmethod
    def truncate_response(response_body: Optional[str], max_size: int = 10240) -> Optional[str]:
        """Truncate response body if larger than max_size (default 10KB)."""
        if not response_body:
            return None
        if len(response_body) > max_size:
            return response_body[:max_size] + f"\n... [TRUNCATED - {len(response_body)} bytes total]"
        return response_body
    
    def log_api_request(
        self,
        session: Session,
        endpoint: str,
        method: str,
        response_code: int,
        user_id: Optional[int] = None,
        request_id: Optional[str] = None,
        request_headers: Optional[Dict] = None,
        request_body: Optional[Dict] = None,
        response_body: Optional[str] = None,
        duration_ms: Optional[int] = None,
        ip_address: Optional[str] = None,
        user_agent: Optional[str] = None,
    ) -> APILog:
        """
        Log API request to database.
        Implements: FR-032, LLR-028, LLR-031
        """
        api_log = APILog(
            user_id=user_id,
            request_id=request_id or self.generate_request_id(),
            endpoint=endpoint,
            method=method.upper(),
            request_headers=json.dumps(request_headers) if request_headers else None,
            request_body=self.sanitize_request_body(request_body),
            response_code=response_code,
            response_body=self.truncate_response(response_body),
            duration_ms=duration_ms,
            ip_address=ip_address,
            user_agent=user_agent,
        )
        
        session.add(api_log)
        session.commit()
        
        # Also log to file
        self.info(
            f"API {method.upper()} {endpoint} -> {response_code} ({duration_ms}ms)",
            request_id=request_id
        )
        
        return api_log
    
    def log_error(
        self,
        session: Session,
        error_code: str,
        error_message: str,
        user_id: Optional[int] = None,
        api_log_id: Optional[int] = None,
        error_type: Optional[str] = None,
        stack_trace: Optional[str] = None,
        module_name: Optional[str] = None,
        function_name: Optional[str] = None,
        line_number: Optional[int] = None,
        context_data: Optional[Dict] = None,
        severity: str = "error",
    ) -> ErrorLog:
        """
        Log error to database.
        Implements: FR-030, FR-033, LLR-027, LLR-029
        """
        error_log = ErrorLog(
            user_id=user_id,
            api_log_id=api_log_id,
            error_code=error_code,
            error_message=error_message,
            error_type=error_type or "UnknownError",
            stack_trace=stack_trace,
            module_name=module_name,
            function_name=function_name,
            line_number=line_number,
            context_data=json.dumps(context_data) if context_data else None,
            severity=severity,
        )
        
        session.add(error_log)
        session.commit()
        
        # Also log to file
        log_method = getattr(self, severity, self.error)
        log_method(f"[{error_code}] {error_message}")
        
        return error_log
    
    def log_exception(
        self,
        session: Session,
        exception: Exception,
        user_id: Optional[int] = None,
        api_log_id: Optional[int] = None,
        context_data: Optional[Dict] = None,
    ) -> ErrorLog:
        """Log exception with full stack trace."""
        tb = traceback.extract_tb(exception.__traceback__)
        last_frame = tb[-1] if tb else None
        
        return self.log_error(
            session=session,
            error_code=exception.__class__.__name__,
            error_message=str(exception),
            user_id=user_id,
            api_log_id=api_log_id,
            error_type=exception.__class__.__name__,
            stack_trace=traceback.format_exc(),
            module_name=last_frame.filename if last_frame else None,
            function_name=last_frame.name if last_frame else None,
            line_number=last_frame.lineno if last_frame else None,
            context_data=context_data,
            severity="error",
        )
    
    def log_audit(
        self,
        session: Session,
        action: str,
        entity_type: str,
        user_id: Optional[int] = None,
        entity_id: Optional[str] = None,
        old_values: Optional[Dict] = None,
        new_values: Optional[Dict] = None,
        ip_address: Optional[str] = None,
        description: Optional[str] = None,
    ) -> AuditTrail:
        """
        Log audit trail entry.
        Actions: create, update, delete, login, logout
        Entity types: user, config, auth_token, qb_sync
        """
        audit = AuditTrail(
            user_id=user_id,
            action=action,
            entity_type=entity_type,
            entity_id=entity_id,
            old_values=json.dumps(old_values) if old_values else None,
            new_values=json.dumps(new_values) if new_values else None,
            ip_address=ip_address,
            description=description,
        )
        
        session.add(audit)
        session.commit()
        
        self.info(f"AUDIT: {action} {entity_type} {entity_id or ''}")
        
        return audit


def log_request(func):
    """Decorator for logging API requests."""
    @wraps(func)
    async def async_wrapper(*args, **kwargs):
        logger = LoggerService()
        request_id = logger.generate_request_id()
        start_time = datetime.now()
        
        try:
            result = await func(*args, **kwargs)
            duration = (datetime.now() - start_time).total_seconds() * 1000
            logger.info(f"Request completed in {duration:.2f}ms", request_id=request_id)
            return result
        except Exception as e:
            logger.error(f"Request failed: {str(e)}", request_id=request_id)
            raise
    
    @wraps(func)
    def sync_wrapper(*args, **kwargs):
        logger = LoggerService()
        request_id = logger.generate_request_id()
        start_time = datetime.now()
        
        try:
            result = func(*args, **kwargs)
            duration = (datetime.now() - start_time).total_seconds() * 1000
            logger.info(f"Request completed in {duration:.2f}ms", request_id=request_id)
            return result
        except Exception as e:
            logger.error(f"Request failed: {str(e)}", request_id=request_id)
            raise
    
    import asyncio
    if asyncio.iscoroutinefunction(func):
        return async_wrapper
    return sync_wrapper
