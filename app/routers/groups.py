from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response

from ..db import TERMINAL_STATES
from ..merge import PartNotReady, build_zip, load_parts, merge_markdown, merged_filename
from ..mineru import MinerUError
from ..schemas import public_task
from ..utils import content_disposition

router = APIRouter(prefix="/api/v1/groups", tags=["groups"])


def _group_tasks(request: Request, group_id: str) -> list[dict[str, Any]]:
    tasks = request.app.state.db.tasks_by_group(group_id)
    if not tasks:
        raise HTTPException(status_code=404, detail="Group not found.")
    return tasks


def _require_done(tasks: list[dict[str, Any]]) -> None:
    pending = [task for task in tasks if task["state"] != "done"]
    if pending:
        raise HTTPException(
            status_code=409,
            detail={
                "message": "Not all parts are finished yet.",
                "parts": [
                    {
                        "file_name": task["file_name"],
                        "state": task["state"],
                        "err_msg": task.get("err_msg"),
                    }
                    for task in pending
                ],
            },
        )


@router.get("/{group_id}", summary="Get a group of split PDF parts")
async def get_group(request: Request, group_id: str) -> dict[str, Any]:
    tasks = _group_tasks(request, group_id)
    states = {task["state"] for task in tasks}
    if "failed" in states:
        state = "failed"
    elif states == {"done"}:
        state = "done"
    elif states & {"running", "converting"}:
        state = "running"
    else:
        state = "pending"
    return {
        "group_id": group_id,
        "state": state,
        "parts_total": len(tasks),
        "file_name": merged_filename(tasks),
        "tasks": [public_task(task) for task in tasks],
        "merged_markdown_url": f"/api/v1/groups/{group_id}/markdown",
        "merged_result_url": f"/api/v1/groups/{group_id}/result",
    }


@router.get("/{group_id}/markdown", summary="Download the merged Markdown of all parts")
async def group_markdown(request: Request, group_id: str, refresh: bool = False) -> Response:
    tasks = _group_tasks(request, group_id)
    if refresh:
        poller = request.app.state.poller
        for index, task in enumerate(tasks):
            if task["state"] not in TERMINAL_STATES:
                tasks[index] = await poller.refresh_task(task)

    _require_done(tasks)
    try:
        parts = await load_parts(request.app.state.client, tasks)
    except PartNotReady as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except MinerUError as exc:
        raise HTTPException(status_code=502, detail=exc.message) from exc

    return Response(
        content=merge_markdown(parts),
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": content_disposition(merged_filename(tasks), inline=True)},
    )


@router.get("/{group_id}/result", summary="Download the merged archive (Markdown + images)")
async def group_result(request: Request, group_id: str) -> Response:
    tasks = _group_tasks(request, group_id)
    _require_done(tasks)
    try:
        parts = await load_parts(request.app.state.client, tasks)
    except PartNotReady as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except MinerUError as exc:
        raise HTTPException(status_code=502, detail=exc.message) from exc

    filename = f"{Path(merged_filename(tasks)).stem}.zip"
    return Response(
        content=build_zip(parts, filename),
        media_type="application/zip",
        headers={"Content-Disposition": content_disposition(filename)},
    )
