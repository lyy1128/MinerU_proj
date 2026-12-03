from __future__ import annotations

import io
import json
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .mineru import MinerUClient
from .utils import extract_markdown


class PartNotReady(Exception):
    pass


@dataclass
class Part:
    task: dict[str, Any]
    markdown: str
    images: dict[str, bytes] = field(default_factory=dict)


def _images_from_zip(archive: bytes) -> dict[str, bytes]:
    images: dict[str, bytes] = {}
    with zipfile.ZipFile(io.BytesIO(archive)) as bundle:
        for item in bundle.infolist():
            if item.is_dir():
                continue
            name = item.filename.replace("\\", "/")
            if "images/" not in name:
                continue
            basename = Path(name).name
            if basename:
                images[basename] = bundle.read(item)
    return images


async def load_part(client: MinerUClient, task: dict[str, Any]) -> Part:
    """Download one finished task's Markdown and images."""
    if task["state"] != "done":
        raise PartNotReady(f"{task['file_name']} is {task['state']}, not done.")

    if task["provider"] == "agent":
        if not task.get("markdown_url"):
            raise PartNotReady(f"{task['file_name']} has no markdown_url.")
        data = await client.download(task["markdown_url"])
        return Part(task=task, markdown=data.decode("utf-8", errors="replace"))

    if not task.get("full_zip_url"):
        raise PartNotReady(f"{task['file_name']} has no full_zip_url.")
    archive = await client.download(task["full_zip_url"])
    markdown = extract_markdown(archive)
    if markdown is None:
        raise PartNotReady(f"full.md missing in {task['file_name']} archive.")
    return Part(
        task=task,
        markdown=markdown.decode("utf-8", errors="replace"),
        images=_images_from_zip(archive),
    )


async def load_parts(client: MinerUClient, tasks: list[dict[str, Any]]) -> list[Part]:
    ordered = sorted(tasks, key=lambda item: (item.get("part") or 0, item["created_at"]))
    return [await load_part(client, task) for task in ordered]


def part_header(task: dict[str, Any]) -> str:
    if task.get("page_start"):
        return f"<!-- {task['file_name']} (pages {task['page_start']}-{task['page_end']}) -->"
    return f"<!-- {task['file_name']} -->"


def merge_markdown(parts: list[Part]) -> str:
    chunks = [f"{part_header(part.task)}\n\n{part.markdown.strip()}" for part in parts]
    return "\n\n---\n\n".join(chunks) + "\n"


def merge_markdown_with_images(parts: list[Part]) -> str:
    """Merge Markdown for a zip, rewriting image links to the bundled names."""
    chunks = []
    for part in parts:
        index = part.task.get("part") or 0
        markdown = re.sub(r"(\./)?images/", f"images/part{index}_", part.markdown.strip())
        chunks.append(f"{part_header(part.task)}\n\n{markdown}")
    return "\n\n---\n\n".join(chunks) + "\n"


def merged_filename(tasks: list[dict[str, Any]]) -> str:
    name = tasks[0]["file_name"] if tasks else "merged"
    cleaned = re.sub(r"_p\d+-\d+(?=\.(pdf|html|docx?|pptx?)$)", "", name, flags=re.IGNORECASE)
    stem = Path(cleaned).stem or "merged"
    return f"{stem}.md"


def build_zip(parts: list[Part], name_hint: str) -> bytes:
    """Build a self-contained archive: merged full.md, images, per-part markdown."""
    buffer = io.BytesIO()
    manifest = {
        "source": name_hint,
        "parts": [],
    }
    used_images: set[str] = set()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("full.md", merge_markdown_with_images(parts))
        for part in parts:
            task = part.task
            index = task.get("part") or 0
            for basename, data in part.images.items():
                target = f"images/part{index}_{basename}"
                if target in used_images:  # extremely unlikely, keep zip valid
                    target = f"images/part{index}_{len(used_images)}_{basename}"
                used_images.add(target)
                archive.writestr(target, data)
            part_name = f"parts/part-{index or 1}"
            if task.get("page_start"):
                part_name += f"-pages-{task['page_start']}-{task['page_end']}"
            archive.writestr(f"{part_name}.md", part.markdown)
            manifest["parts"].append(
                {
                    "part": index,
                    "file_name": task["file_name"],
                    "pages": [task.get("page_start"), task.get("page_end")],
                    "images": len(part.images),
                    "state": task["state"],
                }
            )
        archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
    return buffer.getvalue()
