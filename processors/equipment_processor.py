from __future__ import annotations

import csv
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from time import monotonic
from typing import Any
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile

import xlrd
from openpyxl import load_workbook

from diagnostic_events import emit


WORKSPACE = Path(__file__).resolve().parents[1]
TEMPLATE = WORKSPACE / "02_equipment_lists" / "templates" / "设备清单模版.xls"
TOOL_ROOT = Path(__file__).resolve().parent / "poi"
MAX_TEMPLATE_ROWS = 1022
WORD_EXTS = {".doc", ".docx"}
EQUIPMENT_EXTS = {".xls", ".xlsx", ".csv"} | WORD_EXTS
_FIRE_INSPECTION_TABLE_TITLE = "涉及消防的建筑材料、构配件和设备的进场试验报告汇总表"
_FIRE_INSPECTION_TABLE_COLUMNS = (
    "序号", "材料/构配件/设备名称", "规格（型号）", "生产厂家及生产日期/批号", "使用数量",
    "工程使用部位", "见证单位及见证人", "检验机构名称", "检验报告编号",
)

SYSTEM_OPTIONS = (
    "消火栓系统",
    "自动喷水灭火系统",
    "雨淋、水幕及水喷雾灭火系统",
    "气体灭火系统",
    "泡沫灭火系统",
    "固定消防炮灭火系统",
    "干粉灭火系统",
    "火灾自动报警系统",
    "防烟和排烟设施",
    "防火门、窗和防火卷帘",
    "消防电源及其配电",
    "消防应急照明和疏散指示系统",
    "灭火器",
)

SYSTEM_KEYWORDS = (
    ("灭火器", ("灭火器", "悬挂式灭火器", "手提式干粉灭火器", "干粉灭火器")),
    ("火灾自动报警系统", ("消火栓按钮", "消火栓报警按钮", "防火门监控器", "防火门监控主机", "防火门监控系统", "火灾报警", "报警控制器", "烟感", "感烟", "温感", "感温", "手报", "消报", "声光", "模块", "火灾显示盘", "多线盘", "总线盘")),
    ("消防应急照明和疏散指示系统", ("应急照明", "疏散指示", "安全出口", "标志灯", "集中电源", "应急照明控制器")),
    ("消防电源及其配电", ("消防电源", "消防配电", "双电源", "配电箱", "配电柜", "控制柜", "消防泵控制柜", "消防泵控制箱", "风机控制箱", "EPS")),
    ("雨淋、水幕及水喷雾灭火系统", ("雨淋", "水幕", "水喷雾", "雨淋阀", "水幕喷头")),
    ("气体灭火系统", ("七氟丙烷", "气体灭火", "IG541", "IG100", "灭火剂瓶组", "选择阀", "气体喷头")),
    ("固定消防炮灭火系统", ("消防炮", "水炮", "泡沫炮", "固定炮")),
    ("泡沫灭火系统", ("泡沫", "泡沫罐", "泡沫比例", "泡沫枪", "泡沫栓", "泡沫喷头")),
    ("干粉灭火系统", ("干粉灭火系统", "干粉灭火装置", "干粉炮", "干粉罐")),
    ("自动喷水灭火系统", ("喷头", "喷淋", "湿式报警阀", "水流指示器", "信号蝶阀", "末端试水", "压力开关")),
    ("消火栓系统", ("消火栓", "消防栓", "消防水带", "水枪", "消防接口", "水带接口", "消火栓接口", "消火栓箱", "消防栓箱", "消防软管卷盘")),
    ("防烟和排烟设施", ("排烟", "送风", "补风", "防烟", "风机", "风口", "排烟阀", "送风阀", "防火阀", "排烟窗", "挡烟垂壁")),
    ("防火门、窗和防火卷帘", ("防火门", "防火窗", "防火卷帘", "闭门器", "顺序器")),
)

