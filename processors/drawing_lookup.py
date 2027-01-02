"""Find labelled equipment and locations in the PDFs of a finished drawing batch."""
from __future__ import annotations

import csv
import filecmp
import json
import re
import shutil
import tempfile
import unicodedata
import zipfile
from collections import defaultdict
from contextlib import ExitStack
from pathlib import Path

from lookup_vision import ModelUnavailable, read_pages

from drawing_geometry import plan_geometry
from lookup_rules import (FIRE_LIFT, GENERATOR, PATTERNS, ROOF_LEVEL, VALVE, WINDOW, WindowIndex, combine_plans,
                          consolidate, is_note, is_plan, is_schedule, is_window_table, lookup_terms, normalize, plan_groups,
                          sheet_terms, top_floors, window_match)


def member_key(name: str) -> str:
    return unicodedata.normalize("NFC", name.replace("\\", "/"))


def title(row: dict) -> str:
    return row.get("整理图名") or row.get("图签图名") or row.get("输出文件名") or ""


def code(row: dict) -> str:
    return row.get("整理图号") or row.get("图签图号") or ""


def floor_label(name: str) -> str:
    number = r"(?:地下|地上|负|第|[Bb-])?[0-9一二三四五六七八九十百]+"
    floor = rf"{number}(?:(?:层|[Ff])?[至到~～—、-]{number})*(?:层|[Ff])"
    name = re.sub(r"\s", "", name)
    return "、".join(dict.fromkeys(re.findall(rf"首层|{ROOF_LEVEL}|{floor}", name)))


def selected_rows(manifest: Path, scope: list[str], terms: list[str]) -> list[tuple[dict, bool, list[str]]]:
    filters = [normalize(value) for value in scope]
    with manifest.open(encoding="utf-8-sig", newline="") as source:
        rows = csv.DictReader(source)
        if not {"状态", "输出相对路径"}.issubset(rows.fieldnames or []):
            raise ValueError("图纸整理清单缺少状态或输出相对路径。")
        sheets = []
        for row in rows:
            if row.get("状态") != "已整理":
                continue
            sheet = {"building": row.get("判断单体") or "", "discipline": row.get("判断专业") or "",
                     "title": title(row), "code": code(row), "floor": floor_label(title(row)),
                     "member": member_key(row["输出相对路径"] or ""), "originalPage": row.get("原PDF页码") or ""}
            fields = [sheet[k] for k in ("building", "discipline", "title", "code", "member")]
            selected = not filters or any(key in normalize(field) for field in fields for key in filters)
            sheets.append((sheet, selected))
    buildings = {sheet["building"] for sheet, selected in sheets if selected}
    highest = top_floors(sheet for sheet, _ in sheets) if FIRE_LIFT in terms else {}
    schedules, plans = [], []
    for sheet, selected in sheets:
        # A floor filter must not hide the schedule used to decide if its windows matter.
        schedule = WINDOW in terms and is_schedule(sheet) and sheet["building"] in buildings
        targets = sheet_terms(sheet, terms, highest.get(sheet["building"])) if selected else []
        # Each pass has its own OCR instructions. Finish all schedules first so
        # their window IDs can guide the plan pass, even on the very same PDF.
        if schedule:
            schedules.append((sheet.copy(), True, []))
        if targets:
            plans.append((sheet, False, targets))
    return schedules + plans


def overlaps(a: dict, b: dict) -> bool:
    for axis, size in (("x", "width"), ("y", "height")):
        shared = min(a[axis] + a[size], b[axis] + b[size]) - max(a[axis], b[axis])
        if shared < min(a[size], b[size]) * 0.5:
            return False
    return True


def lift_ocr(text):
    # OCR sometimes reads the 梯 in 电梯 as 棉 or 様. The fire-lift
    # matcher still requires both a fire designation and a machine room.
    return re.sub(r"电[棉様]", "电梯", text)


