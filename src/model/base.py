"""
QBAutomation Database Models
============================
SQLAlchemy ORM models implementing the Entity Relationship Diagram.

Version: 1.0
Created: January 14, 2026
Implements: LLR-030, LLR-031, LLR-032, ERD Schema
"""

import uuid
from datetime import datetime
from typing import Optional, List
from sqlalchemy import (
    Column, Integer, String, Text, Boolean, DateTime, 
    ForeignKey, Float, create_engine, event
)
from sqlalchemy.orm import declarative_base, relationship, Session
from sqlalchemy.sql import func

# Create base class
Base = declarative_base()


class BaseModel(Base):
    """Abstract base model with common fields."""
    __abstract__ = True
    
    id = Column(Integer, primary_key=True, autoincrement=True)
    created_at = Column(DateTime, default=func.now(), nullable=False)
    updated_at = Column(DateTime, default=func.now(), onupdate=func.now())
    
    def to_dict(self) -> dict:
        """Convert model to dictionary."""
        return {c.name: getattr(self, c.name) for c in self.__table__.columns}
    
    def __repr__(self) -> str:
        return f"<{self.__class__.__name__}(id={self.id})>"


# =============================================================================
# USER & CREDENTIALS ENTITIES
# =============================================================================

class User(BaseModel):
    """
    User entity for application users.
    Implements: User Management in ERD
    """
    __tablename__ = "users"
    
    username = Column(String(100), unique=True, nullable=False, index=True)
    email = Column(String(255), nullable=False, index=True)
    password_hash = Column(String(255))
    is_active = Column(Boolean, default=True)
    last_login_at = Column(DateTime)
    eula_accepted = Column(Boolean, default=False)
    eula_accepted_at = Column(DateTime)
    
    # Relationships
    qb_credentials = relationship("UserQBCredentials", back_populates="user", uselist=False)
    auth_tokens = relationship("AuthToken", back_populates="user", cascade="all, delete-orphan")
    oauth_states = relationship("OAuthState", back_populates="user", cascade="all, delete-orphan")
    sessions = relationship("UserSession", back_populates="user", cascade="all, delete-orphan")
    notifications = relationship("Notification", back_populates="user", cascade="all, delete-orphan")
    notification_preferences = relationship("NotificationPreference", back_populates="user", cascade="all, delete-orphan")
    api_logs = relationship("APILog", back_populates="user")
    error_logs = relationship("ErrorLog", back_populates="user")
    audit_trails = relationship("AuditTrail", back_populates="user")
    qb_sync_history = relationship("QBSyncHistory", back_populates="user")
    qb_entity_cache = relationship("QBEntityCache", back_populates="user")
    qb_batch_submissions = relationship("QBBatchSubmission", back_populates="user")


class UserQBCredentials(BaseModel):
    """
    QuickBooks credentials for a user.
    Implements: FR-014, user_qb_credentials in ERD
    Note: client_secret is Fernet encrypted
    """
    __tablename__ = "user_qb_credentials"
    
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), unique=True, nullable=False)
    qb_username = Column(String(255))
    qb_company_name = Column(String(255))
    client_id = Column(String(255))
    client_secret = Column(Text)  # Fernet encrypted
    redirect_uri = Column(String(500))
    environment = Column(String(20), default="sandbox")  # sandbox or production
    is_configured = Column(Boolean, default=False)
    
    # Relationships
    user = relationship("User", back_populates="qb_credentials")


# =============================================================================
# AUTHENTICATION & SECURITY ENTITIES
# =============================================================================

class AuthToken(BaseModel):
    """
    OAuth2 tokens for QuickBooks API.
    Implements: FR-016, FR-017, LLR-015, LLR-016, auth_tokens in ERD
    Note: access_token and refresh_token are Fernet encrypted
    """
    __tablename__ = "auth_tokens"
    
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    access_token = Column(Text, nullable=False)  # Fernet encrypted
    refresh_token = Column(Text, nullable=False)  # Fernet encrypted
    token_type = Column(String(50), default="Bearer")
    expires_at = Column(DateTime, nullable=False, index=True)
    realm_id = Column(String(100), nullable=False)  # QuickBooks Company ID
    company_name = Column(String(255))
    scope = Column(String(500))
    is_active = Column(Boolean, default=True, index=True)
    last_used_at = Column(DateTime)
    refresh_count = Column(Integer, default=0)
    
    # Relationships
    user = relationship("User", back_populates="auth_tokens")


class OAuthState(BaseModel):
    """
    OAuth state for CSRF protection.
    Implements: LLR-013, LLR-014, FR-018, oauth_states in ERD
    """
    __tablename__ = "oauth_states"
    
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), index=True)
    state = Column(String(100), unique=True, nullable=False, index=True)
    expires_at = Column(DateTime, nullable=False)
    is_used = Column(Boolean, default=False)
    used_at = Column(DateTime)
    redirect_url = Column(String(500))
    
    # Relationships
    user = relationship("User", back_populates="oauth_states")


