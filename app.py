"""
Main application entry point
============================
Initializes controllers and launches the FastAPI application using Uvicorn.

Version: 1.0
Created: January 15, 2026
"""

import os
import sys
import argparse
import uvicorn
from pathlib import Path
from dotenv import load_dotenv
from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles
from fastapi.responses import HTMLResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi.templating import Jinja2Templates

# Add the project root to the Python path
sys.path.insert(0, os.path.abspath(os.path.dirname(__file__)))

# Load environment variables from .env file
load_dotenv()

# Now import from the correct paths
from src.config import Config
from src.model.base import init_db, seed_default_data, get_session
from src.fastAPI.routers import documents, quickbooks, users


def parse_args():
    """Parse command line arguments"""
    parser = argparse.ArgumentParser(description="Launch the QBAutomation FastAPI Application")
    parser.add_argument("--host", type=str, default=Config.FASTAPI_HOST, help="Host to bind the server to")
    parser.add_argument("--port", type=int, default=Config.FASTAPI_PORT, help="Port to bind the server to")
    parser.add_argument("--reload", action="store_true", default=False, help="Enable auto-reload for development")
    parser.add_argument("--debug", action="store_true", default=Config.DEBUG, help="Enable debug mode [default: False]")
    return parser.parse_args()


def create_app() -> FastAPI:
    """
    Create and configure the FastAPI application
    
    Returns:
        FastAPI: Configured FastAPI application instance
    """
    # Initialize FastAPI app
    app = FastAPI(
        title="QBAutomation API",
        description="Secure finance application for spreadsheet processing and QuickBooks integration",
        version="1.0.0",
        docs_url="/api/docs",
        redoc_url="/api/redoc"
    )
    
    # CORS Middleware configuration - restrict origins in production
    if Config.APP_ENV == "production":
        # Production: Only allow specific origins
        allowed_origins = [
            f"https://{Config.FLASK_HOST}",
            f"https://{Config.FLASK_HOST}:{Config.FLASK_PORT}",
            f"https://{Config.FASTAPI_HOST}:{Config.FASTAPI_PORT}",
        ]
    else:
        # Development: Allow localhost and common dev ports
        allowed_origins = [
            "http://localhost:8000",
            "http://localhost:5000",
            "http://127.0.0.1:8000",
            "http://127.0.0.1:5000",
            f"http://{Config.FLASK_HOST}:{Config.FLASK_PORT}",
            f"http://{Config.FASTAPI_HOST}:{Config.FASTAPI_PORT}",
        ]
    
    app.add_middleware(
        CORSMiddleware,
        allow_origins=allowed_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    
    # Initialize database
    print("Initializing database...")
    db_engine = init_db(Config.DATABASE_URL)
    app.state.db_engine = db_engine
    
    # Seed default data
    session = get_session(db_engine)
    try:
        seed_default_data(session)
        session.commit()
        print("Database initialized and seeded successfully")
    except Exception as e:
        session.rollback()
        print(f"Error seeding database: {e}")
    finally:
        session.close()
    
    # Controllers are initialized per-request via FastAPI dependency injection
    # See src/fastAPI/dependencies.py for controller instantiation
    print("FastAPI dependency injection configured for controllers")
    
    # Mount static files BEFORE defining routes (must be done before routers)
    static_path = Path(__file__).parent / "static"
    if static_path.exists():
        app.mount("/static", StaticFiles(directory=str(static_path)), name="static")
    
    # Include API routers
    app.include_router(documents.router, prefix="/api")
    app.include_router(quickbooks.router, prefix="/api")
    app.include_router(users.router, prefix="/api")
    
    # Setup Jinja2 templates
    templates_path = Path(__file__).parent / "templates"
    templates = Jinja2Templates(directory=str(templates_path))
    
    # Add custom filter for static URLs (FastAPI doesn't use Flask's url_for for static files)
    def static_url(filename: str) -> str:
        """Generate static file URL"""
        return f"/static/{filename}"
    
    templates.env.globals['static_url'] = static_url
    
    @app.get("/", response_class=HTMLResponse)
    async def home_page(request: Request):
        """Serve the home/landing page with Home, EULA, and Login tabs"""
        # Check if user is authenticated via session cookie
        session_token = request.cookies.get("session_token")
        
        if session_token:
            # Validate session
            from src.model.base import get_session as get_db_session
            from src.controller import UserAuthService
            
            db_session = get_db_session(app.state.db_engine)
            try:
                auth_service = UserAuthService(db_session)
                user = auth_service.validate_session(session_token)
                
                if user:
                    # User is authenticated, serve the main app
                    return templates.TemplateResponse(
                        "index.html",
                        {
                            "request": request,
                            "config": {
                                "app_name": Config.APP_NAME,
                                "environment": Config.APP_ENV
                            }
                        }
                    )
            finally:
                db_session.close()
        
        # Not authenticated, show home/landing page
        return templates.TemplateResponse(
            "home.html",
            {
                "request": request,
                "config": {
                    "app_name": Config.APP_NAME,
                    "environment": Config.APP_ENV
                }
            }
        )
    
    @app.get("/login", response_class=HTMLResponse)
    async def login_page(request: Request):
        """Serve the login page"""
        return templates.TemplateResponse(
            "login.html",
            {
                "request": request,
                "config": {
                    "app_name": Config.APP_NAME,
                    "environment": Config.APP_ENV
                }
            }
        )
    
    @app.get("/health")
    async def health_check():
        """Health check endpoint"""
        return {
            "status": "healthy",
            "application": "QBAutomation",
            "version": "1.0.0"
        }
    
    return app


def main():
    """Main entry point for the application"""
    # Parse command line arguments
    args = parse_args()
    
    # Create the FastAPI application
    app = create_app()
    
    print(f"\n{'='*60}")
    print(f"Starting QBAutomation FastAPI Server")
    print(f"{'='*60}")
    print(f"Host: {args.host}")
    print(f"Port: {args.port}")
    print(f"Debug Mode: {args.debug}")
    print(f"Auto-reload: {args.reload}")
    print(f"API Documentation: http://{args.host}:{args.port}/api/docs")
    print(f"{'='*60}\n")
    
    # Launch the application using Uvicorn
    uvicorn.run(
        "app:create_app",
        host=args.host,
        port=args.port,
        reload=args.reload,
        factory=True,
        log_level="debug" if args.debug else "info"
    )


if __name__ == "__main__":
    main()
