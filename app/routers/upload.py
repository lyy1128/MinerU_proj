from __future__ import annotations

import asyncio
import logging
import shutil
import uuid
from collections import defaultdict
from pathlib import Path
from typing import Any

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile

from ..formats import EXTRA_FORMATS, describe, extension_of, is_allowed
from ..mineru import FileSpec, MinerUError
from ..pdf import page_count, split_pdf
from ..schemas import public_task
from ..utils import safe_filename, unique_names

logger = logging.getLogger("mineru.upload")
router = APIRouter(prefix="/api/v1", tags=["upload"])

MB = 1024 * 1024


@router.post("/files/upload", summary="Upload local files to MinerU for parsing")
async def upload_files(
    request: Request,
    files: list[UploadFile] = File(..., description="Documents to parse"),
    provider: str = Form("auto", description="auto | standard | agent"),
    model_version: str | None = Form(None, description="pipeline | vlm"),
    language: str | None = Form(None),
    is_ocr: bool = Form(False),
    enable_formula: bool = Form(True),
    enable_table: bool = Form(True),
    page_ranges: str | None = Form(None, description='e.g. "1-10" or "2,4-6"'),
    extra_formats: str | None = Form(None, description="comma separated: docx,html,latex"),
) -> dict[str, Any]:
    cfg = request.app.state.settings
    db = request.app.state.db
    client = request.app.state.client
    poller = request.app.state.poller

    if not files:
        raise HTTPException(status_code=400, detail="No files were provided.")
    if len(files) > cfg.max_batch_files:
        raise HTTPException(
            status_code=400,
            detail=f"Too many files: {len(files)} (max {cfg.max_batch_files}).",
        )

    provider = provider.strip().lower()
    if provider == "auto":
        provider = cfg.resolved_mode()
    if provider not in {"standard", "agent"}:
        raise HTTPException(status_code=400, detail="provider must be auto, standard or agent.")
    if provider == "standard" and not cfg.token and not cfg.mock:
        raise HTTPException(
            status_code=400,
            detail="Standard mode requires MINERU_TOKEN. Configure a token or use provider=agent.",
        )

    model = (model_version or cfg.default_model).strip()
    if model not in {"pipeline", "vlm"}:
        raise HTTPException(status_code=400, detail="model_version must be pipeline or vlm.")
    lang = (language or cfg.default_language).strip()

    extras = [item.strip().lower() for item in (extra_formats or "").split(",") if item.strip()]
    unknown = sorted(set(extras) - EXTRA_FORMATS)
    if unknown:
        raise HTTPException(status_code=400, detail=f"Unsupported extra_formats: {unknown}.")
    if extras and provider == "agent":
        raise HTTPException(status_code=400, detail="extra_formats is only supported by the standard provider.")

    if provider == "agent" and page_ranges and "," in page_ranges:
        raise HTTPException(
            status_code=400,
            detail="Agent mode page_range only supports a single range like 1-10 or a single page.",
        )

    # ---- validate ------------------------------------------------------
    try:
        raw_names = [safe_filename(upload.filename or "document") for upload in files]
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"Invalid filename: {exc}") from exc
    names = unique_names(raw_names)

    entries: list[dict[str, Any]] = []
    errors: list[str] = []
    for upload, name in zip(files, names):
        extension = extension_of(name)
        if not is_allowed(provider, extension):
            errors.append(f"{name}: .{extension or '?'} is not supported by the {provider} provider")
            continue
        content = await upload.read()
        if not content:
            errors.append(f"{name}: file is empty")
            continue
        limit = cfg.agent_max_mb if provider == "agent" else cfg.upload_max_mb
        if len(content) > limit * MB:
            errors.append(f"{name}: {len(content) / MB:.1f}MB exceeds the {limit}MB limit")
            continue
        entries.append(
            {
                "task_id": uuid.uuid4().hex,
                "name": name,
                "extension": extension,
                "content": content,
                "size": len(content),
                "model": "MinerU-HTML" if extension == "html" else model,
            }
        )

    if errors:
        raise HTTPException(
            status_code=400,
            detail={"errors": errors, "supported": describe(provider)},
        )

    # MinerU caps files at ~200 pages; split long PDFs into page chunks and
    # treat each chunk as an independent task in the same group.
    entries = await _split_large_pdfs(entries, cfg, provider, page_ranges)

    # ---- persist locally ----------------------------------------------
    for entry in entries:
        directory = cfg.uploads_dir / entry["task_id"]
        directory.mkdir(parents=True, exist_ok=True)
        entry["stored_path"] = directory / entry["name"]
        await asyncio.to_thread(entry["stored_path"].write_bytes, entry["content"])

    batches: list[str] = []
    try:
        if provider == "standard":
            groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
            for entry in entries:
                groups[entry["model"]].append(entry)

            for group_model, group in groups.items():
                specs = [
                    FileSpec(
                        name=entry["name"],
                        data_id=entry["task_id"],
                        content=entry["content"],
                        is_ocr=is_ocr,
                        page_ranges=page_ranges or None,
                    )
                    for entry in group
                ]
                batch_id, urls = await client.create_batch(
                    specs,
                    model_version=group_model,
                    language=lang,
                    enable_formula=enable_formula,
                    enable_table=enable_table,
                    extra_formats=extras or None,
                )
                batches.append(batch_id)
                for entry, spec, url in zip(group, specs, urls):
                    task = db.insert_task(
                        {
                            "id": entry["task_id"],
                            "batch_id": batch_id,
                            "provider": "standard",
                            "file_name": entry["name"],
                            "stored_path": str(entry["stored_path"]),
                            "size": entry["size"],
                            "data_id": entry["task_id"],
                            "model_version": group_model,
                            "state": "uploading",
                            "group_id": entry.get("group_id"),
                            "part": entry.get("part"),
                            "parts_total": entry.get("parts_total"),
                            "page_start": entry.get("page_start"),
                            "page_end": entry.get("page_end"),
                        }
                    )
                    try:
                        await client.put(url, spec)
                    except MinerUError as exc:
                        db.update_task(task["id"], state="failed", err_msg=f"upload failed: {exc.message}")
                    else:
                        db.update_task(task["id"], state="submitted")
        else:
            for entry in entries:
                spec = FileSpec(
                    name=entry["name"],
                    data_id=entry["task_id"],
                    content=entry["content"],
                    is_ocr=is_ocr,
                    page_ranges=page_ranges or None,
                )
                try:
                    remote_id, url = await client.agent_create(
                        spec,
                        language=lang,
                        enable_formula=enable_formula,
                        enable_table=enable_table,
                        page_range=page_ranges or None,
                    )
                except MinerUError as exc:
                    db.insert_task(
                        {
                            "id": entry["task_id"],
                            "provider": "agent",
                            "file_name": entry["name"],
                            "stored_path": str(entry["stored_path"]),
                            "size": entry["size"],
                            "data_id": entry["task_id"],
                            "state": "failed",
                            "err_msg": exc.message,
                        }
                    )
                    continue

                task = db.insert_task(
                    {
                        "id": entry["task_id"],
                        "remote_task_id": remote_id,
                        "provider": "agent",
                        "file_name": entry["name"],
                        "stored_path": str(entry["stored_path"]),
                        "size": entry["size"],
                        "data_id": entry["task_id"],
                        "state": "uploading",
                    }
                )
                try:
                    await client.put(url, spec)
                except MinerUError as exc:
                    db.update_task(task["id"], state="failed", err_msg=f"upload failed: {exc.message}")
                else:
                    db.update_task(task["id"], state="submitted")
    except MinerUError as exc:
        # Clean up files that never reached MinerU.
        for entry in entries:
            if db.get_task(entry["task_id"]) is None:
                shutil.rmtree(Path(entry["stored_path"]).parent, ignore_errors=True)
        raise HTTPException(
            status_code=502,
            detail=f"MinerU rejected the upload: {exc.message} (code={exc.code})",
        ) from exc
    finally:
        for upload in files:
            await upload.close()

    poller.trigger()

    tasks = [db.get_task(entry["task_id"]) for entry in entries]
    return {
        "provider": provider,
        "batches": batches,
        "tasks": [public_task(task) for task in tasks if task is not None],
    }


