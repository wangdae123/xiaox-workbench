"""Typed worker events share stderr, separate from the bidirectional vision pipe."""
import json
import os
import sys
from pathlib import Path

_ENABLED = os.environ.get("XIAOX_DIAGNOSTICS") == "1"


def emit(event, **facts):
    if not _ENABLED:
        return
    try:
        print("XIAOX_LOG " + json.dumps({"event": event, **facts}), file=sys.stderr, flush=True)
    except Exception:
        pass  # Logging must not change the result of a batch.


def exception(error):
    if not _ENABLED:
        return
    frames = []
    frame = error.__traceback__
    while frame:
        frames.append(f"{Path(frame.tb_frame.f_code.co_filename).name}:{frame.tb_lineno}")
        frame = frame.tb_next
    emit("exception", type=type(error).__name__, errno=getattr(error, "errno", None), frames=frames[-8:])


def drawing_method(value):
    if "文件名" in value or "原文件" in value:
        return "filename"
    if "Flash" in value:
        return "flash"
    if "文字" in value:
        return "text"
    if "OCR" in value or "截图" in value or "图面识别" in value or "版式识别" in value:
        return "ocr"
    if "核对" in value:
        return "verified"
    return "automatic" if value == "自动编号" else "other"
