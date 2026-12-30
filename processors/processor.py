from __future__ import annotations

import csv
import hashlib
import json
import os
import re
import shutil
import subprocess
import unicodedata
import zipfile
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path, PureWindowsPath
from queue import Empty, Queue
from threading import Thread
from time import monotonic

from diagnostic_events import drawing_method, emit, exception
from pdf_reader import reader_command


WORKSPACE = Path(__file__).resolve().parents[1]

DELETE_KEYWORDS = (
    "目录",
    "节能",
    "绿色",
    "卫生",
    "无障碍",
    "光伏",
    "插座",
    "接地",
    "防雷",
    "动力",
    "热水",
    "太阳能",
    "冷水",
    "冷媒",
    "海绵",
    "结构",
    "生活",
    "防坠",
    "封面",
    "智能",
    "监控",
    "白蚁",
    "防水",
    "雨水",
    "污水",
    "废水",
    "地坪",
    "能耗",
    "再生",
    "排放",
    "电力",
    "计算机网络",
    "光纤",
    "医气",
    "空调水",
    "五方",
    "呼叫",
    "能源",
    "电缆沟",
    "电视",
    "信息",
    "安防",
    "可视化",
    "探视",
    "布线",
    "定位",
    "合格书",
    "合格意见书",
    "设计概况表",
    "许可证",
    "证件",
    "证书",
)

ALWAYS_DELETE_KEYWORDS = (
    "更改施工图送申表",
    "施工图送审表",
    "施工图送申表",
    "合格书",
    "合格意见书",
    "审查合格意见",
    "设计概况表",
    "资料审查登记表",
    "工程设计图纸真实性承诺书",
    "许可证",
    "证件",
    "证书",
)

MONITOR_KEEP_KEYWORDS = (
    "电气火灾监控",
    "电源监控",
    "防火门监控",
)

SYSTEM_NAMES = {".DS_Store", "Thumbs.db"}
DRAWING_EXTS = {".pdf", ".dwg", ".cad"}
_GENERAL_SITE_PLAN_TITLES = {"总平面", "总平面图", "总平面布置图", "规划总平面图"}
ARCHIVE_EXTS = {".zip", ".rar", ".7z"}
IGNORED_FOLDER_KEYWORDS = ("防雷", "结构", "海绵", "绿色", "绿建", "绿")
UNKNOWN_PLAN_PREFIXES = tuple("QRSTUVWZACDGHKLMN")
DISCIPLINE_ORDER = ("建筑", "装修", "幕墙", "电气", "给排水", "暖通", "待确认专业", "其他")
MAX_OUTPUT_ZIP_BYTES = 1_000_000_000
SPLIT_ZIP_TARGET_BYTES = 900_000_000
MAX_NESTED_ARCHIVE_DEPTH = 20
MAX_EXPANDED_FILES = 50_000
MAX_EXPANDED_BYTES = 100 * 1024 * 1024 * 1024
EXTERNAL_LIST_TIMEOUT = 60
EXTERNAL_EXTRACT_TIMEOUT = 300


@dataclass
class ProcessResult:
    project_name: str
    batch_id: str
    input_count: int
    organized_count: int
    removed_count: int
    review_count: int
    failed_count: int
    output_zip: Path
    output_zips: tuple[Path, ...]
    manifest_csv: Path


def ensure_user_workspace(workspace_root: Path) -> None:
    for relative in (
        "03_drawings/inbox",
        "03_drawings/processing",
        "03_drawings/output",
        "03_drawings/archive",
        "03_drawings/state",
    ):
        (workspace_root / relative).mkdir(parents=True, exist_ok=True)


def drawing_paths(workspace_root: Path | None = None) -> dict[str, Path]:
    root = workspace_root if workspace_root is not None else WORKSPACE
    drawings = root / "03_drawings"
    return {
        "drawings": drawings,
        "inbox": drawings / "inbox",
        "processing": drawings / "processing",
        "output": drawings / "output",
        "state_file": drawings / "state" / "pending_drawings_batch.json",
    }