class UserSession(BaseModel):
    """
    User session management.
    Implements: NFR-016, user_sessions in ERD
    """
    __tablename__ = "user_sessions"
    
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    session_token = Column(String(255), unique=True, nullable=False)
    expires_at = Column(DateTime, nullable=False)
    ip_address = Column(String(45))
    user_agent = Column(String(500))
    is_active = Column(Boolean, default=True)
    last_activity_at = Column(DateTime)
    
    # Relationships
    user = relationship("User", back_populates="sessions")


# =============================================================================
# NOTIFICATION ENTITIES
# =============================================================================

class Notification(BaseModel):
    """
    User notifications.
    Implements: FR-026, FR-027, FR-028, FR-029, LLR-023, LLR-024, notifications in ERD
    """
    __tablename__ = "notifications"
    
    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    type = Column(String(20), nullable=False)  # success, error, warning, info
    title = Column(String(255), nullable=False)
    message = Column(Text, nullable=False)
    category = Column(String(50))  # upload, extraction, submission, auth
    reference_type = Column(String(50))  # invoice, bill, credit_note, batch
    reference_id = Column(String(100))
    data = Column(Text)  # JSON data
    is_read = Column(Boolean, default=False, index=True)
    read_at = Column(DateTime)
    
    # Override base id
    created_at = Column(DateTime, default=func.now(), nullable=False, index=True)
    updated_at = None  # No updated_at for notifications
    
    # Relationships
    user = relationship("User", back_populates="notifications")


class NotificationPreference(BaseModel):
    """
    User notification preferences.
    Implements: notification_preferences in ERD
    """
    __tablename__ = "notification_preferences"
    
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    notification_type = Column(String(50), nullable=False)  # success, error, warning, info
    is_enabled = Column(Boolean, default=True)
    show_popup = Column(Boolean, default=True)
    display_duration_ms = Column(Integer, default=5000)
    
    # Relationships
    user = relationship("User", back_populates="notification_preferences")


# =============================================================================
# LOGGING & AUDIT ENTITIES
# =============================================================================

class APILog(BaseModel):
    """
    API request/response logging.
    Implements: FR-032, LLR-028, LLR-031, api_logs in ERD
    """
    __tablename__ = "api_logs"
    
    user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), index=True)
    request_id = Column(String(36), unique=True, nullable=False, index=True)
    endpoint = Column(String(255), nullable=False, index=True)
    method = Column(String(10), nullable=False)
    request_headers = Column(Text)
    request_body = Column(Text)  # Sanitized - tokens masked
    response_code = Column(Integer, nullable=False, index=True)
    response_body = Column(Text)  # Truncated if > 10KB
    duration_ms = Column(Integer)
    ip_address = Column(String(45))
    user_agent = Column(String(500))
    
    # Relationships
    user = relationship("User", back_populates="api_logs")
    error_logs = relationship("ErrorLog", back_populates="api_log")


class ErrorLog(BaseModel):
    """
    Error logging for troubleshooting.
    Implements: FR-030, FR-033, LLR-027, LLR-029, error_logs in ERD
    """
    __tablename__ = "error_logs"
    
    api_log_id = Column(Integer, ForeignKey("api_logs.id", ondelete="SET NULL"), index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), index=True)
    error_code = Column(String(50), nullable=False, index=True)
    error_message = Column(Text, nullable=False)
    error_type = Column(String(100))
    stack_trace = Column(Text)
    module_name = Column(String(100))
    function_name = Column(String(100))
    line_number = Column(Integer)
    context_data = Column(Text)  # JSON
    severity = Column(String(20), default="error")  # debug, info, warning, error, critical
    is_resolved = Column(Boolean, default=False)
    resolved_at = Column(DateTime)
    
    # Relationships
    api_log = relationship("APILog", back_populates="error_logs")
    user = relationship("User", back_populates="error_logs")


class AuditTrail(BaseModel):
    """
    Audit trail for compliance.
    Implements: audit_trail in ERD
    """
    __tablename__ = "audit_trail"
    
    user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), index=True)
    action = Column(String(50), nullable=False, index=True)  # create, update, delete, login, logout
    entity_type = Column(String(50), nullable=False, index=True)  # user, config, auth_token, qb_sync
    entity_id = Column(String(100))
    old_values = Column(Text)  # JSON
    new_values = Column(Text)  # JSON
    ip_address = Column(String(45))
    description = Column(Text)
    
    # Relationships
    user = relationship("User", back_populates="audit_trails")


# =============================================================================
# CONFIGURATION ENTITIES
# =============================================================================

