"""Model-only OCR for drawing lookup. Local operations render tiles and map coordinates."""
from __future__ import annotations

import base64
import io
import json
import math
import sys
from collections import deque

import pypdfium2 as pdfium

from lookup_rules import WINDOW


class ModelUnavailable(RuntimeError):
    """A model outage must never fall back to the native OCR reader."""


def _spans(length):
    # Overlap for long callouts and window IDs crossing the cut line.
    count = max(1, math.ceil((length - 220) / (1600 - 220)))
    step = length / count
    return [(max(0, i * step - 110), min(length, (i + 1) * step + 110)) for i in range(count)]


def _tiles(page):
    w, h = page.get_size()
    scale = min(3, 6200 / max(w, h))
    return [(x / (w*scale), y / (h*scale), (r-x) / (w*scale), (t-y) / (h*scale))
            for y, t in reversed(_spans(h*scale)) for x, r in _spans(w*scale)]


def _render(page, tile, detail):
    x, y, w, h = tile
    width, height = page.get_size()
    crop = (x * width, y * height, max(0, (1-x-w) * width), max(0, (1-y-h) * height))
    scale = min(5 if detail else 3, (2050 if detail else 1600) / max(w*width, h*height))
    bitmap = page.render(scale=scale, crop=crop, grayscale=True)
    try:
        image = bitmap.to_pil()
        if image.getextrema()[0] >= 250:
            return None
        data = io.BytesIO()
        image.save(data, format="PNG", compress_level=3)
        return base64.b64encode(data.getvalue()).decode("ascii")
    finally:
        bitmap.close()


def _label(line, tile):
    """Map a tight 0..1000 top-left text box to the visible PDF's lower-left origin."""
    if not isinstance(line, dict):
        return None
    text, box = line.get("text"), line.get("box")
    if not isinstance(text, str) or not 0 < len(text.strip()) <= 96 or not isinstance(box, list) or len(box) != 4:
        return None
    if any(type(v) not in (int, float) or not 0 <= v <= 1000 for v in box):
        return None
    left, top, right, bottom = box
    if right <= left or bottom <= top or max(right, bottom) <= 1:
        return None
    x, y, w, h = tile
    return {"text": text.strip(), "x": x + left*w/1000, "y": y + (1000-bottom)*h/1000,
            "width": (right-left)*w/1000, "height": (bottom-top)*h/1000}


def _receive(pending):
    try:
        reply = json.loads(sys.stdin.readline())
        if not isinstance(reply, dict) or type(reply.get("requestId")) is not int:
            raise ValueError
        task = pending.pop(reply["requestId"])
    except (OSError, ValueError, KeyError) as exc:
        raise ModelUnavailable("DeepSeek 识图连接中断，请重试。") from exc
    if reply.get("unavailable"):
        raise ModelUnavailable((reply.get("reason") or "DeepSeek 识图服务不可用") + "。请检查登录状态或网络后重试。")
    return task, reply


def _read_page(page, vision, query, report):
    tiles = _tiles(page)
    queue = deque((i, False) for i in range(len(tiles)))
    pending, results, partial = {}, {}, {}
    limit = 4
    issue = ""
    stopped = False
    while queue or pending:
        # Only one renderer touches PDFium. Requests may finish out of order.
        while queue and len(pending) < limit:
            i, retry = queue.popleft()
            image = _render(page, tiles[i], retry)
            if not image:
                results[i] = []
                continue
            vision.requests += 1
            key = vision.requests
            pending[key] = i, retry
            print(json.dumps(dict(query, requestId=key, images=[image], detail=retry)), flush=True)
            del image
        if not pending:
            break
        try:
            (i, retry), reply = _receive(pending)
        except ModelUnavailable as exc:
            if not partial and not any(results.values()):
                raise
            results.update(partial)
            issue = str(exc)
            stopped = True
            break
        lines = reply.get("lines")
        valid = isinstance(lines, list) and len(lines) <= 150
        labels = [_label(item, tiles[i]) for item in lines] if valid else []
        if reply.get("failed") or reply.get("throttled"):
            limit = max(1, limit // 2)
        if not valid or reply.get("failed") or reply.get("complete") is not True or None in labels:
            if not retry:
                if any(labels):
                    partial[i] = [label for label in labels if label]
                queue.append((i, True))
                continue
            issue = "模型未能完整识别部分图块，请复核原图"
            if reply.get("failed") or not valid:
                issue = "模型识图请求失败，请重试或复核原图"
            # Preserve usable first-pass evidence if the retry also failed.
            labels = partial.get(i, []) + labels
        partial.pop(i, None)
        results[i] = [label for label in labels if label]
        report({"tiles": len(tiles), "done": len(results), "requests": vision.requests})
    return {"ocr": [item for i in sorted(results) for item in results[i]], "method": "DeepSeek Flash",
            "modelRead": True, "stopped": stopped, "incomplete": bool(issue), "issue": issue}


def read_pages(path, vision, targets, schedule, codes, progress):
    if vision is None:
        raise ModelUnavailable("图纸查找需要 DeepSeek 模型识图，请从已登录的小X面板发起。")
    query = {"targets": list(dict.fromkeys([*targets, *([WINDOW] if schedule else [])])),
             "schedule": schedule, "codes": sorted(codes) if WINDOW in targets else []}
    pages = []
    with open(path, "rb") as source, pdfium.PdfDocument(source) as document:
        for i, page in enumerate(document, 1):
            try:
                result = _read_page(page, vision, query, lambda info: progress({"page": i, **info}))
            except ModelUnavailable as exc:
                if not pages:
                    raise
                result = {"stopped": True, "incomplete": True, "issue": str(exc)}
            pages.append(result)
            if result.get("stopped"):
                break
    return pages
