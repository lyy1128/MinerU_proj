from __future__ import annotations

import io
import json
import time
import uuid
import zipfile
from dataclasses import dataclass
from typing import Any

import httpx

from .config import Settings


class MinerUError(Exception):
    """Raised when the MinerU API rejects a request."""

    def __init__(self, message: str, code: Any = None, status: int | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.status = status


@dataclass
class FileSpec:
    name: str
    data_id: str
    content: bytes
    is_ocr: bool = False
    page_ranges: str | None = None


class MinerUClient:
    """Client for the precise MinerU API (requires a token)."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._http = httpx.AsyncClient(timeout=httpx.Timeout(settings.request_timeout))

    # ---- helpers --------------------------------------------------------
    @property
    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.settings.token}"}

    def _check(self, response: httpx.Response) -> dict[str, Any]:
        try:
            payload = response.json()
        except json.JSONDecodeError:
            raise MinerUError(
                f"Unexpected non-JSON response from MinerU (HTTP {response.status_code})",
                status=response.status_code,
            ) from None
        if response.status_code != 200 or payload.get("code") != 0:
            raise MinerUError(
                payload.get("msg") or f"MinerU returned HTTP {response.status_code}",
                payload.get("code"),
                response.status_code,
            )
        return payload.get("data") or {}

    async def create_batch(
        self,
        files: list[FileSpec],
        *,
        model_version: str,
        language: str,
        enable_formula: bool,
        enable_table: bool,
        extra_formats: list[str] | None = None,
    ) -> tuple[str, list[str]]:
        body: dict[str, Any] = {
            "files": [
                {
                    key: value
                    for key, value in {
                        "name": spec.name,
                        "data_id": spec.data_id,
                        "is_ocr": spec.is_ocr,
                        "page_ranges": spec.page_ranges,
                    }.items()
                    if value is not None
                }
                for spec in files
            ],
            "model_version": model_version,
            "language": language,
            "enable_formula": enable_formula,
            "enable_table": enable_table,
        }
        if extra_formats:
            body["extra_formats"] = extra_formats

        response = await self._http.post(
            f"{self.settings.base_url}/api/v4/file-urls/batch",
            headers={**self._headers, "Content-Type": "application/json"},
            json=body,
        )
        data = self._check(response)
        batch_id = data.get("batch_id")
        urls = data.get("file_urls") or []
        if not batch_id or len(urls) != len(files):
            raise MinerUError("MinerU returned an incomplete upload response")
        return batch_id, urls

    async def put(self, url: str, spec: FileSpec) -> None:
        # MinerU explicitly asks clients not to set Content-Type on the signed PUT.
        response = await self._http.put(url, content=spec.content)
        if response.status_code not in (200, 201):
            raise MinerUError(
                f"Upload failed with HTTP {response.status_code}", status=response.status_code
            )

    async def batch_results(self, batch_id: str) -> list[dict[str, Any]]:
        response = await self._http.get(
            f"{self.settings.base_url}/api/v4/extract-results/batch/{batch_id}",
            headers=self._headers,
        )
        data = self._check(response)
        return data.get("extract_result") or []

    async def agent_create(
        self,
        spec: FileSpec,
        *,
        language: str,
        enable_formula: bool,
        enable_table: bool,
        page_range: str | None = None,
    ) -> tuple[str, str]:
        body: dict[str, Any] = {
            "file_name": spec.name,
            "language": language,
            "enable_formula": enable_formula,
            "enable_table": enable_table,
            "is_ocr": spec.is_ocr,
        }
        if page_range:
            body["page_range"] = page_range
        response = await self._http.post(
            f"{self.settings.base_url}/api/v1/agent/parse/file", json=body
        )
        data = self._check(response)
        task_id = data.get("task_id")
        file_url = data.get("file_url")
        if not task_id or not file_url:
            raise MinerUError("MinerU returned an incomplete agent upload response")
        return task_id, file_url

    async def agent_get(self, task_id: str) -> dict[str, Any]:
        response = await self._http.get(
            f"{self.settings.base_url}/api/v1/agent/parse/{task_id}"
        )
        return self._check(response)

    async def download(self, url: str) -> bytes:
        response = await self._http.get(url)
        if response.status_code != 200:
            raise MinerUError(
                f"Download failed with HTTP {response.status_code}", status=response.status_code
            )
        return response.content

    async def aclose(self) -> None:
        await self._http.aclose()


class MockMinerUClient(MinerUClient):
    """In-process fake used for local demos and tests (MINERU_MOCK=1)."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._delay = max(settings.mock_delay, 0.0)
        self._batches: dict[str, dict[str, Any]] = {}
        self._agent_tasks: dict[str, dict[str, Any]] = {}

    def _state(self, created: float) -> str:
        elapsed = time.monotonic() - created
        if elapsed < self._delay * 0.4:
            return "pending"
        if elapsed < self._delay:
            return "running"
        return "done"

    async def create_batch(self, files: list[FileSpec], **_: Any) -> tuple[str, list[str]]:
        batch_id = f"mock-batch-{uuid.uuid4().hex[:12]}"
        self._batches[batch_id] = {
            "created": time.monotonic(),
            "files": [spec.name for spec in files],
        }
        return batch_id, [f"mock://put/{batch_id}/{index}" for index in range(len(files))]

    async def put(self, url: str, spec: FileSpec) -> None:
        if not (url.startswith("mock://put/") or url.startswith("mock://put-agent/")):
            raise MinerUError(f"Invalid mock upload URL: {url}")

    async def batch_results(self, batch_id: str) -> list[dict[str, Any]]:
        batch = self._batches.get(batch_id)
        if batch is None:
            raise MinerUError("Mock batch not found", code=-60012)
        state = self._state(batch["created"])
        results = []
        for index, name in enumerate(batch["files"]):
            item: dict[str, Any] = {"file_name": name, "state": state, "err_msg": ""}
            if state == "done":
                item["full_zip_url"] = f"mock://zip/{batch_id}/{index}"
            elif state == "running":
                item["extract_progress"] = {
                    "extracted_pages": 1,
                    "total_pages": 2,
                    "start_time": "2026-01-01 00:00:00",
                }
            results.append(item)
        return results

    async def agent_create(self, spec: FileSpec, **_: Any) -> tuple[str, str]:
        task_id = f"mock-task-{uuid.uuid4().hex[:12]}"
        self._agent_tasks[task_id] = {
            "created": time.monotonic(),
            "file_name": spec.name,
        }
        return task_id, f"mock://put-agent/{task_id}"

    async def agent_get(self, task_id: str) -> dict[str, Any]:
        task = self._agent_tasks.get(task_id)
        if task is None:
            raise MinerUError("Mock task not found", code=-30004)
        state = self._state(task["created"])
        data: dict[str, Any] = {"task_id": task_id, "state": state}
        if state == "done":
            data["markdown_url"] = f"mock://md/{task_id}"
        return data

    async def download(self, url: str) -> bytes:
        if url.startswith("mock://md/"):
            task_id = url.rsplit("/", 1)[-1]
            name = self._agent_tasks.get(task_id, {}).get("file_name", "document")
            return _mock_markdown(name).encode("utf-8")
        if url.startswith("mock://zip/"):
            batch_id, _, index = url[len("mock://zip/"):].rpartition("/")
            batch = self._batches.get(batch_id, {})
            names = batch.get("files") or ["document"]
            position = int(index) if index.isdigit() else 0
            name = names[position] if position < len(names) else names[0]
            buffer = io.BytesIO()
            with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
                archive.writestr("full.md", _mock_markdown(name))
                archive.writestr("images/diagram.png", b"mock-image-bytes")
                archive.writestr(
                    "content_list.json",
                    json.dumps([{"type": "text", "text": "mock"}], ensure_ascii=False),
                )
            return buffer.getvalue()
        raise MinerUError(f"Unsupported mock download URL: {url}")

    async def aclose(self) -> None:
        return None


def _mock_markdown(name: str) -> str:
    return (
        f"# {name}\n\n"
        "> Generated by the built-in mock client. Set MINERU_MOCK=0 and provide "
        "MINERU_TOKEN to call the real MinerU API.\n\n"
        "## Overview\n\n"
        "This is a simulated parse result used to verify the upload, polling and "
        "download pipeline end to end.\n\n"
        "| Item | Value |\n| --- | --- |\n| Source | " + name + " |\n\n"
        "![diagram](images/diagram.png)\n"
    )


def build_client(settings: Settings) -> MinerUClient:
    if settings.mock:
        return MockMinerUClient(settings)
    return MinerUClient(settings)
