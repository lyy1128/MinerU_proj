from __future__ import annotations

from typing import Any


def public_task(task: dict[str, Any]) -> dict[str, Any]:
    """Shape a database row for API responses (hides local storage paths)."""
    task_id = task["id"]
    return {
        "id": task_id,
        "provider": task["provider"],
        "file_name": task["file_name"],
        "size": task["size"],
        "state": task["state"],
        "batch_id": task.get("batch_id"),
        "remote_task_id": task.get("remote_task_id"),
        "model_version": task.get("model_version"),
        "err_msg": task.get("err_msg"),
        "extracted_pages": task.get("extracted_pages"),
        "total_pages": task.get("total_pages"),
        "group_id": task.get("group_id"),
        "part": task.get("part"),
        "parts_total": task.get("parts_total"),
        "page_start": task.get("page_start"),
        "page_end": task.get("page_end"),
        "created_at": task["created_at"],
        "updated_at": task["updated_at"],
        "markdown_url": f"/api/v1/tasks/{task_id}/markdown",
        "result_url": f"/api/v1/tasks/{task_id}/result",
        "source_url": f"/api/v1/tasks/{task_id}/source",
        "merged_markdown_url": (
            f"/api/v1/groups/{task['group_id']}/markdown" if task.get("group_id") else None
        ),
        "merged_result_url": (
            f"/api/v1/groups/{task['group_id']}/result" if task.get("group_id") else None
        ),
    }
