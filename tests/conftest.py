"""
Test Configuration and Fixtures
================================
Shared pytest fixtures for QBAutomation tests.

Version: 1.0
Created: January 14, 2026
"""

import pytest
import tempfile
import os
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from src.model.base import Base, seed_default_data
from src.config import TestingConfig


@pytest.fixture(scope="session")
def test_engine():
    """Create a test database engine."""
    engine = create_engine("sqlite:///:memory:", echo=False)
    Base.metadata.create_all(engine)
    return engine


@pytest.fixture
def db_session(test_engine):
    """Create a test database session."""
    SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=test_engine)
    session = SessionLocal()
    
    # Seed default data
    seed_default_data(session)
    
    yield session
    
    session.rollback()
    session.close()


@pytest.fixture
def temp_upload_dir():
    """Create a temporary upload directory."""
    with tempfile.TemporaryDirectory() as tmpdir:
        yield Path(tmpdir)


@pytest.fixture
def sample_csv_file(temp_upload_dir):
    """Create a sample CSV file for testing."""
    csv_content = """Invoice Number,Customer Name,Invoice Date,Description,Quantity,Unit Price,Amount
INV-001,Acme Corp,2026-01-15,Consulting Services,10,100.00,1000.00
INV-001,Acme Corp,2026-01-15,Software License,1,500.00,500.00
INV-002,Beta Inc,2026-01-16,Training,5,150.00,750.00
"""
    csv_file = temp_upload_dir / "test_invoices.csv"
    csv_file.write_text(csv_content)
    return csv_file


@pytest.fixture
def sample_xlsx_file(temp_upload_dir):
    """Create a sample XLSX file for testing."""
    import pandas as pd
    
    data = {
        "Invoice Number": ["INV-003", "INV-003", "INV-004"],
        "Customer Name": ["Gamma LLC", "Gamma LLC", "Delta Co"],
        "Invoice Date": ["2026-01-17", "2026-01-17", "2026-01-18"],
        "Description": ["Product A", "Product B", "Service X"],
        "Quantity": [5, 10, 2],
        "Unit Price": [50.00, 25.00, 200.00],
        "Amount": [250.00, 250.00, 400.00],
    }
    
    df = pd.DataFrame(data)
    xlsx_file = temp_upload_dir / "test_invoices.xlsx"
    df.to_excel(xlsx_file, index=False)
    return xlsx_file


@pytest.fixture
def mock_auth_token(db_session):
    """Create a mock auth token for testing."""
    from src.model.base import User, AuthToken
    from datetime import datetime, timedelta
    
    # Create user
    user = User(username="test_user", email="test@example.com", is_active=True)
    db_session.add(user)
    db_session.commit()
    
    # Create token
    token = AuthToken(
        user_id=user.id,
        access_token="mock_access_token",
        refresh_token="mock_refresh_token",
        token_type="Bearer",
        expires_at=datetime.utcnow() + timedelta(hours=1),
        realm_id="1234567890",
        is_active=True,
    )
    db_session.add(token)
    db_session.commit()
    
    return token
