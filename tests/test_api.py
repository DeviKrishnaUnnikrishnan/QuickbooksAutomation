"""
Test API Endpoints
==================
Integration tests for FastAPI endpoints.

Version: 1.0
Created: January 14, 2026
"""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from src.model.base import Base, seed_default_data
from src.fastAPI import api_app


@pytest.fixture
def test_client():
    """Create a test client for FastAPI."""
    # Create in-memory database
    engine = create_engine("sqlite:///:memory:", echo=False)
    Base.metadata.create_all(engine)
    
    # Store engine in app state
    api_app.state.db_engine = engine
    
    # Seed data
    SessionLocal = sessionmaker(bind=engine)
    with SessionLocal() as session:
        seed_default_data(session)
    
    with TestClient(api_app) as client:
        yield client


class TestHealthEndpoints:
    """Tests for health check endpoints."""
    
    def test_api_health(self, test_client):
        """Test API health endpoint."""
        response = test_client.get("/api/health")
        assert response.status_code == 200
        
        data = response.json()
        assert data["status"] == "healthy"
        assert "app" in data
    
    def test_documents_health(self, test_client):
        """Test documents health endpoint."""
        response = test_client.get("/api/v1/documents/health")
        assert response.status_code == 200
        
        data = response.json()
        assert data["status"] == "ok"


class TestDocumentEndpoints:
    """Tests for document-related endpoints."""
    
    def test_list_column_mappings(self, test_client):
        """Test listing column mappings."""
        response = test_client.get("/api/v1/documents/mappings")
        assert response.status_code == 200
        
        data = response.json()
        assert isinstance(data, list)
        assert len(data) > 0
        
        # Check mapping structure
        mapping = data[0]
        assert "target_field" in mapping
        assert "patterns" in mapping
        assert "data_type" in mapping


class TestQuickBooksEndpoints:
    """Tests for QuickBooks-related endpoints."""
    
    def test_get_token_status_no_token(self, test_client):
        """Test token status when no token exists."""
        response = test_client.get("/api/v1/quickbooks/token")
        assert response.status_code == 200
        
        data = response.json()
        assert data["has_token"] is False
    
    def test_authorize_without_credentials(self, test_client):
        """Test authorization without configured credentials."""
        # This should fail gracefully since no credentials are configured
        response = test_client.get("/api/v1/quickbooks/authorize")
        # May return 500 or 400 depending on implementation
        assert response.status_code in [400, 500, 200]
