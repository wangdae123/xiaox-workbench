"""Bounded, out-of-order vision reads with deterministic, ordered batch output."""
from __future__ import annotations

import json
import re
import sys
import time
from collections import deque
from pathlib import Path

import processor as rules
from drawing_vision import VisionPipe


def _has_source_code(context):
    code = context["filename_code"]
    if context["page_number"]:
        return False
    if rules._sheet_code(code):
        return True
    # Multi-part discipline codes already parsed from structured filenames
    # (e.g. J-D-02, DF-T-SM1) stay filename evidence, never model evidence.
    return bool(rules._discipline_from_code(code) and
                re.fullmatch(r"[A-Za-z0-9]{1,8}(?:-[A-Za-z0-9]{1,8}){2,4}", code))


def _possible_exclusion(record, context, grouped):
    if record.get("method") != rules._FLASH_METHOD:
        return False
    title = record.get("title", "")
    discipline = rules._discipline_from_text(record.get("discipline", "")) or context["source_discipline"]
    # Group flags are only known after every page is read. Ask for a local
    # cross-check if this title could be excluded when a substitute is found.
    # This does not make a deletion decision or set flags in the actual group.
    return bool(rules._delete_reason(
        title, discipline, title, plumbing_has_fire_plan=grouped,
        plumbing_has_fire_system_diagram=grouped, plumbing_has_fire_description=grouped,
        electrical_has_emergency_lighting_plan=grouped, electrical_has_lighting_plan=grouped,
        electrical_has_fire_or_alarm_plan=grouped, hvac_has_smoke_exhaust_plan=grouped,
        plumbing_has_outdoor_fire_plan=grouped,
    ))


class VisionUnavailable(RuntimeError):
    pass


