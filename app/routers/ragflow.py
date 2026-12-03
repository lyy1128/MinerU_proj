from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel

from ..merge import PartNotReady
from ..mineru import MinerUError
from ..push import PushConfigError, PushNotReady, push_tasks
from ..ragflow import RagflowError

router = APIRouter(prefix="/api/v1", tags=["ragflow"])


class PushRequest(BaseModel):
    dataset_id: str | None = None
    file_name: str | None = None
    parse: bool | None = None


def _ragflow_client(request: Request):
    settings = request.app.state.settings
    if not settings.ragflow_mock and not settings.ragflow_api_key:
        raise HTTPException(
            status_code=400,
            detail="RAGFlow is not configured. Set RAGFLOW_API_KEY (and optionally RAGFLOW_BASE_URL / RAGFLOW_DATASET_ID).",
        )
    return request.app.state.ragflow


@router.get("/ragflow/config", summary="RAGFlow integration status")
async def ragflow_config(request: Request) -> dict[str, Any]:
    settings = request.app.state.settings
    return {
        "configured": bool(settings.ragflow_api_key or settings.ragflow_mock),
        "base_url": settings.ragflow_base_url,
        "dataset_id": settings.ragflow_dataset_id,
        "auto_parse": settings.ragflow_auto_parse,
        "auto_push": settings.ragflow_auto_push,
        "mock": settings.ragflow_mock,
    }


@router.get("/ragflow/datasets", summary="List RAGFlow datasets")
async def ragflow_datasets(
    request: Request,
    page: int = Query(1, ge=1),
    page_size: int = Query(30, ge=1, le=100),
    name: str | None = Query(None),
) -> Any:
    client = _ragflow_client(request)
    try:
        return await client.list_datasets(page=page, page_size=page_size, name=name)
    except RagflowError as exc:
        raise HTTPException(status_code=502, detail=exc.message) from exc


@router.get("/ragflow/pushes", summary="List previous RAGFlow pushes")
async def ragflow_pushes(
    request: Request,
    group_id: str | None = Query(None),
    task_id: str | None = Query(None),
    limit: int = Query(50, ge=1, le=200),
) -> list[dict[str, Any]]:
    return request.app.state.db.list_pushes(group_id=group_id, task_id=task_id, limit=limit)


@router.post("/groups/{group_id}/ragflow", summary="Push the merged group Markdown to RAGFlow")
async def push_group(
    request: Request, group_id: str, payload: PushRequest | None = None
) -> dict[str, Any]:
    db = request.app.state.db
    tasks = db.tasks_by_group(group_id)
    if not tasks:
        raise HTTPException(status_code=404, detail="Group not found.")
    return await _push(request, tasks, payload or PushRequest(), group_id=group_id)


@router.post("/tasks/{task_id}/ragflow", summary="Push one task's Markdown to RAGFlow")
async def push_task(
    request: Request, task_id: str, payload: PushRequest | None = None
) -> dict[str, Any]:
    db = request.app.state.db
    task = db.get_task(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="Task not found.")
    return await _push(request, [task], payload or PushRequest(), task_id=task_id)


async def _push(
    request: Request,
    tasks: list[dict[str, Any]],
    payload: PushRequest,
    *,
    group_id: str | None = None,
    task_id: str | None = None,
) -> dict[str, Any]:
    client = _ragflow_client(request)
    try:
        result = await push_tasks(
            request.app.state.db,
            request.app.state.client,
            client,
            request.app.state.settings,
            tasks,
            dataset_id=payload.dataset_id,
            file_name=payload.file_name,
            parse=payload.parse,
            group_id=group_id,
            task_id=task_id,
        )
    except PushNotReady as exc:
        raise HTTPException(
            status_code=409,
            detail={
                "message": str(exc),
                "parts": [
                    {
                        "file_name": task["file_name"],
                        "state": task["state"],
                        "err_msg": task.get("err_msg"),
                    }
                    for task in exc.pending
                ],
            },
        ) from exc
    except PushConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except PartNotReady as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except MinerUError as exc:
        raise HTTPException(status_code=502, detail=exc.message) from exc
    except RagflowError as exc:
        raise HTTPException(status_code=502, detail=f"RAGFlow error: {exc.message}") from exc

    result["push_id"] = result["record"]["id"]
    return result
