"""Process a batch prepared by the local 小X workbench."""
from __future__ import annotations

import csv
import json
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from contextlib import ExitStack
from dataclasses import asdict
from pathlib import Path

from diagnostic_events import emit, exception

ROOT = Path(__file__).resolve().parents[1]
PREVIEW_ROWS = 50
PREVIEW_CACHE_VERSION = "v2"


def write_state(job: Path, state: dict) -> None:
    if isinstance(state.get("progress"), dict):
        data = state["progress"]
        emit("progress", **{key: data[key] for key in (
            "index", "total", "completed", "cached", "reviewed", "fallback", "requests", "inflight", "limit", "hits"
        ) if isinstance(data.get(key), int)})
    target = job / "job.json"
    temporary = target.with_suffix(".writing")
    temporary.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    temporary.replace(target)


def preview_csv(path: Path) -> list[dict]:
    with path.open(encoding="utf-8-sig", newline="") as source:
        rows = csv.DictReader(source)
        concerning = []
        first = []
        for row in rows:
            if len(first) < PREVIEW_ROWS:
                first.append(row)
            if len(concerning) < PREVIEW_ROWS and (row.get("状态", "").startswith("待") or row.get("状态") in {"解压失败", "处理失败"}):
                concerning.append(row)
        return concerning or first


def drawing_outputs(job: Path, state: dict, *, read_vision=None, cache_path: Path | None = None) -> dict:
    import processor
    from drawing_vision import DrawingFieldCache, VisionPipe
    from fast_drawings import FastBatch, VisionUnavailable

    paths = processor.drawing_paths(job)
    processor._save_state({"batch_id": state["id"], "project_name": state["project"], "explicit_project_name": True}, paths["state_file"])
    verified_titles_path = job / "verified-titleblocks.json"
    verified_titleblocks = json.loads(verified_titles_path.read_text(encoding="utf-8")) if verified_titles_path.is_file() else None

    fast = None
    with ExitStack() as stack:
        cache = stack.enter_context(DrawingFieldCache(cache_path or ROOT / "03_drawings/state/pdf-fields.sqlite3"))
        if state.get("drawingMode") == "fast":
            fast = stack.enter_context(FastBatch(read_vision, cache,
                lambda progress: write_state(job, {**state, "progress": progress})))
        try:
            result = processor.process_pending_batch(
                job, read_titleblocks=True, automatic=True, read_vision=read_vision, drawing_cache=cache,
                verified_titleblocks=verified_titleblocks, fast_batch=fast,
            )
        except VisionUnavailable as exc:
            return {"status": "paused", "message": str(exc), "fastStats": fast.stats}
    all_failed = result.failed_count and not result.organized_count and not result.removed_count
    status = "failed" if all_failed else "partial" if result.failed_count else "completed"
    outputs = [result.manifest_csv] if all_failed else [*result.output_zips, result.manifest_csv]
    vision = read_vision if isinstance(read_vision, VisionPipe) else None
    return {
        "status": status,
        **({"fastStats": fast.stats} if fast else {}),
        "message": "没有可整理的文件，详情见清单。" if all_failed else "",
        "vision": {
            "connected": vision is not None,
            "requests": vision.requests if vision else 0,
            "unavailable": vision.shared_unavailable if vision else False,
            "reason": vision.unavailable_reason if vision else "",
            "failedPages": vision.failed_pages if vision else 0,
            "failedRequests": vision.failed_requests if vision else 0,
            "failureReason": vision.last_failure_reason if vision else "",
        },
        "artifacts": [path.relative_to(job).as_posix() for path in outputs],
        "reviewRows": preview_csv(result.manifest_csv),
        "counts": {"source": result.input_count, "organized": result.organized_count,
                   "excluded": result.removed_count, "failed": result.failed_count},
    }


