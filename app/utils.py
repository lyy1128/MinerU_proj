from __future__ import annotations

import re
import zipfile
from io import BytesIO
from pathlib import Path
from urllib.parse import quote


def safe_filename(raw: str) -> str:
    """Strip directories and control characters from a client-supplied filename."""
    name = Path(raw.replace("\\", "/")).name.strip()
    name = re.sub(r"[\x00-\x1f\x7f]", "", name)
    name = name.strip(" .")
    if not name:
        raise ValueError("empty filename")
    return name[:180]


def unique_names(names: list[str]) -> list[str]:
    """Make filenames unique (case-insensitively) inside a single request."""
    seen: dict[str, int] = {}
    result: list[str] = []
    for name in names:
        key = name.lower()
        if key not in seen:
            seen[key] = 1
            result.append(name)
            continue
        seen[key] += 1
        path = Path(name)
        candidate = f"{path.stem}_{seen[key]}{path.suffix}"
        while candidate.lower() in seen:
            seen[key] += 1
            candidate = f"{path.stem}_{seen[key]}{path.suffix}"
        seen[candidate.lower()] = 1
        result.append(candidate)
    return result


def extract_markdown(archive: bytes) -> bytes | None:
    """Return full.md (or the first .md file) from a MinerU result zip."""
    with zipfile.ZipFile(BytesIO(archive)) as bundle:
        entries = [item for item in bundle.infolist() if not item.is_dir()]
        exact = [item for item in entries if Path(item.filename).name == "full.md"]
        markdown = exact or [item for item in entries if item.filename.lower().endswith(".md")]
        if not markdown:
            return None
        return bundle.read(markdown[0])


def markdown_filename(file_name: str) -> str:
    return f"{Path(file_name).stem or 'result'}.md"


def zip_filename(file_name: str) -> str:
    return f"{Path(file_name).stem or 'result'}.zip"


def content_disposition(filename: str, inline: bool = False) -> str:
    """Build an RFC 5987 Content-Disposition header that supports CJK filenames."""
    disposition = "inline" if inline else "attachment"
    fallback = re.sub(r"[^\x20-\x7e]", "_", filename).replace('"', "")
    return f"{disposition}; filename=\"{fallback}\"; filename*=UTF-8''{quote(filename)}"
