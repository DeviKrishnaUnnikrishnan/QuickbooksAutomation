"""
QBAutomation Configuration Module
=================================
Centralizes application configuration with environment variable support.

Version: 1.0
Created: January 14, 2026
Implements: LLR-032, NFR-009
"""

import os
from pathlib import Path
from typing import List, Optional
from dotenv import load_dotenv
from cryptography.fernet import Fernet

# Load environment variables from .env file
load_dotenv()

# Base directory
BASE_DIR = Path(__file__).resolve().parent.parent


class Config:
    """Base configuration class with default settings."""
    
    # Application Settings
    APP_NAME: str = os.getenv("APP_NAME", "QBAutomation")
    APP_ENV: str = os.getenv("APP_ENV", "development")
    DEBUG: bool = os.getenv("DEBUG", "True").lower() == "true"
    SECRET_KEY: str = os.getenv("SECRET_KEY", "dev-secret-key")
    
    # Server Settings
    FLASK_HOST: str = os.getenv("FLASK_HOST", "127.0.0.1")
    FLASK_PORT: int = int(os.getenv("FLASK_PORT", "5000"))
    FASTAPI_HOST: str = os.getenv("FASTAPI_HOST", "127.0.0.1")
    FASTAPI_PORT: int = int(os.getenv("FASTAPI_PORT", "8000"))
    
    # Database Settings
    DATABASE_URL: str = os.getenv(
        "DATABASE_URL", 
        f"sqlite:///{BASE_DIR / 'src' / 'database' / 'QBAutomation.db'}"
    )
    
    # QuickBooks API Settings
    QB_CLIENT_ID: str = os.getenv("QB_CLIENT_ID", "")
    QB_CLIENT_SECRET: str = os.getenv("QB_CLIENT_SECRET", "")
    QB_REDIRECT_URI: str = os.getenv("QB_REDIRECT_URI", "http://localhost:8000/api/quickbooks/callback")
    QB_ENVIRONMENT: str = os.getenv("QB_ENVIRONMENT", "sandbox")
    QB_SANDBOX_BASE_URL: str = os.getenv(
        "QB_SANDBOX_BASE_URL", 
        "https://sandbox-quickbooks.api.intuit.com"
    )
    QB_PRODUCTION_BASE_URL: str = os.getenv(
        "QB_PRODUCTION_BASE_URL", 
        "https://quickbooks.api.intuit.com"
    )
    
    # Security Settings
    ENCRYPTION_KEY: str = os.getenv("ENCRYPTION_KEY", "")
    TOKEN_EXPIRY_BUFFER_MINUTES: int = int(os.getenv("TOKEN_EXPIRY_BUFFER_MINUTES", "5"))
    
    # File Upload Settings
    MAX_FILE_SIZE_MB: int = int(os.getenv("MAX_FILE_SIZE_MB", "10"))
    MAX_FILE_SIZE_BYTES: int = MAX_FILE_SIZE_MB * 1024 * 1024
    MAX_BATCH_SIZE: int = int(os.getenv("MAX_BATCH_SIZE", "50"))
    ALLOWED_EXTENSIONS: List[str] = os.getenv(
        "ALLOWED_EXTENSIONS", 
        "pdf,jpg,jpeg,png,xlsx,xls,csv"
    ).split(",")
    TEMP_UPLOAD_FOLDER: Path = BASE_DIR / os.getenv("TEMP_UPLOAD_FOLDER", "temp/uploads")
    
    # Logging Settings
    LOG_LEVEL: str = os.getenv("LOG_LEVEL", "INFO")
    LOG_FILE: Path = BASE_DIR / os.getenv("LOG_FILE", "logs/qbautomation.log")
    LOG_MAX_SIZE_MB: int = int(os.getenv("LOG_MAX_SIZE_MB", "10"))
    LOG_BACKUP_COUNT: int = int(os.getenv("LOG_BACKUP_COUNT", "5"))
    
    # Notification Settings
    NOTIFICATION_RETENTION_DAYS: int = int(os.getenv("NOTIFICATION_RETENTION_DAYS", "30"))
    
    @classmethod
    def get_qb_base_url(cls) -> str:
        """Get QuickBooks API base URL based on environment."""
        if cls.QB_ENVIRONMENT == "production":
            return cls.QB_PRODUCTION_BASE_URL
        return cls.QB_SANDBOX_BASE_URL
    
    @classmethod
    def get_fernet(cls) -> Optional[Fernet]:
        """Get Fernet encryption instance for token encryption."""
        # Check for explicitly configured encryption key
        if cls.ENCRYPTION_KEY and cls.ENCRYPTION_KEY.strip():
            try:
                return Fernet(cls.ENCRYPTION_KEY.encode())
            except Exception as e:
                print(f"Warning: Invalid ENCRYPTION_KEY in environment: {e}")
                # Don't generate a new key if an invalid one is configured
                return None
        
        # No key configured in environment
        if cls.APP_ENV == "development":
            # In development, try to load from a persistent file
            key_file = BASE_DIR / ".encryption_key"
            if key_file.exists():
                try:
                    stored_key = key_file.read_text().strip()
                    print(f"Using stored encryption key from {key_file}")
                    return Fernet(stored_key.encode())
                except Exception as e:
                    print(f"Warning: Could not load encryption key from file: {e}")
            
            # Generate new key and save it
            new_key = Fernet.generate_key()
            try:
                key_file.write_text(new_key.decode())
                print(f"Generated and saved new encryption key to {key_file}")
            except Exception as e:
                print(f"Warning: Could not save encryption key to file: {e}")
            
            return Fernet(new_key)
        
        # Production without key - no encryption
        print("Warning: No encryption key configured in production. Tokens will be stored in plain text.")
        return None
    
    @classmethod
    def generate_encryption_key(cls) -> str:
        """Generate a new Fernet encryption key."""
        return Fernet.generate_key().decode()
    
    @classmethod
    def ensure_directories(cls) -> None:
        """Ensure required directories exist."""
        cls.TEMP_UPLOAD_FOLDER.mkdir(parents=True, exist_ok=True)
        cls.LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        (BASE_DIR / "src" / "database").mkdir(parents=True, exist_ok=True)


class DevelopmentConfig(Config):
    """Development environment configuration."""
    DEBUG = True
    APP_ENV = "development"


class ProductionConfig(Config):
    """Production environment configuration."""
    DEBUG = False
    APP_ENV = "production"


class TestingConfig(Config):
    """Testing environment configuration."""
    DEBUG = True
    APP_ENV = "testing"
    DATABASE_URL = "sqlite:///:memory:"


# Configuration mapping
config_by_name = {
    "development": DevelopmentConfig,
    "production": ProductionConfig,
    "testing": TestingConfig,
}


def get_config():
    """Get configuration based on environment."""
    env = os.getenv("APP_ENV", "development")
    return config_by_name.get(env, DevelopmentConfig)
