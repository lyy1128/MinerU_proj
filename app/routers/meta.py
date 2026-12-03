from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request

from ..formats import describe

router = APIRouter(prefix="/api/v1", tags=["meta"])


@router.get("/health", summary="Health check")
async def health(request: Request) -> dict[str, Any]:
    return {
        "status": "ok",
        "mode": request.app.state.settings.resolved_mode(),
        "mock": request.app.state.settings.mock,
    }


@router.get("/formats", summary="Supported formats and limits")
async def formats(request: Request) -> dict[str, Any]:
    cfg = request.app.state.settings
    return {
        "standard": {
            "extensions": describe("standard"),
            "max_mb": cfg.upload_max_mb,
            "max_pages": 600,
            "max_files_per_request": cfg.max_batch_files,
            "requires_token": True,
            "outputs": ["markdown", "json", "zip", "docx", "html", "latex"],
        },
        "agent": {
            "extensions": describe("agent"),
            "max_mb": cfg.agent_max_mb,
            "max_pages": 20,
            "max_files_per_request": 1,
            "requires_token": False,
            "outputs": ["markdown"],
        },
        "defaults": {
            "provider": cfg.resolved_mode(),
            "model_version": cfg.default_model,
            "language": cfg.default_language,
        },
        "token_configured": bool(cfg.token),
        "mock": cfg.mock,
    }
