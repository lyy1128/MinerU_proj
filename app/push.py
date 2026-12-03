from __future__ import annotations

from typing import Any

from .config import Settings
from .db import Database
from .merge import PartNotReady, load_parts, merge_markdown, merged_filename
from .mineru import MinerUClient, MinerUError
from .ragflow import RagflowClient


class PushNotReady(Exception):
    """Some parts have not finished parsing yet."""

    def __init__(self, pending: list[dict[str, Any]]) -> None:
        super().__init__("All parts must be successfully parsed before pushing to RAGFlow.")
        self.pending = pending


class PushConfigError(Exception):
    """RAGFlow is not configured well enough to push."""


def _pending(tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [task for task in tasks if task["state"] != "done"]


async def push_tasks(
    db: Database,
    mineru: MinerUClient,
    ragflow: RagflowClient,
    settings: Settings,
    tasks: list[dict[str, Any]],
    *,
    dataset_id: str | None = None,
    file_name: str | None = None,
    parse: bool | None = None,
    group_id: str | None = None,
    task_id: str | None = None,
) -> dict[str, Any]:
    """Merge parsed Markdown and upload it as one document to RAGFlow."""
    pending = _pending(tasks)
    if pending:
        raise PushNotReady(pending)

    dataset = dataset_id or settings.ragflow_dataset_id
    if not dataset:
        raise PushConfigError(
            "No RAGFlow dataset selected. Pass dataset_id or set RAGFLOW_DATASET_ID."
        )

    name = file_name or merged_filename(tasks)
    if not name.lower().endswith(".md"):
        name += ".md"
    should_parse = settings.ragflow_auto_parse if parse is None else parse

    try:
        parts = await load_parts(mineru, tasks)
    except PartNotReady:
        raise
    except MinerUError:
        raise

    markdown = merge_markdown(parts).encode("utf-8")

    try:
        document = await ragflow.upload_document(dataset, name, markdown, mime="text/markdown")
        document_id = document.get("id")
        if should_parse and document_id:
            await ragflow.parse_documents(dataset, [document_id])
    except Exception as exc:  # record the failed attempt before surfacing it
        db.insert_push(
            {
                "task_id": task_id,
                "group_id": group_id,
                "dataset_id": dataset,
                "file_name": name,
                "state": "failed",
                "message": str(getattr(exc, "message", exc)),
            }
        )
        raise

    record = db.insert_push(
        {
            "task_id": task_id,
            "group_id": group_id,
            "dataset_id": dataset,
            "document_id": document_id,
            "file_name": name,
            "state": "parsing" if should_parse and document_id else "uploaded",
            "message": None,
        }
    )
    return {
        "dataset_id": dataset,
        "document_id": document_id,
        "file_name": name,
        "parse_started": bool(should_parse and document_id),
        "document": document,
        "record": record,
    }
