"""
RepoMind API – v1 Router
=========================
Collects all endpoint modules and mounts them under /api/v1/.
Adding a new feature = create its router and include it here.
"""

from fastapi import APIRouter
from app.api.v1.endpoints import agents, architecture, auth, chat, comparisons, health, repositories

api_router = APIRouter()

# Health check — always public, used by Docker and load balancers
api_router.include_router(
    health.router,
    prefix="/health",
    tags=["Health"],
)

# Authentication — registration, login, token refresh, and profile (Phase 9)
api_router.include_router(
    auth.router,
    prefix="/auth",
    tags=["Authentication"],
)

# Repositories — GitHub ingestion and metadata management
api_router.include_router(
    repositories.router,
    prefix="/repositories",
    tags=["Repositories"],
)

# Architecture & Dependency Visualization (Phase 8 — repo-scoped dependency graphs)
api_router.include_router(
    architecture.router,
    prefix="/repositories",
    tags=["Architecture & Dependency Graph"],
)

# Chat & RAG — Natural-language codebase Q&A (Phase 5)
api_router.include_router(
    chat.router,
    prefix="/chat",
    tags=["Chat & RAG"],
)

# AI Agents — Bounded LangGraph specialist orchestration & history (Phase 6)
api_router.include_router(
    agents.router,
    prefix="/agents",
    tags=["AI Agents"],
)

# Comparisons — Side-by-side multi-repository comparison (Phase 7)
api_router.include_router(
    comparisons.router,
    prefix="/comparisons",
    tags=["Comparisons"],
)