async def _split_large_pdfs(
    entries: list[dict[str, Any]],
    cfg: Any,
    provider: str,
    page_ranges: str | None,
) -> list[dict[str, Any]]:
    """Split PDFs above ``cfg.split_pages`` into multiple tasks of one group."""
    if provider != "standard" or not cfg.auto_split_pdf or page_ranges:
        return entries

    expanded: list[dict[str, Any]] = []
    for entry in entries:
        if entry["extension"] != "pdf":
            expanded.append(entry)
            continue
        pages = await asyncio.to_thread(page_count, entry["content"])
        if pages <= cfg.split_pages:
            expanded.append(entry)
            continue
        try:
            parts = await asyncio.to_thread(split_pdf, entry["content"], cfg.split_pages)
        except Exception as exc:  # broken/encrypted PDF: let MinerU report it
            logger.warning("could not split %s: %s", entry["name"], exc)
            expanded.append(entry)
            continue

        group_id = uuid.uuid4().hex
        stem = Path(entry["name"]).stem
        logger.info("splitting %s (%s pages) into %s parts", entry["name"], pages, len(parts))
        for index, (start, end, chunk) in enumerate(parts, start=1):
            expanded.append(
                {
                    **entry,
                    "task_id": uuid.uuid4().hex,
                    "name": f"{stem}_p{start}-{end}.pdf",
                    "content": chunk,
                    "size": len(chunk),
                    "group_id": group_id,
                    "part": index,
                    "parts_total": len(parts),
                    "page_start": start,
                    "page_end": end,
                }
            )
    return expanded
