from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .config import Settings
from .config import settings as default_settings
from .db import Database
from .mineru import MinerUError, build_client
from .poller import Poller
from .ragflow import RagflowError, build_ragflow_client
from .routers import groups, meta, ragflow, tasks, upload

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("mineru")

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"


def create_app(cfg: Settings | None = None) -> FastAPI:
    cfg = cfg or default_settings

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        cfg.ensure_dirs()
        db = Database(cfg.db_path)
        db.init()
        client = build_client(cfg)
        ragflow_client = build_ragflow_client(cfg)
        poller = Poller(db, client, cfg, ragflow_client)

        app.state.settings = cfg
        app.state.db = db
        app.state.client = client
        app.state.poller = poller
        app.state.ragflow = ragflow_client
        poller.start()
        logger.info(
            "MinerU uploader started (mode=%s, mock=%s, data=%s)",
            cfg.resolved_mode(),
            cfg.mock,
            cfg.data_dir,
        )
        try:
            yield
        finally:
            await poller.stop()
            await client.aclose()
            await ragflow_client.aclose()
            db.close()

    app = FastAPI(
        title="MinerU Uploader",
        version="0.1.0",
        description=(
            "Upload local PDF / Word / PowerPoint / image / HTML files to the MinerU "
            "parsing API and download the resulting Markdown."
        ),
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.cors_list,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["Content-Disposition"],
    )

    app.include_router(meta.router)
    app.include_router(upload.router)
    app.include_router(tasks.router)
    app.include_router(groups.router)
    app.include_router(ragflow.router)

    if STATIC_DIR.is_dir():
        app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

        @app.get("/", include_in_schema=False)
        async def index() -> FileResponse:
            return FileResponse(STATIC_DIR / "index.html")

    @app.exception_handler(MinerUError)
    async def mineru_error_handler(request: Request, exc: MinerUError) -> JSONResponse:
        return JSONResponse(status_code=502, content={"detail": exc.message, "code": exc.code})

    @app.exception_handler(RagflowError)
    async def ragflow_error_handler(request: Request, exc: RagflowError) -> JSONResponse:
        return JSONResponse(status_code=502, content={"detail": exc.message, "code": exc.code})

    return app


app = create_app()


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app.main:app", host="127.0.0.1", port=8000)