def joined_labels(lines: list[dict], *, ocr=False):
    """Room names sometimes wrap across two centered lines in small spaces."""
    parts = [(normalize(item["text"]), item) for item in lines]
    if ocr:
        parts = [(lift_ocr(name), item) for name, item in parts]
    endings = [(name, item) for name, item in parts if name in {
        "泵房", "水泵房", "机房", "电梯机房", "发电机房", "机组房", "房", "风机房", "送风机房", "灭火系统", "防火窗", "灭火装置",
    } or re.fullmatch(r"(?:报警)?阀组?[间室房]?|间|组", name) or (ocr and name == "报警周")]
    for name, top in parts:
        valve = re.fullmatch(r"(?:湿式|干式|雨淋|预作用)(?:报警阀?)?|报警阀?", name)
        if name not in {"消防", "消防水", "排烟", "排烟风", "送风", "补风", "正压", "加压", "加压送风", "正压送风",
                        "柴油", "柴油发电", "发电", "柴发", "柴油发电机", "发电机", "柴油发电机组",
                        "消防电梯", "消防梯", "消梯", "消防员电梯", "气体", "七氟丙烷", "甲级", "乙级", "丙级"} and not valve:
            continue
        for suffix, bottom in endings:
            combined = name + suffix
            if suffix in ("房", "机组房", "发电机房") and not re.fullmatch(PATTERNS[GENERATOR], combined):
                continue
            # Require the aligned wet-system label before correcting OCR's 周/阀 confusion.
            if ocr and combined == "湿式报警周":
                combined = "湿式报警阀"
            if valve and not re.fullmatch(PATTERNS[VALVE], combined):
                continue
            if not valve and ("阀" in suffix or suffix in ("间", "组", "报警周")):
                continue
            h = max(top["height"], bottom["height"])
            gap = top["y"] - bottom["y"] - bottom["height"]
            dx = abs(top["x"] + top["width"] / 2 - bottom["x"] - bottom["width"] / 2)
            if not (-.15 * h <= gap < 1.1 * h and dx < .35 * max(top["width"], bottom["width"])):
                continue
            x = min(top["x"], bottom["x"])
            yield {"text": combined, "x": x, "y": bottom["y"],
                   "width": max(top["x"] + top["width"], bottom["x"] + bottom["width"]) - x,
                   "height": top["height"] + gap + bottom["height"]}


def page_hits(page: dict, terms: list[str], drawing_title: str = "", window_codes=()) -> list[dict]:
    # Overlapping model crops can contain the same annotation.
    reference_only = not is_plan(normalize(drawing_title)) and re.search(
        r"说明|图例|系统图|原理图|门窗表|材料表|设备表|专篇|计算书|详图|大样", drawing_title)
    found = defaultdict(list)
    result = []
    needles = {term: re.compile(PATTERNS.get(term, re.escape(normalize(term)))) for term in terms}
    for source, label in (("text", "文字层"), ("ocr", "OCR")):
        lines = page.get(source, [])
        joined = list(joined_labels(lines, ocr=source == "ocr"))
        pressure = [part for part in joined if re.search(PATTERNS["加压送风机房"], part["text"])]
        for line in [*joined, *lines]:
            evidence = line["text"].strip()
            text = normalize(evidence)
            for term, pattern in needles.items():
                candidate = re.sub(r"[()、/]", "", text) if term.endswith("机房") else text
                if term == FIRE_LIFT and source == "ocr":
                    candidate = lift_ocr(candidate)
                if term == GENERATOR and re.search(
                        r"控制室|烟井|风井|烟道|风管|储油|油箱|油泵|排烟口|进风口|排风口|送风口|配电|详见|通往|排水|送至|引自|上方|下方|[房室间]门|[房室间]内|[房室间]外", candidate):
                    continue
                if term == VALVE:
                    if source == "ocr":
                        candidate = candidate.replace("湿式报警周", "湿式报警阀")
                    if re.search(r"接自|接至|引自|通往|无.{0,4}报警阀|压力开关|信号反馈|阀前|阀后|报警阀的|报警阀应", candidate):
                        continue
                match = pattern.search(candidate)
                if not match and not (term == WINDOW and window_match(text, window_codes)):
                    continue
                if term == "送风机房" and any(overlaps(line, part) for part in pressure):
                    continue
                if any(overlaps(line, other) for other in found[term]):
                    continue
                hint = "说明或图表" if reference_only or is_note(text) else "图面标注"
                found[term].append(line)
                result.append({"term": term, "evidence": evidence,
                               "method": page.get("method", label), "hint": hint, "box": [line[k] for k in ("x", "y", "width", "height")]})
    return result


def _load_sheet(detail, members, pdf, vision, targets, schedule, codes, progress):
    name = detail["member"]
    if not name.lower().endswith(".pdf"):
        raise ValueError("非 PDF，未读取")
    if len(members[name]) != 1:
        raise ValueError("压缩包内未找到该图或有重名")
    archive, item = members[name][0]
    detail["archive"] = Path(archive.filename).name
    if item.file_size > 1024**3:
        raise ValueError("单张 PDF 大于 1 GB，未读取")
    with archive.open(item) as source, pdf.open("wb") as output:
        shutil.copyfileobj(source, output)
    return read_pages(pdf, vision, targets, schedule, codes, progress)


