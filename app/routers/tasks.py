from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse, Response

from ..db import TERMINAL_STATES
from ..mineru import MinerUError
from ..schemas import public_task
from ..utils import content_disposition, extract_markdown, markdown_filename, zip_filename

router = APIRouter(prefix="/api/v1/tasks", tags=["tasks"])


def _get_task(request: Request, task_id: str) -> dict[str, Any]:
    task = request.app.state.db.get_task(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="Task not found.")
    return task


@router.get("", summary="List parse tasks")
async def list_tasks(
    request: Request,
    limit: int = Query(50, ge=1, le=500),
    state: str | None = Query(None),
) -> list[dict[str, Any]]:
    return [public_task(task) for task in request.app.state.db.list_tasks(limit=limit, state=state)]


@router.get("/{task_id}", summary="Get a task and optionally refresh it")
async def get_task(request: Request, task_id: str, refresh: bool = False) -> dict[str, Any]:
    task = _get_task(request, task_id)
    if refresh and task["state"] not in TERMINAL_STATES:
        task = await request.app.state.poller.refresh_task(task)
    return public_task(task)


@router.post("/{task_id}/refresh", summary="Query MinerU immediately")
async def refresh_task(request: Request, task_id: str) -> dict[str, Any]:
    task = _get_task(request, task_id)
    if task["state"] in TERMINAL_STATES:
        return public_task(task)
    task = await request.app.state.poller.refresh_task(task)
    return public_task(task)


@router.get("/{task_id}/markdown", summary="Download the parsed Markdown")
async def task_markdown(request: Request, task_id: str) -> Response:
    task = _get_task(request, task_id)
    client = request.app.state.client
    data: bytes | None = None

    try:
        if task["provider"] == "agent":
            if not task.get("markdown_url"):
                raise HTTPException(status_code=409, detail=f"Result is not ready (state={task['state']}).")
            data = await client.download(task["markdown_url"])
        else:
            if not task.get("full_zip_url"):
                raise HTTPException(status_code=409, detail=f"Result is not ready (state={task['state']}).")
            data = extract_markdown(await client.download(task["full_zip_url"]))
            if data is None:
                raise HTTPException(status_code=404, detail="full.md was not found in the result archive.")
    except MinerUError as exc:
        raise HTTPException(status_code=502, detail=exc.message) from exc

    filename = markdown_filename(task["file_name"])
    return Response(
        content=data,
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": content_disposition(filename, inline=True)},
    )


@router.get("/{task_id}/result", summary="Download the raw MinerU result (zip or markdown)")
async def task_result(request: Request, task_id: str) -> Response:
    task = _get_task(request, task_id)
    client = request.app.state.client

    try:
        if task["provider"] == "agent":
            if not task.get("markdown_url"):
                raise HTTPException(status_code=409, detail=f"Result is not ready (state={task['state']}).")
            data = await client.download(task["markdown_url"])
            filename, media_type = markdown_filename(task["file_name"]), "text/markdown"
        else:
            if not task.get("full_zip_url"):
                raise HTTPException(status_code=409, detail=f"Result is not ready (state={task['state']}).")
            data = await client.download(task["full_zip_url"])
            filename, media_type = zip_filename(task["file_name"]), "application/zip"
    except MinerUError as exc:
        raise HTTPException(status_code=502, detail=exc.message) from exc

    return Response(
        content=data,
        media_type=media_type,
        headers={"Content-Disposition": content_disposition(filename)},
    )


@router.get("/{task_id}/source", summary="Download the original uploaded file")
async def task_source(request: Request, task_id: str) -> FileResponse:
    task = _get_task(request, task_id)
    path = Path(task.get("stored_path") or "")
    if not task.get("stored_path") or not path.is_file():
        raise HTTPException(status_code=404, detail="Original file is no longer available.")
    return FileResponse(path, filename=task["file_name"])


@router.delete("/{task_id}", status_code=204, summary="Delete a task and its local files")
async def delete_task(request: Request, task_id: str) -> Response:
    task = _get_task(request, task_id)
    request.app.state.db.delete_task(task_id)
    if task.get("stored_path"):
        shutil.rmtree(Path(task["stored_path"]).parent, ignore_errors=True)
    return Response(status_code=204)
