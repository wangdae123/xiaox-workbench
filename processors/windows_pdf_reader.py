"""PDFium and local Chinese OCR implementation of the title-block reader protocol."""
from __future__ import annotations

import json
import sys
from contextlib import redirect_stdout
from functools import lru_cache
from math import ceil, floor
from pathlib import Path

import pypdfium2 as pdfium
from PIL import Image, ImageEnhance, ImageOps


# Fractions of the visible page measured from the bottom left, as in the Mac reader.
CROPS = {
    "sheet-column": (0.918, 0.008, 0.08, 0.24),
    "vision-column": (0.918, 0.008, 0.08, 0.24),
    "catalog-header": (0.026, 0.63, 0.90, 0.365),
    "vision-title": (0.76, 0.028, 0.228, 0.18),
    "vision-corner": (0.69, 0.015, 0.30, 0.28),
    "vision-right": (0.69, 0.015, 0.30, 0.28),
    "vision-heading": (0.18, 0.79, 0.64, 0.19),
    "notice-header": (0.05, 0.70, 0.90, 0.28),
    "vision-notice": (0.05, 0.70, 0.90, 0.28),
    "corner": (0.66, 0, 0.34, 0.28),
    "bottom": (0.20, 0, 0.80, 0.24),
    "heading": (0.16, 0.77, 0.64, 0.23),
    "caption": (0.16, 0.03, 0.64, 0.48),
    "right-detail": (0.70, 0.18, 0.30, 0.60),
    "title-bottom": (0.81, 0, 0.19, 0.24),
    "page": (0, 0, 1, 1),
    "right": (0.68, 0, 0.32, 1),
}
RED_CHANNEL_MODES = {"sheet-column", "vision-column", "catalog-header", "notice-header", "vision-notice"}
PORTRAIT_MODES = {"portrait-right", "vision-right", "vision-notice"}


@lru_cache(maxsize=1)
def ocr_engine():
    from onnxruntime import disable_telemetry_events
    from rapidocr_onnxruntime import RapidOCR

    disable_telemetry_events()
    return RapidOCR(intra_op_num_threads=2, inter_op_num_threads=1)


def text_lines(page, *, max_rects: int | None = None) -> list[dict]:
    if page.get_rotation():
        return []
    left, bottom, right, top = page.get_bbox()
    width, height = right - left, top - bottom
    text = page.get_textpage()
    lines = []
    count = text.count_rects()
    # For dense CAD exports, bounded text extraction per rectangle can be
    # quadratic. Defer the whole field set to vision rather than truncate it.
    if max_rects is not None and count > max_rects:
        return []
    for index in range(count):
        x0, y0, x1, y1 = text.get_rect(index)
        if x1 < left + width * 0.72 and y0 > bottom + height * 0.20:
            continue
        content = text.get_text_bounded(x0, y0, x1, y1).strip()
        if content:
            lines.append({
                "text": content, "x": (x0 - left) / width, "y": (y0 - bottom) / height,
                "width": (x1 - x0) / width, "height": (y1 - y0) / height,
            })
    return lines


def recognize(image: Image.Image) -> list[dict]:
    import numpy as np

    width, height = image.size
    # ONNX Runtime receives the same BGR byte order as OpenCV.
    bgr = np.asarray(image.convert("RGB"))[:, :, ::-1].copy()
    with redirect_stdout(sys.stderr):
        results, _ = ocr_engine()(bgr)
    lines = []
    for points, text, confidence in results or []:
        if not text.strip() or confidence < 0.5:
            continue
        xs, ys = zip(*points)
        lines.append({
            "text": text, "x": min(xs) / width, "y": 1 - max(ys) / height,
            "width": (max(xs) - min(xs)) / width, "height": (max(ys) - min(ys)) / height,
        })
    return lines