HEADER_ALIASES = {
    "system": ("系统名称", "所属系统", "类别", "专业", "产品类别", "系统", "使用部位"),
    "name": (
        "设备名称",
        "产品名称",
        "名称",
        "材料名称",
        "消防产品名称",
        "设备材料名称",
        "名称及规格",
        "材料名称及规格",
        "设备名称及规格",
    ),
    "quantity": (
        "数量",
        "数 量",
        "数量(台)",
        "数量（台）",
        "工程量",
        "供货数量",
        "设备数量",
        "产品数量",
        "材料数量",
        "数量单位",
        "数量/单位",
    ),
    "date": ("出厂日期", "生产日期", "制造日期", "出厂时间", "生产时间"),
    "certificate": ("合格证", "出厂合格证", "合格证编号", "产品合格证"),
    "model": ("产品型号", "规格型号", "型号", "规格", "型号规格"),
    "maker": (
        "生产厂家",
        "厂家",
        "制造商",
        "生产单位",
        "生产企业",
        "来源和产地/用途",
        "来源和产地",
        "来源产地",
    ),
    "proof": (
        "型式检验报告编号",
        "型式检验报告",
        "检验报告",
        "产品认证证书编号",
        "产品认证证书",
        "认证证书编号",
        "检验报告编号",
        "报告编号",
        "证书编号",
        "认证编号",
        "强制性产品认证证书编号",
        "自愿性产品认证证书编号",
        "符合法定市场准入规则的证明文件",
        "市场准入证明文件",
        "证明文件",
        "证书",
        "报告",
        "编号",
    ),
}


@dataclass
class EquipmentPreview:
    rows: list[list[str]]
    unknown: list[dict[str, Any]]
    source_count: int
    review_notes: list[str] = field(default_factory=list)


def prepare_equipment_lists(
    workspace_root: Path | None = None,
    file_names: list[str] | None = None,
) -> EquipmentPreview:
    inbox = (workspace_root or WORKSPACE) / "02_equipment_lists" / "inbox"
    paths = list(inbox.iterdir()) if file_names is None and inbox.is_dir() else [
        inbox / name for name in (file_names or []) if Path(name).name == name
    ]
    files = sorted({path for path in paths if path.is_file() and path.suffix.lower() in EQUIPMENT_EXTS})
    if not files:
        raise RuntimeError("未找到可处理的设备清单文件。")

    preview = EquipmentPreview(rows=[], unknown=[], source_count=len(files))
    for index, path in enumerate(files, 1):
        start = monotonic()
        before = len(preview.rows), len(preview.unknown), len(preview.review_notes)
        emit("equipment", index=index, format=path.suffix.lower()[1:])
        for row in _extract_source_rows(path, preview.review_notes):
            mapped, notes = _map_row(row)
            preview.rows.append(mapped)
            emit("classification", index=len(preview.rows), notes=len(notes),
                 systemIndex=SYSTEM_OPTIONS.index(mapped[0]) + 1 if mapped[0] in SYSTEM_OPTIONS else 0,
                 method="unknown" if not mapped[0] else "supplied" if _text(row.get("system")) == mapped[0] else "inferred")
            location = f"{path.name} [{row.get('_sheet_name', '')}] 第{row.get('_row_index', '')}行"
            preview.review_notes.extend(f"{location}：{note}" for note in notes)
            if not mapped[0]:
                preview.unknown.append({
                    "id": len(preview.rows), "name": mapped[1], "model": _text(row.get("model")),
                    "system_hint": _text(row.get("system")), "source": location,
                })
        emit("mapped", index=index, rows=len(preview.rows) - before[0], unknown=len(preview.unknown) - before[1],
             notes=len(preview.review_notes) - before[2], ms=int((monotonic() - start) * 1000))
    return preview


def export_equipment_lists(
    preview: EquipmentPreview, workspace_root: Path, project_name: str, systems: dict[int, str],
) -> list[Path]:
    expected = {item["id"] for item in preview.unknown}
    if set(systems) != expected or any(value not in SYSTEM_OPTIONS for value in systems.values()):
        raise ValueError("请为每项待分类设备选择一个有效的消防系统。")
    if not TEMPLATE.is_file():
        raise RuntimeError(f"未找到设备清单模板：{TEMPLATE}")
    rows = [[systems.get(i, row[0]), *row[1:]] for i, row in enumerate(preview.rows, 1)]
    output = workspace_root / "02_equipment_lists" / "output"
    output.mkdir(parents=True, exist_ok=True)
    project = _safe_name(project_name) or datetime.now().strftime("%m%d")
    count = (len(rows) + MAX_TEMPLATE_ROWS - 1) // MAX_TEMPLATE_ROWS
    files = []
    with tempfile.TemporaryDirectory(prefix="equipment-poi-", dir=output) as tmpdir:
        staging = Path(tmpdir)
        for part, start in enumerate(range(0, len(rows), MAX_TEMPLATE_ROWS), 1):
            suffix = f"_{part:02d}" if count > 1 else ""
            name = f"{project}_设备清单{suffix}.xls"
            rows_tsv = staging / "rows.tsv"
            _write_tsv(rows_tsv, rows[start:start + MAX_TEMPLATE_ROWS])
            emit("xls", index=part, total=count, selected=len(systems))
            _run_poi_writer(TEMPLATE, rows_tsv, staging / name)
            emit("validate", index=part)
            _validate_output(staging / name)
            files.append(output / name)
        for path in files:
            (staging / path.name).replace(path)
    return files