class FastBatch:
    def __init__(self, vision, cache, progress):
        self.vision = vision
        self.cache = cache
        self.progress = progress
        self.reader = None
        self.tasks = deque()
        self.limit = 4
        self.successes = 0
        self.stats = dict(total=0, completed=0, cached=0, reviewed=0, fallback=0, requests=0)
        self.last_report = 0.0

    def __enter__(self):
        return self

    def __exit__(self, *args):
        if self.reader:
            self.reader.__exit__(*args)

    def _pdf(self, action, path, *args):
        if self.reader is None:
            command = [sys.executable, "-B", "-X", "utf8", str(Path(__file__).with_name("fast_pdf.py"))]
            self.reader = rules._TitleblockSession(command).__enter__()
        status, data = self.reader.query(json.dumps([action, str(path), *args]),
                                         timeout=180 if action == "split" else 35)
        if status:
            self.reader.__exit__()
            self.reader = None
            return []
        return data

    def split(self, path, destination):
        # A single-page PDF needs no copy. Keep PDFKit's splitting semantics
        # for Mac booklets and reuse one PDFium process across Windows files.
        windows = sys.platform == "win32"
        counts = self._pdf("split" if windows else "count", path, str(destination))
        if counts and (windows or counts[0] == 1):
            return rules._split_result(counts[0], destination)
        return rules._split_pdf_pages(path, destination)

    def add(self, path, digest, cached, context, *, grouped=False):
        # The processor consumes these records in input order after run().
        target = {}
        self.tasks.append((self._page(target, path, digest, cached, context, grouped), None))
        self.stats["total"] += 1
        return target

    def _report(self, pending, force=False):
        now = time.monotonic()
        if force or now - self.last_report >= 0.4:
            self.progress(dict(self.stats, inflight=pending, limit=self.limit))
            self.last_report = now

    def _page(self, target, path, digest, cached, context, grouped):
        number = context["page_number"]
        if digest and cached.get("method") != "原图图签核对" and not cached.get("discard"):
            cached = self.cache.get(digest, number, fast=True) or cached
        if cached.get("method") in {rules._FILENAME_METHOD, rules._GENERIC_METHOD}:
            cached = {}
        check_catalog = 0 < number <= 3 and not cached.get("catalog_checked")
        if check_catalog and rules._read_pdf_catalog(path):
            local = {"title": "图纸目录", "method": "目录表头OCR", "discard": "图纸目录"}
        elif cached.get("discard") or rules._valid_titleblock_title(cached.get("title", "")):
            local = dict(cached)
            self.stats["cached"] += 1
        else:
            local = {}
        portrait = False
        if not local:
            info = self._pdf("text", path)
            if info:
                portrait, lines = info
                local = rules._titleblock_fields(lines)
                if rules._valid_titleblock_title(local.get("title", "")):
                    local["method"] = "图签文字"
                else:
                    local.pop("title", None)
                if not rules._sheet_code(local.get("code", "")):
                    local.pop("code", None)
        # Ask the standard resolver which fields actually require evidence.
        needed = []

        def collect(_, fields):
            needed.extend(fields)
            return {}

        record = rules._resolve_pdf_fields(path, local, read_vision=collect, **context)
        # An otherwise complete cached sheet with an explicit filename code
        # already has the standard resolver's fallback. Avoid reading it again.
        if (cached and needed == ["code"] and not local.get("code")
                and _has_source_code(context) and not record.get("unresolved_conflict")):
            needed.clear()
        if needed:
            if cached:
                info = self._pdf("text", path)
                portrait = bool(info and info[0])
            record = yield from self._recognize(path, local, needed, context, portrait, bool(cached), grouped)
        if check_catalog:
            record["catalog_checked"] = "1"
        clean = {k: v for k, v in record.items() if k not in rules._EPHEMERAL_RECORD_KEYS}
        if cached and clean == cached:
            record["reused"] = "1"
        elif (digest and clean.get("title") and not any(record.get(k) for k in
              ("unresolved_conflict", "vision_failed", "local_title_alt"))
              and clean.get("method") not in {rules._FILENAME_METHOD, rules._GENERIC_METHOD}):
            self.cache.put(digest, number, clean, fast=True)
        target.update(record)

    def _recognize(self, path, local, needed, context, portrait, cached, grouped):
        if portrait:
            rounds = [("vision-corner", "vision-right"), ("vision-notice", "vision-column"),
                      ("vision-title", "vision-heading")]
        else:
            rounds = [("vision-corner", "vision-title"), ("vision-column", "vision-heading"),
                      ("vision-title", "vision-corner")]
        readings = {}
        remaining = list(needed)
        record = rules._resolve_pdf_fields(path, local, read_vision=None, **context)
        failed = False
        for index, modes in enumerate(rounds):
            if index == 1:
                self.stats["reviewed"] += 1
            images = self._pdf("crops", path, modes, index > 0)
            if not images:
                break
            reply = yield {"fields": remaining, "images": images}
            del images
            failed |= bool(reply.get("failed"))
            values = reply.get("fields")
            if not isinstance(values, dict):
                continue
            for key in rules.validate_vision_readings(remaining, values):
                readings[key] = values[key]
            record = rules._resolve_pdf_fields(path, local, read_vision=lambda *_: readings, **context)
            # The resolver may reject a syntactically valid but conflicting answer.
            if "title" in needed and record.get("method") != rules._FLASH_METHOD:
                readings.pop("title", None)
            if "code" in needed and record.get("code_method") != rules._FLASH_METHOD:
                readings.pop("code", None)
            remaining = [key for key in needed if key not in readings]
            if not remaining or (index and set(remaining) <= {"building"}):
                break
            if index and remaining == ["code"] and _has_source_code(context):
                break

        title = record.get("title", "")
        # A newly proposed exclusion or ambiguous page merits independent local
        # evidence, even when the transcription passed the format checks.
        uncertain = (not title or "title" in remaining or "discipline" in remaining
                     or ("code" in remaining and not _has_source_code(context))
                     or record.get("unresolved_conflict")
                     or _possible_exclusion(record, context, grouped))
        if uncertain and not (cached and "title" not in needed):
            self.stats["fallback"] += 1
            backup = rules._read_pdf_titleblock(path)
            if backup.get("discard") or rules._valid_titleblock_title(backup.get("title", "")):
                local = backup
            else:
                local = {**backup, **local}
            record = rules._resolve_pdf_fields(path, local, read_vision=lambda *_: readings, **context)
        if failed and remaining:
            record["vision_failed"] = "1"
            if isinstance(self.vision, VisionPipe):
                self.vision.failed_pages += 1
        return record

    def _feedback(self, reply):
        if reply.get("unavailable"):
            raise VisionUnavailable((reply.get("reason") or "视觉服务不可用") +
                                    "。已暂停，请恢复连接后重试或改用标准模式。")
        if reply.get("failed") or reply.get("throttled"):
            self.limit = max(2, self.limit // 2)
            self.successes = 0
        else:
            self.successes += 1
            if self.successes >= max(2, self.limit // 2):
                self.limit = min(8, self.limit + 1)
                self.successes = 0

    def run(self):
        # One local renderer, up to eight remote requests. Only the response
        # matching a request ID can resume that page's generator.
        pending = {}
        self._report(0, True)
        while self.tasks or pending:
            while self.tasks and len(pending) < self.limit:
                task, reply = self.tasks.popleft()
                try:
                    request = task.send(reply)
                except StopIteration:
                    self.stats["completed"] += 1
                    self._report(len(pending))
                    continue
                if not isinstance(self.vision, VisionPipe):
                    self._feedback({"unavailable": True})
                self.vision.requests += 1
                key = self.vision.requests
                self.stats["requests"] = key
                pending[key] = task
                print(json.dumps(dict(request, requestId=key)), flush=True)
                request["images"].clear()  # Do not retain screenshots in suspended generators.
                del request
                self._report(len(pending))
            if not pending:
                break
            try:
                reply = json.loads(sys.stdin.readline())
                task = pending.pop(reply["requestId"])
            except (OSError, ValueError, TypeError, KeyError) as exc:
                raise VisionUnavailable("视觉识别通信中断，请重试或改用标准模式。") from exc
            self._feedback(reply)
            if reply.get("failed"):
                self.vision.failed_requests += 1
                self.vision.last_failure_reason = reply.get("reason", "")
            # Retry failures at the back of the queue. Finish other pages
            # promptly to persist their validated fields before a possible outage.
            if reply.get("failed"):
                self.tasks.append((task, reply))
            else:
                self.tasks.appendleft((task, reply))
            self._report(len(pending))
        self._report(0, True)
