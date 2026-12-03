from __future__ import annotations

import io
import time
import zipfile
from io import BytesIO
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfWriter

from app.config import Settings
from app.main import create_app


def make_client(tmp_path: Path, **overrides) -> TestClient:
    options = {
        "mock": True,
        "data_dir": tmp_path / "data",
        "mock_delay": 0.2,
        "poll_interval": 0.05,
        "token": None,
        "mode": "auto",
        "ragflow_mock": True,
        "ragflow_dataset_id": None,
    }
    options.update(overrides)
    return TestClient(create_app(Settings(**options)))


def upload(client: TestClient, files: list[tuple[str, bytes]], **form) -> dict:
    payload = {
        "provider": form.pop("provider", "auto"),
        "model_version": form.pop("model_version", "vlm"),
        "language": form.pop("language", "ch"),
        "enable_formula": "true",
        "enable_table": "true",
        **{key: str(value).lower() if isinstance(value, bool) else str(value) for key, value in form.items()},
    }
    response = client.post(
        "/api/v1/files/upload",
        files=[("files", (name, content, "application/octet-stream")) for name, content in files],
        data=payload,
    )
    assert response.status_code == 200, response.text
    return response.json()


def wait_done(client: TestClient, task_id: str, timeout: float = 6.0) -> dict:
    deadline = time.time() + timeout
    task = {}
    while time.time() < deadline:
        task = client.get(f"/api/v1/tasks/{task_id}", params={"refresh": "true"}).json()
        if task["state"] in {"done", "failed"}:
            return task
        time.sleep(0.05)
    pytest.fail(f"task did not finish: {task}")


def make_pdf(pages: int) -> bytes:
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=200, height=200)
    buffer = BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def test_formats_and_health(tmp_path: Path) -> None:
    with make_client(tmp_path) as client:
        formats = client.get("/api/v1/formats").json()
        assert "html" in formats["standard"]["extensions"]
        assert "xlsx" in formats["agent"]["extensions"]
        assert formats["standard"]["max_mb"] == 200
        health = client.get("/api/v1/health").json()
        assert health["status"] == "ok"


def test_standard_upload_markdown_and_zip(tmp_path: Path) -> None:
    with make_client(tmp_path) as client:
        body = upload(client, [("demo.pdf", b"%PDF-1.4 fake pdf payload")])
        assert body["provider"] == "standard"
        task = wait_done(client, body["tasks"][0]["id"])
        assert task["state"] == "done", task

        markdown = client.get(task["markdown_url"])
        assert markdown.status_code == 200
        assert "# demo.pdf" in markdown.text

        archive = client.get(task["result_url"])
        assert archive.status_code == 200
        assert archive.content[:2] == b"PK"

        source = client.get(task["source_url"])
        assert source.status_code == 200
        assert source.content == b"%PDF-1.4 fake pdf payload"


def test_html_uses_mineru_html_model(tmp_path: Path) -> None:
    with make_client(tmp_path) as client:
        body = upload(client, [("page.html", b"<html><body>hi</body></html>")])
        assert body["tasks"][0]["model_version"] == "MinerU-HTML"
        task = wait_done(client, body["tasks"][0]["id"])
        assert task["state"] == "done"


def test_large_pdf_is_split_and_merged(tmp_path: Path) -> None:
    with make_client(tmp_path, split_pages=2) as client:
        body = upload(client, [("Go 每日一库.pdf", make_pdf(5))])
        tasks = body["tasks"]
        assert len(tasks) == 3
        assert len({task["group_id"] for task in tasks}) == 1
        assert [task["part"] for task in tasks] == [1, 2, 3]
        assert [task["parts_total"] for task in tasks] == [3, 3, 3]

        for task in tasks:
            assert wait_done(client, task["id"])["state"] == "done"

        group = client.get(f"/api/v1/groups/{tasks[0]['group_id']}").json()
        assert group["state"] == "done"
        assert group["parts_total"] == 3

        merged = client.get(tasks[0]["merged_markdown_url"])
        assert merged.status_code == 200
        assert "pages 1-2" in merged.text
        assert "pages 3-4" in merged.text
        assert "pages 5-5" in merged.text
        assert "filename*=UTF-8''" in merged.headers["content-disposition"]


def test_group_zip_contains_merged_markdown_and_images(tmp_path: Path) -> None:
    with make_client(tmp_path, split_pages=2) as client:
        body = upload(client, [("Go 每日一库.pdf", make_pdf(5))])
        for task in body["tasks"]:
            wait_done(client, task["id"])

        response = client.get(body["tasks"][0]["merged_result_url"])
        assert response.status_code == 200
        assert response.headers["content-type"] == "application/zip"
        with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
            names = set(archive.namelist())
            assert "full.md" in names
            assert "manifest.json" in names
            assert "images/part1_diagram.png" in names
            assert "images/part3_diagram.png" in names
            assert "parts/part-1-pages-1-2.md" in names
            merged = archive.read("full.md").decode("utf-8")
            assert "images/part1_diagram.png" in merged
            assert "images/part3_diagram.png" in merged


