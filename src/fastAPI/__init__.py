"""
QBAutomation FastAPI Package
============================
FastAPI application for REST API endpoints.

Version: 1.0
Created: January 14, 2026
"""

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from src.config import Config
from src.fastAPI.routers import documents, quickbooks


def create_api_app() -> FastAPI:
    """Create and configure the FastAPI application."""
    
    app = FastAPI(
        title="QBAutomation API",
        description="QuickBooks Automation REST API for document processing and QuickBooks integration",
        version="1.0.0",
        docs_url="/api/docs",
        redoc_url="/api/redoc",
        openapi_url="/api/openapi.json",
    )
    
    # CORS middleware
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],  # Configure appropriately for production
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    
    # Include routers
    app.include_router(
        documents.router,
        prefix="/api/v1/documents",
        tags=["Documents"]
    )
    
    app.include_router(
        quickbooks.router,
        prefix="/api/v1/quickbooks",
        tags=["QuickBooks"]
    )
    
    @app.get("/api/health")
    async def health_check():
        """Health check endpoint."""
        return {
            "status": "healthy",
            "app": Config.APP_NAME,
            "environment": Config.APP_ENV,
        }
    
    return app


# Create app instance
api_app = create_api_app()