class PageReader:
    def __init__(self, page):
        self.page = page
        self.width, self.height = page.get_size()
        self.rendered: dict[int, Image.Image] = {}
        self.rotated: dict[Image.Transpose, Image.Image] = {}

    def image(self, requested: str, mode: str) -> Image.Image:
        limit = 2600 if mode == "page" else 6000
        if limit not in self.rendered:
            bitmap = self.page.render(scale=min(5, limit / max(self.width, self.height)))
            try:
                self.rendered[limit] = bitmap.to_pil().convert("RGB")
            finally:
                bitmap.close()
        full = self.rendered[limit]
        if full.height > full.width and (
            requested in {"portrait-right", "title-region"}
            or mode == "sheet-column" or mode.startswith("vision-") and mode != "vision-notice"
        ):
            rotation = Image.Transpose.ROTATE_270 if requested in {"portrait-right", "vision-right"} else Image.Transpose.ROTATE_90
            if rotation not in self.rotated:
                self.rotated[rotation] = full.transpose(rotation)
            full = self.rotated[rotation]
        x, y, width, height = CROPS[mode]
        image = full.crop((
            floor(x * full.width), floor((1 - y - height) * full.height),
            ceil((x + width) * full.width), ceil((1 - y) * full.height),
        ))
        if mode in RED_CHANNEL_MODES:
            return image.getchannel("R")
        if mode in {"right-detail", "title-bottom"}:
            return ImageEnhance.Contrast(ImageOps.grayscale(image)).enhance(1.6)
        return image

    def run(self, requested: str, output: str | None = None) -> tuple[int, list[dict]]:
        if requested == "text":
            return 0, text_lines(self.page)
        if requested in PORTRAIT_MODES and self.height <= self.width:
            return 4, []
        mode = "corner" if requested in {"portrait-right", "title-region"} else requested
        if mode not in CROPS:
            return 3, []
        image = self.image(requested, mode)
        if output:
            image.save(output, format="PNG")
        if mode == "page" or mode.startswith("vision-"):
            return (0 if output else 3), []
        return 0, recognize(image)


def split_pages(document, destination: Path) -> int:
    count = len(document)
    if count == 1:
        return 1
    # Bit 5 allows copying. Keep the same 5,000-page limit as the Mac reader.
    if count > 5000 or not pdfium.raw.FPDF_GetDocPermissions(document) & 0x10:
        raise pdfium.PdfiumError("无法拆分页数超过限制或禁止复制的 PDF。")
    destination.mkdir(parents=True, exist_ok=True)
    for index in range(count):
        with pdfium.PdfDocument.new() as page:
            page.import_pages(document, [index])
            page.save(destination / f"{index + 1}.pdf")
    return count


def main(mode: str, filename: str, outputs: list[str]) -> int:
    try:
        with pdfium.PdfDocument(Path(filename)) as document:
            count = len(document)
            if not count:
                return 2
            if mode == "split":
                print(split_pages(document, Path(outputs[0])))
                return 0
            if mode == "document" and count > 1:
                print(document[0].get_textpage().get_text_bounded()[:900])
                return 0
            if count != 1 or mode == "document":
                return 2
            reader = PageReader(document[0])
            if mode == "ocr-session":
                for line in sys.stdin:
                    request, _, output = line.rstrip("\r\n").partition("\t")
                    if request:
                        status, lines = reader.run(request, output or None)
                        print(json.dumps({"status": status, "lines": lines}, ensure_ascii=False), flush=True)
                return 0
            if mode == "vision-batch":
                for crop, output in zip(outputs[::2], outputs[1::2], strict=True):
                    reader.run(crop, output)
                return 0
            status, lines = reader.run(mode, outputs[0] if outputs else None)
            if status == 0 and mode != "page" and not mode.startswith("vision-"):
                print(json.dumps(lines, ensure_ascii=False))
            return status
    except (OSError, pdfium.PdfiumError) as error:
        print(error, file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1], sys.argv[2], sys.argv[3:]))