def equipment_preview(job: Path) -> dict:
    from equipment_processor import SYSTEM_OPTIONS, prepare_equipment_lists

    preview = prepare_equipment_lists(job)
    (job / "equipment-preview.json").write_text(json.dumps(asdict(preview), ensure_ascii=False), encoding="utf-8")
    counts = {"source": preview.source_count, "rows": len(preview.rows)}
    for label, column in (("quantity", 2), ("date", 3), ("proof", 5), ("certificate", 6)):
        counts[label] = sum(not row[column] for row in preview.rows)
    return {"status": "preview", "rows": preview.rows[:PREVIEW_ROWS], "unknown": preview.unknown,
            "options": SYSTEM_OPTIONS, "notes": preview.review_notes[:PREVIEW_ROWS], "counts": counts}


def equipment_export(job: Path, state: dict, selections: dict[str, str]) -> dict:
    from equipment_processor import EquipmentPreview, export_equipment_lists

    preview = EquipmentPreview(**json.loads((job / "equipment-preview.json").read_text(encoding="utf-8")))
    files = export_equipment_lists(preview, job, state["project"], {int(key): value for key, value in selections.items()})
    rows = [[selections.get(str(index), row[0]), *row[1:]] for index, row in enumerate(preview.rows[:PREVIEW_ROWS], 1)]
    return {"status": "completed", "rows": rows, "artifacts": [path.relative_to(job).as_posix() for path in files]}


def _norm_archive_member(name: str) -> str:
    norm = (name or "").replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    return norm


def source_preview(job: Path, index: int) -> Path:
    import processor
    from processor import _extract_archive_tree, _safe_extract_target, _zip_member_name

    state = json.loads((job / "job.json").read_text(encoding="utf-8"))
    rows = state.get("reviewRows", [])
    if not isinstance(index, int) or not 0 <= index < len(rows):
        raise ValueError("找不到对应的原图。")
    row = rows[index]
    package = row.get("原始压缩包", "")
    name = row.get("原始文件名", "")
    member = _norm_archive_member(row.get("原始路径", ""))
    if not package or Path(package).name != package or not name or Path(name).name != name:
        raise ValueError("无法定位原图。")
    inbox = job / "03_drawings" / "inbox"
    source = inbox / package
    if not source.is_file():
        raise ValueError("原图包已移出当前批次的收件目录。")
    if source.suffix.lower() == ".pdf":
        return source
    if Path(name).suffix.lower() != ".pdf":
        raise ValueError("只有 PDF 支持预览。")

    output = job / "review" / PREVIEW_CACHE_VERSION / f"{index + 1:02d}"
    output.mkdir(parents=True, exist_ok=True)
    target = output / name
    if target.is_file():
        return target
    legacy = job / "review" / f"{index + 1:02d}" / name
    if legacy.is_file() and not legacy.is_symlink():
        legacy.unlink(missing_ok=True)
    with tempfile.TemporaryDirectory(dir=output) as temporary:
        folder = Path(temporary)
        staged = folder / "preview.pdf"
        if source.suffix.lower() == ".zip":
            with zipfile.ZipFile(source) as archive:
                for item in archive.infolist():
                    if not item.is_dir() and _norm_archive_member(_zip_member_name(item)) == member:
                        if item.file_size > processor.MAX_EXPANDED_BYTES:
                            raise RuntimeError("递归解压后的数据量超过100GB安全上限")
                        copied = 0
                        with archive.open(item) as original, staged.open("wb") as writer:
                            while chunk := original.read(1024 * 1024):
                                copied += len(chunk)
                                if copied > processor.MAX_EXPANDED_BYTES:
                                    raise RuntimeError("递归解压后的数据量超过100GB安全上限")
                                writer.write(chunk)
                        break
        if not staged.is_file() and source.suffix.lower() in {".7z", ".rar"}:
            seven_zip = shutil.which("7zz") or shutil.which("7z")
            single_dir = folder / "single"
            if seven_zip and _safe_extract_target(single_dir, member) is not None:
                entries = processor._external_archive_entries(source)
                if entries is None:
                    raise RuntimeError(f"无法在解压前读取压缩包目录：{source.name}")
                target_norm = _norm_archive_member(member)
                matches = [
                    (entry_name, size)
                    for entry_name, size, is_dir in entries
                    if not is_dir and _norm_archive_member(entry_name) == target_norm
                ]
                matched = matches[0] if len(matches) == 1 else None
                if matched is not None:
                    if matched[1] > processor.MAX_EXPANDED_BYTES:
                        raise RuntimeError("递归解压后的数据量超过100GB安全上限")
                    single_dir.mkdir(parents=True, exist_ok=True)
                    completed = None
                    try:
                        completed = subprocess.run(
                            [seven_zip, "x", "-y", "-bd", "-bb0", "-p", "-spd", f"-o{single_dir}", "--", str(source), matched[0]],
                            stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE,
                            timeout=45,
                            check=False,
                        )
                    except (OSError, subprocess.TimeoutExpired):
                        completed = None
                    if completed is not None and completed.returncode == 0:
                        candidate = (single_dir / matched[0]).resolve()
                        if (
                            candidate.is_relative_to(single_dir.resolve())
                            and not candidate.is_symlink()
                            and candidate.is_file()
                        ):
                            if candidate.stat().st_size > processor.MAX_EXPANDED_BYTES:
                                raise RuntimeError("递归解压后的数据量超过100GB安全上限")
                            shutil.copyfile(candidate, staged)
        if not staged.is_file():
            extracted = folder / "extracted"
            _extract_archive_tree(source, extracted)
            original = (extracted / member).resolve()
            if not original.is_relative_to(extracted.resolve()) or not original.is_file():
                raise ValueError("未能从原包找到此图纸。")
            shutil.copyfile(original, staged)
        staged.replace(target)
    return target