class Configuration(BaseModel):
    """
    System configuration storage.
    Implements: LLR-032, configurations in ERD
    """
    __tablename__ = "configurations"
    
    key = Column(String(100), unique=True, nullable=False, index=True)
    value = Column(Text)
    description = Column(Text)
    data_type = Column(String(20), default="string")  # string, integer, boolean, json
    category = Column(String(50))  # upload, extraction, quickbooks, security
    is_encrypted = Column(Boolean, default=False)
    is_system = Column(Boolean, default=False)
    is_editable = Column(Boolean, default=True)


class FileTypeSetting(BaseModel):
    """
    Allowed file type configurations.
    Implements: FR-006, LLR-001, file_type_settings in ERD
    """
    __tablename__ = "file_type_settings"
    
    extension = Column(String(10), unique=True, nullable=False)
    mime_type = Column(String(100), nullable=False)
    display_name = Column(String(50))
    is_allowed = Column(Boolean, default=True)
    max_size_mb = Column(Integer, default=10)
    processor_type = Column(String(50))  # spreadsheet, image, pdf
    icon_class = Column(String(50))


class ColumnMapping(BaseModel):
    """
    Column mapping configurations for data extraction.
    Implements: FR-009, LLR-008, column_mappings in ERD
    """
    __tablename__ = "column_mappings"
    
    target_field = Column(String(100), nullable=False, index=True)
    source_patterns = Column(Text, nullable=False)  # JSON array of possible column names
    data_type = Column(String(50), nullable=False)  # string, decimal, integer, date
    field_category = Column(String(50))  # invoice, line_item, bill, credit_note
    is_required = Column(Boolean, default=False)
    default_value = Column(String(255))
    transformation_rule = Column(Text)  # JSON transformation rules
    validation_rule = Column(Text)  # JSON validation rules
    display_order = Column(Integer, default=0)


# =============================================================================
# QUICKBOOKS SYNC ENTITIES
# =============================================================================

class QBSyncHistory(BaseModel):
    """
    QuickBooks synchronization history.
    Implements: FR-020 to FR-025, LLR-018 to LLR-022, qb_sync_history in ERD
    """
    __tablename__ = "qb_sync_history"
    
    user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), index=True)
    entity_type = Column(String(50), nullable=False, index=True)  # Invoice, Bill, CreditMemo, Customer, Vendor
    entity_reference = Column(String(100))  # Local reference
    qb_entity_id = Column(String(100), nullable=False)  # QuickBooks entity ID
    sync_action = Column(String(20), nullable=False)  # CREATE, UPDATE, DELETE, READ
    sync_status = Column(String(20), nullable=False, index=True)  # PENDING, SUCCESS, FAILED, RETRYING
    qb_sync_token = Column(String(50))
    request_payload = Column(Text)
    response_payload = Column(Text)
    error_message = Column(Text)
    retry_count = Column(Integer, default=0)
    synced_at = Column(DateTime, index=True)
    
    # Relationships
    user = relationship("User", back_populates="qb_sync_history")


class QBEntityCache(BaseModel):
    """
    Cache for QuickBooks entities (Customers, Vendors, Items).
    Implements: qb_entity_cache in ERD
    """
    __tablename__ = "qb_entity_cache"
    
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    entity_type = Column(String(50), nullable=False, index=True)  # Customer, Vendor, Item, Account
    qb_entity_id = Column(String(100), nullable=False)
    qb_entity_name = Column(String(255), nullable=False)
    qb_sync_token = Column(String(50))
    entity_data = Column(Text)  # JSON
    last_fetched_at = Column(DateTime)
    is_active = Column(Boolean, default=True)
    cache_expires_at = Column(DateTime)
    
    # Relationships
    user = relationship("User", back_populates="qb_entity_cache")


class QBBatchSubmission(BaseModel):
    """
    Batch submission tracking.
    Implements: FR-024, LLR-021, qb_batch_submissions in ERD
    """
    __tablename__ = "qb_batch_submissions"
    
    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=False, index=True)
    batch_type = Column(String(50), nullable=False)  # invoice, bill, credit_note, mixed
    status = Column(String(20), nullable=False, index=True)  # PENDING, PROCESSING, COMPLETED, FAILED
    total_items = Column(Integer, default=0)
    successful_items = Column(Integer, default=0)
    failed_items = Column(Integer, default=0)
    started_at = Column(DateTime)
    completed_at = Column(DateTime)
    error_summary = Column(Text)
    
    # Override base id
    created_at = Column(DateTime, default=func.now(), nullable=False)
    updated_at = Column(DateTime, default=func.now(), onupdate=func.now())
    
    # Relationships
    user = relationship("User", back_populates="qb_batch_submissions")


