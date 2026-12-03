from __future__ import annotations

from pathlib import Path

# Formats accepted by the precise/standard API (v4 file-urls/batch).
# HTML is accepted but must be submitted with model_version="MinerU-HTML".
STANDARD_EXTENSIONS: dict[str, str] = {
    "pdf": "PDF",
    "doc": "Word 97-2003",
    "docx": "Word",
    "ppt": "PowerPoint 97-2003",
    "pptx": "PowerPoint",
    "png": "Image",
    "jpg": "Image",
    "jpeg": "Image",
    "jp2": "Image",
    "webp": "Image",
    "gif": "Image",
    "bmp": "Image",
    "html": "HTML (MinerU-HTML)",
}

# Formats accepted by the token-free Agent API (10MB / 20 pages, single file).
AGENT_EXTENSIONS: dict[str, str] = {
    "pdf": "PDF",
    "doc": "Word 97-2003",
    "docx": "Word",
    "ppt": "PowerPoint 97-2003",
    "pptx": "PowerPoint",
    "xls": "Excel 97-2003",
    "xlsx": "Excel",
    "png": "Image",
    "jpg": "Image",
    "jpeg": "Image",
    "jp2": "Image",
    "webp": "Image",
    "gif": "Image",
    "bmp": "Image",
}

EXTRA_FORMATS = {"docx", "html", "latex"}


def extension_of(filename: str) -> str:
    return Path(filename).suffix.lower().lstrip(".")


def is_allowed(provider: str, extension: str) -> bool:
    table = AGENT_EXTENSIONS if provider == "agent" else STANDARD_EXTENSIONS
    return extension in table


def describe(provider: str) -> dict[str, str]:
    table = AGENT_EXTENSIONS if provider == "agent" else STANDARD_EXTENSIONS
    return dict(sorted(table.items()))
