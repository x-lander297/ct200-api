"""
FastAPI entry point for the CT-200 document management system.

Mounts all API routers and initializes database tables on startup.
"""

import os
import logging
from contextlib import asynccontextmanager
from dotenv import load_dotenv
#load_dotenv()   # Load .env before anything else
#load_dotenv(os.path.join(os.path.dirname(__file__), '..', '.env'), override=True)

from pathlib import Path

env_path = Path(__file__).parent.parent / ".env"
load_dotenv(dotenv_path=str(env_path), override=True)

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text

from app.database import engine, Base
from app.routes import browse, selection, generation, retrieval

# Constants
APP_VERSION = "1.0.0"
#DEFAULT_ALLOWED_ORIGINS = os.getenv("CORS_ALLOWED_ORIGINS", "*").split(",")
DEFAULT_ALLOWED_ORIGINS = os.getenv(
    "CORS_ALLOWED_ORIGINS",
    "http://localhost:3000,http://127.0.0.1:3000",
).split(",")

# Configure logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """
    Startup/shutdown lifespan context manager.
    Creates database tables on startup and logs any errors.
    """
    # Startup
    logger.info("Starting up...")
    try:
        Base.metadata.create_all(bind=engine)
        logger.info("Database tables created (if missing).")
        # Check database connectivity with a simple query
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
            conn.commit()
        logger.info("Database connection verified.")
    except Exception:
        logger.exception("Database initialization or connection failed")
        # Re-raise because DB is mandatory
        raise

    yield  # Application runs here

    # Shutdown
    logger.info("Shutting down...")


# Initialize FastAPI app
app = FastAPI(
    title="CT-200 Document API",
    description="Hierarchical document parser, versioning, selection, and LLM test-case generation.",
    version=APP_VERSION,
    lifespan=lifespan,
    openapi_tags=[
        {"name": "browse", "description": "Browse the document hierarchy, search, and diff nodes."},
        {"name": "selections", "description": "Create and retrieve named selections of document nodes."},
        {"name": "generations", "description": "Generate and retrieve LLM test cases for a selection."},
        {"name": "retrieval", "description": "Retrieve generations with staleness information."},
    ],
)

# CORS configuration
allowed_origins = [
    origin.strip()
    for origin in DEFAULT_ALLOWED_ORIGINS
    if origin.strip()
]

app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Include routers
app.include_router(browse.router)
app.include_router(selection.router)
app.include_router(generation.router)
app.include_router(retrieval.router)


@app.get("/")
def root():
    """Root endpoint providing basic API information."""
    return {
        "name": "CT-200 Document API",
        "version": APP_VERSION,
        "endpoints": {
            "browse": [
                "/browse/sections",
                "/browse/nodes/{node_id}",
                "/browse/search?q={term}",
                "/browse/nodes/{node_id}/diff",
            ],
            "selections": ["/selections (POST, GET)", "/selections/{selection_id}"],
            "generations": ["/generations (POST)", "/generations/{selection_id}"],
            "retrieval": ["/retrieval/selection/{selection_id}", "/retrieval/node/{node_id}"],
        },
        "docs": "/docs",
    }


@app.get("/health")
def health():
    """
    Health check endpoint. Returns degraded status if DB is unreachable.
    """
    db_status = "healthy"
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception:
        logger.exception("Health check DB query failed")
        db_status = "unhealthy"

    health_status = "degraded" if db_status == "unhealthy" else "healthy"

    return {
        "status": health_status,
        "version": APP_VERSION,
        "database": db_status,
    }