# =============================================================================
# DATABASE INITIALIZATION
# =============================================================================

def init_db(database_url: str) -> None:
    """Initialize database and create all tables."""
    engine = create_engine(database_url, echo=False)
    Base.metadata.create_all(engine)
    return engine


def get_session(engine) -> Session:
    """Create a new database session."""
    from sqlalchemy.orm import sessionmaker
    SessionLocal = sessionmaker(autocommit=False, autoflush=True, bind=engine)
    return SessionLocal()


def seed_default_data(session: Session) -> None:
    """Seed default configuration data."""
    
    # Check if data already exists
    if session.query(Configuration).first():
        return
    
    # Default configurations
    default_configs = [
        Configuration(
            key="max_file_size_mb", value="10", description="Maximum file size in MB",
            data_type="integer", category="upload", is_system=True
        ),
        Configuration(
            key="batch_size_limit", value="50", description="Maximum batch upload size",
            data_type="integer", category="upload", is_system=True
        ),
        Configuration(
            key="temp_file_retention_hours", value="24", description="Temp file retention in hours",
            data_type="integer", category="upload", is_system=True
        ),
        Configuration(
            key="qb_api_rate_limit_per_sec", value="10", description="QuickBooks API rate limit",
            data_type="integer", category="quickbooks", is_system=True
        ),
        Configuration(
            key="token_refresh_buffer_minutes", value="5", description="Token refresh buffer in minutes",
            data_type="integer", category="security", is_system=True
        ),
        Configuration(
            key="notification_retention_days", value="30", description="Notification retention in days",
            data_type="integer", category="notification", is_system=True
        ),
    ]
    
    # Default file type settings
    file_types = [
        FileTypeSetting(extension="pdf", mime_type="application/pdf", display_name="PDF Document", processor_type="pdf"),
        FileTypeSetting(extension="jpg", mime_type="image/jpeg", display_name="JPEG Image", processor_type="image"),
        FileTypeSetting(extension="jpeg", mime_type="image/jpeg", display_name="JPEG Image", processor_type="image"),
        FileTypeSetting(extension="png", mime_type="image/png", display_name="PNG Image", processor_type="image"),
        FileTypeSetting(extension="xlsx", mime_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", 
                       display_name="Excel Spreadsheet", processor_type="spreadsheet"),
        FileTypeSetting(extension="xls", mime_type="application/vnd.ms-excel", 
                       display_name="Excel Spreadsheet (Legacy)", processor_type="spreadsheet"),
        FileTypeSetting(extension="csv", mime_type="text/csv", display_name="CSV File", processor_type="spreadsheet"),
    ]
    
    # Default column mappings for invoice extraction
    column_mappings = [
        ColumnMapping(
            target_field="invoice_number", source_patterns='["Invoice Number", "Invoice No", "Invoice #", "Inv No", "Inv #"]',
            data_type="string", field_category="invoice", is_required=True, display_order=1
        ),
        ColumnMapping(
            target_field="customer_name", source_patterns='["Customer Name", "Customer", "Client Name", "Client", "Bill To"]',
            data_type="string", field_category="invoice", is_required=True, display_order=2
        ),
        ColumnMapping(
            target_field="invoice_date", source_patterns='["Invoice Date", "Date", "Inv Date", "Issue Date"]',
            data_type="date", field_category="invoice", is_required=True, display_order=3
        ),
        ColumnMapping(
            target_field="due_date", source_patterns='["Due Date", "Payment Due", "Due"]',
            data_type="date", field_category="invoice", is_required=False, display_order=4
        ),
        ColumnMapping(
            target_field="description", source_patterns='["Description", "Item Description", "Product", "Service"]',
            data_type="string", field_category="line_item", is_required=True, display_order=5
        ),
        ColumnMapping(
            target_field="quantity", source_patterns='["Quantity", "Qty", "Qty.", "Units"]',
            data_type="decimal", field_category="line_item", is_required=True, default_value="1", display_order=6
        ),
        ColumnMapping(
            target_field="unit_price", source_patterns='["Unit Price", "Price", "Rate", "Unit Cost", "Cost"]',
            data_type="decimal", field_category="line_item", is_required=True, display_order=7
        ),
        ColumnMapping(
            target_field="amount", source_patterns='["Amount", "Total", "Line Total", "Extended Amount"]',
            data_type="decimal", field_category="line_item", is_required=False, display_order=8
        ),
        ColumnMapping(
            target_field="tax_rate", source_patterns='["Tax Rate", "Tax %", "VAT Rate", "GST Rate"]',
            data_type="decimal", field_category="line_item", is_required=False, default_value="0", display_order=9
        ),
    ]
    
    # Add all defaults
    session.add_all(default_configs)
    session.add_all(file_types)
    session.add_all(column_mappings)
    session.commit()