def run(job: Path, operation: str, config: dict, *, read_vision=None) -> int:
    state = json.loads((job / "job.json").read_text(encoding="utf-8"))
    try:
        if operation == "export" and state["kind"] == "equipment":
            result = equipment_export(job, state, config.get("systems", {}))
        elif operation == "process" and state["kind"] == "equipment":
            result = equipment_preview(job)
        elif operation == "process" and state["kind"] == "drawings":
            result = drawing_outputs(job, state, read_vision=read_vision)
        elif operation == "process" and state["kind"] == "lookup" and sys.platform == "darwin":
            from drawing_lookup import lookup

            result = lookup(job, state, config, lambda progress: write_state(job, {**state, "progress": progress}),
                            read_vision=read_vision)
        else:
            raise ValueError("无法识别该任务操作。")
    except Exception as exc:
        exception(exc)
        message = str(exc) or type(exc).__name__
        result = {"status": "preview" if operation == "export" else "failed", "message": message}
    write_state(job, {**state, "message": "", **result})
    failed = result["status"] == "failed" or (operation == "export" and result["status"] == "preview")
    vision = result.get("vision", {})
    emit("result", status="failed" if failed else result["status"], outputs=len(result.get("artifacts", [])),
         failedPages=vision.get("failedPages", 0), failedRequests=vision.get("failedRequests", 0),
         **result.get("counts", {}))
    return 0


if __name__ == "__main__":
    batch = Path(sys.argv[1]).resolve(strict=True)
    read_vision = None
    if sys.argv[2] == "process" and os.environ.get("FIRECHECK_VISION_PIPE") == "1":
        from drawing_vision import VisionPipe

        options = json.loads(sys.stdin.readline())
        read_vision = VisionPipe()
    else:
        options = json.load(sys.stdin)
    if sys.argv[2] == "source":
        try:
            if "archive" in options and sys.platform == "darwin":
                from drawing_lookup import preview_match

                pdf = preview_match(batch, options["index"], Path(options["archive"]))
            else:
                pdf = source_preview(batch, options["index"])
            print(json.dumps(str(pdf), ensure_ascii=False))
        except Exception as error:
            raise SystemExit(str(error)) from error
    else:
        raise SystemExit(run(batch, sys.argv[2], options, read_vision=read_vision))
