from __future__ import annotations

from io import BytesIO

from pypdf import PdfReader, PdfWriter


def page_count(data: bytes) -> int:
    """Return the page count, or 0 when the PDF cannot be parsed."""
    try:
        return len(PdfReader(BytesIO(data)).pages)
    except Exception:
        return 0


def split_pdf(data: bytes, chunk_size: int) -> list[tuple[int, int, bytes]]:
    """Split a PDF into page ranges of at most ``chunk_size`` pages.

    Returns ``(start_page, end_page, bytes)`` tuples with 1-based inclusive pages.
    """
    reader = PdfReader(BytesIO(data))
    total = len(reader.pages)
    parts: list[tuple[int, int, bytes]] = []
    for start in range(0, total, chunk_size):
        end = min(start + chunk_size, total)
        writer = PdfWriter()
        for index in range(start, end):
            writer.add_page(reader.pages[index])
        buffer = BytesIO()
        writer.write(buffer)
        parts.append((start + 1, end, buffer.getvalue()))
    return parts
