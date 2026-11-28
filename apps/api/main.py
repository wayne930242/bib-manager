import os
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from routers import admin, cli, entries, mcp_tokens, remote_mcp, sync
from services import database as db


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup creates the canonical database. Legacy BibTeX is imported only
    # once for a brand-new DB and never overwrites an existing library.
    db.init_db()
    yield
    # Shutdown: cleanup if needed
    pass


app = FastAPI(
    title="Bibliography Database API",
    description="DB-first research library with on-demand BibTeX exports",
    version="0.2.0",
    lifespan=lifespan,
)

cors_origins = [
    origin.strip()
    for origin in os.environ.get(
        "BIB_CORS_ORIGINS",
        "http://localhost:3000,http://localhost:3001,http://localhost:4321",
    ).split(",")
    if origin.strip()
]

# CORS for the Blog (deployed and local) and local tools.
app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Include routers
app.include_router(entries.router, prefix="/api")
app.include_router(admin.router, prefix="/api")
app.include_router(cli.router, prefix="/api")
app.include_router(sync.router, prefix="/api")
app.include_router(mcp_tokens.router, prefix="/api")
remote_mcp.install(app)


@app.get("/")
def root():
    return {
        "message": "Bibliography Database API",
        "source_of_truth": "database",
        "database_backend": db.database_backend(),
        "docs": "/docs",
    }


@app.get("/health")
def health():
    return {"status": "ok"}