def _extract_source_rows(path: Path, review_notes: list[str]) -> list[dict[str, Any]]:
    suffix = path.suffix.lower()
    if suffix == ".xlsx":
        sheets = _read_xlsx(path)
    elif suffix == ".xls":
        sheets = _read_xls(path)
    elif suffix == ".csv":
        sheets = [("CSV", _read_csv(path))]
    elif suffix in WORD_EXTS:
        sheets = _read_word_tables(path)
    else:
        raise RuntimeError(f"暂不支持该清单格式：{path.name}")

    result: list[dict[str, Any]] = []
    recognized_sheets = 0
    for sheet_name, rows in sheets:
        header, mapping, score = _find_header(rows)
        if header < 0 or not _is_usable_sheet_mapping(mapping, score):
            continue
        if suffix in WORD_EXTS and not (
            "name" in mapping and any(key in mapping for key in ("model", "maker", "quantity", "proof"))
        ):
            continue
        recognized_sheets += 1
        sheet_result = _extract_rows_from_sheet(rows, header, mapping, sheet_name)
        if suffix in WORD_EXTS:
            name_header = _norm(_cell(rows[header], mapping["name"]))
            sheet_result = [row for row in sheet_result if (name := _norm(row.get("name"))) and name != name_header]
        if "maker" in mapping and _is_maker_date_header(_norm(_cell(rows[header], mapping["maker"]))):
            has_dedicated_date = "date" in mapping and mapping["date"] != mapping["maker"]
            for row in sheet_result:
                _split_maker_date(row, prefer_existing_date=has_dedicated_date)
        result.extend(sheet_result)
        if "name" not in mapping:
            review_notes.append(
                f"{path.name} [{sheet_name}]：未明确识别设备名称列，已尝试从其他字段补全。"
            )

    if not recognized_sheets:
        raise RuntimeError(f"未能识别清单表头：{path.name}")
    if not result:
        raise RuntimeError(f"已识别清单表头，但没有找到有效设备行：{path.name}")
    return result


def _is_usable_sheet_mapping(mapping: dict[str, Any], score: int) -> bool:
    if score <= 0:
        return False
    if "name" in mapping:
        return True
    return "model" in mapping and any(key in mapping for key in ("maker", "system", "proof"))


def _extract_rows_from_sheet(
    rows: list[list[Any]],
    header: int,
    mapping: dict[str, Any],
    sheet_name: str,
) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for row_index, row in enumerate(rows[header + 1:], header + 2):
        values = {}
        for key, idx in mapping.items():
            if key == "proof" and isinstance(idx, list):
                values[key] = "；".join(_text(_cell(row, col)) for col in idx if _text(_cell(row, col)))
            else:
                values[key] = _cell(row, idx)
        if _is_empty_row(values) or _looks_like_total_row(values, row):
            continue
        if not any(values.get(key) for key in ("name", "model", "maker", "proof")):
            continue
        values["_raw_row"] = row
        values["_header_mapping"] = mapping
        values["_sheet_name"] = sheet_name
        values["_row_index"] = row_index
        result.append(values)
    return result


def _read_xlsx(path: Path) -> list[tuple[str, list[list[Any]]]]:
    workbook = load_workbook(path, read_only=True, data_only=True)
    return [
        (ws.title, [list(row) for row in ws.iter_rows(values_only=True)])
        for ws in workbook.worksheets
    ]


def _read_xls(path: Path) -> list[tuple[str, list[list[Any]]]]:
    book = xlrd.open_workbook(str(path))
    sheets = []
    for sheet in book.sheets():
        rows = []
        for rowx in range(sheet.nrows):
            row = []
            for colx in range(sheet.ncols):
                cell = sheet.cell(rowx, colx)
                if cell.ctype == xlrd.XL_CELL_DATE:
                    try:
                        row.append(xlrd.xldate_as_datetime(cell.value, book.datemode))
                    except Exception:
                        row.append(cell.value)
                else:
                    row.append(cell.value)
            rows.append(row)
        sheets.append((sheet.name, rows))
    return sheets


