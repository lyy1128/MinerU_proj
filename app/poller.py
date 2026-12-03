from __future__ import annotations

import asyncio
import logging
from typing import Any

from .config import Settings
from .db import TERMINAL_STATES, Database
from .mineru import MinerUClient, MinerUError
from .push import push_tasks
from .ragflow import RagflowClient

logger = logging.getLogger("mineru.poller")


class Poller:
    """Background worker that refreshes non-terminal MinerU tasks."""

    def __init__(
        self,
        db: Database,
        client: MinerUClient,
        settings: Settings,
        ragflow: RagflowClient | None = None,
    ) -> None:
        self.db = db
        self.client = client
        self.settings = settings
        self.ragflow = ragflow
        self._task: asyncio.Task[None] | None = None
        self._stop = asyncio.Event()
        self._wake = asyncio.Event()
        self._auto_push_keys: set[str] = set()
        self._auto_push_jobs: set[asyncio.Task[None]] = set()

    def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name="mineru-poller")

    async def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._task is not None:
            try:
                await self._task
            except asyncio.CancelledError:  # pragma: no cover - shutdown path
                pass

    def trigger(self) -> None:
        self._wake.set()

    async def _run(self) -> None:
        while not self._stop.is_set():
            try:
                await self.poll_once()
            except Exception:  # keep the worker alive on transient API errors
                logger.exception("poll cycle failed")
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=self.settings.poll_interval)
            except TimeoutError:
                pass
            self._wake.clear()

    async def poll_once(self) -> None:
        tasks = self.db.active_tasks()
        if not tasks:
            return

        standard: dict[str, dict[str, Any]] = {}
        for task in tasks:
            if task["provider"] == "standard" and task.get("batch_id"):
                standard.setdefault(task["batch_id"], {})[task["file_name"]] = task
            elif task["provider"] == "agent" and task.get("remote_task_id"):
                await self._refresh_agent(task)

        for batch_id, files in standard.items():
            try:
                results = await self.client.batch_results(batch_id)
            except MinerUError as exc:
                logger.warning("batch %s query failed: %s", batch_id, exc)
                continue
            for result in results:
                task = files.get(result.get("file_name", ""))
                if task is not None:
                    self._apply(task, result, source="standard")

    async def refresh_task(self, task: dict[str, Any]) -> dict[str, Any]:
        """Refresh a single task immediately (used by the refresh endpoint)."""
        if task["provider"] == "agent" and task.get("remote_task_id"):
            return await self._refresh_agent(task)
        if task["provider"] == "standard" and task.get("batch_id"):
            results = await self.client.batch_results(task["batch_id"])
            for result in results:
                if result.get("file_name") == task["file_name"]:
                    return self._apply(task, result, source="standard")
        return self.db.get_task(task["id"]) or task

    async def _refresh_agent(self, task: dict[str, Any]) -> dict[str, Any]:
        try:
            data = await self.client.agent_get(task["remote_task_id"])
        except MinerUError as exc:
            logger.warning("agent task %s query failed: %s", task["id"], exc)
            return task
        return self._apply(task, data, source="agent")

    def _apply(self, task: dict[str, Any], data: dict[str, Any], *, source: str) -> dict[str, Any]:
        state = data.get("state")
        if not state:
            return task
        fields: dict[str, Any] = {"state": state}
        if data.get("err_msg"):
            fields["err_msg"] = data["err_msg"]
        elif state != "failed":
            fields["err_msg"] = None

        if source == "standard" and data.get("full_zip_url"):
            fields["full_zip_url"] = data["full_zip_url"]
        if source == "agent" and data.get("markdown_url"):
            fields["markdown_url"] = data["markdown_url"]

        progress = data.get("extract_progress") or {}
        if progress.get("extracted_pages") is not None:
            fields["extracted_pages"] = progress["extracted_pages"]
        if progress.get("total_pages") is not None:
            fields["total_pages"] = progress["total_pages"]

        self.db.update_task(task["id"], **fields)
        updated = self.db.get_task(task["id"]) or task
        if state in TERMINAL_STATES:
            logger.info("task %s finished with state=%s", task["id"], state)
            if state == "done" and updated.get("state") == "done":
                job = asyncio.create_task(self._auto_push(updated))
                self._auto_push_jobs.add(job)
                job.add_done_callback(self._auto_push_jobs.discard)
        return updated

    async def _auto_push(self, task: dict[str, Any]) -> None:
        """Optionally push a finished group/task to RAGFlow once."""
        settings = self.settings
        if not settings.ragflow_auto_push or self.ragflow is None:
            return
        if not (settings.ragflow_api_key or settings.ragflow_mock):
            return
        if not settings.ragflow_dataset_id:
            return

        if task.get("group_id"):
            key = f"group:{task['group_id']}"
            tasks = self.db.tasks_by_group(task["group_id"])
            kwargs: dict[str, Any] = {"group_id": task["group_id"]}
        else:
            key = f"task:{task['id']}"
            tasks = [task]
            kwargs = {"task_id": task["id"]}

        if key in self._auto_push_keys:
            return
        if any(item["state"] != "done" for item in tasks):
            return
        if self.db.list_pushes(limit=1, **kwargs):
            return

        self._auto_push_keys.add(key)
        try:
            result = await push_tasks(
                self.db,
                self.client,
                self.ragflow,
                settings,
                tasks,
                **kwargs,
            )
            logger.info(
                "auto-pushed %s to RAGFlow dataset %s (document=%s)",
                result["file_name"],
                result["dataset_id"],
                result["document_id"],
            )
        except Exception as exc:  # never kill the poller because of RAGFlow
            logger.warning("auto push failed for %s: %s", key, exc)
        finally:
            self._auto_push_keys.discard(key)
