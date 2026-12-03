from __future__ import annotations

import uuid
from typing import Any

import httpx

from .config import Settings


class RagflowError(Exception):
    def __init__(self, message: str, code: Any = None, status: int | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.status = status


class RagflowClient:
    """Minimal RAGFlow HTTP API client (dataset document upload + parse)."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        base = settings.ragflow_base_url.rstrip("/")
        if base.endswith("/api/v1"):
            base = base[: -len("/api/v1")]
        self._http = httpx.AsyncClient(
            base_url=base,
            timeout=httpx.Timeout(settings.ragflow_timeout),
            headers={"Authorization": f"Bearer {settings.ragflow_api_key or ''}"},
        )

    async def _request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        try:
            return await self._http.request(method, url, **kwargs)
        except httpx.HTTPError as exc:
            raise RagflowError(
                f"Cannot reach RAGFlow at {self.settings.ragflow_base_url}: {exc}"
            ) from exc

    def _check(self, response: httpx.Response) -> Any:
        try:
            payload = response.json()
        except ValueError:
            raise RagflowError(
                f"RAGFlow returned non-JSON response (HTTP {response.status_code})",
                status=response.status_code,
            ) from None
        code = payload.get("code")
        if response.status_code >= 400 or (code is not None and code != 0):
            raise RagflowError(
                payload.get("message") or f"RAGFlow returned HTTP {response.status_code}",
                code,
                response.status_code,
            )
        return payload.get("data")

    async def list_datasets(
        self, page: int = 1, page_size: int = 30, name: str | None = None
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"page": page, "page_size": page_size}
        if name:
            params["name"] = name
        response = await self._request("GET", "/api/v1/datasets", params=params)
        data = self._check(response)
        try:
            total = response.json().get("total_datasets")
        except ValueError:
            total = None
        return {"datasets": data or [], "total": total}

    async def list_documents(
        self, dataset_id: str, document_id: str | None = None
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"page": 1, "page_size": 30}
        if document_id:
            params["id"] = document_id
        response = await self._request("GET", f"/api/v1/datasets/{dataset_id}/documents", params=params)
        data = self._check(response)
        return data if isinstance(data, dict) else {"documents": data or []}

    async def upload_document(
        self,
        dataset_id: str,
        filename: str,
        content: bytes,
        mime: str = "text/markdown",
    ) -> dict[str, Any]:
        response = await self._request(
            "POST",
            f"/api/v1/datasets/{dataset_id}/documents",
            files={"file": (filename, content, mime)},
        )
        data = self._check(response)
        if isinstance(data, list):
            if not data:
                raise RagflowError("RAGFlow returned an empty document list")
            return data[0]
        if isinstance(data, dict):
            return data
        raise RagflowError("Unexpected RAGFlow upload response")

    async def parse_documents(self, dataset_id: str, document_ids: list[str]) -> None:
        response = await self._request(
            "POST",
            f"/api/v1/datasets/{dataset_id}/chunks",
            json={"document_ids": document_ids},
        )
        try:
            self._check(response)
        except RagflowError as exc:
            # Datasets configured with an ingestion pipeline use a different endpoint.
            fallback = await self._request(
                "POST",
                "/api/v1/documents/ingest",
                json={"doc_ids": document_ids, "run": "1"},
            )
            try:
                self._check(fallback)
            except RagflowError:
                raise exc from None

    async def aclose(self) -> None:
        await self._http.aclose()


class MockRagflowClient(RagflowClient):
    """In-process fake used when RAGFLOW_MOCK=1 (no RAGFlow server needed)."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.documents: dict[str, dict[str, Any]] = {}
        self.datasets: dict[str, dict[str, Any]] = {
            settings.ragflow_dataset_id or "mock-dataset": {
                "id": settings.ragflow_dataset_id or "mock-dataset",
                "name": "mock-dataset",
                "document_count": 0,
                "chunk_count": 0,
            }
        }
        self.parsed: set[str] = set()

    async def list_datasets(self, page: int = 1, page_size: int = 30, name: str | None = None):
        datasets = list(self.datasets.values())
        if name:
            datasets = [item for item in datasets if name in item["name"]]
        return {"datasets": datasets, "total": len(datasets)}

    async def list_documents(self, dataset_id: str, document_id: str | None = None):
        documents = [
            item for item in self.documents.values() if item["dataset_id"] == dataset_id
        ]
        if document_id:
            documents = [item for item in documents if item["id"] == document_id]
        return {"documents": documents}

    async def upload_document(
        self, dataset_id: str, filename: str, content: bytes, mime: str = "text/markdown"
    ) -> dict[str, Any]:
        document_id = f"mock-doc-{uuid.uuid4().hex[:12]}"
        document = {
            "id": document_id,
            "dataset_id": dataset_id,
            "name": filename,
            "size": len(content),
            "type": "doc",
            "run": "UNSTART",
            "state": "uploaded",
            "mime": mime,
        }
        self.documents[document_id] = document
        return document

    async def parse_documents(self, dataset_id: str, document_ids: list[str]) -> None:
        for document_id in document_ids:
            document = self.documents.get(document_id)
            if document is None or document["dataset_id"] != dataset_id:
                raise RagflowError("Document not found", code=102)
            document["run"] = "RUNNING"
            self.parsed.add(document_id)

    async def aclose(self) -> None:
        return None


def build_ragflow_client(settings: Settings) -> RagflowClient:
    if settings.ragflow_mock:
        return MockRagflowClient(settings)
    return RagflowClient(settings)