def _read_csv(path: Path) -> list[list[str]]:
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            with path.open("r", encoding=encoding, newline="") as handle:
                return [row for row in csv.reader(handle)]
        except UnicodeDecodeError:
            continue
    raise RuntimeError(f"无法识别 CSV 编码：{path.name}")


def _read_word_tables(path: Path) -> list[tuple[str, list[list[str]]]]:
    if path.suffix.lower() == ".docx":
        return _read_docx_tables(path)

    candidates = (
        shutil.which("soffice"),
        Path(os.environ["ProgramFiles"]) / "LibreOffice/program/soffice.com" if os.name == "nt" else None,
        "/Applications/LibreOffice.app/Contents/MacOS/soffice",
        Path.home() / ".cache/codex-runtimes/codex-primary-runtime/dependencies/bin/override/soffice",
    )
    soffice = next((str(candidate) for candidate in candidates if candidate and Path(candidate).is_file()), "")
    if not soffice:
        raise RuntimeError("本机无法读取旧版 Word .doc，请另存为 .docx 后重新发送。")
    with tempfile.TemporaryDirectory(prefix="equipment-word-") as temp:
        folder = Path(temp).resolve()
        converted = folder / f"{path.stem}.docx"
        try:
            completed = subprocess.run(
                [soffice, f"-env:UserInstallation={(folder / 'profile').as_uri()}",
                 "--headless", "--nologo", "--norestore", "--convert-to", "docx",
                 "--outdir", str(folder), str(path.resolve())],
                capture_output=True, timeout=60, check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise RuntimeError(f"无法读取旧版 Word 清单：{path.name}，请另存为 .docx 后重试。") from exc
        if completed.returncode != 0 or not converted.is_file():
            raise RuntimeError(f"无法读取旧版 Word 清单：{path.name}，请另存为 .docx 后重试。")
        return _read_docx_tables(converted, path.name)


def _read_docx_tables(path: Path, source_name: str = "") -> list[tuple[str, list[list[str]]]]:
    try:
        with ZipFile(path) as package:
            entry = package.getinfo("word/document.xml")
            if entry.file_size > 32 * 1024 * 1024:
                raise RuntimeError(f"Word 正文过大，无法读取清单：{source_name or path.name}")
            doc = ElementTree.fromstring(package.read(entry))
    except (BadZipFile, KeyError, ElementTree.ParseError) as exc:
        raise RuntimeError(f"无法读取 Word 清单：{source_name or path.name}") from exc

    ns = {"w": doc.tag.partition("}")[0].lstrip("{")}
    val = f"{{{ns['w']}}}val"
    inspection_tables = _word_inspection_tables(doc, ns)
    tables = []
    for index, table in enumerate(doc.findall(".//w:tbl", ns), 1):
        rows = []
        logical_rows = []
        for tr in table.findall("w:tr", ns):
            before = tr.find("w:trPr/w:gridBefore", ns)
            row = [""] * _word_grid_count(before, val, 0)
            cells = []
            for tc in tr.findall("w:tc", ns):
                text = " ".join(
                    "".join(run.text or "" for run in para.findall(".//w:t", ns))
                    for para in tc.findall("w:p", ns)
                ).strip()
                cell = "" if text in {"/", "／", "-", "—"} else text
                row.append(cell)
                cells.append(cell)
                row.extend([""] * (_word_grid_count(tc.find("w:tcPr/w:gridSpan", ns), val, 1) - 1))
            rows.append(row)
            if table in inspection_tables:
                logical_rows.append(cells)
        name = f"Word 表 {index}"
        restored = _restore_word_inspection_header(logical_rows)
        if restored:
            rows = restored
            name += "（按查验报告版式识别）"
        tables.append((name, rows))
    return tables


def _word_inspection_tables(doc: ElementTree.Element, ns: dict[str, str]) -> set[ElementTree.Element]:
    body = doc.find("w:body", ns)
    if body is None:
        return set()
    prior_heading = ""
    tables = set()
    for element in body:
        tag = element.tag.rsplit("}", 1)[-1]
        if tag == "p":
            text = _norm("".join(n.text or "" for n in element.findall(".//w:t", ns)))
            prior_heading = text or prior_heading
        elif tag == "tbl":
            heading = re.sub(r"^[一二三四五六七八九十\d]+[、.．]", "", prior_heading)
            if heading == _FIRE_INSPECTION_TABLE_TITLE:
                tables.add(element)
            prior_heading = ""
    return tables


def _restore_word_inspection_header(rows: list[list[str]]) -> list[list[str]]:
    # A missing header is safe to restore only in the named report table, with
    # consistent physical cells and independent evidence for the last columns.
    if not rows or len(rows[0]) != len(_FIRE_INSPECTION_TABLE_COLUMNS) or any(rows[0]):
        return []
    records = [row for row in rows[1:] if len(row) > 1 and any(row)]
    if not records or any(
        len(row) != len(_FIRE_INSPECTION_TABLE_COLUMNS) or not re.fullmatch(r"\d+", row[0]) or not row[1]
        for row in records
    ):
        return []
    matches = sum(
        bool(row[2] and row[3] and re.search(r"检验|检测|认证|研究院|研究所|质检", row[7]) and re.search(r"\d{4}", row[8]))
        for row in records
    )
    if matches < 2:
        return []
    return [list(_FIRE_INSPECTION_TABLE_COLUMNS), *(row if len(row) > 1 else [] for row in rows[1:])]


def _word_grid_count(node: ElementTree.Element | None, attr: str, default: int) -> int:
    if node is not None:
        try:
            return min(256, max(default, int(node.get(attr, ""))))
        except ValueError:
            pass
    return default


def _is_maker_date_header(normalized: str) -> bool:
    return (
        any(_header_alias_matches("maker", alias, normalized) for alias in HEADER_ALIASES["maker"])
        and any(_header_alias_matches("date", alias, normalized) for alias in HEADER_ALIASES["date"])
    )


def _split_maker_date(row: dict[str, Any], *, prefer_existing_date: bool = False) -> None:
    maker = _text(row["maker"])
    match = re.search(r"(?<!\d)(?:20\d{2}[-/.年]\d{1,2}[-/.月]\d{1,2}日?|20\d{6})(?!\d)", maker)
    parsed = _date_text(match.group()) if match else ""
    if parsed and match:
        row["maker"] = (maker[:match.start()] + " " + maker[match.end():]).strip(" /／;；,，")
    if not prefer_existing_date or not _date_text(row.get("date")):
        row["date"] = parsed or (row.get("date") if prefer_existing_date else "")


def _find_header(rows: list[list[Any]]) -> tuple[int, dict[str, Any], int]:
    best = (-1, {}, -1)
    for row_index, row in enumerate(rows[:30]):
        mapping: dict[str, Any] = {}
        weak_system_col: int | None = None
        combined_date_col: int | None = None
        for col_index, value in enumerate(row):
            normalized = _norm(value)
            if not normalized:
                continue
            is_maker_date = _is_maker_date_header(normalized)
            for key, aliases in HEADER_ALIASES.items():
                if not any(_header_alias_matches(key, alias, normalized) for alias in aliases):
                    continue
                if key == "proof":
                    mapping.setdefault("proof", []).append(col_index)
                elif key == "system":
                    is_weak = "使用部位" in normalized and "系统" not in normalized
                    if key not in mapping:
                        mapping[key] = col_index
                        if is_weak:
                            weak_system_col = col_index
                    elif weak_system_col == mapping[key] and not is_weak:
                        mapping[key] = col_index
                        weak_system_col = None
                elif key == "date":
                    if key not in mapping:
                        mapping[key] = col_index
                        if is_maker_date:
                            combined_date_col = col_index
                    elif combined_date_col == mapping[key] and not is_maker_date:
                        mapping[key] = col_index
                        combined_date_col = None
                elif key not in mapping:
                    mapping[key] = col_index
        score = len(mapping)
        if "name" in mapping:
            score += 2
        if "model" in mapping:
            score += 1
        if "maker" in mapping:
            score += 1
        if score > best[2]:
            best = (row_index, mapping, score)
    return best


def _header_alias_matches(key: str, alias: str, normalized: str) -> bool:
    alias_norm = _norm(alias)
    if not alias_norm:
        return False
    if normalized == alias_norm:
        return True
    if alias_norm in {"名称", "系统", "编号", "报告", "证书"}:
        return False
    if key == "proof" and any(word in normalized for word in ("日期", "时间", "有效期", "机构", "单位", "附件", "备注")):
        return False
    if key == "maker" and any(word in normalized for word in ("电话", "联系", "地址", "邮箱", "网址", "传真")):
        return False
    if key == "quantity" and alias_norm == "数量":
        return normalized.startswith("数量") or normalized.endswith("数量")
    return alias_norm in normalized


def _map_row(row: dict[str, Any]) -> tuple[list[str], list[str]]:
    name = _text(row.get("name")) or _guess_name(row)
    system = _choose_system(_text(row.get("system")), name, row)
    quantity = _quantity(row.get("quantity"))
    output_date = _date_text(row.get("date"))
    model = _text(row.get("model"))
    maker = _text(row.get("maker"))
    combined_model_maker = False
    if model and maker and (_norm(model) == _norm(maker) or "生产厂家" in _norm(model)):
        combined_model_maker = "/" in model or "／" in model or "生产厂家" in _norm(model)
        maker = ""
    model_maker = " / ".join(part for part in (model, maker) if part)
    proof = _proof_text(row)
    certificate = _text(row.get("certificate"))
    fields = (
        (quantity, "数量"), (output_date, "出厂日期"), (model, "产品型号"),
        (maker or ("1" if combined_model_maker else ""), "生产厂家"), (proof, "证明文件编号"), (certificate, "合格证"),
    )
    notes = [f"{label}缺失或无法识别" for value, label in fields if not value]
    return [system, name, quantity, output_date, model_maker, proof, certificate, ""], notes


def _choose_system(system_value: str, name: str, row: dict[str, Any]) -> str:
    # Match only system hint, equipment name, and model; never maker or proof numbers.
    name_model = " ".join(part for part in (name, _text(row.get("model"))) if part)
    equipment_source = " ".join(part for part in (system_value, name_model) if part)
    if any(word in name_model for word in ("消火栓按钮", "消火栓报警按钮")):
        return "火灾自动报警系统"
    if any(word in name_model for word in ("防火门监控器", "防火门监控主机", "防火门监控系统")):
        return "火灾自动报警系统"
    if "灭火器" in name_model:
        return "灭火器"
    if system_value in SYSTEM_OPTIONS:
        return system_value
    if any(word in equipment_source for word in ("消火栓箱", "消防栓箱", "室外地上栓", "室外消火栓", "地上式消火栓")):
        return "消火栓系统"
    if "挡烟垂壁" in equipment_source:
        return "防烟和排烟设施"
    pump_system = _pump_system(equipment_source)
    if pump_system:
        return pump_system
    for system, keywords in SYSTEM_KEYWORDS:
        if any(keyword in equipment_source for keyword in keywords):
            return system
    return ""


def _pump_system(equipment_source: str) -> str:
    compact = _norm(equipment_source)
    if "泵" not in compact:
        return ""
    if any(word in compact for word in ("控制柜", "控制箱", "配电柜", "配电箱")):
        return ""
    if "泡沫" in compact:
        return "泡沫灭火系统"
    if any(word in compact for word in ("喷淋", "自动喷水", "自动喷洒")):
        return "自动喷水灭火系统"
    if any(word in compact for word in ("雨淋", "水幕", "水喷雾")):
        return "雨淋、水幕及水喷雾灭火系统"
    if any(word in compact for word in ("消防炮", "水炮", "固定炮")):
        return "固定消防炮灭火系统"
    return "消火栓系统"


def _split_proof_items(text: str) -> list[str]:
    return [part.strip() for part in re.split(r"[；;]+", text or "") if part.strip()]


def _proof_text(row: dict[str, Any]) -> str:
    values: list[str] = []
    raw = row.get("_raw_row")
    mapping = row.get("_header_mapping") or {}
    proof_indexes = mapping.get("proof") or []
    if not isinstance(proof_indexes, list):
        proof_indexes = [proof_indexes]
    if isinstance(raw, list) and proof_indexes:
        for idx in proof_indexes:
            values.extend(_split_proof_items(_text(_cell(raw, int(idx)))))
    else:
        direct = _text(row.get("proof"))
        if direct:
            values.extend(_split_proof_items(direct))
    joined = "；".join(_dedupe([value for value in values if value]))
    if joined:
        return joined
    if not isinstance(raw, list):
        return ""
    candidates = []
    for cell in raw:
        text = _text(cell)
        if _looks_like_proof_number(text):
            candidates.extend(_split_proof_items(text))
    return "；".join(_dedupe(candidates))


def _looks_like_proof_number(text: str) -> bool:
    if not text or text in {"有", "无", "/"}:
        return False
    compact = re.sub(r"\s+", "", text)
    if any(mark in compact for mark in ("/", "&")):
        return False
    if not re.search(r"[A-Za-z0-9]", compact):
        return False
    if re.fullmatch(r"\d{1,4}", compact):
        return False
    if re.fullmatch(r"GB\d{3,}(?:-\d{4})?", compact, re.IGNORECASE):
        return True
    if re.fullmatch(r"(XF|CCCF|DZ|ZB|CN|GN)[A-Z0-9-]{4,}", compact, re.IGNORECASE):
        return True
    if re.search(r"(检验|报告|证书|认证)", compact) and re.search(r"\d{4,}", compact):
        return True
    return False


def _dedupe(values: list[str]) -> list[str]:
    seen = set()
    result = []
    for value in values:
        key = re.sub(r"\s+", "", value)
        if key in seen:
            continue
        seen.add(key)
        result.append(value)
    return result


def _guess_name(row: dict[str, Any]) -> str:
    for key in ("model", "system"):
        value = _text(row.get(key))
        if value:
            return value
    return "待复核设备"


def _quantity(value: Any) -> str:
    text = _text(value)
    if not text:
        return ""
    match = re.search(r"\d+(?:\.\d+)?", text)
    if not match:
        return ""
    number = match.group(0)
    if number.endswith(".0"):
        number = number[:-2]
    return number


def _date_text(value: Any) -> str:
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    text = _text(value)
    if not text:
        return ""
    text = text.replace("年", "-").replace("月", "-").replace("日", "")
    text = text.replace("/", "-").replace(".", "-")
    match = re.search(r"(20\d{2})-(\d{1,2})-(\d{1,2})", text)
    if match:
        y, m, d = map(int, match.groups())
        try:
            return date(y, m, d).isoformat()
        except ValueError:
            return ""
    match = re.search(r"(20\d{2})(\d{2})(\d{2})", text)
    if match:
        y, m, d = map(int, match.groups())
        try:
            return date(y, m, d).isoformat()
        except ValueError:
            return ""
    return ""


def _write_tsv(path: Path, rows: list[list[str]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        for row in rows:
            handle.write("\t".join(_escape_tsv(value) for value in row) + "\n")


def _escape_tsv(value: str) -> str:
    return (
        str(value)
        .replace("\\", "\\\\")
        .replace("\t", "\\t")
        .replace("\r", "\\r")
        .replace("\n", "\\n")
    )


def _poi_java_env() -> tuple[dict[str, str], str]:
    env = dict(os.environ)
    if os.name == "nt":
        installed_java = WORKSPACE / ".venv" / "java-home.txt"
        if installed_java.is_file():
            java_bin = Path(installed_java.read_text(encoding="utf-8").strip()) / "bin" / "java.exe"
            if java_bin.is_file():
                return env, str(java_bin)
    elif "JAVA_HOME" not in env:
        for brew_prefix in ("/opt/homebrew", "/usr/local"):
            java_home = Path(brew_prefix) / "opt/openjdk/libexec/openjdk.jdk/Contents/Home"
            if (java_home / "bin/java").is_file():
                env["JAVA_HOME"] = str(java_home)
                break
    java_name = "java.exe" if os.name == "nt" else "java"
    java_candidate = Path(env["JAVA_HOME"]) / "bin" / java_name if env.get("JAVA_HOME") else None
    java_bin = str(java_candidate) if java_candidate and java_candidate.is_file() else (shutil.which("java") or "")
    return env, java_bin


def _ensure_poi_classpath(env: dict[str, str], *, offline: bool = True) -> str:
    target_dir = TOOL_ROOT / "target"
    class_file = target_dir / "classes" / "com" / "firecheck" / "equipment" / "EquipmentXlsWriter.class"
    source_file = TOOL_ROOT / "src" / "main" / "java" / "com" / "firecheck" / "equipment" / "EquipmentXlsWriter.java"
    cp_file = target_dir / "poi-classpath.txt"
    classes_up_to_date = (
        class_file.is_file()
        and (not source_file.is_file() or class_file.stat().st_mtime >= source_file.stat().st_mtime)
    )
    if classes_up_to_date and cp_file.is_file():
        cached = cp_file.read_text(encoding="utf-8").strip()
        entries = [part for part in cached.split(os.pathsep) if part]
        if entries and all(Path(part).exists() for part in entries):
            return cached

    if os.name == "nt":
        raise RuntimeError("小X 的 XLS 导出依赖未准备好，请重新运行 scripts/install-windows.ps1。")
    maven = shutil.which("mvn")
    if not maven:
        raise RuntimeError("未找到共享 Maven，无法生成兼容 .xls。")
    cmd = [
        maven, *(["-o"] if offline else []), "-q", "-f", str(TOOL_ROOT / "pom.xml"),
        "compile", "exec:exec",
        "-Dexec.executable=/bin/echo",
        "-Dexec.args=%classpath",
    ]
    completed = subprocess.run(cmd, cwd=WORKSPACE, env=env, encoding="utf-8", errors="replace", capture_output=True, timeout=180)
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "").strip()
        raise RuntimeError(f"POI 编译或解析依赖失败：{detail[:1000]}")
    lines = [line.strip() for line in completed.stdout.splitlines() if line.strip()]
    classpath = next((line for line in reversed(lines) if "target/classes" in line or "poi-" in line), "")
    if not classpath:
        raise RuntimeError("POI 依赖类路径解析为空，无法生成兼容 .xls。")
    target_dir.mkdir(parents=True, exist_ok=True)
    tmp = cp_file.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(classpath, encoding="utf-8")
    tmp.replace(cp_file)
    return classpath


def _run_poi_writer(template: Path, rows_tsv: Path, output_xls: Path) -> None:
    env, java_bin = _poi_java_env()
    if not java_bin:
        raise RuntimeError("未找到 Java 运行环境，无法生成兼容 .xls。")
    classpath = _ensure_poi_classpath(env)
    paths = [str(template), str(rows_tsv), str(output_xls)]
    stdin = None
    if os.name == "nt":
        # Java versions that use the Windows code page for arguments can still
        # receive Unicode filenames through their UTF-8 standard input.
        classpath = os.pathsep.join(os.path.relpath(path, WORKSPACE) for path in classpath.split(os.pathsep))
        stdin = "\n".join(paths) + "\n"
        paths = ["--paths-from-stdin"]
    cmd = [java_bin, "-cp", classpath, "com.firecheck.equipment.EquipmentXlsWriter", *paths]
    completed = subprocess.run(
        cmd, cwd=WORKSPACE, env=env, input=stdin, encoding="utf-8", errors="replace", capture_output=True, timeout=180,
    )
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "").strip()
        raise RuntimeError(f"POI 生成 xls 失败：{detail[:1000]}")


def _validate_output(path: Path) -> None:
    if not path.exists() or path.stat().st_size < 16000:
        raise RuntimeError("生成的 .xls 文件大小异常，已停止发送。")
    with path.open("rb") as handle:
        if handle.read(8).hex() != "d0cf11e0a1b11ae1":
            raise RuntimeError("生成文件不是原生 OLE .xls，已停止发送。")


def _cell(row: list[Any], idx: int) -> Any:
    if idx < 0 or idx >= len(row):
        return ""
    return row[idx]


def _data_values(values: dict[str, Any]) -> list[str]:
    return [_text(value) for key, value in values.items() if not key.startswith("_")]


def _is_empty_row(values: dict[str, Any]) -> bool:
    return not any(_data_values(values))


_TOTAL_LABEL_RE = re.compile(
    r"^(?:合计|总计|小计)(?:[:：].*|(?:数量|金额|共计|共)?\d+(?:\.\d+)?(?:台|套|个|只|具|樘|米|m|项|种|批)?|数量|金额)?$",
    re.IGNORECASE,
)


def _is_total_label(value: Any) -> bool:
    compact = re.sub(r"\s+", "", _text(value))
    return bool(compact and _TOTAL_LABEL_RE.fullmatch(compact))


def _looks_like_total_row(values: dict[str, Any], raw_row: list[Any] | None = None) -> bool:
    name = _text(values.get("name"))
    if _is_total_label(name):
        return True
    system = _text(values.get("system"))
    if _is_total_label(system) and not name:
        return True
    if raw_row:
        raw_first = next((_text(cell) for cell in raw_row if _text(cell)), "")
        if _is_total_label(raw_first):
            if not name or _is_total_label(name) or re.fullmatch(r"共\s*\d+\s*(?:项|种|台|套|个|批)?", name):
                return True
            if not any(_text(values.get(k)) for k in ("model", "maker", "proof")):
                return True
    return False


def _norm(value: Any) -> str:
    return re.sub(r"\s+", "", _text(value)).lower()


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def _safe_name(value: str) -> str:
    value = re.sub(r'[\\/:*?"<>|]+', " ", value or "")
    return re.sub(r"\s+", " ", value).strip()
