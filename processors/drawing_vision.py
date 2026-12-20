"""Local crop transport and reusable PDF field records for the desktop workbench."""
from __future__ import annotations

import base64
import json
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

from pdf_reader import reader_command


class VisionPipe:
    _ALL_MODES = (
        "vision-corner", "vision-title", "vision-notice",
        "vision-column", "vision-right", "vision-heading", "vision-left-title", "vision-right-title",
    )

    def __init__(self):
        self.shared_unavailable = False
        self.unavailable_reason = ""
        self.requests = 0
        self.failed_requests = 0
        self.failed_pages = 0
        self.last_failure_reason = ""
        self.last_call_failed = False

    def _render_crops(self, path: Path, temporary: Path) -> dict[str, Path]:
        outputs = {mode: temporary / f"{mode}.png" for mode in self._ALL_MODES}
        batch_args = [*reader_command(), "vision-batch", str(path)]
        for mode, out in outputs.items():
            batch_args.extend((mode, str(out)))
        try:
            result = subprocess.run(batch_args, capture_output=True, timeout=45, check=False)
            if result.returncode == 0:
                return {mode: out for mode, out in outputs.items() if out.is_file()}
        except (OSError, subprocess.TimeoutExpired):
            return {}
        return {}

    def __call__(self, path: Path, fields: list[str]) -> dict:
        from processor import validate_vision_readings

        self.last_call_failed = False
        if self.shared_unavailable:
            return {}
        fields = list(fields)
        found = {}
        had_failure = False
        with tempfile.TemporaryDirectory(prefix="xiaox-titleblock-") as temporary:
            crops = self._render_crops(path, Path(temporary))
            if not crops:
                return {}
            # Standard bottom-right titleblock + close-up first. On landscape drawings,
            # pair narrow-column + heading in one second pass instead of sending an 8% sliver first.
            portrait = "vision-notice" in crops or "vision-right" in crops
            if portrait and ("vision-left-title" in crops or "vision-right-title" in crops):
                rounds = (
                    ("vision-corner", "vision-left-title"),
                    ("vision-notice", "vision-column"),
                    ("vision-right", "vision-right-title"),
                    ("vision-title", "vision-heading"),
                )
            elif portrait:
                rounds = (
                    ("vision-corner", "vision-title"),
                    ("vision-notice", "vision-column"),
                    ("vision-right", "vision-heading"),
                )
            else:
                rounds = (
                    ("vision-corner", "vision-title"),
                    ("vision-column", "vision-heading"),
                )
            for modes in rounds:
                images = []
                for mode in modes:
                    crop_path = crops.get(mode)
                    if not crop_path or not crop_path.is_file():
                        continue
                    try:
                        if crop_path.stat().st_size <= 4 * 1024 * 1024:
                            images.append(base64.b64encode(crop_path.read_bytes()).decode("ascii"))
                    except OSError:
                        continue
                if not images:
                    continue
                try:
                    self.requests += 1
                    print(json.dumps({"fields": fields, "images": images}), flush=True)
                    reply = json.loads(sys.stdin.readline())
                except (OSError, ValueError):
                    self.shared_unavailable = True
                    self.unavailable_reason = "视觉补读通信中断"
                    self.failed_requests += 1
                    had_failure = True
                    break
                if reply.get("unavailable"):
                    self.shared_unavailable = True
                    self.unavailable_reason = str(reply.get("reason") or "")
                    self.failed_requests += 1
                    had_failure = True
                    break
                if reply.get("failed"):
                    had_failure = True
                    self.failed_requests += 1
                    reason = str(reply.get("reason") or "")
                    if reason:
                        self.last_failure_reason = reason
                values = reply.get("fields")
                if isinstance(values, dict) and values:
                    accepted = validate_vision_readings(fields, values)
                    for key in accepted:
                        found[key] = values[key]
                    fields = [key for key in fields if key not in found]
                    if not fields:
                        break
        if had_failure and fields:
            self.failed_pages += 1
            self.last_call_failed = True
        return found


class DrawingFieldCache:
    # Change this when the crop, evidence validation, or OCR interpretation changes.
    revision = 3
    fast_revision = -1  # Separate namespace. Standard mode never consumes fast-only records.

    def __init__(self, path: Path):
        self.path = path
        self.connection = None

    def __enter__(self):
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.connection = sqlite3.connect(self.path, timeout=2, isolation_level=None)
            self.connection.execute(
                "CREATE TABLE IF NOT EXISTS pdf_fields ("
                "digest TEXT, page INTEGER, revision INTEGER, fields TEXT NOT NULL, "
                "PRIMARY KEY (digest, page, revision))"
            )
        except (OSError, sqlite3.Error):
            self.__exit__()
        return self

    def __exit__(self, *_):
        if self.connection is not None:
            self.connection.close()
            self.connection = None

    def get(self, digest: str, page: int, *, fast=False) -> dict[str, str]:
        if not self.connection:
            return {}
        try:
            row = self.connection.execute(
                "SELECT fields FROM pdf_fields WHERE digest=? AND page=? AND revision=?",
                (digest, page, self.fast_revision if fast else self.revision),
            ).fetchone()
            return json.loads(row[0]) if row else {}
        except (sqlite3.Error, ValueError):
            return {}

    def put(self, digest: str, page: int, fields: dict[str, str], *, fast=False) -> None:
        if not self.connection:
            return
        try:
            self.connection.execute(
                "INSERT INTO pdf_fields VALUES (?, ?, ?, ?) "
                "ON CONFLICT DO UPDATE SET fields=excluded.fields",
                (digest, page, self.fast_revision if fast else self.revision, json.dumps(fields, ensure_ascii=False)),
            )
        except sqlite3.Error:
            pass