def _load_state(state_file: Path) -> dict:
    try:
        return json.loads(state_file.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_state(state: dict, state_file: Path) -> None:
    state_file.parent.mkdir(parents=True, exist_ok=True)
    tmp = state_file.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(state_file)


def _safe_part(value: str) -> str:
    value = re.sub(r'[\\/:*?"<>|]+', " ", value or "")
    value = re.sub(r"\s+", " ", value).strip()
    return value or "待确认"


def _compact_building_name(value: str) -> str:
    value = _safe_part(value)
    value = re.sub(r"[-_\s]*(?:审图章|审图盖章)\s*(?:pdf)?图纸$", "", value, flags=re.I).strip()
    value = re.sub(r"[\s_~～]+(?:全套图纸|全套图|全图)$", "", value).strip()
    value = re.sub(r"[\s_.-]*(?:pdf|dwg|cad)(?:图纸)?$", "", value, flags=re.IGNORECASE).strip()
    if _is_noise_building_part(value):
        return ""
    value = re.sub(r"第三方检测资料\s*[-_]*", "", value).strip()
    paren_match = re.search(r"[（(]([^（）()]+)[）)]", value)
    if paren_match and re.search(r"(住宅|宿舍|楼|栋|半地下室|地下室|区)", paren_match.group(1)):
        value = paren_match.group(1).strip()
    combined_match = re.search(r"([A-Za-z]\d+)[、,，]+([A-Za-z]?\d+)(住宅|宿舍|楼|栋)?", value)
    if combined_match:
        return _safe_part("".join(part or "" for part in combined_match.groups()))
    compact_unit = re.search(r"([A-Za-z]\d+(?:[A-Za-z]?\d+)+(?:住宅|宿舍|楼|栋)?)", value)
    if compact_unit:
        return _safe_part(compact_unit.group(1))
    basement = re.search(r"([一二三四五六七八九十\d]+期半地下室(?:[A-Za-z0-9]+区)?)", value, flags=re.IGNORECASE)
    if basement:
        return _safe_part(basement.group(1))
    parts = [part.strip() for part in re.split(r"[、,，;；]+", value) if part.strip()]
    parts = [part for part in parts if not _is_noise_building_part(part)]
    if parts:
        value = parts[-1]
    parts = [part.strip() for part in re.split(r"[-–—]+", value) if part.strip()]
    parts = [part for part in parts if not _is_noise_building_part(part)]
    if parts:
        value = parts[-1]
    value = re.sub(r".*?(项目|工程|主体)", "", value).strip()
    value = re.sub(r"^(主体|单体|建筑)$", "", value).strip()
    return _safe_part(value)


def _is_noise_building_part(value: str) -> bool:
    compact = _norm_for_match(value)
    generic_archive_name = re.sub(r"\(\d+\)$", "", compact)
    if re.fullmatch(r"[+‐‑–—−-]?\d{1,4}", generic_archive_name):
        return True
    if re.fullmatch(r"(?:变更[-—]?)?(?:第)?\d+版(?:[\d.]+(?:kb|mb|gb))?|[\d.]+(?:kb|mb|gb)", generic_archive_name):
        return True
    if any(word in compact for word in ("施工图送申表", "施工图送审表")):
        return True
    if generic_archive_name in {
        "消防", "室内消防", "室外消防", "通用", "通用图", "总平", "总图", "pdf", "dwg", "cad",
        "厨房", "电梯厅", "过道", "走道", "公共区域", "公区",
        "project", "projectname", "subproject", "client", "title", "项目", "项目名称", "工程名称",
        "名称", "建筑单体名称", "子项名称", "子工程名称", "单体", "单体名称", "建设单位", "日期", "设计阶段",
    }:
        return True
    if re.search(r"审图(?:最终|终|完成)版|审图归档包|有盖的?pdf", generic_archive_name):
        return True
    if re.fullmatch(r"(?:\d+f|\d+层)(?:[\s、,~～-]*(?:\d+f|\d+层))*(?:总平|公区|公共区域|电梯厅|过道|走道|电梯厅、过道)?", generic_archive_name):
        return True
    if re.fullmatch(r"\d+(?:[-~～]\d+)?f(?:总平|公区|公共区域|电梯厅、过道)?", generic_archive_name):
        return True
    if re.fullmatch(r"(?:豪华)?(?:大床房|双床房|套房|无障碍)[a-z0-9]*|(?:[a-z]\d+)+样板间", generic_archive_name):
        return True
    generic_archive_name = re.sub(
        r"^\d{1,4}(?:[.\-年]\d{1,2}){1,2}(?:日)?",
        "",
        generic_archive_name,
    )
    if re.fullmatch(
        r"(?:消防|建筑|电气|给排水|暖通|装修)?(?:施工图|竣工图|图纸)"
        r"(?:\([^)]*(?:审图|盖章)[^)]*\))?",
        generic_archive_name,
    ):
        return True
    if re.fullmatch(r"(?:默认)?[（(]?\d{1,4}[）)]?", compact):
        return True
    if re.fullmatch(r"\d{6,}", compact):
        return True
    if re.fullmatch(r"20\d{6,12}", compact):
        return True
    if generic_archive_name in {
        "默认",
        "all",
        "图纸",
        "收图纸",
        "施工图",
        "变更",
        "主体",
        "施工图+规划图",
        "施工图规划图",
        "通过审图pdf",
        "审图pdf",
        "建筑方案图",
        "方案图",
        "消防资料",
    }:
        return True
    return False


def _is_project_level_building(building: str, project_name: str) -> bool:
    building_key = _norm_for_match(building)
    project_key = _norm_for_match(project_name)
    if not building_key or not project_key:
        return False
    if building_key == project_key:
        return True
    # Strip only explicit document/discipline wrappers, never a project's suffix.
    # Otherwise project N29N30 would swallow the independent building N30.
    project_without_wrapper = re.sub(
        r"^(?:(?:土建|建筑|装修|装饰|幕墙|玻璃幕墙|电气|给排水|暖通|施工图|图纸)"
        r"[-_—–:：]+)+",
        "",
        project_key,
    )
    return project_without_wrapper == building_key


def _pdf_building_key(value: str) -> str:
    key = _norm_for_match(value).replace("宿舎", "宿舍")
    key = re.sub(r"^地块[一二三四五六七八九十\d]+[_-]+(?=\d+#)", "", key)
    return re.sub(r"办公(?:楼)?((?:及|和)\d+#)(?:商业|商|业)$", r"办公\1商业", key)


def _norm_for_match(value: str) -> str:
    value = unicodedata.normalize("NFKC", value or "")
    return re.sub(r"\s+", "", value).lower()


def _zip_member_name(info: zipfile.ZipInfo) -> str:
    """Return a readable member name for Windows-created Chinese zip files."""
    name = info.filename or ""
    if info.flag_bits & 0x800:
        return unicodedata.normalize("NFC", name)

    normalized = unicodedata.normalize("NFC", name)
    try:
        raw_name = normalized.encode("cp437")
    except Exception:
        return normalized
    for encoding in ("utf-8", "gb18030"):
        try:
            return unicodedata.normalize("NFC", raw_name.decode(encoding))
        except UnicodeDecodeError:
            continue
    return normalized


def _delete_reason(
    name: str,
    discipline: str = "",
    drawing_title: str = "",
    plumbing_has_fire_plan: bool = False,
    plumbing_has_fire_system_diagram: bool = False,
    plumbing_has_fire_description: bool = False,
    electrical_has_emergency_lighting_plan: bool = False,
    electrical_has_lighting_plan: bool = False,
    electrical_has_fire_or_alarm_plan: bool = False,
    hvac_has_smoke_exhaust_plan: bool = False,
    plumbing_has_outdoor_fire_plan: bool = False,
) -> str:
    normalized = _norm_for_match(name)
    normalized_title = _norm_for_match(drawing_title or name)
    # On blue-line scans Vision sometimes reads the 白 in 白蚁防治 as 自.
    normalized_title = re.sub(r"[白自][蚁蟻](?=防治)", "白蚁", normalized_title)
    always_delete_hits = [
        keyword
        for keyword in ALWAYS_DELETE_KEYWORDS
        if _norm_for_match(keyword) in normalized_title
    ]
    if always_delete_hits:
        return "、".join(always_delete_hits)
    # A combined fire-protection drawing must survive conflicting delete words.
    if "消防" in normalized_title or (
        discipline == "给排水"
        and any(word in normalized_title for word in ("喷淋", "自动喷水", "消火栓", "水喷雾", "水幕", "消防炮"))
    ):
        return ""
    monitor_keep = any(_norm_for_match(kw) in normalized_title for kw in MONITOR_KEEP_KEYWORDS)
    hits = []
    for kw in DELETE_KEYWORDS:
        normalized_kw = _norm_for_match(kw)
        if normalized_kw not in normalized_title:
            continue
        if normalized_kw == "监控" and monitor_keep:
            continue
        if normalized_kw == "生活" and not _is_life_water_title(normalized_title):
            continue
        if normalized_kw == "防水" and "防水" not in normalized_title.replace("消防水", ""):
            continue
        hits.append(kw)
    if discipline == "给排水":
        if "排水" in normalized_title and not any(word in normalized_title for word in ("给排水", "给水排水")):
            hits.append("排水")
        is_non_fire_plumbing = (
            ("给排水" in normalized_title or "给水" in normalized_title)
            and "消防" not in normalized_title
        )
        is_outdoor_water_supply_general_plan = (
            _is_outdoor_general_plan(normalized_title)
            and ("给排水" in normalized_title or "给水" in normalized_title)
        )
        matching_fire_plan_exists = (
            plumbing_has_outdoor_fire_plan
            if is_outdoor_water_supply_general_plan
            else plumbing_has_fire_plan
        )
        if matching_fire_plan_exists and "平面图" in normalized_title:
            if (
                is_non_fire_plumbing
                and not _is_plumbing_description_title(normalized, normalized_title)
            ):
                hits.append("存在消防平面图、消防给水平面图或消火栓平面图时剔除普通给排水平面图")
        if plumbing_has_fire_system_diagram and (
            "系统图" in normalized_title or "系统原理图" in normalized_title
        ):
            if is_non_fire_plumbing:
                hits.append("存在消防系统图或消防给水系统图时剔除普通给排水系统图")
        if plumbing_has_fire_description and _is_plumbing_description_title(normalized, normalized_title):
            hits.append("存在消防说明时剔除给排水说明")
    if discipline == "电气" and electrical_has_emergency_lighting_plan:
        if "照明" in normalized_title and "应急照明" not in normalized_title:
            hits.append("存在应急照明平面图时剔除普通照明")
    if discipline == "电气" and electrical_has_lighting_plan:
        if "配电平面图" in normalized_title or "电气平面图" in normalized_title:
            hits.append("存在照明平面图或应急照明平面图时剔除配电平面图/电气平面图")
    if discipline == "电气" and electrical_has_fire_or_alarm_plan:
        if "弱电" in normalized_title:
            hits.append("存在消防平面图或报警平面图/报警系统图时剔除弱电")
    if discipline == "暖通" and hvac_has_smoke_exhaust_plan:
        if (
            "通风平面图" in normalized_title
            and "排烟" not in normalized_title
            and "防烟" not in normalized_title
        ):
            hits.append("存在防排烟/排烟平面图时剔除通风平面图")
    return "、".join(hits)


def _is_system_path(path: str) -> bool:
    parts = Path(path).parts
    return any(part in SYSTEM_NAMES or part == "__MACOSX" or part.startswith("~$") for part in parts)


def _ignored_folder_reason(path: str) -> str:
    for part in Path(path).parts[:-1]:
        normalized = _norm_for_match(part)
        for kw in IGNORED_FOLDER_KEYWORDS:
            if _norm_for_match(kw) in normalized:
                return f"原始文件夹命中无关专业关键词：{kw}"
    return ""


def _is_life_water_title(normalized_title: str) -> bool:
    return bool(re.search(r"生活(?:给排水|给水排水|给水|排水|热水|冷水|污水|废水|污废水|水)", normalized_title))


def _is_description_title(normalized_title: str) -> bool:
    return "设计说明" in normalized_title or "总说明" in normalized_title or "说明图" in normalized_title


def _is_plumbing_description_title(normalized_name: str, normalized_title: str) -> bool:
    return (
        _is_description_title(normalized_title)
        and any(word in normalized_name for word in ("给排水", "给水排水"))
        and "消防" not in normalized_title
        and not any(word in normalized_title for word in ("抗震", "支吊架", "支架"))
    )


def _is_outdoor_general_plan(normalized_title: str) -> bool:
    return "总平面图" in normalized_title or "室外" in normalized_title


def _is_fire_plumbing_plan(normalized_title: str) -> bool:
    return (
        bool(re.search(
            r"消防(?:给水)?(?:总)?平面图|"
            r"消火栓(?:系统)?(?:[、,，及与和/＋+](?:(?:自动)?喷淋|自动喷水(?:灭火)?)(?:系统)?)?(?:总)?平面图",
            normalized_title,
        ))
        and not any(keyword in normalized_title for keyword in ("抗震", "支架", "支吊架"))
    )


def _is_fire_plumbing_description_title(normalized_title: str) -> bool:
    fire_words = ("消防", "消火栓", "喷淋", "自动喷水", "灭火", "七氟丙烷")
    excluded_electrical_words = ("火灾自动报警", "自动报警", "消防联动", "电源监控", "防火门监控")
    return (
        _is_description_title(normalized_title)
        and any(word in normalized_title for word in fire_words)
        and not any(word in normalized_title for word in excluded_electrical_words)
    )


def _project_name_from_state_or_date(state: dict, now: datetime) -> str:
    raw = str(state.get("project_name") or "").strip()
    if raw:
        cleaned = re.sub(r"\d{3,8}\s*收?图纸|收图纸|图纸", "", raw).strip()
        name = _safe_part(raw if state.get("explicit_project_name") else cleaned or raw)
        if name in {".", ".."}:
            raise ValueError("请填写有效的项目名。")
        return name
    return now.strftime("%m%d") + "图纸"


def _retained_inbox_state(inbox: Path) -> Path:
    return inbox.parent / "state" / "retained_drawings.json"


def _inbox_signature(path: Path) -> list[int]:
    stat = path.stat()
    return [stat.st_ino, stat.st_size, stat.st_mtime_ns]


def pending_inbox_files(inbox: Path, *, include_pdf: bool = False) -> list[Path]:
    extensions = ARCHIVE_EXTS | ({".pdf"} if include_pdf else set())
    retained = _load_state(_retained_inbox_state(inbox))
    pending = []
    for path in sorted(inbox.iterdir()):
        try:
            if path.suffix.lower() in extensions and path.is_file() and retained.get(path.name) != _inbox_signature(path):
                pending.append(path)
        except FileNotFoundError:
            continue
    return pending


def _archive_names(state: dict, inbox: Path, *, include_pdf: bool = False) -> list[str]:
    pending = {path.name: None for path in pending_inbox_files(inbox, include_pdf=include_pdf)}
    recorded = [name for name in (state.get("files") or []) if isinstance(name, str) and name in pending]
    return list(dict.fromkeys([*recorded, *pending]))


def _is_archive_dir(member_name: str) -> bool:
    return member_name.endswith("/") or member_name.endswith("\\")


_BSDTAR_TV_RE = re.compile(
    r"^([dlcbps-]\S+)\s+\d+\s+.+?\s+(\d+)\s+"
    r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s+\d{1,2}\s+"
    r"(?:\d{2}:\d{2}|\d{4})\s+(.+)$"
)


def _bsdtar_archive_entries(archive_path: Path, bsdtar: str) -> tuple[list[tuple[str, int, bool]] | None, str]:
    env = {k: v for k, v in os.environ.items() if k != "LC_ALL"}
    env.update({"LANG": "en_US.UTF-8", "LC_TIME": "C", "LC_CTYPE": "UTF-8"})
    try:
        result = subprocess.run(
            [bsdtar, "-tvf", str(archive_path)],
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=EXTERNAL_LIST_TIMEOUT,
            check=False,
        )
    except OSError as exc:
        return None, str(exc)
    except subprocess.TimeoutExpired:
        return None, "bsdtar 读取压缩包目录超时"
    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", errors="replace").strip()
        return None, detail or f"bsdtar 读取目录失败，退出码 {result.returncode}"
    text = result.stdout.decode("utf-8", errors="replace")
    entries: list[tuple[str, int, bool]] = []
    for line in text.splitlines():
        if not line.strip():
            continue
        match = _BSDTAR_TV_RE.match(line)
        if not match:
            return None, f"bsdtar 目录输出无法解析，已拒绝落盘：{line[:120]}"
        mode, raw_size, raw_name = match.groups()
        is_dir = mode.startswith("d")
        if mode.startswith("l"):
            raw_name = raw_name.split(" -> ", 1)[0]
            size = 0
        else:
            size = int(raw_size)
        entries.append((raw_name.strip(), size, is_dir))
    return entries, ""


def _unrar_archive_entries(archive_path: Path, unrar: str) -> tuple[list[tuple[str, int, bool]] | None, str]:
    try:
        result = subprocess.run(
            [unrar, "lt", "-p-", "--", str(archive_path)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=EXTERNAL_LIST_TIMEOUT,
            check=False,
        )
    except OSError as exc:
        return None, str(exc)
    except subprocess.TimeoutExpired:
        return None, "UnRAR 读取压缩包目录超时"
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).decode("utf-8", errors="replace").strip()
        return None, detail or f"UnRAR 读取目录失败，退出码 {result.returncode}"
    text = result.stdout.decode("utf-8", errors="replace")
    entries: list[tuple[str, int, bool]] = []
    current_path = ""
    current_size = 0
    current_is_dir = False

    def flush() -> None:
        nonlocal current_path, current_size, current_is_dir
        if current_path:
            entries.append((current_path, current_size, current_is_dir))
        current_path = ""
        current_size = 0
        current_is_dir = False

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            flush()
        elif line.startswith("Name: "):
            flush()
            current_path = line.removeprefix("Name: ").strip()
        elif line.startswith("Type: "):
            current_is_dir = line.removeprefix("Type: ").strip().lower() == "directory"
        elif line.startswith("Size: "):
            raw_size = line.removeprefix("Size: ").strip()
            current_size = int(raw_size) if raw_size.isdigit() else 0
    flush()
    return entries, ""


def _external_archive_entries(archive_path: Path) -> list[tuple[str, int, bool]] | None:
    seven_zip = shutil.which("7zz") or shutil.which("7z")
    if seven_zip:
        try:
            result = subprocess.run(
                [seven_zip, "l", "-slt", "-sccUTF-8", "-p", "--", str(archive_path)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=EXTERNAL_LIST_TIMEOUT,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            result = None
        if result is not None and result.returncode == 0:
            text = result.stdout.decode("utf-8", errors="replace")
            entries: list[tuple[str, int, bool]] = []
            in_members = False
            current_path = ""
            current_size = 0
            current_is_dir = False

            def flush_current() -> None:
                nonlocal current_path, current_size, current_is_dir
                if current_path:
                    entries.append((current_path, current_size, current_is_dir))
                current_path = ""
                current_size = 0
                current_is_dir = False

            for line in text.splitlines():
                if line.startswith("----------"):
                    in_members = True
                    continue
                if not in_members:
                    continue
                if not line.strip():
                    flush_current()
                elif line.startswith("Path = "):
                    flush_current()
                    current_path = line.removeprefix("Path = ").strip()
                elif line.startswith("Size = "):
                    raw_size = line.removeprefix("Size = ").strip()
                    current_size = int(raw_size) if raw_size.isdigit() else 0
                elif line.startswith("Folder = "):
                    current_is_dir = line.removeprefix("Folder = ").strip() == "+"
                elif line.startswith("Attributes = ") and "D" in line.removeprefix("Attributes = ").split()[0:1]:
                    current_is_dir = True
            flush_current()
            if in_members:
                return entries

    unrar = shutil.which("unrar")
    if archive_path.suffix.lower() == ".rar" and unrar:
        entries, _ = _unrar_archive_entries(archive_path, unrar)
        if entries is not None:
            return entries

    bsdtar = shutil.which("bsdtar")
    if bsdtar:
        entries, _ = _bsdtar_archive_entries(archive_path, bsdtar)
        if entries is not None:
            return entries
    return None


def _external_archive_members(archive_path: Path) -> list[str]:
    entries = _external_archive_entries(archive_path)
    if entries is not None:
        return [name for name, _, _ in entries]
    return []


def _archive_member_names(archive_path: Path) -> list[str]:
    if archive_path.suffix.lower() == ".zip":
        try:
            with zipfile.ZipFile(archive_path) as archive:
                return [_zip_member_name(info) for info in archive.infolist()]
        except Exception:
            return []
    return _external_archive_members(archive_path)


def _preflight_external_archive(archive_path: Path, budget: dict[str, int]) -> None:
    entries = _external_archive_entries(archive_path)
    if entries is None:
        raise RuntimeError(f"无法在解压前读取压缩包目录（可能已加密、损坏或缺少解压工具）：{archive_path.name}")
    projected_files = budget.get("files", 0)
    projected_bytes = budget.get("bytes", 0)
    for member_name, size, is_dir in entries:
        if is_dir or _is_archive_dir(member_name):
            continue
        if _safe_extract_target(Path("."), member_name) is None:
            raise RuntimeError(f"压缩包包含不安全路径：{member_name}")
        projected_files += 1
        projected_bytes += max(0, size)
        if projected_files > MAX_EXPANDED_FILES:
            raise RuntimeError(f"递归解压文件数超过安全上限：{MAX_EXPANDED_FILES}")
        if projected_bytes > MAX_EXPANDED_BYTES:
            raise RuntimeError("递归解压后的数据量超过100GB安全上限")


def _extract_external_archive(archive_path: Path, dest: Path) -> None:
    errors: list[str] = []
    seven_zip = shutil.which("7zz") or shutil.which("7z")
    if seven_zip:
        dest.mkdir(parents=True, exist_ok=True)
        try:
            result = subprocess.run(
                [seven_zip, "x", "-y", "-bd", "-bb0", "-sccUTF-8", "-p", f"-o{dest}", "--", str(archive_path)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=EXTERNAL_EXTRACT_TIMEOUT,
                check=False,
            )
        except subprocess.TimeoutExpired:
            errors.append("7-Zip 解压超时")
        else:
            if result.returncode == 0:
                return
            detail = "\n".join(
                part.decode("utf-8", errors="replace").strip()
                for part in (result.stdout, result.stderr)
                if part.strip()
            )
            errors.append(detail or f"7-Zip 解压失败，退出码 {result.returncode}")

    unrar = shutil.which("unrar")
    if archive_path.suffix.lower() == ".rar" and unrar:
        if dest.exists():
            shutil.rmtree(dest)
        dest.mkdir(parents=True, exist_ok=True)
        try:
            result = subprocess.run(
                [unrar, "x", "-o+", "-idq", "-p-", "--", str(archive_path), f"{dest}/"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=EXTERNAL_EXTRACT_TIMEOUT,
                check=False,
            )
        except subprocess.TimeoutExpired:
            errors.append("UnRAR 解压超时")
        else:
            if result.returncode == 0:
                return
            detail = "\n".join(
                part.decode("utf-8", errors="replace").strip()
                for part in (result.stdout, result.stderr)
                if part.strip()
            )
            errors.append(detail or f"UnRAR 解压失败，退出码 {result.returncode}")

    bsdtar = shutil.which("bsdtar")
    if not bsdtar:
        detail = "\n\n".join(errors)
        raise RuntimeError(detail or "缺少 7zz/7z/unrar/bsdtar，无法解压 rar/7z")
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True, exist_ok=True)
    try:
        result = subprocess.run(
            [bsdtar, "-xf", str(archive_path), "-C", str(dest)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=EXTERNAL_EXTRACT_TIMEOUT,
            check=False,
        )
    except subprocess.TimeoutExpired:
        errors.append("bsdtar 解压超时")
        raise RuntimeError("\n\n".join(errors))
    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", errors="replace").strip()
        errors.append(detail or f"bsdtar 解压失败，退出码 {result.returncode}")
        raise RuntimeError("\n\n".join(errors))


def _safe_extract_target(dest: Path, member_name: str) -> Path | None:
    normalized = member_name.replace("\\", "/")
    parts = [part for part in normalized.split("/") if part not in {"", "."}]
    if not parts or any(part == ".." for part in parts):
        return None
    if normalized.startswith("/") or re.match(r"^[A-Za-z]:", normalized):
        return None
    if os.name == "nt" and any(
        PureWindowsPath(part).is_reserved() or part.endswith((" ", ".")) or re.search(r'[<>:"|?*\x00-\x1f]', part)
        for part in parts
    ):
        return None
    return dest.joinpath(*parts)


def _reserve_expanded_file(budget: dict[str, int], size: int) -> None:
    budget["files"] = budget.get("files", 0) + 1
    budget["bytes"] = budget.get("bytes", 0) + max(0, size)
    if budget["files"] > MAX_EXPANDED_FILES:
        raise RuntimeError(f"递归解压文件数超过安全上限：{MAX_EXPANDED_FILES}")
    if budget["bytes"] > MAX_EXPANDED_BYTES:
        raise RuntimeError("递归解压后的数据量超过100GB安全上限")


def _extract_zip_archive(
    archive_path: Path,
    dest: Path,
    budget: dict[str, int],
) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(archive_path) as archive:
        for info in archive.infolist():
            if info.is_dir():
                continue
            if ((info.external_attr >> 16) & 0o170000) == 0o120000:
                continue
            member_name = _zip_member_name(info)
            target = _safe_extract_target(dest, member_name)
            if target is None:
                continue
            _reserve_expanded_file(budget, info.file_size)
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(info) as src, target.open("wb") as dst:
                shutil.copyfileobj(src, dst, length=1024 * 1024)


def _extract_external_archive_with_budget(
    archive_path: Path,
    dest: Path,
    budget: dict[str, int],
) -> None:
    _preflight_external_archive(archive_path, budget)
    _extract_external_archive(archive_path, dest)
    for path in sorted(dest.rglob("*")):
        if path.is_symlink():
            path.unlink(missing_ok=True)
        elif path.is_file():
            _reserve_expanded_file(budget, path.stat().st_size)


def _extract_one_archive(
    archive_path: Path,
    dest: Path,
    budget: dict[str, int],
) -> None:
    if archive_path.suffix.lower() == ".zip":
        _extract_zip_archive(archive_path, dest, budget)
    else:
        _extract_external_archive_with_budget(archive_path, dest, budget)


def _nested_extract_dir(archive_path: Path) -> Path:
    base = archive_path.parent / _safe_part(archive_path.stem)
    candidate = base
    index = 2
    while candidate.exists():
        candidate = archive_path.parent / f"{base.name}_解压{index}"
        index += 1
    return candidate


def _extract_archive_tree(archive_path: Path, dest: Path) -> None:
    budget: dict[str, int] = {"files": 0, "bytes": 0}
    _extract_one_archive(archive_path, dest, budget)
    queue = [
        (path, 1)
        for path in sorted(dest.rglob("*"))
        if path.is_file() and path.suffix.lower() in ARCHIVE_EXTS
    ]
    while queue:
        nested_archive, depth = queue.pop(0)
        if not nested_archive.exists():
            continue
        relative_path = str(nested_archive.relative_to(dest))
        _, _, title, _ = _parse_original_name(nested_archive.name)
        if _ignored_folder_reason(relative_path) or ("节能" in title and "消防" not in title):
            continue
        if depth > MAX_NESTED_ARCHIVE_DEPTH:
            raise RuntimeError(f"嵌套压缩包层级超过安全上限：{MAX_NESTED_ARCHIVE_DEPTH}")
        nested_dest = _nested_extract_dir(nested_archive)
        _extract_one_archive(nested_archive, nested_dest, budget)
        nested_archive.unlink()
        queue.extend(
            (path, depth + 1)
            for path in sorted(nested_dest.rglob("*"))
            if path.is_file() and path.suffix.lower() in ARCHIVE_EXTS
        )


def _archive_contains_nested_archive(archive_path: Path) -> bool:
    try:
        return any(
            not _is_archive_dir(member_name)
            and Path(member_name).suffix.lower() in ARCHIVE_EXTS
            for member_name in _archive_member_names(archive_path)
        )
    except Exception:
        return False


def _zip_has_fire_plan(zip_path: Path) -> bool:
    try:
        for member_name in _archive_member_names(zip_path):
            name = Path(member_name).name
            if _is_archive_dir(member_name) or _is_system_path(member_name) or _ignored_folder_reason(member_name):
                continue
            normalized = _norm_for_match(_parse_original_name(name)[2])
            if (
                Path(name).suffix.lower() in DRAWING_EXTS
                and _is_fire_plumbing_plan(normalized)
                and not _is_outdoor_general_plan(normalized)
            ):
                return True
    except Exception:
        return False
    return False


def _zip_has_outdoor_fire_plan(zip_path: Path) -> bool:
    try:
        for member_name in _archive_member_names(zip_path):
            name = Path(member_name).name
            if _is_archive_dir(member_name) or _is_system_path(member_name) or _ignored_folder_reason(member_name):
                continue
            normalized = _norm_for_match(_parse_original_name(name)[2])
            if (
                Path(name).suffix.lower() in DRAWING_EXTS
                and _is_fire_plumbing_plan(normalized)
                and _is_outdoor_general_plan(normalized)
            ):
                return True
    except Exception:
        return False
    return False


def _is_fire_plumbing_system_diagram(normalized_title: str) -> bool:
    return any(
        keyword in normalized_title
        for keyword in (
            "消防系统图",
            "消防给水系统图",
            "消防系统原理图",
            "消防给水系统原理图",
        )
    )


def _zip_has_fire_plumbing_system_diagram(zip_path: Path) -> bool:
    try:
        for member_name in _archive_member_names(zip_path):
            name = Path(member_name).name
            if _is_archive_dir(member_name) or _is_system_path(member_name):
                continue
            normalized = _norm_for_match(name)
            if (
                Path(name).suffix.lower() in DRAWING_EXTS
                and _is_fire_plumbing_system_diagram(normalized)
            ):
                return True
    except Exception:
        return False
    return False


def _zip_has_fire_plumbing_description(zip_path: Path) -> bool:
    try:
        for member_name in _archive_member_names(zip_path):
            name = Path(member_name).name
            if _is_archive_dir(member_name) or _is_system_path(member_name):
                continue
            normalized = _norm_for_match(name)
            if Path(name).suffix.lower() in DRAWING_EXTS and _is_fire_plumbing_description_title(normalized):
                return True
    except Exception:
        return False
    return False


def _zip_has_emergency_lighting_plan(zip_path: Path) -> bool:
    try:
        for member_name in _archive_member_names(zip_path):
            name = Path(member_name).name
            if _is_archive_dir(member_name) or _is_system_path(member_name):
                continue
            if Path(name).suffix.lower() in DRAWING_EXTS and "应急照明平面图" in _norm_for_match(name):
                return True
    except Exception:
        return False
    return False


def _zip_has_lighting_plan(zip_path: Path) -> bool:
    try:
        for member_name in _archive_member_names(zip_path):
            name = Path(member_name).name
            if _is_archive_dir(member_name) or _is_system_path(member_name):
                continue
            if Path(name).suffix.lower() in DRAWING_EXTS and "照明平面图" in _norm_for_match(name):
                return True
    except Exception:
        return False
    return False


def _zip_has_fire_or_alarm_plan(zip_path: Path) -> bool:
    try:
        for member_name in _archive_member_names(zip_path):
            name = Path(member_name).name
            if _is_archive_dir(member_name) or _is_system_path(member_name):
                continue
            normalized = _norm_for_match(name)
            if (
                Path(name).suffix.lower() in DRAWING_EXTS
                and (
                    "消防平面图" in normalized
                    or "报警平面图" in normalized
                    or "报警系统图" in normalized
                    or "火灾自动报警" in normalized
                    or "自动报警" in normalized
                )
            ):
                return True
    except Exception:
        return False
    return False


def _zip_has_smoke_exhaust_plan(zip_path: Path) -> bool:
    try:
        for member_name in _archive_member_names(zip_path):
            name = Path(member_name).name
            if _is_archive_dir(member_name) or _is_system_path(member_name):
                continue
            normalized = _norm_for_match(name)
            if (
                Path(name).suffix.lower() in DRAWING_EXTS
                and any(
                    keyword in normalized
                    for keyword in ("防排烟平面图", "排烟平面图", "防烟排烟平面图")
                )
            ):
                return True
    except Exception:
        return False
    return False


def _drawing_group_flags(
    member_names: list[str], *, confirmed_titles: list[str] | None = None
) -> tuple[bool, bool, bool, bool, bool, bool, bool, bool]:
    normalized_names = [_norm_for_match(title) for title in confirmed_titles] if confirmed_titles is not None else [
        _norm_for_match(_parse_original_name(Path(name).name)[2])
        for name in member_names
        if Path(name).suffix.lower() in DRAWING_EXTS and not _is_system_path(name) and not _ignored_folder_reason(name)
    ]
    plumbing_has_fire_plan = any(
        _is_fire_plumbing_plan(name) and not _is_outdoor_general_plan(name)
        for name in normalized_names
    )
    plumbing_has_outdoor_fire_plan = any(
        _is_fire_plumbing_plan(name) and _is_outdoor_general_plan(name)
        for name in normalized_names
    )
    plumbing_has_fire_system_diagram = any(
        _is_fire_plumbing_system_diagram(name)
        for name in normalized_names
    )
    plumbing_has_fire_description = any(
        _is_fire_plumbing_description_title(name)
        for name in normalized_names
    )
    electrical_has_emergency_lighting_plan = any(
        "应急照明平面图" in name
        for name in normalized_names
    )
    electrical_has_lighting_plan = any(
        "照明平面图" in name
        for name in normalized_names
    )
    electrical_has_fire_or_alarm_plan = any(
        any(
            keyword in name
            for keyword in (
                "消防平面图",
                "报警平面图",
                "报警系统图",
                "火灾自动报警",
                "自动报警",
            )
        )
        for name in normalized_names
    )
    hvac_has_smoke_exhaust_plan = any(
        any(
            keyword in name
            for keyword in ("防排烟平面图", "排烟平面图", "防烟排烟平面图")
        )
        for name in normalized_names
    )
    return (
        plumbing_has_fire_plan,
        plumbing_has_fire_system_diagram,
        plumbing_has_fire_description,
        electrical_has_emergency_lighting_plan,
        electrical_has_lighting_plan,
        electrical_has_fire_or_alarm_plan,
        hvac_has_smoke_exhaust_plan,
        plumbing_has_outdoor_fire_plan,
    )


def _plumbing_plan_group_key(
    member_name: str,
    source_building: str,
    source_discipline: str,
    aliases: dict[str, str],
) -> tuple[str, str, str]:
    context_building, context_discipline = _parse_member_context(member_name, aliases)
    named_building, code, renamed, _ = _parse_original_name(Path(member_name).name)
    building = next((
        candidate for candidate in (context_building, named_building, source_building)
        if candidate and candidate != "待确认" and not _is_noise_building_part(candidate)
    ), "")
    discipline = _drawing_discipline(
        Path(member_name).name, renamed, context_discipline, source_discipline, filename_code=code,
    )
    return str(Path(member_name).parent), _norm_for_match(building), discipline


def _plumbing_plan_scopes(
    member_names: list[str],
    source_building: str,
    source_discipline: str,
    aliases: dict[str, str],
) -> dict[tuple[str, str, str], tuple[bool, bool]]:
    scopes: dict[tuple[str, str, str], tuple[bool, bool]] = {}
    for name in member_names:
        if Path(name).suffix.lower() not in DRAWING_EXTS or _is_system_path(name) or _ignored_folder_reason(name):
            continue
        key = _plumbing_plan_group_key(name, source_building, source_discipline, aliases)
        if key[2] != "给排水":
            continue
        title = _norm_for_match(_parse_original_name(Path(name).name)[2])
        if not _is_fire_plumbing_plan(title) or _delete_reason(name, key[2], title):
            continue
        indoor, outdoor = scopes.get(key, (False, False))
        is_outdoor = _is_outdoor_general_plan(title)
        scopes[key] = (indoor or not is_outdoor, outdoor or is_outdoor)
    return scopes


def _split_name_parts(value: str) -> list[str]:
    return [part.strip() for part in re.split(r"[_\s]+", value or "") if part.strip()]


def _dedupe_parts(parts: list[str]) -> list[str]:
    result: list[str] = []
    seen = set()
    for part in parts:
        key = _norm_for_match(part)
        if key and key not in seen:
            result.append(part)
            seen.add(key)
    return result


def _building_labels_from_text(value: str) -> list[str]:
    """Extract explicit building labels without treating arbitrary numbers as buildings."""
    normalized = unicodedata.normalize("NFKC", value or "")
    pattern = re.compile(
        r"(?<![A-Za-z0-9])"
        r"([A-Za-z]?\d+[A-Za-z]?|[一二三四五六七八九十]+)\s*"
        r"([#＃号]\s*)?"
        r"(厂房|住宅|宿舍|公寓|教学楼|实验楼|办公楼|综合楼|楼|栋)",
        flags=re.IGNORECASE,
    )
    labels: list[str] = []
    for match in pattern.finditer(normalized):
        number, marker, kind = match.groups()
        normalized_marker = unicodedata.normalize("NFKC", marker or "").strip()
        marker_text = "#" if normalized_marker == "#" else ("号" if normalized_marker == "号" else "")
        label = f"{number}{marker_text}{kind}"
        if label not in labels:
            labels.append(label)
    return labels


def _numeric_building_aliases(value: str) -> dict[str, str]:
    aliases: dict[str, str] = {}
    for label in _building_labels_from_text(value):
        match = re.match(r"^([A-Za-z]?\d+[A-Za-z]?)", label, flags=re.IGNORECASE)
        if match:
            aliases[_norm_for_match(match.group(1))] = label
    return aliases


def _parse_zip_stem(stem: str) -> tuple[str, str]:
    discipline = _discipline_from_text(stem)
    explicit_buildings = _building_labels_from_text(stem)
    if len(explicit_buildings) > 1:
        return "", discipline
    if len(explicit_buildings) == 1:
        return explicit_buildings[0], discipline
    if not discipline:
        return _compact_building_name(stem), ""

    pattern = r"(?:^|[_\s-])" + re.escape(discipline) + r"(?:$|[_\s-])"
    candidates = [
        part
        for part in _split_name_parts(re.sub(pattern, "_", stem))
        if _discipline_from_text(part) != discipline and not _is_noise_building_part(part)
    ]
    building = "、".join(_dedupe_parts(candidates))
    return _compact_building_name(building) if building else "", discipline


_DISCIPLINE_FOLDER_LABELS = {"建筑", "装修", "电气", "给排水", "暖通", "幕墙", "强电", "弱电"}


def _parse_member_context(
    member_name: str,
    numeric_building_aliases: dict[str, str] | None = None,
) -> tuple[str, str]:
    parts = list(Path(member_name).parts[:-1])
    building = ""
    discipline = ""
    explicit_discipline = ""
    numeric_building_aliases = numeric_building_aliases or {}

    for part in parts:
        numeric_building = numeric_building_aliases.get(_norm_for_match(part))
        if numeric_building:
            building = numeric_building
            continue
        if part in {".", "", "主体", "总包"} or _is_noise_building_part(part):
            continue
        # An expanded drawing wrapper contains sheet metadata, not a new building.
        if re.match(r"^.+_\d+_[^_]+_", part):
            continue
        tokens = _split_name_parts(part)
        explicit_labels = {
            _discipline_from_text(label)
            for token in tokens if (label := _norm_for_match(token)) in _DISCIPLINE_FOLDER_LABELS
        }
        found_discipline = _discipline_from_text(part)
        if len(explicit_labels) == 1:
            # A discipline directory may sit inside a project wrapper named 装修.
            found_discipline = explicit_discipline = next(iter(explicit_labels))
        if found_discipline and not discipline:
            discipline = found_discipline

        candidates = [
            token
            for token in tokens
            if _discipline_from_text(token) != found_discipline
            and not _is_noise_building_part(token)
            and token not in {"主体", "总包"}
        ]
        if candidates:
            candidate = _clean_context_building_part(candidates[-1])
            if candidate and candidate not in {"主体", "总包"}:
                building = _prefer_building_name(building, _compact_building_name(candidate))
        elif not found_discipline:
            candidate = _clean_context_building_part(part)
            if candidate and candidate not in {"主体", "总包"}:
                building = _prefer_building_name(building, _compact_building_name(candidate))

    return building, explicit_discipline or discipline


def _prefer_building_name(current: str, candidate: str) -> str:
    candidate = _safe_part(candidate)
    if not candidate or candidate == "待确认" or _is_noise_building_part(candidate):
        return current
    if not current:
        return candidate
    current_key = _norm_for_match(current)
    candidate_key = _norm_for_match(candidate)
    if current_key == candidate_key:
        return current
    if re.search(r"[a-z0-9]+区", current_key) and not re.search(r"[a-z0-9]+区", candidate_key):
        return current
    if re.search(r"[a-z0-9]+区", candidate_key) and not re.search(r"[a-z0-9]+区", current_key):
        return candidate
    if "新熙花园" in current_key and "新熙花园" not in candidate_key:
        return candidate
    if len(candidate_key) < len(current_key) and any(word in candidate_key for word in ("住宅", "宿舍", "半地下室", "楼", "区")):
        return candidate
    return current


def _clean_context_building_part(value: str) -> str:
    value = _safe_part(value)
    value = re.sub(r"\(\d+\)$", "", value).strip()
    value = re.sub(r"（\d+）$", "", value).strip()
    return value


def _discipline_from_text(text: str) -> str:
    compact = _norm_for_match(text)
    if "幕墙" in compact:
        return "幕墙"
    if (
        "电气" in compact
        or "强电施" in compact
        or "弱电施" in compact
        or re.search(r"电施\d*$", compact)
        or compact in {"电", "强电", "弱电", "电施", "报警", "消防报警", "火灾报警", "配电", "供配电"}
        or any(
            keyword in compact
            for keyword in (
                "火灾自动报警",
                "自动报警",
                "火灾报警",
                "报警平面图",
                "报警系统图",
                "配电系统图",
                "配电箱系统图",
                "配电平面图",
                "配电干线",
                "插座平面图",
                "光纤",
                "消防设备电源监控",
                "防火门监控",
                "电气火灾监控",
                "余压检测",
                "应急照明",
                "照明",
                "疏散指示",
                "照明配电",
            )
        )
    ):
        return "电气"
    if (
        "给排水" in compact
        or "给排" in compact
        or "给水" in compact
        or "排水" in compact
        or "消防水" in compact
        or "消防给水" in compact
        or "水施" in compact
        or compact in {"水消防", "水消", "消水", "消水改"}
    ):
        return "给排水"
    if "暖通" in compact or "通风" in compact or "防排烟" in compact or "暖施" in compact:
        return "暖通"
    if "装修" in compact or "装饰" in compact or "室内施" in compact or "装施" in compact:
        return "装修"
    if "建筑" in compact or "建施" in compact:
        return "建筑"
    return ""


def _fallback_discipline_from_title(title: str) -> str:
    compact = _norm_for_match(title)
    title_path = Path(compact)
    if (title_path.stem if title_path.suffix in DRAWING_EXTS else compact) in _GENERAL_SITE_PLAN_TITLES:
        return "建筑"
    if re.search(r"消防(?:设计)?(?:说明)?专篇", compact):
        return "建筑"
    if "平面图" in compact and _floor_code(compact) and not _has_non_architectural_system_word(compact):
        return "建筑"
    return ""


def _has_non_architectural_system_word(compact_title: str) -> bool:
    system_words = (
        "消防",
        "报警",
        "给排",
        "给水",
        "排水",
        "消防水",
        "消火栓",
        "喷淋",
        "自动喷水",
        "照明",
        "配电",
        "强电",
        "弱电",
        "电气",
        "电力",
        "防排烟",
        "排烟",
        "送风",
        "通风",
        "暖通",
        "空调",
        "幕墙",
    )
    return any(word in compact_title for word in system_words)


_DESIGN_EXPORT_CODE = r"[A-Z]\d{3,}[A-Z]\d+-([AEMPT])\d{4}(?:-(?:[A-Z]?\d{3,5}|F)?)?-?"
_DESIGN_EXPORT_DISCIPLINES = {"A": "建筑", "E": "电气", "M": "暖通", "P": "给排水", "T": "电气"}


def _discipline_from_code(code: str) -> str:
    code = unicodedata.normalize("NFKC", code or "").strip().upper()
    exported = re.fullmatch(_DESIGN_EXPORT_CODE, code)
    if exported:
        return _DESIGN_EXPORT_DISCIPLINES[exported[1]]
    chinese = re.fullmatch(r"(电施|强电施|弱电施|建施|水施|消水施|消水改|暖施|装施)[-‐‑–—_.]?\d+[A-Z0-9.-]*", code)
    if chinese:
        return _discipline_from_text(chinese[1])
    code = re.sub(r"^\d{1,3}-(?=[A-Z]+-)", "", code)
    match = re.fullmatch(r"([A-Z]+)(?:[-_‐‑–—](?:[A-Z]+-)*[\dA-Z][\dA-Z.\-]*|\d[\dA-Z.\-]*)?", code)
    if not match:
        return ""
    prefix = match[1]
    if prefix in {"DX", "DS", "DF", "DK", "DQ", "BJ", "DKZ", "EL", "XD", "RD"}:
        return "电气"
    if prefix in {"S", "SS", "XS", "SXF", "XSS", "KS", "JPS", "SKZ"}:
        return "给排水"
    if prefix in {"N", "NT", "NS", "TS"}:
        return "暖通"
    if prefix in {"J", "JS", "JZ"}:
        return "建筑"
    return ""


def _drawing_discipline(
    name: str, title: str, context: str, package: str, *,
    code: str = "", titleblock: str = "", filename_code: str = "",
) -> str:
    return (
        _discipline_from_text(titleblock)
        or context
        or _discipline_from_code(code)
        or _discipline_from_text(name)
        or _discipline_from_text(title)
        or package
        or _discipline_from_code(filename_code)
        or _fallback_discipline_from_title(title)
    )


def _strip_before_drawing_title(value: str) -> str:
    stem = re.sub(r"[_\s]+", " ", value or "").strip()
    if not stem:
        return stem

    candidates: list[int] = []
    floor = (
        r"(?:地下[一二两三四五六七八九十\d]+层|负[一二两三四五六七八九十\d]+层|"
        r"[一二两三四五六七八九十\d]+(?:至|到|[-~～])?[一二两三四五六七八九十\d]*层|"
        r"首层|屋顶层|天面|屋面|屋顶|标准层|夹层)"
    )
    drawing_tail = (
        r"(?:平面图|布置图|示意图|系统图|原理图|展开原理图|设计说明|说明|"
        r"施工说明|通用说明|统一说明|图例说明|图例|总构架图|构架图|专篇|"
        r"材料表|设备表|器材表|大样|详图|剖面图|立面图|目录)"
    )
    title_patterns = (
        rf"{floor}.{{0,45}}{drawing_tail}",
        r"(?:火灾自动报警|自动报警|消防联动|消防给水|消防|给排水及消防|给排水|消火栓|"
        r"自动喷淋|喷淋|防排烟|防烟|排烟|送风|通风|空调|暖通|应急照明|"
        r"医气|普通照明|照明|配电箱|配电|电力|弱电|强电|电气火灾监控|"
        r"消防设备电源监控|电源监控|防火门监控|集中控制应急疏散指示|"
        r"电气|竖向干线|变电所|门窗表|门窗大样|墙身大样|节点大样|楼电梯大样)"
        rf".{{0,45}}{drawing_tail}",
        r"(?:图纸目录|设计说明|强电设计说明|弱电设计说明|暖通设计说明|消防专篇|"
        r"图例说明|图例|总构架图|构架图|安全生产专篇|"
        r"主要设备及材料表|主要设备表|主要材料表|主要器材表|设备表|材料表|器材表)",
        r"(?:\d+\s*[~～\-]\s*\d+轴|[A-Za-zＡ-Ｚ]\s*[~～\-]\s*[A-Za-zＡ-Ｚ]轴).{0,35}立面图",
        r"\d+\s*[-－]\s*\d+剖面图",
        r"(?:节点大样|墙身大样|楼电梯大样|门窗表|门窗大样)",
    )
    for pattern in title_patterns:
        match = re.search(pattern, stem, flags=re.IGNORECASE)
        if match:
            candidates.append(match.start())

    for match in re.finditer(r"[_—–-]\s*", stem):
        tail = stem[match.end():].strip()
        if re.match(rf"(?:{floor}|图纸目录|设计说明|主要|火灾|消防|给排水|消火栓|自动喷淋|喷淋|防排烟|通风|空调|暖通|医气|应急照明|普通照明|照明|配电|电力|弱电|强电|电气|节点|墙身|楼电梯|门窗)", tail):
            candidates.append(match.end())

    if not candidates:
        return stem

    start = min(index for index in candidates if index >= 0)
    start = _extend_start_to_area_prefix(stem, start)
    cleaned = stem[start:].strip()
    cleaned = re.sub(r"^[\s_\-—–、，,：:（）()]+", "", cleaned).strip()
    return cleaned or stem


def _extend_start_to_area_prefix(stem: str, start: int) -> int:
    if start <= 0:
        return start
    prefix = stem[:start].rstrip()
    if not prefix:
        return start

    separators = [prefix.rfind(mark) for mark in (" ", "_", "—", "–", "-", "：", ":")]
    segment_start = max(separators) + 1
    segment = prefix[segment_start:].strip().rstrip("、，,")
    if not segment:
        return start
    if _looks_like_area_prefix(segment):
        return segment_start
    return start


def _looks_like_area_prefix(value: str) -> bool:
    compact = _norm_for_match(value)
    if not compact:
        return False
    if re.search(r"(宿舍|公寓|教学楼|实验楼|办公楼|食堂|后勤楼|楼栋)[a-z0-9一二三四五六七八九十]{1,4}(栋|区|座)?$", compact):
        return True
    if re.search(r"[a-z0-9一二三四五六七八九十]{1,4}(栋|区|座)$", compact):
        return True
    if re.search(r"(宿舍|公寓|教学楼|实验楼|办公楼|食堂|后勤楼|楼栋)[a-z0-9一二三四五六七八九十]{1,4}(栋|区|座)?", compact):
        return True
    if re.search(r"[a-z0-9一二三四五六七八九十]{1,4}(栋|区|座)", compact):
        return True
    if re.fullmatch(r"[a-z]{1,4}", compact):
        return True
    return False


def _parse_original_name(filename: str) -> tuple[str, str, str, str]:
    stem = Path(filename).stem
    ext = Path(filename).suffix
    parts = stem.split("_", 3)
    if len(parts) >= 4 and parts[1].strip().isdigit():
        outer_building = _compact_building_name(parts[0])
        outer_code = parts[2].strip()
        title = re.sub(r"[_\s]+", " ", parts[3]).strip()
        dashed = _parse_dashed_original_stem(title, ext)
        if dashed:
            building, code, renamed, status = dashed
            return building or outer_building, code or outer_code, renamed, status
        # The structured prefix already isolates the title; do not truncate it again.
        return outer_building, outer_code, _safe_part(title) + ext, ""

    dashed = _parse_dashed_original_stem(stem, ext)
    if dashed:
        return dashed
    coded = _parse_coded_original_stem(stem, ext)
    if coded:
        return coded
    cleaned = _strip_before_drawing_title(stem)
    if cleaned and cleaned != stem:
        status = "" if _is_reliable_drawing_title(cleaned) else "待复核命名"
        return "", "", _safe_part(cleaned) + ext, status
    if _is_reliable_drawing_title(stem):
        return "", "", filename, ""
    return "", "", filename, "待复核命名"


def _is_reliable_drawing_title(value: str) -> bool:
    compact = _norm_for_match(Path(value).stem)
    if "消防专篇" in compact:
        return True
    if any(kind in compact for kind in ("平面图", "布置图", "示意图")) and _floor_code(compact):
        return True
    if any(kind in compact for kind in (
        "系统图", "原理图", "设计说明", "施工说明", "通用说明", "统一说明",
        "系统说明", "图例", "构架图", "专篇", "材料表", "设备表", "大样",
        "详图", "剖面图", "立面图", "做法表",
    )):
        return True
    return False


def _parse_dashed_original_stem(stem: str, ext: str) -> tuple[str, str, str, str] | None:
    dash_parts = [part.strip() for part in re.split(r"[—–]+", stem) if part.strip()]
    if len(dash_parts) >= 4 and _discipline_from_text(dash_parts[0]):
        building = _compact_building_name(dash_parts[1])
        code = dash_parts[2].strip()
        title = " ".join(dash_parts[3:]).strip()
        title = _strip_leading_building(title, building)
        title = _strip_before_drawing_title(title)
        return building, code, _safe_part(title) + ext, ""
    return None


def _parse_coded_original_stem(stem: str, ext: str) -> tuple[str, str, str, str] | None:
    work = stem.strip()
    code = ""
    exported = re.match(rf"^(?P<code>{_DESIGN_EXPORT_CODE})_+\s*(?P<title>.+)$", work, flags=re.I)
    if exported:
        return "", exported["code"].rstrip("-"), _safe_part(exported["title"]) + ext, ""
    match = re.match(r"^\d+_([A-Za-z]+-\d+[A-Za-z0-9.\-]*)_\s*(.+)$", work)
    if match:
        # The drawing number is already separated from the full title by the export format.
        return "", match[1], _safe_part(match[2]) + ext, ""

    serial = re.fullmatch(
        r"(?P<code>[A-Z]{1,6}[-‐‑–—]\d{1,4}[A-Z]?)[-‐‑–—]\s*(?P<title>[^\W\d_].+)", work, re.I,
    )
    if serial and _discipline_from_code(serial["code"]):
        return "", serial["code"], _safe_part(serial["title"]) + ext, ""

    dash_parts = [part.strip() for part in re.split(r"[—–]+", work) if part.strip()]
    if len(dash_parts) >= 2 and _looks_like_sheet_code(dash_parts[0]):
        code = code or dash_parts[0]
        title = " ".join(dash_parts[1:]).strip()
        title = _strip_before_drawing_title(title)
        return "", code, _safe_part(title) + ext, ""

    return None


def _looks_like_sheet_code(value: str) -> bool:
    compact = _norm_for_match(value)
    if re.fullmatch(r"\d{2,}[-－]\d{2,}", compact):
        return True
    if re.fullmatch(r"(?:强电施|弱电施|建施|水施|暖施|室内施|装施)?\d{2,}[-－]\d{2,}", compact):
        return True
    return False


_CHINESE_DIGITS = {
    "零": 0,
    "〇": 0,
    "一": 1,
    "二": 2,
    "两": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
}
_FLOOR_LIST = re.compile(r"([一二两三四五六七八九十\d]+)(?:[、，,及与至到~～-]+[一二两三四五六七八九十\d]+)+层")
_FLOOR_NUMBER = r"[一二两三四五六七八九十\d]+"
_PLAN_FLOOR_PREFIX = re.compile(
    rf"^(?:首层|(?:屋面|屋顶|天面)层?|(?:地下|负|b|-)?{_FLOOR_NUMBER}"
    rf"(?:[层f]?[至到~、,-]{_FLOOR_NUMBER})*[层f])"
)
_COMBINED_VIEW_END = re.compile(r"平面图|布置图|立面图|剖面图|系统示意图|系统图|原理图")


def _chinese_number(value: str) -> int | None:
    value = (value or "").strip()
    if not value:
        return None
    if value.isdigit():
        return int(value)
    if value == "十":
        return 10
    if "十" in value:
        left, right = value.split("十", 1)
        tens = _CHINESE_DIGITS.get(left, 1 if not left else None)
        ones = _CHINESE_DIGITS.get(right, 0 if not right else None)
        if tens is None or ones is None:
            return None
        return tens * 10 + ones
    if len(value) == 1:
        return _CHINESE_DIGITS.get(value)
    return None


def _floor_code(title: str) -> str:
    raw = unicodedata.normalize("NFKC", title or "").lower()
    compact = _norm_for_match(title)
    views = list(_COMBINED_VIEW_END.finditer(raw))
    if len(views) > 1:
        first_floor = _floor_code(raw[:views[0].end()])
        if first_floor:
            return first_floor
    if any(word in compact for word in ("天面", "屋面", "屋顶")):
        return "98"

    match = re.search(r"地下([一二两三四五六七八九十\d]+)层", compact)
    if match:
        number = _chinese_number(match.group(1))
        if number is not None:
            return f"B{number}"

    match = re.search(r"负([一二两三四五六七八九十\d]+)层", compact)
    if match:
        number = _chinese_number(match.group(1))
        if number is not None:
            return f"B{number}"

    if "首层" in compact:
        return "01"

    match = _FLOOR_LIST.search(compact)
    if match:
        number = _chinese_number(match.group(1))
        if number is not None:
            return f"{number:02d}"

    spaced = re.search(
        r"(?<![a-z0-9间楼号#])([一二两三四五六七八九十]+|[1-9]\d?)\s+"
        r"([一二两三四五六七八九十]+|[1-9]\d?)"
        r"(?:\s+(?:[一二两三四五六七八九十]+|[1-9]\d?))*(?:f(?![a-z0-9])|层)",
        raw,
    )
    if spaced:
        first = _chinese_number(spaced.group(1))
        second = _chinese_number(spaced.group(2))
        if first is not None and second is not None and 1 <= first < second <= 99:
            return f"{first:02d}"

    arabic = re.search(
        r"(?<!\d)([1-9]\d*)(?:f)?(?:\s*[-~～至到、，,]+\s*(?:[1-9]\d*)(?:f|层)|f(?![a-z0-9])|层)",
        raw,
    ) or re.search(
        r"(?<!\d)([1-9]\d*)(?:f)?(?:[-~～至到、，,]+(?:[1-9]\d*)(?:f|层)|f(?![a-z0-9])|层)",
        compact,
    )
    if arabic:
        return f"{int(arabic.group(1)):02d}"

    match = re.search(r"([一二两三四五六七八九十\d]+)(?:至|到|[-~～])([一二两三四五六七八九十\d]+)层", compact)
    if match:
        number = _chinese_number(match.group(1))
        if number is not None:
            return f"{number:02d}"

    match = re.search(r"([一二两三四五六七八九])([一二两三四五六七八九])层", compact)
    if match:
        number = _chinese_number(match.group(1))
        if number is not None:
            return f"{number:02d}"

    match = re.search(r"([一二两三四五六七八九十\d]+)层", compact)
    if match:
        number = _chinese_number(match.group(1))
        if number is not None:
            return f"{number:02d}"

    match = re.search(r"([1-9]\d*)f\b", compact)
    if match:
        return f"{int(match.group(1)):02d}"

    return ""


def _category_code(title: str, discipline: str) -> str:
    compact = _norm_for_match(title)
    if "应急照明" in compact:
        return "Y"
    if "照明" in compact:
        return "Y"
    if "配电" in compact:
        return "E"
    if "喷淋" in compact or "自动喷水" in compact:
        return "P"
    if "火灾自动报警" in compact or "自动报警" in compact or "报警平面" in compact:
        return "B"
    if discipline == "电气" and "平面" in compact and any(word in compact for word in ("消防", "消火栓线路")):
        return "B"
    if "消防给水" in compact or "消火栓" in compact:
        return "X"
    if discipline == "给排水" and "消防" in compact and "平面" in compact:
        return "X"
    if "防排烟" in compact or "排烟" in compact or "送风" in compact:
        return "F"
    if discipline in {"建筑", "装修"} and "平面" in compact:
        return "J"
    return ""


def _unknown_plan_group_key(title: str) -> str:
    compact = _norm_for_match(Path(title).stem)
    views = list(_COMBINED_VIEW_END.finditer(compact))
    if len(views) > 1:
        compact = compact[:views[0].end()]
    compact = re.sub(r"^[\u4e00-\u9fff]{1,4}施", "", compact)
    compact = re.sub(r".*?[—–]", "", compact)
    compact = re.sub(r"^\d{1,3}[-–—]\d{1,4}", "", compact)
    compact = re.sub(r"地下[一二两三四五六七八九十\d]+层", "", compact)
    compact = re.sub(r"[一二两三四五六七八九十\d]+(?:至|到|[-~～])[一二两三四五六七八九十\d]+层", "", compact)
    compact = _FLOOR_LIST.sub("", compact)
    compact = re.sub(r"[一二两三四五六七八九十\d]+层", "", compact)
    compact = re.sub(r"(?:天面|屋面|屋顶)层?", "", compact)
    compact = re.sub(r"[1-9]\d*f", "", compact)
    for token in ("首层", "平面图", "平面", "布置", "管道", "图"):
        compact = compact.replace(token, "")
    compact = compact.replace("示意", "")
    compact = re.sub(r"第[一二两三四五六七八九十\d]+版", "", compact)
    compact = re.sub(r"\d+(?:kb|mb)$", "", compact)
    compact = re.sub(r"变更|版|[-_（）()，,、:：]+", "", compact)
    return compact or "其他"


def _unknown_plan_prefix(title: str, discipline: str, groups: dict[str, dict[str, str]]) -> str:
    discipline_key = discipline or "待确认专业"
    by_group = groups.setdefault(discipline_key, {})
    group_key = _unknown_plan_group_key(title)
    if group_key not in by_group:
        index = len(by_group)
        by_group[group_key] = UNKNOWN_PLAN_PREFIXES[index % len(UNKNOWN_PLAN_PREFIXES)]
    return by_group[group_key]


def _sort_prefixed_name(filename: str, discipline: str, unknown_plan_groups: dict[str, dict[str, str]] | None = None) -> str:
    path = Path(filename)
    stem = path.stem
    ext = path.suffix
    if re.match(r"^[A-Z](?:\d{2}|B\d)_", stem, flags=re.IGNORECASE):
        return filename

    compact = _norm_for_match(stem)
    if not any(kind in compact for kind in ("平面图", "布置图", "示意图")):
        return filename

    category = _category_code(stem, discipline)
    floor = _floor_code(stem)
    if floor:
        if not category:
            category = _unknown_plan_prefix(stem, discipline, unknown_plan_groups if unknown_plan_groups is not None else {})
        return f"{category}{floor}_{stem}{ext}"

    return filename


def _strip_leading_building(title: str, building: str) -> str:
    title = (title or "").strip()
    building = (building or "").strip()
    if not title or not building:
        return title
    normalized_title = _norm_for_match(title)
    normalized_building = _norm_for_match(building)
    if not normalized_title.startswith(normalized_building):
        return title
    stripped = title[len(building):]
    if _looks_like_area_title_tail(stripped):
        return title
    stripped = re.sub(r"^[\s_\-、，,：:（）()]+", "", stripped).strip()
    return stripped or title


def _looks_like_area_title_tail(value: str) -> bool:
    compact = _norm_for_match(value)
    if not compact:
        return False
    floor = r"(?:地下[一二两三四五六七八九十\d]+层|[一二两三四五六七八九十\d]+[、，,]?[一二两三四五六七八九十\d]*层|首层|屋顶层|天面|屋面|屋顶|标准层|夹层)"
    return bool(re.match(rf"^[a-z0-9一二三四五六七八九十]{{1,4}}(?:栋|区|座)?{floor}", compact))


def _strip_confirmed_building(title: str, building: str) -> str:
    if not building or _is_noise_building_part(building):
        return title
    key = _norm_for_match(building)
    for end in range(1, len(title) + 1):
        prefix = _norm_for_match(title[:end])
        if prefix == key:
            remainder = title[end:].strip()
            # A shared subproject may be printed as 公寓-2、公寓-3 or 公寓-2、-3.
            number = r"[-‐‑–—−－]\s*\d{1,4}"
            repeated = re.escape(building)
            group = re.match(rf"{number}(?:\s*[、，,]\s*(?:{repeated})?{number})+", remainder, re.I)
            if group:
                remainder = re.sub(r"^层(?=[\u3400-\u9fff])", "", remainder[group.end():].strip())
            area_prefix = re.match(r"(?:[A-Za-z][A-Za-z0-9]*|[一二三四五六七八九十\d]{1,4}(?:栋|区|座))", remainder)
            if not remainder or (area_prefix and _looks_like_area_title_tail(remainder)):
                return title
            return re.sub(r"^[\s_、，,:：—–-]+", "", remainder).strip() or title
        if len(prefix) > len(key):
            break
    return title


def _title_integrity_reason(original_name: str, renamed: str, output_name: str, building: str = "") -> str:
    parts = Path(original_name).stem.split("_", 3)
    if len(parts) == 4 and parts[1].strip().isdigit():
        expected = re.sub(r"[_\s]+", " ", parts[3]).strip()
        expected = _strip_confirmed_building(expected, building)
        if not _parse_dashed_original_stem(expected, Path(original_name).suffix):
            if _norm_for_match(expected) not in _norm_for_match(Path(renamed).stem):
                return "待复核命名：原图标题信息丢失"
    prefix = re.match(r"^[A-Z](\d{2}|B\d+)_", output_name)
    floor = _floor_code(Path(renamed).stem)
    if prefix and floor and prefix.group(1) != floor:
        return "待复核排序：编号与标题楼层不一致"
    if floor and not prefix and any(kind in renamed for kind in ("平面图", "布置图", "示意图")):
        return "待复核排序：楼层图缺少编号"
    return ""


def _unique_path(path: Path) -> Path:
    if not path.exists():
        return path
    stem = path.stem
    suffix = path.suffix
    idx = 2
    while True:
        candidate = path.with_name(f"{stem}（{idx}）{suffix}")
        if not candidate.exists():
            return candidate
        idx += 1


def _write_manifest(rows: list[dict], path: Path, *, automatic: bool = False) -> None:
    fields = [
        "原始压缩包",
        "原始路径",
        "原始文件名",
        "原PDF页码",
        "图签图名",
        "图签图号",
        "图签单体",
        "图签专业",
        "命名依据",
        *(["整理图名", "整理图号", "图号依据"] if automatic else []),
        "判断项目名",
        "判断单体",
        "判断专业",
        "输出相对路径",
        "输出文件名",
        "状态",
        "说明" if automatic else "剔除关键词或待复核原因",
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            writer.writerow({field: row.get("剔除关键词或待复核原因" if field == "说明" else field, "")
                             for field in fields})


def _zip_dir(source_dir: Path, zip_path: Path) -> None:
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    if zip_path.exists():
        zip_path.unlink()
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, allowZip64=True) as archive:
        for path in sorted(source_dir.rglob("*")):
            if path.is_file():
                archive.write(path, path.relative_to(source_dir))


def _archive_discipline(filename: str) -> str:
    directory_parts = Path(filename).parts[:-1]
    for discipline in DISCIPLINE_ORDER[:-1]:
        if discipline in directory_parts:
            return discipline
    return "其他"


def _pair_discipline_groups(
    grouped: dict[str, list[zipfile.ZipInfo]],
) -> list[tuple[list[str], list[zipfile.ZipInfo]]]:
    pending = sorted(
        grouped,
        key=lambda name: (
            -sum(info.compress_size for info in grouped[name]),
            DISCIPLINE_ORDER.index(name) if name in DISCIPLINE_ORDER else len(DISCIPLINE_ORDER),
            name,
        ),
    )
    batches: list[tuple[list[str], list[zipfile.ZipInfo]]] = []

    while pending:
        first = pending.pop(0)
        names = [first]
        infos = list(grouped[first])
        estimated_size = sum(info.compress_size + 256 for info in infos)

        partner_index = None
        for index in range(len(pending) - 1, -1, -1):
            candidate = pending[index]
            candidate_size = sum(info.compress_size + 256 for info in grouped[candidate])
            if estimated_size + candidate_size <= SPLIT_ZIP_TARGET_BYTES:
                partner_index = index
                break
        if partner_index is not None:
            partner = pending.pop(partner_index)
            names.append(partner)
            infos.extend(grouped[partner])

        batches.append((names, infos))
    return batches


def _chunk_large_discipline(
    name: str,
    infos: list[zipfile.ZipInfo],
) -> list[tuple[list[str], list[zipfile.ZipInfo]]]:
    chunks: list[tuple[list[str], list[zipfile.ZipInfo]]] = []
    current: list[zipfile.ZipInfo] = []
    current_size = 0
    for info in sorted(infos, key=lambda item: item.filename):
        estimated_size = info.compress_size + 256
        if current and current_size + estimated_size > SPLIT_ZIP_TARGET_BYTES:
            chunks.append(([name], current))
            current = []
            current_size = 0
        current.append(info)
        current_size += estimated_size
    if current:
        chunks.append(([name], current))
    return chunks


def _copy_zip_entries(
    source: zipfile.ZipFile,
    infos: list[zipfile.ZipInfo],
    output_path: Path,
) -> None:
    if output_path.exists():
        output_path.unlink()
    with zipfile.ZipFile(
        output_path,
        "w",
        compression=zipfile.ZIP_DEFLATED,
        allowZip64=True,
    ) as target:
        for info in sorted(infos, key=lambda item: item.filename):
            copied = zipfile.ZipInfo(info.filename, date_time=info.date_time)
            copied.compress_type = zipfile.ZIP_DEFLATED
            copied.comment = info.comment
            copied.external_attr = info.external_attr
            copied.internal_attr = info.internal_attr
            copied.create_system = info.create_system
            with source.open(info) as src, target.open(copied, "w", force_zip64=True) as dst:
                shutil.copyfileobj(src, dst, length=1024 * 1024)


def _split_oversized_zip(zip_path: Path, project_name: str) -> tuple[Path, ...]:
    if zip_path.stat().st_size <= MAX_OUTPUT_ZIP_BYTES:
        return (zip_path,)

    created: list[Path] = []
    try:
        with zipfile.ZipFile(zip_path) as source:
            grouped: dict[str, list[zipfile.ZipInfo]] = defaultdict(list)
            for info in source.infolist():
                if not info.is_dir():
                    grouped[_archive_discipline(info.filename)].append(info)

            normal_groups: dict[str, list[zipfile.ZipInfo]] = {}
            batches: list[tuple[list[str], list[zipfile.ZipInfo]]] = []
            for name, infos in grouped.items():
                estimated_size = sum(info.compress_size + 256 for info in infos)
                if estimated_size > SPLIT_ZIP_TARGET_BYTES:
                    batches.extend(_chunk_large_discipline(name, infos))
                else:
                    normal_groups[name] = infos
            batches.extend(_pair_discipline_groups(normal_groups))

            duplicate_counts: dict[str, int] = defaultdict(int)
            for names, infos in batches:
                label = "+".join(
                    sorted(
                        names,
                        key=lambda name: (
                            DISCIPLINE_ORDER.index(name)
                            if name in DISCIPLINE_ORDER
                            else len(DISCIPLINE_ORDER),
                            name,
                        ),
                    )
                )
                duplicate_counts[label] += 1
                suffix = f"_{duplicate_counts[label]}" if sum(1 for item, _ in batches if item == names) > 1 else ""
                output_path = zip_path.with_name(f"{project_name}_{label}{suffix}.zip")
                _copy_zip_entries(source, infos, output_path)
                if output_path.stat().st_size > MAX_OUTPUT_ZIP_BYTES:
                    raise RuntimeError(f"分包后文件仍超过1GB：{output_path.name}")
                created.append(output_path)
    except Exception:
        for path in created:
            path.unlink(missing_ok=True)
        raise

    if not created:
        raise RuntimeError("超大压缩包未能按专业拆分")
    zip_path.unlink()
    return tuple(created)


def _cleanup_processing(batch_dir: Path) -> list[str]:
    try:
        if batch_dir.exists():
            shutil.rmtree(batch_dir)
            return [str(batch_dir)]
    except OSError:
        pass
    return []


_TITLEBLOCK_LABELS = {
    "title": r"图纸名称|图纸内容|图名|图纸名|drawing\s*title|sheet\s*title",
    "code": r"图纸编号|图号|图\s*号|drawing\s*(?:no\.?|number)|sheet\s*no\.?",
    "building": r"建筑单体名称|单体名称|子项名称|单体名(?=\s|[:：]|$)|子项名(?=\s|[:：]|$)|子项(?=\s*[:：]|$)",
    "discipline": r"设计专业|专业名称|图别|专业(?=\s|[:：]|$)|discipline",
}
_TITLEBLOCK_FIELD = re.compile(
    "|".join(f"(?P<{key}>{pattern})" for key, pattern in _TITLEBLOCK_LABELS.items()), re.I
)


_TITLE_CELL_DRAWING_NAME = re.compile(
    r"[\w、，,（）()—–~～.·\-至]*(?:图|说明|专篇|大样|平面|立面|剖面|做法表|门窗表|装置设计|专项设计)"
    r"(?:[（(]?[一二三四五六七八九十\d]+[）)]?|[（(](?:暖通|给排水|电气|建筑)[）)])?$"
)
_NOTICE_TITLE = re.compile(
    r"(?:(?:施工图(?:设计)?|设计|工程|图纸|施工)?(?:变更[、,，/]\s*修改|变更|更改|修改)|图变更[、,，/]修改)"
    r"通知(?:单|书)?(?:[一二三四五六七八九十\d]{1,3})?"
)


def _unlabeled_title_cell(lines: list[dict]) -> str:
    def drawing_name(label: str) -> bool:
        return 3 <= len(label) <= 52 and bool(_TITLE_CELL_DRAWING_NAME.fullmatch(label)) and _valid_titleblock_title(label)

    def display_title(line: dict) -> str:
        return re.sub(r"\s+", "", unicodedata.normalize("NFKC", line["text"]))

    focused = sorted((line for line in lines if line.get("titleCell")), key=lambda line: (-line["y"], line["x"]))
    names = list(dict.fromkeys(label for line in focused if drawing_name(label := display_title(line))))
    if names:
        return "、".join(names)

    # The CAD title cell can be unlabeled. Locate it below the project row,
    # immediately to the left of the column for design number / sheet number / date.
    labels = [(line, _norm_for_match(line["text"])) for line in lines if not line.get("titleCell")]
    projects = [(line, name) for line, name in labels if name.startswith(("工程名称", "项目名称", "兴建单位", "建设单位"))]
    for project, _ in sorted(projects, key=lambda pair: not pair[1].startswith(("工程名称", "项目名称"))):
        if not 0.08 < project["y"] < 0.75:
            continue
        anchors = [line for line, label in labels if label in {"设计号", "设计编号", "图别", "图号", "日期"}
                   and 0.10 <= line["x"] - project["x"] <= 0.55
                   and 0.005 < project["y"] - line["y"] <= 0.32]
        for anchor in anchors:
            column = [line for line in anchors if abs(line["x"] - anchor["x"]) <= 0.055]
            dates = [line["y"] for line, label in labels if re.fullmatch(r"20\d{2}(?:[./-]\d{1,2}){1,2}", label)
                     and 0.02 < line["x"] - anchor["x"] < 0.32 and 0 < project["y"] - line["y"] < 0.40]
            design_number = any(re.fullmatch(r"[a-z]*20\d{2}[-–—]\d+", label)
                                and 0.02 < line["x"] - anchor["x"] < 0.32
                                and abs(line["y"] - anchor["y"]) <= 0.04 for line, label in labels)
            if len(column) < 2 and not dates and not design_number:
                continue
            bottom = max(0, min(dates, default=anchor["y"] - 0.18) - 0.015)
            candidates = {
                display_title(line) for line, label in labels
                if project["x"] - 0.025 <= line["x"]
                and line["x"] + line["width"] <= anchor["x"] + 0.018
                and bottom <= line["y"] < project["y"] - 0.02
                and drawing_name(label)
            }
            if len(candidates) == 1:
                return next(iter(candidates))
    return ""


def _titleblock_fields(lines: list[dict]) -> dict[str, str]:
    fields: dict[str, set[str]] = defaultdict(set)
    lines = [dict(line) for line in lines]
    for line in lines:
        if _norm_for_match(line["text"]) != "图纸":
            continue
        below = next((
            other for other in lines
            if _norm_for_match(other["text"]) in {"名称", "内容"}
            and abs(other["x"] - line["x"]) <= line["width"] * 0.35
            and 0 < line["y"] - other["y"] <= line["height"] * 2.8
        ), None)
        if below:
            line["text"] += below["text"]
            line["height"] += line["y"] - below["y"]
            line["y"] = below["y"]
    for line in lines:
        text = re.sub(r"(?<=[\u4e00-\u9fff])\s+(?=[\u4e00-\u9fff])", "", line["text"]).strip()
        matches = list(_TITLEBLOCK_FIELD.finditer(text))
        for index, match in enumerate(matches):
            if index == 0 and text[:match.start()].strip():
                break
            end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
            value = text[match.end():end].strip(" ：:\t\n")
            if not value and len(matches) == 1:
                height = line["height"]
                right = line["x"] + line["width"]
                neighbors = [
                    other for other in lines
                    if 0 <= other["x"] - right <= height * 12
                    and abs(other["y"] + other["height"]/2 - line["y"] - height/2) <= height * 0.6
                    and not _TITLEBLOCK_FIELD.match(other["text"].strip())
                    and (match.lastgroup != "title" or _valid_titleblock_title(other["text"]))
                ]
                if not neighbors and match.lastgroup == "code":
                    # A bilingual "图号 / DRAWING NO." label can sit one line
                    # above its value. Only widen for a recognizable coded number.
                    neighbors = [
                        other for other in lines
                        if 0 <= other["x"] - right <= height * 12
                        and abs(other["y"] + other["height"]/2 - line["y"] - height/2) <= height * 1.6
                        and re.search(r"\d", other["text"])
                        and _discipline_from_code(other["text"])
                    ]
                if neighbors:
                    value = min(neighbors, key=lambda other: other["x"])["text"].strip()
            if value and len(value) <= 120 and "\ufffd" not in value:
                fields[match.lastgroup].add(value)
    return {key: next(iter(values)) for key, values in fields.items() if len(values) == 1}


def _valid_titleblock_title(title: str) -> bool:
    compact = _norm_for_match(title)
    return bool(compact and compact not in {
        "施工图", "竣工图", "方案图", "设计图", "图纸", "图纸名称", "图纸内容",
        "出图章", "审图章", "施工图审查专用章", "施工图数字化审查专用章",
    } and (
        _NOTICE_TITLE.fullmatch(compact) or re.search(r"(?:装置设计|专项设计)(?:\((?:暖通|建筑|给排水|电气)\))?$", compact)
        or re.search(r"图|表|说明|专篇|详图|剖面|立面|大样|布置|示意|系统|目录|封面", compact)
    ))


def _notice_header_fields(lines: list[dict]) -> dict[str, str]:
    has_type_column = any(_norm_for_match(line["text"]) == "drawingtype" for line in lines)
    titles = {
        value for line in lines
        if line["y"] >= 0.58 and 0.22 < line["x"] + line["width"] / 2 < 0.78
        and (value := _norm_for_match(line["text"]))
        and (value := re.sub(r"^前工图(?=变更)", "施工图", value) if has_type_column else value)
        and _NOTICE_TITLE.fullmatch(value)
    }
    if len(titles) != 1:
        return {}
    fields = _titleblock_fields(lines)
    fields["title"] = next(iter(titles))
    codes = {
        match[1] for line in lines if line["x"] < 0.40 and line["y"] >= 0.58
        and (match := re.fullmatch(r"(?:编)?号\s*[:：]?\s*([A-Z]+[-–—]\d+[A-Z0-9-]*)", line["text"].strip(), re.I))
    }
    if len(codes) == 1 and not fields.get("code"):
        fields["code"] = next(iter(codes))
    return fields


def _titleblock_building(value: str) -> str:
    key = _norm_for_match(value)
    if not key or _is_noise_building_part(value) or re.search(r"负责人|设计人|审核|审批|校对|^[-—/]+$", key):
        return ""
    if re.fullmatch(r"(?:[a-z0-9一二三四五六七八九十]+区|屋面|屋顶|天面|总图|总平面图)", key):
        return ""
    return _compact_building_name(value)


def _building_from_titleblock_and_source(value: str, source: str) -> str:
    source_key = _pdf_building_key(source)
    parts = re.split(r"[、,]", _pdf_building_key(value))
    if source_key and any(part == source_key or part.endswith(source_key) and re.fullmatch(
        r".+(?:校区|园区)", part[:-len(source_key)],
    ) for part in parts):
        return source
    # A shared title block lists full or abbreviated building names. Resolve it only
    # when the explicit source names one of those buildings from the same group.
    source_unit = re.fullmatch(r"(.+?)([a-z]\d{1,4}[a-z]?)", source_key)
    if source_unit and len(parts) > 1 and parts[0].startswith(source_unit[1]):
        units = [part.removeprefix(source_unit[1]) for part in parts]
        if source_unit[2] in units and all(re.fullmatch(r"[a-z]\d{1,4}[a-z]?", unit) for unit in units):
            return source
    return _titleblock_building(value)


def _drawing_heading(lines: list[dict], *, top: bool) -> str:
    candidates: dict[str, tuple[float, float]] = {}
    for line in lines:
        title = _norm_for_match(line["text"])
        if not title or not title[0].isalnum() or len(title) > 45 or not re.fullmatch(
            r"[\w、，,()（）·~～\-—至]*(?:平面图|系统图|系统原理图|布置图|立面图|剖面图|大样图|详图|设计(?:总)?说明|门窗表)"
            r"(?:[（(]?[一二三四五六七八九十\d]+[）)]?)?(?:1[:：]\d+)?", title
        ):
            continue
        title = re.sub(r"1[:：]\d+$", "", title)
        if re.search(r"详见|见图|如下|参见|示意|索引|说明详|本图|图纸目录", title):
            continue
        if not 0.12 <= line["x"] + line["width"] / 2 <= 0.88:
            continue
        candidates[title] = max(candidates.get(title, (0, 0)), (line["height"], line["y"]))
    ranked = sorted(candidates, key=lambda title: candidates[title], reverse=True)
    if not ranked:
        return ""
    size, y = candidates[ranked[0]]
    if top and y < 0.55:
        return ""
    if len(ranked) > 1 and size < candidates[ranked[1]][0] * 1.35:
        return ""
    return ranked[0]


def _has_directory_layout(lines: list[dict]) -> bool:
    headers = [line for line in lines if line["y"] >= 0.55]
    headings = [line for line in headers if _norm_for_match(line["text"]) in {"图纸目录", "图纸总目录"}]
    def side_by_side(items: list[dict], distance: float) -> bool:
        return any(
            abs(first["x"] - second["x"]) >= distance and abs(first["y"] - second["y"]) <= 0.12
            for first in items for second in items
        )

    if side_by_side(headings, 0.15):
        return True
    columns = {_norm_for_match(line["text"]) for line in headers}
    if headings and "图号" in columns and columns & {"图名", "图纸名称", "图纸编号"} and columns & {
        "序号", "图幅", "图别", "备注",
    }:
        return True
    # Some scanned indexes have two tables with spaced-out column labels that OCR splits.
    by_text = defaultdict(list)
    for line in lines:
        by_text[_norm_for_match(line["text"])].append(line)
    return (
        side_by_side(by_text["工程名称"], 0.35)
        and side_by_side(by_text["设计阶段"], 0.35)
        and any(re.fullmatch(r"a[0-4]", text) for text in by_text)
    )


def _read_pdf_catalog(path: Path) -> bool:
    try:
        raw = subprocess.run([*reader_command(), "catalog-header", str(path)], capture_output=True, timeout=18, check=True)
        lines = json.loads(raw.stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        return False
    if _has_directory_layout(lines):
        return True
    # A stamp can obscure the heading. The index column labels and repeated
    # paper sizes still distinguish these pages from ordinary sheets.
    texts = [_norm_for_match(line["text"]) for line in lines]
    if sum(bool(re.fullmatch(r"a[0-4]", text)) for text in texts) < 3:
        return False
    return {"序号", "图纸名称", "图幅"} <= set(texts) or (
        "图纸目录" in texts and any(text in {"图号", "图幅", "序号"} for text in texts)
    )


def _narrow_title_fields(lines: list[dict]) -> dict[str, str]:
    labels = {_norm_for_match(line["text"]): line for line in lines}
    stage, kind = labels.get("status"), labels.get("drawingtype")
    if not stage or not kind or abs(stage["x"] - kind["x"]) > 0.09 or not 0 < stage["y"] - kind["y"] < 0.20:
        return {}
    fields = {}
    title_lines = [re.sub(r"\s+", "", line["text"]) for line in lines if not line.get("titleCell")
                   and line["x"] >= stage["x"] + 0.12
                   and stage["y"] + stage["height"] < line["y"] < stage["y"] + 0.22]
    titles = {title for title in title_lines if _TITLE_CELL_DRAWING_NAME.fullmatch(title) and _valid_titleblock_title(title)}
    if len(titles) == 1:
        fields["title"] = next(iter(titles))
    type_values = {line["text"] for line in lines if kind["x"] < line["x"] < kind["x"] + 0.45
                   and abs(line["y"] - kind["y"]) < 0.06 and _discipline_from_text(line["text"])}
    if len(type_values) == 1:
        fields["discipline"] = next(iter(type_values))
    codes = {line["text"] for line in lines if line["y"] < kind["y"] and line["x"] > kind["x"] + 0.40
             and re.fullmatch(r"(?:\d+-)?[a-z]+\d*(?:-?\d+)+", _norm_for_match(line["text"]))}
    if len(codes) == 1:
        fields["code"] = next(iter(codes))
    return fields


class _TitleblockSession:
    """Keep one PDF reader alive per page so it can reuse the rendered image."""

    def __init__(self, command: list[str], path: Path | None = None):
        self.command = command
        self.path = path
        self.proc: subprocess.Popen | None = None
        self._replies: Queue[bytes] = Queue()
        self._failed = False

    def _read_replies(self, stdout) -> None:
        try:
            for line in stdout:
                self._replies.put(line)
        except (OSError, ValueError):
            pass
        finally:
            self._replies.put(b"")

    def __enter__(self) -> _TitleblockSession:
        try:
            self.proc = subprocess.Popen(
                [*self.command, "ocr-session", str(self.path)] if self.path else self.command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
        except OSError:
            self._failed = True
        else:
            Thread(target=self._read_replies, args=(self.proc.stdout,), daemon=True).start()
        return self

    def __exit__(self, *_) -> None:
        if self.proc is None:
            return
        try:
            if self.proc.stdin:
                self.proc.stdin.close()
        except OSError:
            pass
        try:
            self.proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(timeout=2)
        if self.proc.stdout:
            try:
                self.proc.stdout.close()
            except OSError:
                pass
        self.proc = None

    def query(self, mode: str, output_path: Path | None = None, timeout: float = 25.0) -> tuple[int, list[dict]]:
        if self._failed or self.proc is None or self.proc.stdin is None or self.proc.stdout is None:
            return 3, []
        if self.proc.poll() is not None:
            return self.proc.returncode or 3, []
        line = f"{mode}\t{output_path}\n" if output_path else f"{mode}\n"
        try:
            self.proc.stdin.write(line.encode("utf-8"))
            self.proc.stdin.flush()
        except OSError:
            self._failed = True
            return 3, []
        try:
            raw_line = self._replies.get(timeout=timeout)
        except Empty:
            self._failed = True
            self.proc.kill()
            return 3, []
        if not raw_line:
            self._failed = True
            code = self.proc.wait(timeout=2)
            return code or 3, []
        try:
            reply = json.loads(raw_line.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return 3, []
        return int(reply.get("status", 3)), reply.get("lines") or []


def _read_pdf_titleblock(path: Path, vision_reader=None) -> dict[str, str]:
    command = reader_command()
    if not Path(command[-1]).is_file():
        emit("reader", ok=False, reason="unavailable")
        return {}
    best: dict[str, str] = {}
    crop = path.parent / f".{path.name}.图签.png"
    heading_crop = path.parent / f".{path.name}.图面标题.png"
    whole_page = path.parent / f".{path.name}.整页.png"
    use_session = path.is_file() and vision_reader is None
    session = _TitleblockSession(command, path) if use_session else None
    try:
        if session is not None:
            session.__enter__()
        for mode, method in (
            ("text", "图签文字"), ("portrait-left-title", _SIDEWAYS_FOCUS_METHOD),
            ("sheet-column", "窄栏图签OCR"), ("title-region", "图签裁切OCR"), ("right-detail", "右侧图签增强OCR"),
            ("title-bottom", "右下图签增强OCR"),
            ("right", "本地OCR"), ("corner", "本地OCR"), ("portrait-right-title", _SIDEWAYS_FOCUS_METHOD),
            ("portrait-right", "旋正图签OCR"), ("bottom", "本地OCR"),
            ("notice-header", "变更通知表头OCR"),
            ("heading", "图面上方标题OCR"), ("caption", "图面图名OCR"),
        ):
            weak_sideways_title = best.get("method") == _SIDEWAYS_FOCUS_METHOD
            if best.get("title") and not weak_sideways_title and mode not in {"title-region", "title-bottom", "right"}:
                continue
            out_path: Path | None = None
            if mode != "text" and vision_reader is not None:
                if mode == "right-detail":
                    out_path = crop
                elif mode == "heading":
                    out_path = heading_crop
            try:
                if session is not None:
                    returncode, lines = session.query(mode, out_path, timeout=25.0)
                    if returncode == 2:
                        return {}
                    if returncode != 0:
                        continue
                else:
                    args = [*command, mode, str(path)]
                    if out_path is not None:
                        args.append(str(out_path))
                    result = subprocess.run(args, capture_output=True, timeout=25, check=False)
                    if result.returncode == 2:
                        return {}
                    if result.returncode != 0:
                        continue
                    lines = json.loads(result.stdout)
                if mode == "notice-header":
                    fields = _notice_header_fields(lines)
                elif mode in {"heading", "caption"}:
                    if mode == "heading" and _has_directory_layout(lines):
                        return {"title": "图纸目录", "method": "图面目录表头OCR", "discard": "图纸目录"}
                    title = _drawing_heading(lines, top=mode == "heading")
                    fields = {"title": title} if title else {}
                else:
                    fields = _titleblock_fields([line for line in lines if not line.get("titleCell")])
                    if method == _SIDEWAYS_FOCUS_METHOD and fields.get("title"):
                        fields["title"] = re.sub(r"^([+-]?\s*\d+)\s*阝(?=\s*[\u3400-\u9fff])", r"\1F", fields["title"])
                    if mode == "sheet-column":
                        fields.update(_narrow_title_fields(lines))
                    if mode in {"sheet-column", "title-region", "title-bottom", "right", "corner", "portrait-right"}:
                        cell_lines = [line for line in lines if line.get("titleCell")]
                        if cell_lines or not _valid_titleblock_title(fields.get("title", "")):
                            title = _unlabeled_title_cell(cell_lines or lines)
                            if title:
                                fields["title"] = title
            except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
                exception(exc)
                continue
            if _valid_titleblock_title(fields.get("title", "")):
                if not best.get("title") or (weak_sideways_title and method not in _LOW_CONFIDENCE_OCR_METHODS) or (
                    best["method"] != "图签文字"
                    and _more_complete_sheet_title(fields["title"], best["title"])
                ):
                    best.update(title=fields["title"], method=method)
            for key in ("building", "discipline", "code"):
                if fields.get(key) and (
                    not best.get(key) or key == "discipline" and not _discipline_from_text(best[key])
                ):
                    if key != "code" or re.search(r"\d", fields[key]):
                        best[key] = fields[key]
            if (best.get("title") and best["method"] != _SIDEWAYS_FOCUS_METHOD
                    and _discipline_from_text(best.get("discipline", "")) and (best.get("code") or mode == "right")):
                return best
        if not best.get("title") and vision_reader is not None:
            try:
                subprocess.run(
                    [*command, "page", str(path), str(whole_page)],
                    capture_output=True, timeout=25, check=False,
                )
            except (OSError, subprocess.TimeoutExpired):
                pass
            for image in (whole_page, crop, heading_crop):
                if not image.is_file():
                    continue
                fields = vision_reader(image)
                if image == whole_page and fields.get("page_type") in {"cover", "directory"}:
                    title = "封面" if fields["page_type"] == "cover" else "图纸目录"
                    return {**best, "title": title, "method": "整页版式识别", "discard": title}
                if _valid_titleblock_title(fields.get("title", "")):
                    method = "整页图面识别" if image == whole_page else "局部截图识别"
                    return {**best, **fields, "method": method}
        return best
    finally:
        if session is not None:
            session.__exit__(None, None, None)
        crop.unlink(missing_ok=True)
        heading_crop.unlink(missing_ok=True)
        whole_page.unlink(missing_ok=True)


def _split_pdf_pages(path: Path, destination: Path) -> list[Path]:
    try:
        result = subprocess.run(
            [*reader_command(), "split", str(path), str(destination)],
            capture_output=True, timeout=180, check=True,
        )
        count = int(result.stdout)
        return _split_result(count, destination)
    except (OSError, ValueError, subprocess.SubprocessError):
        raise ValueError("无法读取或完整拆分 PDF") from None


def _split_result(count: int, destination: Path) -> list[Path]:
    if count == 1:
        return []
    if 1 < count <= 5000:
        pages = [destination / f"{index}.pdf" for index in range(1, count + 1)]
        if all(page.is_file() and page.stat().st_size for page in pages):
            return pages
    raise ValueError("无法读取或完整拆分 PDF")


def _continuous_pdf_title(path: Path) -> str:
    if not re.search(r"计算书|设计说明书|消防设计说明|消防(?:设计)?专篇", _norm_for_match(path.stem)):
        return ""
    try:
        result = subprocess.run([*reader_command(), "document", str(path)],
                                capture_output=True, timeout=8, check=True, encoding="utf-8")
    except (OSError, subprocess.SubprocessError):
        return ""
    text = _norm_for_match(result.stdout)
    titles = ("建筑消防设计说明书", "消防设计说明书", "防烟排烟系统计算书", "防排烟计算书", "防烟计算书")
    cover = text[:280]
    lines = [re.sub(r"\s+", "", unicodedata.normalize("NFKC", line))
             for line in result.stdout[:280].splitlines() if line.strip()]
    if "照度计算书" in lines:
        return "照度计算书"
    cover_fields = ("工程名称" in cover or "项目名称" in cover) and re.search(r"建设单位|设计单位|设计编号", cover)
    for index, line in enumerate(lines):
        heading = re.fullmatch(r"(?:(建筑)[、,]?)?消防(?:设计)?(说明)?专篇(封面|\([^()]{1,40}\))?", line)
        if heading is None or (not cover_fields and heading[3] != "封面"):
            continue
        title = f"{heading[1] or ''}消防设计{heading[2] or ''}专篇"
        subtitle = heading[3] or (lines[index + 1] if index + 1 < len(lines) else "")
        if re.fullmatch(r"\([^()]{1,40}\)", subtitle):
            title += f"（{subtitle[1:-1]}）"
        return title
    return next((title for title in titles if title in cover), "")


def _pdf_admin_prescreen_reason(title: str) -> str:
    stem = _norm_for_match(Path(title).stem)
    return "、".join(word for word in ALWAYS_DELETE_KEYWORDS if _norm_for_match(word) in stem)


def _pdf_prescreen_reason(title: str) -> str:
    stem = _norm_for_match(Path(title).stem)
    stem = re.sub(r"(?:变更[-—]?)?第\d+版(?:\d+(?:kb|mb))?$", "", stem).strip("-_")
    if re.fullmatch(
        r"(?:封面|(?:封面)?(?:图纸)?目录[一二三四五六七八九十\d]*|"
        r"(?:通风|暖通|建筑|电气|给排水|结构|装修)(?:专业)?图纸(?:总)?目录[一二三四五六七八九十\d]*)", stem,
    ):
        return "文件名初筛：封面或目录"
    return ""


_SOURCE_VERSION_SUFFIX = re.compile(r"\s+((?:变更\s*[-—–]?\s*)?第\d+版(?:[\d.]+\s*(?:kb|mb|gb))?)$", re.I)


def _single_sheet_filename_title(code: str, guess: str) -> str:
    if not _discipline_from_code(code):
        return ""
    stem = _SOURCE_VERSION_SUFFIX.sub("", Path(guess).stem).strip()
    if _norm_for_match(stem) in _GENERAL_SITE_PLAN_TITLES:
        return stem
    return stem if _is_reliable_drawing_title(stem) or re.search(
        r"目录|(?:平面|剖面|平面放大图|剖面放大图|大样|详图|设计总说明|系统示意图|修改通知(?:单)?|通知单|"
        r"修改说明|干线图|系统图|到户系统图|门窗表)(?:[一二三四五六七八九十\d]+)?$",
        stem,
    ) else ""


def _more_complete_sheet_title(source_title: str, recognized_title: str, method: str = "") -> bool:
    # A caption on a multi-view sheet is not a replacement for the full sheet title.
    source_key = _norm_for_match(source_title)
    recognized_key = _norm_for_match(recognized_title)
    if method == "图面图名OCR":
        if source_key == "给排水系统图" and recognized_key == "排水系统图":
            return True
        detail = re.match(r"^(lt\d+)(?:楼梯)?平面大样图$", source_key)
        if detail and re.match(rf"^{detail[1]}(?!\d).*层平面图$", recognized_key):
            return True
    return (
        bool(recognized_key)
        and len(_COMBINED_VIEW_END.findall(source_title)) > len(_COMBINED_VIEW_END.findall(recognized_title))
        and recognized_key in source_key
    )


_PAPER_SIZE_PREFIX = re.compile(r"^[（(]A[0-4](?:\s*\+\s*\d+(?:\.\d+)?)?[）)]\s*", re.I)
_FLASH_METHOD = "DeepSeek Flash 图签"
_SIDEWAYS_FOCUS_METHOD = "旋正窄栏图签OCR"
_FILENAME_METHOD = "按文件名整理"
_GENERIC_METHOD = "自动编号"


def _numbered_elevation_title(title: str) -> str:
    axis = r"[A-Z][A-Z0-9]*-[A-Z0-9]+"
    axes = re.fullmatch(rf"({axis})\s*[+~～至—–-]\s*({axis})\s*\+?\s*立面图", title, re.I)
    return f"{axes[1].upper()}至{axes[2].upper()}立面图" if axes else ""


_CHANGE_NOTICE_CODE = re.compile(r"G-[A-Z0-9]+(?:-[A-Z0-9]+)*-\d+", re.I)


def _numbered_notice_title(title: str, code: str) -> str:
    if not _CHANGE_NOTICE_CODE.fullmatch(code):
        return ""
    notice = re.search(r"(?:变更|更改|修改)通知(?:单|书)?([一二三四五六七八九十\d]{1,3})$", _norm_for_match(title))
    return f"设计变更通知单{notice[1]}" if notice else ""


def _filename_drawing_title(name: str, guess: str) -> str:
    source = _PAPER_SIZE_PREFIX.sub("", Path(name).stem)
    stem = source if source != Path(name).stem else Path(guess).stem
    stem = _SOURCE_VERSION_SUFFIX.sub("", stem).strip()
    if re.fullmatch(r"(?:(?:图纸|drawing|sheet|scan|img|document|untitled)[\s_-]*)?\d*", stem, re.I) or re.fullmatch(
        r"(?:扫描全能王|camscanner)[\s_\-]*[\d\s.：:年月日_\-]*", stem, re.I
    ):
        return ""
    match = re.fullmatch(r".+(?:平面|剖面|立面)", stem)
    return stem + "图" if match else _numbered_elevation_title(stem) or stem


def _compare_drawing_field(value: str) -> str:
    text = re.sub(r"[~～‐‑–—]", "-", _norm_for_match(value))
    return re.sub(r"[^\w-]", "", text).replace("_", "")


def _single_sheet_plan_floor_conflict(filename_title: str, candidate: str, filename_code: str) -> bool:
    if not _discipline_from_code(filename_code):
        return False
    expected, observed = _norm_for_match(filename_title), _norm_for_match(candidate)
    expected_floor = _PLAN_FLOOR_PREFIX.match(expected)
    if not expected_floor:
        return False
    drawing_name = expected[expected_floor.end():]
    if not drawing_name.endswith(("平面图", "平面布置图", "平面示意图", "平面放大图")):
        return False
    observed_floor = _PLAN_FLOOR_PREFIX.match(observed)
    if not observed_floor:
        return observed == drawing_name
    if observed[observed_floor.end():] != drawing_name:
        return False
    expected_prefix, observed_prefix = expected_floor[0], observed_floor[0]
    if _floor_code(expected_prefix) != _floor_code(observed_prefix):
        return True
    expected_levels, observed_levels = (re.findall(_FLOOR_NUMBER, prefix)
                                        for prefix in (expected_prefix, observed_prefix))
    if max(len(expected_levels), len(observed_levels)) < 2:
        return False
    return list(map(_chinese_number, expected_levels)) != list(map(_chinese_number, observed_levels))


def _single_sheet_title_conflict(source: str, candidate: str, code: str) -> bool:
    if _single_sheet_plan_floor_conflict(source, candidate, code):
        return True
    axes = _numbered_elevation_title(source)
    if axes and _sheet_code(code) and candidate.endswith("立面图"):
        return _numbered_elevation_title(candidate) != axes
    notice = _numbered_notice_title(source, code)
    return bool(notice and _compare_drawing_field(candidate) != _compare_drawing_field(notice))


def _sheet_code(value: str) -> bool:
    compact = _norm_for_match(value)
    return bool(_CHANGE_NOTICE_CODE.fullmatch(compact) or re.fullmatch(
        r"[a-z0-9建施水电暖消结通]{0,12}[-–—_.]?[a-z0-9]{0,12}\d[a-z0-9._-]{0,12}", compact,
    ))


_LOW_CONFIDENCE_OCR_METHODS = {"图面上方标题OCR", "图面图名OCR", _SIDEWAYS_FOCUS_METHOD}
_EPHEMERAL_RECORD_KEYS = {"unresolved_conflict", "conflict_alt", "local_title_alt", "vision_failed", "reused"}
_TRUSTED_DELETION_METHODS = {"原图图签核对", "整册PDF封面标题", "图签文字"}


def _protection_tokens(title: str, discipline: str = "") -> set[str]:
    normalized = _norm_for_match(title)
    tokens: set[str] = set()
    if "消防" in normalized:
        tokens.add("消防")
    if "应急照明" in normalized or ("应急" in normalized and "照明" in normalized):
        tokens.add("应急照明")
    if "疏散指示" in normalized:
        tokens.add("疏散指示")
    if any(word in normalized for word in ("火灾自动报警", "自动报警", "报警平面", "报警系统")):
        tokens.add("火灾自动报警")
    if "配电箱" in normalized:
        tokens.add("配电箱")
    if any(word in normalized for word in ("防排烟", "防烟", "排烟", "加压送风")):
        tokens.add("防排烟")
    if any(word in normalized for word in ("给排水", "给水排水")):
        tokens.add("给排水")
    for kw in MONITOR_KEEP_KEYWORDS:
        if _norm_for_match(kw) in normalized:
            tokens.add(kw)
    if discipline in {"", "给排水"}:
        for word in ("喷淋", "自动喷水", "消火栓", "水喷雾", "水幕", "消防炮", "七氟丙烷", "灭火"):
            if word in normalized:
                tokens.add(word)
    return tokens


def _dropped_protection_tokens(candidate: str, references: tuple[str, ...], discipline: str = "") -> bool:
    cand_norm = _norm_for_match(candidate)
    if "消防" in cand_norm:
        return False
    cand_tokens = _protection_tokens(candidate, discipline)
    ref_tokens: set[str] = set()
    for ref in references:
        if ref and not _delete_reason(ref, discipline, ref):
            ref_tokens |= _protection_tokens(ref, discipline)
    if "给排水" in (ref_tokens - cand_tokens) and "排水" not in cand_norm:
        ref_tokens.discard("给排水")
    return bool(ref_tokens - cand_tokens)


def validate_vision_readings(fields: list[str], readings: dict) -> dict[str, str]:
    result = {}
    valid = {
        "title": _valid_titleblock_title,
        "code": _sheet_code,
        "building": _titleblock_building,
        "discipline": _discipline_from_text,
    }
    for key, reading in readings.items():
        if key not in fields or not isinstance(reading, dict):
            continue
        value, evidence = reading.get("value"), reading.get("evidence")
        if not isinstance(value, str) or not isinstance(evidence, str):
            continue
        value = value.strip()
        normalized = _compare_drawing_field(value)
        if not normalized or len(value) > 120 or len(evidence) > 240 or normalized not in _compare_drawing_field(evidence):
            continue
        if not re.search(r"[\x00-\x1f/\\]|待确认|待复核", value) and valid[key](value):
            result[key] = value
    return result


def _read_vision_fields(path: Path, fields: list[str], read_vision) -> dict[str, str]:
    return validate_vision_readings(fields, read_vision(path, fields))


def _resolve_pdf_fields(
    path: Path, local: dict[str, str], *, filename_title: str, filename_code: str,
    source_discipline: str, source_building: str, page_number: int, read_vision,
) -> dict[str, str]:
    if local.get("discard"):
        return local
    # Source naming is evidence of a conflict for a single page only.
    if page_number:
        filename_title, filename_code = "", ""
    title_building = source_building or _titleblock_building(local.get("building", ""))
    filename_title = _strip_confirmed_building(filename_title, title_building)
    numbered_notice = _numbered_notice_title(filename_title, filename_code)
    filename_title = numbered_notice or filename_title
    local_title = _strip_confirmed_building(local.get("title", ""), title_building)
    if (local_title.count("(") + local_title.count("（") > local_title.count(")") + local_title.count("）")
            and filename_title.endswith((")", "）"))
            and _compare_drawing_field(filename_title) == _compare_drawing_field(local_title)):
        local_title = filename_title
    if local_title != local.get("title", ""):
        local = {**local, "title": local_title}
    local_code = local.get("code", "")
    title = _compare_drawing_field(local_title)
    filename = _compare_drawing_field(filename_title)
    comparable = _valid_titleblock_title(filename_title) and filename
    locally_expanded = re.sub(r"(?:设计总|设计)说明$", "说明", title) == filename
    trusted = local.get("method") in {"原图图签核对", _FLASH_METHOD, "整册PDF封面标题", "变更通知表头OCR"}
    source_conflict = (local.get("method") not in {"图签文字", "原图图签核对"}
                       and _single_sheet_title_conflict(filename_title, local_title, filename_code))
    title_conflict = source_conflict or (
        comparable and title != filename and not locally_expanded and not trusted
        and not _more_complete_sheet_title(local_title, filename_title)
    )
    source_number = re.search(r"(?:^|[-–—])(\d+)[a-z]?$", _norm_for_match(filename_code))
    code_conflict = (
        local.get("code_method") not in {_FLASH_METHOD, "原图图签核对"}
        and source_number and local_code.isdecimal()
        and int(local_code) != int(source_number[1])
    )
    needed = []
    partial_schedule = title == "门窗表" and local.get("method") == "图面上方标题OCR"
    sideways_title = local.get("method") == _SIDEWAYS_FOCUS_METHOD
    local_title_valid = _valid_titleblock_title(local_title)
    if not local_title_valid or title_conflict or partial_schedule or sideways_title:
        needed.append("title")
    if (local.get("code_method") != "原图图签核对"
            and ((not _sheet_code(local_code) and (local_code or filename_code or "title" in needed))
                 or code_conflict or (numbered_notice and not _CHANGE_NOTICE_CODE.fullmatch(local_code)))):
        needed.append("code")
    if not (_discipline_from_text(local.get("discipline", "")) or source_discipline
            or _norm_for_match(local_title) in _GENERAL_SITE_PLAN_TITLES):
        needed.append("discipline")
    if not (local.get("building") or source_building) and "title" in needed:
        needed.append("building")
    # Disputed fields must be resolved independently. Other local readings remain in place.
    result = {key: value for key, value in local.items() if key not in needed}
    if "code" in needed:
        result.pop("code_method", None)
    if "title" in needed:
        result.pop("method", None)
    if needed and read_vision is not None:
        vision = _read_vision_fields(path, needed, read_vision)
        if getattr(read_vision, "last_call_failed", False):
            result["vision_failed"] = "1"
        if vision.get("title"):
            vision["title"] = _strip_confirmed_building(vision["title"], title_building or _titleblock_building(vision.get("building", "")))
            dropped_protection = _dropped_protection_tokens(
                vision["title"], (filename_title, local_title), source_discipline,
            )
            introduced_delete = (
                bool(_delete_reason(vision["title"], source_discipline, vision["title"]))
                and (comparable or local_title_valid and not sideways_title)
                and not any(_delete_reason(item, source_discipline, item) for item in (filename_title, local_title) if item)
            )
            disagrees_with_source = _single_sheet_title_conflict(filename_title, vision["title"], filename_code)
            if dropped_protection or introduced_delete or disagrees_with_source:
                vision.pop("title")
        if numbered_notice and not _CHANGE_NOTICE_CODE.fullmatch(vision.get("code", "")):
            vision.pop("code", None)
        result.update(vision)
        if "title" in vision:
            result["method"] = _FLASH_METHOD
            if _valid_titleblock_title(local_title) and _compare_drawing_field(local_title) != _compare_drawing_field(vision["title"]):
                result["local_title_alt"] = local_title
        if "code" in vision:
            result["code_method"] = _FLASH_METHOD
        if vision:
            result["vision"] = "1"
    if source_conflict and not result.get("title"):
        result.update(title=filename_title, method=_FILENAME_METHOD)
    elif (partial_schedule or sideways_title and not title_conflict) and local_title_valid and not result.get("title"):
        result.update(title=local_title, method=local["method"])
    elif title_conflict and not result.get("title") and _valid_titleblock_title(local_title):
        method = local.get("method", "")
        dropped_protection = _dropped_protection_tokens(local_title, (filename_title,), source_discipline)
        # Never let low-confidence page-body OCR or protection-word-dropping OCR override a
        # protected filename when Flash could not arbitrate the conflict.
        prefer_local = (
            method == "图签文字"
            or (
                method not in _LOW_CONFIDENCE_OCR_METHODS
                and not dropped_protection
            )
        )
        if prefer_local:
            result["title"] = local_title
            if method:
                result["method"] = method
            if method != "图签文字":
                result["unresolved_conflict"] = "1"
                result["conflict_alt"] = filename_title
        else:
            result["unresolved_conflict"] = "1"
            result["conflict_alt"] = local_title
    return result


def process_pending_batch(
    workspace_root: Path | None = None, *, read_titleblocks: bool = False, vision_reader=None,
    require_resolved_disciplines: bool = False, require_review_free: bool = False,
    verified_titleblocks: dict[str, dict[str, str]] | None = None,
    automatic: bool = False, read_vision=None, drawing_cache=None, fast_batch=None,
) -> ProcessResult:
    if workspace_root is not None:
        ensure_user_workspace(workspace_root)
    paths = drawing_paths(workspace_root)
    inbox = paths["inbox"]
    processing = paths["processing"]
    output = paths["output"]
    state_file = paths["state_file"]

    state = _load_state(state_file)
    now = datetime.now()
    batch_id = str(state.get("batch_id") or f"drawings-{now.strftime('%Y%m%d%H%M%S')}")
    stamp = now.strftime("%Y%m%d_%H%M")
    project_name = _project_name_from_state_or_date(state, now)

    zip_names = _archive_names(state, inbox, include_pdf=read_titleblocks)
    zip_paths = [inbox / name for name in zip_names]
    if not zip_paths:
        raise ValueError("没有待处理的图纸文件。")
    input_signatures = {path.name: _inbox_signature(path) for path in zip_paths}

    batch_dir = processing / batch_id
    organized_root = batch_dir / "organized" / project_name
    if batch_dir.exists():
        shutil.rmtree(batch_dir)
    organized_root.mkdir(parents=True, exist_ok=True)
    output.mkdir(parents=True, exist_ok=True)
    try:
        return _execute_pending_batch(
            paths=paths,
            state=state,
            now=now,
            batch_id=batch_id,
            stamp=stamp,
            project_name=project_name,
            zip_paths=zip_paths,
            input_signatures=input_signatures,
            batch_dir=batch_dir,
            organized_root=organized_root,
            read_titleblocks=read_titleblocks,
            vision_reader=vision_reader,
            require_resolved_disciplines=require_resolved_disciplines,
            require_review_free=require_review_free,
            verified_titleblocks=verified_titleblocks,
            automatic=automatic,
            read_vision=read_vision,
            drawing_cache=drawing_cache, fast_batch=fast_batch,
        )
    finally:
        _cleanup_processing(batch_dir)


def _execute_pending_batch(
    *,
    paths: dict[str, Path],
    state: dict,
    now: datetime,
    batch_id: str,
    stamp: str,
    project_name: str,
    zip_paths: list[Path],
    input_signatures: dict[str, list[int]],
    batch_dir: Path,
    organized_root: Path,
    read_titleblocks: bool,
    vision_reader,
    require_resolved_disciplines: bool,
    require_review_free: bool,
    verified_titleblocks: dict[str, dict[str, str]] | None,
    automatic: bool,
    read_vision,
    drawing_cache, fast_batch,
) -> ProcessResult:
    inbox = paths["inbox"]
    output = paths["output"]
    state_file = paths["state_file"]

    source_infos: list[tuple[Path, str, str, dict[str, str], bool, bool, bool, bool, bool, bool, bool, bool]] = []
    buildings = set()
    for zip_path in zip_paths:
        building, discipline = _parse_zip_stem(zip_path.stem)
        explicit_buildings = _building_labels_from_text(zip_path.stem)
        numeric_aliases = _numeric_building_aliases(zip_path.stem)
        if read_titleblocks:
            if zip_path.suffix.lower() == ".pdf":
                building = explicit_buildings[0] if len(explicit_buildings) == 1 else ""
            source_infos.append((zip_path, building, discipline, numeric_aliases, *([False] * 8)))
            continue
        plumbing_has_fire_plan = _zip_has_fire_plan(zip_path)
        plumbing_has_outdoor_fire_plan = _zip_has_outdoor_fire_plan(zip_path)
        plumbing_has_fire_system_diagram = _zip_has_fire_plumbing_system_diagram(zip_path)
        plumbing_has_fire_description = _zip_has_fire_plumbing_description(zip_path)
        electrical_has_emergency_lighting_plan = _zip_has_emergency_lighting_plan(zip_path)
        electrical_has_lighting_plan = _zip_has_lighting_plan(zip_path)
        electrical_has_fire_or_alarm_plan = _zip_has_fire_or_alarm_plan(zip_path)
        hvac_has_smoke_exhaust_plan = _zip_has_smoke_exhaust_plan(zip_path)
        source_infos.append((
            zip_path,
            building,
            discipline,
            numeric_aliases,
            plumbing_has_fire_plan,
            plumbing_has_fire_system_diagram,
            plumbing_has_fire_description,
            electrical_has_emergency_lighting_plan,
            electrical_has_lighting_plan,
            electrical_has_fire_or_alarm_plan,
            hvac_has_smoke_exhaust_plan,
            plumbing_has_outdoor_fire_plan,
        ))
        for explicit_building in explicit_buildings:
            if not _is_project_level_building(explicit_building, project_name):
                buildings.add(explicit_building)
        if (
            building
            and building != "待确认"
            and not _is_noise_building_part(building)
            and not _is_project_level_building(building, project_name)
        ):
            buildings.add(building)
        for member_name in _archive_member_names(zip_path):
            original_name = Path(member_name).name
            if not original_name or Path(original_name).suffix.lower() not in DRAWING_EXTS:
                continue
            context_building, _ = _parse_member_context(member_name, numeric_aliases)
            building_from_name, _, _, _ = _parse_original_name(original_name)
            for candidate in (context_building, building_from_name, building):
                if (
                    candidate
                    and candidate != "待确认"
                    and not _is_noise_building_part(candidate)
                    and not _is_project_level_building(candidate, project_name)
                ):
                    buildings.add(candidate)
                    break
    rows: list[dict] = []
    unknown_plan_groups: dict[str, dict[str, str]] = {}
    organized_count = 0
    removed_count = 0
    review_count = 0
    failed_count = 0
    failed_inputs: list[Path] = []
    plumbing_plan_scopes: dict[tuple[str, str, str], tuple[bool, bool]] = {}
    extracted_sources: dict[Path, list[tuple[Path, str, int]]] = {}
    pdf_records: dict[tuple[Path, str, int], dict[str, str]] = {}
    confirmed_groups: dict[tuple[Path, str, str, str], list[str]] = defaultdict(list)
    fallback_buildings: set[str] = set()
    source_digests: dict[tuple[Path, str], str] = {}
    pending_records = []
    split_pdf = fast_batch.split if fast_batch else _split_pdf_pages
    unnamed_count = 0

    if read_titleblocks:
        for index, (archive, default_building, default_discipline, aliases, *_) in enumerate(source_infos):
            emit("extract", index=index + 1, format=archive.suffix.lower()[1:])
            started = monotonic()
            extracted = batch_dir / "extracted" / str(index)
            try:
                if archive.suffix.lower() == ".pdf":
                    extracted.mkdir(parents=True)
                    shutil.copy2(archive, extracted / archive.name)
                else:
                    _extract_archive_tree(archive, extracted)
            except Exception as exc:
                exception(exc)
                failed_inputs.append(archive)
                rows.append({
                    "原始压缩包": archive.name, "原始文件名": archive.name,
                    "判断项目名": project_name, "状态": "解压失败",
                    "剔除关键词或待复核原因": str(exc),
                })
                continue
            files = sorted(path for path in extracted.rglob("*") if path.is_file())
            emit("extracted", index=index + 1, files=len(files), ms=int((monotonic() - started) * 1000))
            prepared = extracted_sources[archive] = []
            split_errors = set()
            continuous_documents = {}
            prescreened = {}
            for file_index, path in enumerate(files):
                member = path.relative_to(extracted).as_posix()
                if path.suffix.lower() == ".pdf" and not _is_system_path(member) and not _ignored_folder_reason(member):
                    reason = _pdf_admin_prescreen_reason(_parse_original_name(path.name)[2])
                    if reason:
                        prescreened[member] = reason
                        prepared.append((path, member, 0))
                        continue
                    continuous_title = _continuous_pdf_title(path)
                    if continuous_title:
                        continuous_documents[member] = continuous_title
                        prepared.append((path, member, 0))
                        continue
                    try:
                        pages = split_pdf(path, batch_dir / "split" / str(index) / str(file_index))
                    except ValueError:
                        split_errors.add(member)
                    else:
                        if pages:
                            prepared.extend((page, member, number) for number, page in enumerate(pages, 1))
                            continue
                prepared.append((path, member, 0))
            for number, (path, member, page_number) in enumerate(prepared, 1):
                original_name = Path(member).name
                if path.suffix.lower() not in DRAWING_EXTS or _is_system_path(member) or _ignored_folder_reason(member):
                    continue
                context_building, context_discipline = _parse_member_context(member, aliases)
                named_building, code, guess, _ = _parse_original_name(original_name)
                fallback = next((
                    candidate for candidate in (context_building, named_building, default_building)
                    if candidate and candidate != "待确认" and not _is_noise_building_part(candidate)
                    and not _is_project_level_building(candidate, project_name)
                    and _pdf_building_key(candidate) != _pdf_building_key(project_name)
                ), "")
                if path.suffix.lower() != ".pdf":
                    if fallback:
                        fallback_buildings.add(fallback)
                    continue
                emit("recognize", index=number, total=len(prepared), pageNumber=page_number)
                initial = prescreened.get(member, "")
                if not initial and not page_number and member not in split_errors and member not in continuous_documents:
                    initial = _pdf_prescreen_reason(guess)
                if initial:
                    record = {"discard": initial}
                elif member in split_errors:
                    if automatic:
                        failed_count += 1
                        record = {"failure": "PDF 损坏、加密或无法完整拆分"}
                    else:
                        record = {"review": "待复核PDF拆分"}
                elif member in continuous_documents:
                    record = {"title": continuous_documents[member], "method": "整册PDF封面标题"}
                else:
                    source_verification = (verified_titleblocks or {}).get(member, {})
                    verified = source_verification.get("pages", {}).get(str(page_number), {}) if page_number else source_verification
                    digest = ""
                    if verified and _valid_titleblock_title(verified.get("title", "")):
                        digest = source_digests.get((archive, member), "")
                        if not digest:
                            with (extracted / member).open("rb") as source:
                                digest = hashlib.file_digest(source, "sha256").hexdigest()
                            source_digests[archive, member] = digest
                        if digest != source_verification.get("sha256"):
                            verified = {}
                    else:
                        verified = {}
                    if verified:
                        record = {"title": verified["title"], "method": "原图图签核对"}
                        if verified.get("code"):
                            record.update(code=verified["code"], code_method="原图图签核对")
                        if drawing_cache is not None:
                            if 0 < page_number <= 3:
                                record["catalog_checked"] = "1"
                            drawing_cache.put(digest, page_number, record)
                    elif automatic:
                        digest = ""
                        if drawing_cache is not None:
                            digest = source_digests.get((archive, member), "")
                            if not digest:
                                with (extracted / member).open("rb") as source:
                                    digest = hashlib.file_digest(source, "sha256").hexdigest()
                                source_digests[archive, member] = digest
                        cached = drawing_cache.get(digest, page_number) if digest else {}
                        context = dict(
                            filename_title=_filename_drawing_title(original_name, guess),
                            filename_code=code,
                            source_discipline=_drawing_discipline(
                                original_name, guess, context_discipline, default_discipline, filename_code=code,
                            ),
                            source_building=fallback, page_number=page_number,
                        )
                        if fast_batch:
                            record = fast_batch.add(path, digest, cached, context,
                                                    grouped=len(prepared) > 1)
                        else:
                            first_catalog_check = 0 < page_number <= 3 and not cached.get("catalog_checked")
                            if first_catalog_check and _read_pdf_catalog(path):
                                local = {"title": "图纸目录", "method": "目录表头OCR", "discard": "图纸目录"}
                            else:
                                local = cached if cached.get("discard") or _valid_titleblock_title(cached.get("title", "")) else _read_pdf_titleblock(path)
                            if first_catalog_check:
                                local = {**local, "catalog_checked": "1"}
                            record = _resolve_pdf_fields(path, local, read_vision=read_vision, **context)
                            cacheable = {k: v for k, v in record.items() if k not in _EPHEMERAL_RECORD_KEYS}
                            if digest and cacheable.get("title") and cacheable != cached and not record.get("unresolved_conflict"):
                                drawing_cache.put(digest, page_number, cacheable)
                            elif cached and cacheable == cached:
                                record["reused"] = "1"
                    else:
                        record = _read_pdf_titleblock(path, vision_reader)
                    if not automatic and not verified and not page_number and not record.get("discard"):
                        fallback_title = _single_sheet_filename_title(code, guess)
                        recognized_title = record.get("title", "")
                        if fallback_title and (
                            not recognized_title or _more_complete_sheet_title(fallback_title, recognized_title, record.get("method", ""))
                        ):
                            record = {**record, "title": fallback_title, "method": "单页PDF原文件图号及完整图名"}
                            if not _discipline_from_code(record.get("code", "")):
                                record["code"] = code
                pending_records.append((archive, member, page_number, record, initial, fallback,
                                        context_building, named_building, default_building,
                                        context_discipline, default_discipline, code, guess))
        if fast_batch:
            fast_batch.run()
        # Apply the same naming and group rules in source order, regardless of
        # which page's model response arrived first.
        for (archive, member, page_number, record, initial, fallback, context_building,
             named_building, default_building, context_discipline, default_discipline,
             code, guess) in pending_records:
            original_name = Path(member).name
            if automatic and not (record.get("discard") or record.get("failure")):
                if not record.get("title"):
                    filename_title = _filename_drawing_title(original_name, guess) if not page_number else ""
                    if filename_title:
                        record.update(title=filename_title, method=_FILENAME_METHOD)
                    else:
                        unnamed_count += 1
                        suffix = f"_第{page_number:03d}页" if page_number else ""
                        record.update(title=f"图纸_{unnamed_count:03d}{suffix}", method=_GENERIC_METHOD)
                if not record.get("code") and code and not page_number:
                    record.update(code=code, code_method=_FILENAME_METHOD)
            pdf_records[archive, member, page_number] = record
            if initial or record.get("failure"):
                continue
            label = _building_from_titleblock_and_source(
                record.get("building", ""), context_building or named_building or default_building,
            )
            if _is_noise_building_part(label):
                label = ""
            source_label = next((name for name in (named_building, context_building, default_building)
                                 if name and _pdf_building_key(name) == _pdf_building_key(label)), "")
            label = source_label or label
            if _pdf_building_key(label) == _pdf_building_key(project_name):
                label = ""
            if label == "待确认" or _is_project_level_building(label, project_name):
                label = ""
            discipline = _drawing_discipline(
                original_name, record.get("title", ""), context_discipline, default_discipline,
                code=record.get("code", "") if record.get("code_method") != _FILENAME_METHOD else "",
                titleblock=record.get("discipline", ""), filename_code=code,
            )
            record.update(resolved_building=label, fallback_building=fallback, resolved_discipline=discipline)
            if label and not record.get("discard"):
                buildings.add(label)
            if fallback and not record.get("discard"):
                fallback_buildings.add(fallback)
        failed_count += len(failed_inputs)
        if not buildings:
            buildings = fallback_buildings
        sibling_buildings: dict[tuple[Path, Path], set[str]] = defaultdict(set)
        sibling_disciplines: dict[tuple[Path, Path, str], set[str]] = defaultdict(set)
        document_disciplines: dict[tuple[Path, str], set[str]] = defaultdict(set)
        if automatic:
            for (archive, member, page_number), record in pdf_records.items():
                if record.get("discard") or record.get("failure"):
                    continue
                parent = Path(member).parent
                label = record["resolved_building"] or record["fallback_building"]
                if label and label in buildings:
                    sibling_buildings[archive, parent].add(label)
                if record["resolved_discipline"]:
                    sibling_disciplines[archive, parent, label].add(record["resolved_discipline"])
                    if page_number:
                        document_disciplines[archive, member].add(record["resolved_discipline"])
        for (archive, member, page_number), record in pdf_records.items():
            if not record.get("title") or record.get("discard") or record.get("failure"):
                continue
            parent = Path(member).parent
            label = record["resolved_building"] or record["fallback_building"]
            if automatic and label not in buildings:
                neighbors = sibling_buildings[archive, parent] or buildings
                if len(neighbors) == 1:
                    label = next(iter(neighbors))
                    record["fallback_building"] = label
            discipline = record["resolved_discipline"]
            if automatic and not discipline:
                from_document = document_disciplines[archive, member] if page_number else set()
                neighbors = from_document or (sibling_disciplines[archive, parent, label] if parent != Path(".") else set())
                if len(neighbors) == 1:
                    discipline = next(iter(neighbors))
                    record["resolved_discipline"] = discipline
            if (
                record.get("method") != _GENERIC_METHOD
                and not record.get("unresolved_conflict")
                and not _delete_reason(record["title"], discipline, record["title"])
            ):
                group = (archive, str(parent), _norm_for_match(label), discipline)
                confirmed_groups[group].append(record["title"])
    use_building_level = len(buildings) > 1
    confirmed_flags = {key: _drawing_group_flags([], confirmed_titles=titles) for key, titles in confirmed_groups.items()}

    def handle_member(
        zip_path: Path,
        member_name: str,
        original_name: str,
        source_building: str,
        source_discipline: str,
        numeric_building_aliases: dict[str, str],
        plumbing_has_fire_plan: bool,
        plumbing_has_fire_system_diagram: bool,
        plumbing_has_fire_description: bool,
        electrical_has_emergency_lighting_plan: bool,
        electrical_has_lighting_plan: bool,
        electrical_has_fire_or_alarm_plan: bool,
        hvac_has_smoke_exhaust_plan: bool,
        plumbing_has_outdoor_fire_plan: bool,
        copy_to_target,
        *,
        page_number: int = 0,
    ) -> None:
        nonlocal organized_count, removed_count, review_count, unnamed_count

        if _is_system_path(member_name) or not original_name:
            return
        if Path(original_name).suffix.lower() not in DRAWING_EXTS:
            return
        folder_reason = _ignored_folder_reason(member_name)
        if folder_reason:
            removed_count += 1
            rows.append({
                "原始压缩包": zip_path.name,
                "原始路径": member_name,
                "原始文件名": original_name,
                "判断项目名": project_name,
                "判断单体": "",
                "判断专业": "",
                "状态": "已剔除",
                "剔除关键词或待复核原因": folder_reason,
            })
            return

        context_building, context_discipline = _parse_member_context(
            member_name,
            numeric_building_aliases,
        )
        building_from_name, code, renamed, name_status = _parse_original_name(original_name)
        building_candidate = ""
        for candidate in (context_building, building_from_name, source_building):
            if (
                candidate
                and candidate != "待确认"
                and not _is_noise_building_part(candidate)
                and not _is_project_level_building(candidate, project_name)
            ):
                building_candidate = candidate
                break
        building = _safe_part(
            building_candidate
            or (project_name if not use_building_level else "待确认单体")
        )
        discipline = _drawing_discipline(
            original_name, renamed, context_discipline, source_discipline, filename_code=code,
        ) or "待确认专业"
        record = pdf_records.get((zip_path, member_name, page_number))
        if record is not None and record.get("failure"):
            emit("drawing", index=len(rows) + 1, pageNumber=page_number, status="failed", reason="invalid-file")
            rows.append({
                "原始压缩包": zip_path.name, "原始路径": member_name, "原始文件名": original_name,
                "判断项目名": project_name, "状态": "处理失败", "剔除关键词或待复核原因": record["failure"],
            })
            return
        if record is not None and not record.get("discard"):
            building_candidate = record["resolved_building"] or record["fallback_building"]
            if building_candidate not in buildings:
                building_candidate = next(iter(buildings)) if len(buildings) == 1 else ""
            building = building_candidate or (project_name if not use_building_level else "待确认单体")
            discipline = record["resolved_discipline"] or discipline
            if record.get("title"):
                version = _SOURCE_VERSION_SUFFIX.search(Path(original_name).stem)
                suffix = " " + version[1] if version else ""
                renamed = _safe_part(record["title"] + suffix) + Path(original_name).suffix
                name_status = ""
            else:
                original = Path(original_name)
                renamed = f"{original.stem}_第{page_number:03d}页{original.suffix}" if page_number else original_name
                name_status = record.get("review", "待复核图签")
        if automatic:
            if building == "待确认单体":
                building = "其他单体"
            if discipline == "待确认专业":
                discipline = "其他图纸"
            if record is None:
                filename_title = _filename_drawing_title(original_name, renamed)
                if not filename_title:
                    unnamed_count += 1
                    filename_title = f"图纸_{unnamed_count:03d}"
                version = _SOURCE_VERSION_SUFFIX.search(Path(original_name).stem)
                suffix = " " + version[1] if version else ""
                renamed = _safe_part(filename_title + suffix) + Path(original_name).suffix

        renamed_path = Path(renamed)
        if record is None or record.get("title"):
            title = _strip_confirmed_building(renamed_path.stem, building_candidate or (project_name if record else ""))
            renamed = title + renamed_path.suffix

        base_row = {
            "原始压缩包": zip_path.name,
            "原始路径": member_name,
            "原始文件名": original_name,
            "原PDF页码": page_number or "",
            "判断项目名": project_name,
            "判断单体": building,
            "判断专业": discipline,
        }
        if record is not None:
            method = record.get("method", "")
            code_method = record.get("code_method", "")
            base_row.update({
                "图签图名": record.get("title", "") if method not in {_FILENAME_METHOD, _GENERIC_METHOD} else "",
                "图签图号": record.get("code", "") if code_method != _FILENAME_METHOD else "",
                "图签单体": record.get("building", ""), "图签专业": record.get("discipline", ""),
                "命名依据": method or ("文件名初筛" if record.get("discard") else "原文件名（待复核）"),
            })
            if automatic:
                base_row.update({
                    "整理图名": (record.get("title") if record.get("discard") else "") or Path(renamed).stem,
                    "整理图号": record.get("code", ""),
                    "图号依据": code_method or ("图签" if record.get("code") else ""),
                })
                if record.get("reused") and method not in {_FILENAME_METHOD, _GENERIC_METHOD}:
                    base_row["命名依据"] += "（复用）"
        elif automatic:
            base_row.update({"整理图名": Path(renamed).stem, "整理图号": code, "命名依据": _FILENAME_METHOD})

        # Replacement plans must belong to this building and plumbing subgroup.
        plumbing_has_fire_plan, plumbing_has_outdoor_fire_plan = plumbing_plan_scopes.get(
            _plumbing_plan_group_key(member_name, source_building, source_discipline, numeric_building_aliases),
            (False, False),
        )
        if record is not None:
            key = (zip_path, str(Path(member_name).parent),
                   _norm_for_match(record.get("resolved_building") or record.get("fallback_building", "")), discipline)
            (
                plumbing_has_fire_plan, plumbing_has_fire_system_diagram, plumbing_has_fire_description,
                electrical_has_emergency_lighting_plan, electrical_has_lighting_plan,
                electrical_has_fire_or_alarm_plan, hvac_has_smoke_exhaust_plan, plumbing_has_outdoor_fire_plan,
            ) = confirmed_flags.get(key, (False,) * 8)
        reason = _delete_reason(
            renamed if record is not None and record.get("title") else original_name,
            discipline,
            renamed,
            plumbing_has_fire_plan,
            plumbing_has_fire_system_diagram,
            plumbing_has_fire_description,
            electrical_has_emergency_lighting_plan,
            electrical_has_lighting_plan,
            electrical_has_fire_or_alarm_plan,
            hvac_has_smoke_exhaust_plan,
            plumbing_has_outdoor_fire_plan,
        )
        conflict_note = ""
        if record is not None:
            reason = record.get("discard") or (reason if record.get("title") else "")
            if (
                reason
                and not record.get("discard")
                and not _pdf_admin_prescreen_reason(renamed)
                and record.get("method") not in _TRUSTED_DELETION_METHODS
            ):
                # Deletion-conflict guard:
                # 1. If a title conflict remained unresolved (Flash unavailable/empty), do not
                #    auto-delete when the unresolved alternative title would survive.
                # 2. If Flash/OCR confirmed a title (e.g. "首层照明平面图" from generic "首层平面图.pdf"),
                #    do NOT let a systemless generic filename veto deletion; only block deletion
                #    when a conflicting evidence explicitly carries protection/fire tokens that
                #    `renamed` dropped AND itself survives under the exact final group flags.
                renamed_stem = Path(renamed).stem
                renamed_key = _compare_drawing_field(renamed_stem)
                candidates: list[tuple[str, bool]] = []
                if record.get("unresolved_conflict") and record.get("conflict_alt"):
                    candidates.append((record["conflict_alt"], True))
                if record.get("local_title_alt"):
                    candidates.append((record["local_title_alt"], False))
                if not page_number:
                    source_title = _filename_drawing_title(original_name, _parse_original_name(original_name)[2])
                    if _valid_titleblock_title(source_title):
                        candidates.append((source_title, False))
                for alt_title, allow_general_conflict in candidates:
                    if not alt_title or _compare_drawing_field(alt_title) == renamed_key:
                        continue
                    if not allow_general_conflict and not _dropped_protection_tokens(renamed_stem, (alt_title,), discipline):
                        continue
                    alt_reason = _delete_reason(
                        alt_title,
                        discipline,
                        alt_title,
                        plumbing_has_fire_plan,
                        plumbing_has_fire_system_diagram,
                        plumbing_has_fire_description,
                        electrical_has_emergency_lighting_plan,
                        electrical_has_lighting_plan,
                        electrical_has_fire_or_alarm_plan,
                        hvac_has_smoke_exhaust_plan,
                        plumbing_has_outdoor_fire_plan,
                    )
                    if not alt_reason:
                        reason = ""
                        conflict_note = "识别图名与原名或本地图签存在删除冲突，已保守保留待复核"
                        break
        emit("drawing", index=len(rows) + 1, pageNumber=page_number, discard=bool(reason),
             method=drawing_method(base_row.get("命名依据", "")), reused=bool((record or {}).get("reused")),
             conflict=bool(conflict_note), fallback=int(bool((record or {}).get("vision_failed"))))
        if reason:
            removed_count += 1
            rows.append({
                **base_row,
                "状态": "已剔除",
                "剔除关键词或待复核原因": reason,
            })
            return

        if use_building_level:
            target_dir = organized_root / building / discipline
        else:
            target_dir = organized_root / discipline
        target_dir.mkdir(parents=True, exist_ok=True)
        output_name = renamed if record is not None and not record.get("title") else _sort_prefixed_name(
            renamed, discipline, unknown_plan_groups
        )
        target = _unique_path(target_dir / _safe_part(output_name))
        copy_to_target(target)

        rel_path = target.relative_to(organized_root)
        integrity = _title_integrity_reason(original_name, renamed, output_name, building_candidate) if record is None else ""
        status = "已整理" if automatic else integrity or name_status or "已整理"
        if status == "已整理" and building == "待确认单体":
            status = "待确认单体"
        elif status == "已整理" and discipline == "待确认专业":
            status = "待确认专业"
        if status != "已整理":
            review_count += 1
        organized_count += 1
        extra_notes = []
        if status != "已整理":
            extra_notes.append(status)
        if conflict_note:
            extra_notes.append(conflict_note)
        elif record is not None and record.get("vision_failed"):
            extra_notes.append("视觉补读失败，已按本地结果兜底")
        rows.append({
            **base_row,
            "输出相对路径": str(rel_path),
            "输出文件名": target.name,
            "状态": status,
            "剔除关键词或待复核原因": "；".join(extra_notes),
        })

    for (
        zip_path,
        source_building,
        source_discipline,
        numeric_building_aliases,
        plumbing_has_fire_plan,
        plumbing_has_fire_system_diagram,
        plumbing_has_fire_description,
        electrical_has_emergency_lighting_plan,
        electrical_has_lighting_plan,
        electrical_has_fire_or_alarm_plan,
        hvac_has_smoke_exhaust_plan,
        plumbing_has_outdoor_fire_plan,
    ) in source_infos:
        if read_titleblocks:
            if zip_path not in extracted_sources:
                continue
            files = extracted_sources[zip_path]
            legacy_members = [
                member for path, member, _ in files
                if path.suffix.lower() in DRAWING_EXTS and path.suffix.lower() != ".pdf"
            ]
            legacy_flags = _drawing_group_flags(legacy_members)
            plumbing_plan_scopes = _plumbing_plan_scopes(
                legacy_members, source_building, source_discipline, numeric_building_aliases,
            )
            for path, member, page_number in files:
                handle_member(
                    zip_path, member, Path(member).name,
                    source_building, source_discipline, numeric_building_aliases,
                    *legacy_flags,
                    lambda target: shutil.copy2(path, target),
                    page_number=page_number,
                )
            continue
        if (
            zip_path.suffix.lower() == ".zip"
            and not _archive_contains_nested_archive(zip_path)
        ):
            try:
                archive = zipfile.ZipFile(zip_path)
            except Exception as exc:
                failed_count += 1
                failed_inputs.append(zip_path)
                rows.append({
                    "原始压缩包": zip_path.name,
                    "原始路径": str(zip_path),
                    "原始文件名": zip_path.name,
                    "判断项目名": project_name,
                    "状态": "解压失败",
                    "剔除关键词或待复核原因": str(exc),
                })
                continue
            with archive:
                plumbing_plan_scopes = _plumbing_plan_scopes(
                    [_zip_member_name(info) for info in archive.infolist() if not info.is_dir()],
                    source_building, source_discipline, numeric_building_aliases,
                )
                for info in archive.infolist():
                    member_name = _zip_member_name(info)
                    original_name = Path(member_name).name
                    if info.is_dir():
                        continue

                    def copy_zip_member(target: Path, *, archive=archive, info=info) -> None:
                        with archive.open(info) as src, target.open("wb") as dst:
                            shutil.copyfileobj(src, dst)

                    handle_member(
                        zip_path,
                        member_name,
                        original_name,
                        source_building,
                        source_discipline,
                        numeric_building_aliases,
                        plumbing_has_fire_plan,
                        plumbing_has_fire_system_diagram,
                        plumbing_has_fire_description,
                        electrical_has_emergency_lighting_plan,
                        electrical_has_lighting_plan,
                        electrical_has_fire_or_alarm_plan,
                        hvac_has_smoke_exhaust_plan,
                        plumbing_has_outdoor_fire_plan,
                        copy_zip_member,
                    )
            continue

        extract_dir = batch_dir / "extracted" / _safe_part(zip_path.stem)
        try:
            if extract_dir.exists():
                shutil.rmtree(extract_dir)
            _extract_archive_tree(zip_path, extract_dir)
        except Exception as exc:
            failed_count += 1
            failed_inputs.append(zip_path)
            rows.append({
                "原始压缩包": zip_path.name,
                "原始路径": str(zip_path),
                "原始文件名": zip_path.name,
                "判断项目名": project_name,
                "状态": "解压失败",
                "剔除关键词或待复核原因": str(exc),
            })
            continue

        extracted_files = sorted(path for path in extract_dir.rglob("*") if path.is_file())
        plumbing_plan_scopes = _plumbing_plan_scopes(
            [path.relative_to(extract_dir).as_posix() for path in extracted_files],
            source_building, source_discipline, numeric_building_aliases,
        )
        recursive_flags = _drawing_group_flags(
            [path.relative_to(extract_dir).as_posix() for path in extracted_files]
        )
        plumbing_has_fire_plan = plumbing_has_fire_plan or recursive_flags[0]
        plumbing_has_fire_system_diagram = (
            plumbing_has_fire_system_diagram or recursive_flags[1]
        )
        plumbing_has_fire_description = plumbing_has_fire_description or recursive_flags[2]
        electrical_has_emergency_lighting_plan = (
            electrical_has_emergency_lighting_plan or recursive_flags[3]
        )
        electrical_has_lighting_plan = electrical_has_lighting_plan or recursive_flags[4]
        electrical_has_fire_or_alarm_plan = (
            electrical_has_fire_or_alarm_plan or recursive_flags[5]
        )
        hvac_has_smoke_exhaust_plan = hvac_has_smoke_exhaust_plan or recursive_flags[6]
        plumbing_has_outdoor_fire_plan = (
            plumbing_has_outdoor_fire_plan or recursive_flags[7]
        )

        for extracted_file in extracted_files:
            member_name = extracted_file.relative_to(extract_dir).as_posix()
            original_name = extracted_file.name

            def copy_extracted_member(target: Path, *, extracted_file=extracted_file) -> None:
                shutil.copy2(extracted_file, target)

            handle_member(
                zip_path,
                member_name,
                original_name,
                source_building,
                source_discipline,
                numeric_building_aliases,
                plumbing_has_fire_plan,
                plumbing_has_fire_system_diagram,
                plumbing_has_fire_description,
                electrical_has_emergency_lighting_plan,
                electrical_has_lighting_plan,
                electrical_has_fire_or_alarm_plan,
                hvac_has_smoke_exhaust_plan,
                plumbing_has_outdoor_fire_plan,
                copy_extracted_member,
            )

    output_zip = output / f"{project_name}.zip"
    manifest_csv = output / f"{project_name}_图纸整理清单_{stamp}.csv"
    _write_manifest(rows, manifest_csv, automatic=automatic)
    unknown_disciplines = sum(
        row.get("判断专业") == "待确认专业" and bool(row.get("输出相对路径")) for row in rows
    )
    if require_resolved_disciplines and unknown_disciplines:
        _cleanup_processing(batch_dir)
        raise ValueError(f"{unknown_disciplines} 张图纸尚未识别专业，已保留原包及整理清单，未发送成品。")
    if require_review_free and review_count:
        _cleanup_processing(batch_dir)
        raise ValueError(f"{review_count} 份图纸尚未通过核对，已保留原包及整理清单，未发送成品。")
    if organized_count > 0:
        emit("package", organized=organized_count, excluded=removed_count)
        _zip_dir(organized_root, output_zip)
        output_zips = _split_oversized_zip(output_zip, project_name)
    else:
        output_zips = ()
    recovery_paths = []
    for path in failed_inputs:
        recovery_dir = paths["drawings"] / "archive" / "解压失败"
        recovery_dir.mkdir(parents=True, exist_ok=True)
        recovery_path = _unique_path(recovery_dir / path.name)
        path.rename(recovery_path)
        recovery_paths.append(str(recovery_path))
    retained = {path.name: input_signatures[path.name] for path in zip_paths if path not in failed_inputs}
    if retained:
        retained_state = _retained_inbox_state(inbox)
        _save_state({**_load_state(retained_state), **retained}, retained_state)
    cleaned_paths = _cleanup_processing(batch_dir)

    state.update({
        "status": "completed",
        "processed_at": now.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "project_name": project_name,
        "output_zip": str(output_zips[0]) if output_zips else "",
        "output_zips": [str(path) for path in output_zips],
        "manifest_csv": str(manifest_csv),
        "organized_count": organized_count,
        "removed_count": removed_count,
        "review_count": review_count,
        "failed_count": failed_count,
        "failed_input_archives": recovery_paths,
        "cleaned_paths": cleaned_paths,
    })
    _save_state(state, state_file)

    return ProcessResult(
        project_name=project_name,
        batch_id=batch_id,
        input_count=len(zip_paths),
        organized_count=organized_count,
        removed_count=removed_count,
        review_count=review_count,
        failed_count=failed_count,
        output_zip=output_zips[0] if output_zips else output_zip,
        output_zips=output_zips,
        manifest_csv=manifest_csv,
    )
