"""Single, reusable PDFium process for lightweight reads on Windows and macOS."""
from __future__ import annotations

import base64
import io
import json
import sys
from pathlib import Path

from windows_pdf_reader import CROPS, RED_CHANNEL_MODES, pdfium, split_pages, text_lines


def crop_png(page, mode: str, detail: bool) -> str:
    # PDFium crops after rotation. Render only the requested rectangle, never
    # allocate a full drawing bitmap or a rotated copy of the full drawing.
    width, height = page.get_size()
    rotation = 0
    if height > width and mode != "vision-notice":
        rotation = 90 if mode == "vision-right" else 270
        width, height = height, width
    x, y, w, h = CROPS[mode]
    margins = (width*x, height*y, width*(1-x-w), height*(1-y-h))
    # Same detail as the original reader, with a larger second pass for fine print.
    scale = min(8, (7600 if detail else 6000) / max(width, height),
                (2400 if detail else 1800) / max(width*w, height*h))
    bitmap = page.render(scale=scale, rotation=rotation, crop=margins)
    try:
        image = bitmap.to_pil()
        if mode in RED_CHANNEL_MODES:
            image = image.getchannel("R")
        while True:
            data = io.BytesIO()
            image.save(data, format="PNG", compress_level=2)
            if data.tell() <= 4 * 1024 * 1024:
                return base64.b64encode(data.getvalue()).decode("ascii")
            image = image.resize((max(1, image.width*3//4), max(1, image.height*3//4)))
    finally:
        bitmap.close()


def handle(action, path, *args):
    with pdfium.PdfDocument(Path(path)) as document:
        if action == "count":
            return [len(document)]
        if action == "split":
            return [split_pages(document, Path(args[0]))]
        if len(document) != 1:
            raise ValueError("需要单页 PDF")
        page = document[0]
        if action == "text":
            width, height = page.get_size()
            return [height > width, text_lines(page, max_rects=1000)]
        if action == "crops":
            modes, detail = args
            return [crop_png(page, mode, detail) for mode in modes]
        raise ValueError("未知的读取操作")


if __name__ == "__main__":
    for line in sys.stdin:
        try:
            result = {"status": 0, "lines": handle(*json.loads(line))}
        except Exception:
            # Allow the caller to retry using the platform's standard reader.
            result = {"status": 2}
        print(json.dumps(result), flush=True)
        del result