def test_push_group_to_ragflow(tmp_path: Path) -> None:
    with make_client(tmp_path, split_pages=2) as client:
        body = upload(client, [("Go 每日一库.pdf", make_pdf(5))])
        for task in body["tasks"]:
            wait_done(client, task["id"])
        group_id = body["tasks"][0]["group_id"]

        response = client.post(
            f"/api/v1/groups/{group_id}/ragflow",
            json={"dataset_id": "mock-dataset"},
        )
        assert response.status_code == 200, response.text
        data = response.json()
        assert data["document_id"].startswith("mock-doc-")
        assert data["parse_started"] is True
        assert data["file_name"] == "Go 每日一库.md"

        pushes = client.get("/api/v1/ragflow/pushes", params={"group_id": group_id}).json()
        assert len(pushes) == 1
        assert pushes[0]["document_id"] == data["document_id"]
        assert pushes[0]["state"] == "parsing"

        datasets = client.get("/api/v1/ragflow/datasets").json()
        assert datasets["datasets"]
        config = client.get("/api/v1/ragflow/config").json()
        assert config["configured"] is True


def test_auto_push_after_group_is_done(tmp_path: Path) -> None:
    with make_client(
        tmp_path,
        split_pages=2,
        ragflow_auto_push=True,
        ragflow_dataset_id="mock-dataset",
    ) as client:
        body = upload(client, [("Go 每日一库.pdf", make_pdf(5))])
        for task in body["tasks"]:
            wait_done(client, task["id"])
        group_id = body["tasks"][0]["group_id"]

        pushes: list[dict] = []
        deadline = time.time() + 5
        while time.time() < deadline:
            pushes = client.get("/api/v1/ragflow/pushes", params={"group_id": group_id}).json()
            if pushes:
                break
            time.sleep(0.05)

        assert len(pushes) == 1, pushes
        assert pushes[0]["state"] == "parsing"
        assert pushes[0]["dataset_id"] == "mock-dataset"
        assert pushes[0]["file_name"] == "Go 每日一库.md"


def test_ragflow_unreachable_returns_502(tmp_path: Path) -> None:
    with make_client(
        tmp_path,
        ragflow_mock=False,
        ragflow_api_key="test-key",
        ragflow_base_url="http://127.0.0.1:9",
        ragflow_timeout=0.5,
    ) as client:
        response = client.get("/api/v1/ragflow/datasets")
        assert response.status_code == 502
        assert "Cannot reach RAGFlow" in response.json()["detail"]


def test_ragflow_requires_dataset(tmp_path: Path) -> None:
    with make_client(tmp_path) as client:
        body = upload(client, [("demo.pdf", b"%PDF-1.4")])
        wait_done(client, body["tasks"][0]["id"])
        response = client.post(f"/api/v1/tasks/{body['tasks'][0]['id']}/ragflow", json={})
        assert response.status_code == 400
        assert "dataset" in response.json()["detail"].lower()


def test_agent_upload(tmp_path: Path) -> None:
    with make_client(tmp_path) as client:
        body = upload(client, [("report.docx", b"PK fake docx")], provider="agent")
        assert body["provider"] == "agent"
        task = wait_done(client, body["tasks"][0]["id"])
        assert task["state"] == "done"
        assert client.get(task["markdown_url"]).status_code == 200


def test_rejects_unsupported_extension(tmp_path: Path) -> None:
    with make_client(tmp_path) as client:
        response = client.post(
            "/api/v1/files/upload",
            files=[("files", ("virus.exe", b"MZ", "application/octet-stream"))],
            data={"provider": "auto"},
        )
        assert response.status_code == 400
        detail = response.json()["detail"]
        assert any("not supported" in error for error in detail["errors"])
        assert "pdf" in detail["supported"]


def test_rejects_oversized_agent_file(tmp_path: Path) -> None:
    with make_client(tmp_path, agent_max_mb=1) as client:
        response = client.post(
            "/api/v1/files/upload",
            files=[("files", ("big.pdf", b"x" * (2 * 1024 * 1024), "application/pdf"))],
            data={"provider": "agent"},
        )
        assert response.status_code == 400
        assert "exceeds" in str(response.json()["detail"]["errors"])


def test_standard_requires_token_without_mock(tmp_path: Path) -> None:
    with make_client(tmp_path, mock=False, token=None) as client:
        response = client.post(
            "/api/v1/files/upload",
            files=[("files", ("demo.pdf", b"%PDF-1.4", "application/pdf"))],
            data={"provider": "standard"},
        )
        assert response.status_code == 400
        assert "MINERU_TOKEN" in response.json()["detail"]


def test_delete_task(tmp_path: Path) -> None:
    with make_client(tmp_path) as client:
        body = upload(client, [("demo.pdf", b"%PDF-1.4")])
        task_id = body["tasks"][0]["id"]
        assert client.delete(f"/api/v1/tasks/{task_id}").status_code == 204
        assert client.get(f"/api/v1/tasks/{task_id}").status_code == 404


def test_database_migrates_old_schema(tmp_path: Path) -> None:
    import sqlite3

    from app.db import Database

    path = tmp_path / "old.db"
    connection = sqlite3.connect(path)
    connection.executescript(
        """
        CREATE TABLE tasks (
            id TEXT PRIMARY KEY, batch_id TEXT, remote_task_id TEXT, provider TEXT NOT NULL,
            file_name TEXT NOT NULL, stored_path TEXT, size INTEGER NOT NULL DEFAULT 0,
            data_id TEXT, model_version TEXT, state TEXT NOT NULL, full_zip_url TEXT,
            markdown_url TEXT, err_msg TEXT, extracted_pages INTEGER, total_pages INTEGER,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        """
    )
    connection.commit()
    connection.close()

    db = Database(path)
    db.init()
    db.insert_task({"id": "x", "provider": "standard", "file_name": "a.pdf"})
    assert db.get_task("x")["group_id"] is None
    assert db.tasks_by_group("missing") == []
    db.close()