def lookup(job: Path, state: dict, config: dict, progress, *, read_vision=None) -> dict:
    from lookup_report import write_bundle
    from room_geometry import room_layout

    terms = lookup_terms(state["terms"])
    rows = selected_rows(Path(config["manifest"]), state["scope"], terms)
    if not rows:
        raise ValueError("没有已整理且符合查找条件的图纸，请检查专业、图名和范围。")
    observations, issues = [], []
    scanned = set()
    schedules = defaultdict(WindowIndex)
    considered = set()
    with ExitStack() as stack:
        members = defaultdict(list)
        for path in config["archives"]:
            archive = stack.enter_context(zipfile.ZipFile(path))
            for item in archive.infolist():
                if not item.is_dir():
                    members[member_key(item.filename)].append((archive, item))
        scratch = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="xiaox-lookup-")))
        for index, (detail, schedule, targets) in enumerate(rows, 1):
            gate = schedules[detail["building"]]
            table = schedule and is_window_table(detail)
            if not schedule and WINDOW in targets and gate.excluded:
                targets = [target for target in targets if target != WINDOW]
                if not targets:
                    continue
            considered.add(detail["member"])
            step = {"index": index, "total": len(rows), "title": detail["title"], "hits": len(observations)}
            progress(step)
            pdf = scratch / f"sheet-{index}.pdf"
            try:
                pages = _load_sheet(detail, members, pdf, read_vision, targets, schedule, gate.codes,
                                    lambda info: progress({**step, **info}))
            except ModelUnavailable as exc:
                if not scanned:
                    raise
                issues.append({**detail, "issue": f"{exc} 本图及后续图纸未读取。"})
                break
            except (OSError, RuntimeError, ValueError, zipfile.BadZipFile) as exc:
                if table:
                    gate.read({}, table=True, incomplete=True)
                issue = str(exc) if type(exc) is ValueError else "图面读取失败，请查看原图"
                issues.append({**detail, "issue": issue})
                continue
            for page_number, page in enumerate(pages, 1):
                entry = {**detail, "page": page_number}
                issue = ""
                if page.get("incomplete"):
                    issue = page.get("issue") or "图面识别不完整，请查看原图"
                elif not page.get("modelRead") and not page.get("ocr") and not page.get("text"):
                    issue = "未读到文字，请查看原图"
                if schedule:
                    gate.read(page, table, bool(issue))
                candidates = page_hits(page, targets, detail["title"], gate.codes) if targets else []
                if candidates:
                    plan = plan_geometry(pdf, page_number, page)
                    needs_walls = any(c["term"] != WINDOW and c["hint"] != "说明或图表" for c in candidates)
                    layout = room_layout(pdf, page_number) if needs_walls else None
                    matches = consolidate(candidates, page, entry, plan, layout)
                    observations.extend(({**entry, **match}, pdf) for match in matches)
                    del layout
                scanned.add((detail["member"], page_number))
                if issue:
                    if page.get("stopped"):
                        issue += " 本页未读完，后续页面和图纸未读取。"
                    issues.append({**entry, "issue": issue})
            if pages and pages[-1].get("stopped"):
                break
            if not observations or observations[-1][1] != pdf:
                pdf.unlink(missing_ok=True)
        if not scanned:
            raise ValueError("没有可读取的 PDF。" + issues[0]["issue"])
        directory = job / "04_drawing_lookup" / "output"
        directory.mkdir(parents=True, exist_ok=True)
        filename = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", state["project"])
        bundle = directory / f"{filename}_消防设备与特殊部位标框图纸.zip"
        groups = plan_groups(combine_plans(observations))
        hits, plans = write_bundle(bundle, groups, issues)
    return {"status": "partial" if issues or state.get("sourcePartial") else "completed", "progress": None,
            "terms": terms, "issues": issues,
            "counts": {"sheets": len(considered), "pages": len(scanned), "hits": len(hits), "plans": plans,
                       "estimated": sum(bool(hit.get("estimated")) for hit in hits), "unchecked": len(issues)},
            "matches": hits[:50], "artifacts": [bundle.relative_to(job).as_posix()] if plans else []}


def preview_match(job: Path, index: int, archive: Path) -> Path:
    state = json.loads((job / "job.json").read_text(encoding="utf-8"))
    matches = state.get("matches", [])
    if state["kind"] != "lookup" or type(index) is not int or not 0 <= index < len(matches):
        raise ValueError("找不到对应的查找结果。")
    match = matches[index]
    if archive.name != match["archive"] or not match["member"].lower().endswith(".pdf"):
        raise ValueError("无法验证来源图纸。")
    folder = job / "review"
    folder.mkdir(exist_ok=True)
    if folder.resolve() != folder:
        raise ValueError("无法验证预览目录。")
    output = folder / f"图面线索_{index + 1:02d}.pdf"
    with zipfile.ZipFile(archive) as source, tempfile.TemporaryDirectory(dir=folder) as temporary:
        items = [item for item in source.infolist() if member_key(item.filename) == match["member"]]
        if len(items) != 1 or items[0].file_size > 1024**3:
            raise ValueError("整理结果已变动，无法定位这张图。")
        staged = Path(temporary) / "page.pdf"
        with source.open(items[0]) as original, staged.open("wb") as target:
            shutil.copyfileobj(original, target)
        try:
            staged.replace(output)
        except PermissionError:
            # A Windows PDF viewer can keep the previous preview open without
            # allowing replacement. Reuse it only if the contents still match.
            if output.is_symlink() or not output.is_file() or not filecmp.cmp(staged, output, shallow=False):
                raise
    return output
