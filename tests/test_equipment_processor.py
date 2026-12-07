from pathlib import Path
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import pytest
from openpyxl import Workbook

import equipment_processor
from equipment_processor import _extract_source_rows


def test_extracts_all_valid_sheets_and_skips_non_data_sheets(tmp_path: Path) -> None:
    source = tmp_path / "multi-sheet.xlsx"
    workbook = Workbook()

    cover = workbook.active
    cover.title = "封面"
    cover.append(["项目设备清单"])
    cover.append(["编制说明"])

    alarms = workbook.create_sheet("报警设备")
    alarms.append(["序号", "设备名称", "产品型号", "生产厂家", "数量"])
    alarms.append([1, "点型感烟火灾探测器", "JTY-GD-01", "甲公司", "10个"])

    hydrants = workbook.create_sheet("消火栓设备")
    hydrants.append(["设备名称", "规格型号", "制造商", "工程量", "证书编号"])
    hydrants.append(["室内消火栓", "SN65", "乙公司", "6套", "CCCF-123456"])

    combined = workbook.create_sheet("组合表头")
    combined.append(["序号", None, None, "名称及规格", "来源和产地/用途", "使用部位", None, None, "数量"])
    combined.append([1, None, None, "防火阀FHFWSDc-K-1250*1000", "丙公司", "消防防排烟系统", None, None, "一批"])

    workbook.create_sheet("空表")
    workbook.save(source)

    review_notes: list[str] = []
    rows = _extract_source_rows(source, review_notes)

    assert [row["name"] for row in rows] == [
        "点型感烟火灾探测器",
        "室内消火栓",
        "防火阀FHFWSDc-K-1250*1000",
    ]
    assert [row["maker"] for row in rows] == ["甲公司", "乙公司", "丙公司"]
    assert [row["_sheet_name"] for row in rows] == ["报警设备", "消火栓设备", "组合表头"]
    assert [row["_row_index"] for row in rows] == [2, 2, 2]
    assert review_notes == []


def test_prepare_only_selected_batch(tmp_path: Path) -> None:
    inbox = tmp_path / "02_equipment_lists" / "inbox"
    inbox.mkdir(parents=True)
    for name, device in (("current.xlsx", "室内消火栓"), ("stale.xlsx", "隔膜气压罐")):
        workbook = Workbook()
        sheet = workbook.active
        sheet.append(["设备名称", "数量"])
        sheet.append([device, 1])
        workbook.save(inbox / name)

    with pytest.raises(RuntimeError, match="未找到可处理"):
        equipment_processor.prepare_equipment_lists(tmp_path, file_names=[])
    result = equipment_processor.prepare_equipment_lists(tmp_path, file_names=["current.xlsx"])
    assert result.source_count == 1
    assert result.unknown == []
    assert result.rows[0][0] == "消火栓系统"
    assert result.rows[0][3] == ""
    assert result.rows[0][6] == ""
    assert (inbox / "current.xlsx").exists()
    assert (inbox / "stale.xlsx").exists()


def test_word_report_extracts_only_equipment_rows_and_retains_sources(tmp_path: Path) -> None:
    inbox = tmp_path / "02_equipment_lists" / "inbox"
    inbox.mkdir(parents=True)
    source = inbox / "查验报告.docx"
    stale = inbox / "另一个项目.doc"
    stale.touch()
    ns = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    tag = lambda name: f"{{{ns}}}{name}"
    doc = ET.Element(tag("document"))
    body = ET.SubElement(doc, tag("body"))

    def add_row(table, cells, span=1):
        row = ET.SubElement(table, tag("tr"))
        for value in cells:
            cell = ET.SubElement(row, tag("tc"))
            if span > 1:
                props = ET.SubElement(cell, tag("tcPr"))
                ET.SubElement(props, tag("gridSpan"), {tag("val"): str(span)})
            paragraph = ET.SubElement(cell, tag("p"))
            ET.SubElement(ET.SubElement(paragraph, tag("r")), tag("t")).text = value

    cover = ET.SubElement(body, tag("tbl"))
    add_row(cover, ["工程名称", "项目"])
    table = ET.SubElement(body, tag("tbl"))
    headers = ["序号", "材料/构配件/设备名称", "规格（型号）", "生产厂家及生产日期/批号", "使用数量", "检验报告编号"]
    add_row(table, headers)
    add_row(table, ["（一）涉及消防的建筑设备"], span=len(headers))
    add_row(table, ["1", "/", "／", "-", "—", "/"])
    add_row(table, headers)
    add_row(table, ["2", "室内消火栓", "SN65", "甲公司 / 2025年3月2日", "6套", "XF2500618"])
    with ZipFile(source, "w") as package:
        package.writestr("word/document.xml", ET.tostring(doc))

    rows = _extract_source_rows(source, [])
    assert len(rows) == 1
    assert rows[0]["_sheet_name"] == "Word 表 2"
    assert rows[0]["name"] == "室内消火栓"
    assert rows[0]["model"] == "SN65"
    assert rows[0]["maker"] == "甲公司"
    assert rows[0]["date"] == "2025-03-02"
    assert rows[0]["quantity"] == "6套"
    assert rows[0]["proof"] == "XF2500618"

    assert source.exists()
    assert stale.exists()


@pytest.mark.parametrize(
    ("heading", "shifted", "recognized"),
    [
        ("四、涉及消防的建筑材料、构配件和设备的进场试验报告汇总表", False, True),
        ("四、其他设备记录", False, False),
        ("四、涉及消防的建筑材料、构配件和设备的进场试验报告汇总表", True, False),
    ],
)
def test_blank_word_header_only_recovers_the_known_inspection_table(
    tmp_path: Path, heading: str, shifted: bool, recognized: bool,
) -> None:
    ns = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    tag = lambda name: f"{{{ns}}}{name}"
    doc = ET.Element(tag("document"))
    body = ET.SubElement(doc, tag("body"))

    def paragraph(parent, text):
        p = ET.SubElement(parent, tag("p"))
        ET.SubElement(ET.SubElement(p, tag("r")), tag("t")).text = text

    paragraph(body, heading)
    table = ET.SubElement(body, tag("tbl"))
    rows = [
        [""] * 9,
        ["（四）涉及消防的建筑构配件"],
        ["1", "室内消火栓", "SN65", "甲公司", "", "建筑内", "见证单位", "甲检测有限公司", "XF20260801"],
        ["2", "挡烟垂壁", "YCB-1000", "乙公司 / 2025年3月2日", "8套", "建筑内", "见证单位", "乙检验中心", "GX202601234"],
    ]
    if shifted:
        rows[-1][7], rows[-1][8] = rows[-1][8], rows[-1][7]
    for values in rows:
        tr = ET.SubElement(table, tag("tr"))
        for index, value in enumerate(values):
            cell = ET.SubElement(tr, tag("tc"))
            if index in {0, 3}:
                props = ET.SubElement(cell, tag("tcPr"))
                ET.SubElement(props, tag("gridSpan"), {tag("val"): "2"})
            paragraph(cell, value)
    source = tmp_path / "消防查验报告.docx"
    with ZipFile(source, "w") as package:
        package.writestr("word/document.xml", ET.tostring(doc))

    if not recognized:
        with pytest.raises(RuntimeError, match="未能识别清单表头"):
            _extract_source_rows(source, [])
        return
    extracted = _extract_source_rows(source, [])
    assert [row["name"] for row in extracted] == ["室内消火栓", "挡烟垂壁"]
    assert [row["quantity"] for row in extracted] == ["", "8套"]
    assert [row["maker"] for row in extracted] == ["甲公司", "乙公司"]
    assert [row["date"] for row in extracted] == ["", "2025-03-02"]
    assert [row["proof"] for row in extracted] == ["XF20260801", "GX202601234"]
    assert [row["_row_index"] for row in extracted] == [3, 4]


def test_filters_empty_and_total_rows_and_disambiguates_headers(tmp_path: Path) -> None:
    source = tmp_path / "totals.xlsx"
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "清单"
    sheet.append([
        "序号", "使用部位", "所属系统", "设备名称", "规格型号",
        "厂家电话", "生产厂家及生产日期/批号", "数量",
        "检验报告日期", "型式检验报告编号",
    ])
    sheet.append([None] * 10)
    sheet.append([
        1, "一层大厅", "消火栓系统", "室内消火栓", "SN65",
        "020-12345678", "甲厂 / 2025-04-01", "5套",
        "2025-01-10", "XF2025001",
    ])
    sheet.append(["", "", "", "总计", "", "", "", "5套", "", ""])
    sheet.append(["", "", "", "合计", "", "", "", "5套", "", ""])
    sheet.append(["小计", "", "", "共1项", "", "", "", "5套", "", ""])
    workbook.save(source)

    rows = _extract_source_rows(source, [])
    assert len(rows) == 1
    assert rows[0]["system"] == "消火栓系统"
    assert rows[0]["maker"] == "甲厂"
    assert rows[0]["date"] == "2025-04-01"
    assert rows[0]["proof"] == "XF2025001"


@pytest.mark.parametrize(
    ("row", "expected"),
    [
        ({"name": "水幕喷头"}, "雨淋、水幕及水喷雾灭火系统"),
        ({"name": "雨淋喷头"}, "雨淋、水幕及水喷雾灭火系统"),
        ({"name": "气体喷头"}, "气体灭火系统"),
        ({"name": "七氟丙烷喷头"}, "气体灭火系统"),
        ({"name": "泡沫炮"}, "固定消防炮灭火系统"),
        ({"name": "泡沫喷头"}, "泡沫灭火系统"),
        ({"name": "排烟风机控制柜"}, "消防电源及其配电"),
        ({"name": "消防泵控制柜"}, "消防电源及其配电"),
        ({"name": "应急照明集中电源"}, "消防应急照明和疏散指示系统"),
        ({"name": "手提式干粉灭火器", "system": "干粉灭火系统"}, "灭火器"),
        ({"name": "消火栓按钮", "system": "消火栓系统"}, "火灾自动报警系统"),
        ({"name": "防火门监控器", "system": "防火门、窗和防火卷帘"}, "火灾自动报警系统"),
        ({"name": "室内消火栓", "system": "消火栓系统", "maker": "XX灭火器制造有限公司"}, "消火栓系统"),
        ({"name": "隔膜气压罐", "maker": "广东消火栓设备有限公司"}, ""),
    ],
)
def test_system_classification_precedence_and_maker_isolation(row: dict, expected: str) -> None:
    mapped, _ = equipment_processor._map_row(row)
    assert mapped[0] == expected


def test_escape_tsv_handles_cr_lf_tab_and_backslash() -> None:
    raw = "A\\tB\r\nC\tD\\nE"
    escaped = equipment_processor._escape_tsv(raw)
    assert "\r" not in escaped
    assert "\n" not in escaped
    assert "\t" not in escaped
    assert escaped == "A\\\\tB\\r\\nC\\tD\\\\nE"


def test_export_xls_roundtrips_multiline_backslash_and_quoted_project_name(tmp_path: Path) -> None:
    preview = equipment_processor.EquipmentPreview(
        rows=[
            ["消火栓系统", "室内消火栓\r\n附水带", "6", "2025-03-02", "C:\\temp\\SN65 / 甲公司", "XF2025\t001", "有", ""],
            ["", "隔膜气压罐", "", "", "SQL1000 / 乙公司", "CCCF-99", "", ""],
        ],
        unknown=[{"id": 2, "name": "隔膜气压罐", "model": "SQL1000", "system_hint": "", "source": "a.xlsx"}],
        source_count=1,
    )
    outputs = equipment_processor.export_equipment_lists(
        preview, tmp_path, "A's测试项目", {2: "消火栓系统"},
    )
    assert len(outputs) == 1
    sheets = equipment_processor._read_xls(outputs[0])
    _, rows = sheets[0]
    assert rows[1][0] == "消火栓系统"
    assert rows[1][1] == "室内消火栓\r\n附水带"
    assert rows[1][2] == 6.0
    assert rows[1][4] == "C:\\temp\\SN65 / 甲公司"
    assert rows[1][5] == "XF2025\t001"
    assert rows[1][6] == "有"
    assert rows[2][0] == "消火栓系统"
    assert rows[2][1] == "隔膜气压罐"
    assert rows[2][2] == ""
    assert rows[2][6] == ""


def test_total_filter_keeps_equipment_starting_with_heji(tmp_path: Path) -> None:
    source = tmp_path / "heji-device.xlsx"
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(["设备名称", "规格型号", "数量"])
    sheet.append(["合计计量模块", "M-01", "1"])
    sheet.append(["合计", "", "1"])
    sheet.append(["总计：1台", "", ""])
    sheet.append(["小计1台", "", ""])
    workbook.save(source)

    rows = _extract_source_rows(source, [])
    assert [row["name"] for row in rows] == ["合计计量模块"]


@pytest.mark.parametrize("date_first", [False, True])
def test_dedicated_date_column_beats_combined_maker_date_in_either_order(tmp_path: Path, date_first: bool) -> None:
    source = tmp_path / "maker-date.xlsx"
    workbook = Workbook()
    sheet = workbook.active
    if date_first:
        sheet.append(["设备名称", "出厂日期", "生产厂家及生产日期/批号", "数量"])
        sheet.append(["室内消火栓", "2025-04-01", "甲厂 / 2025-03-01", "2套"])
    else:
        sheet.append(["设备名称", "生产厂家及生产日期/批号", "出厂日期", "数量"])
        sheet.append(["室内消火栓", "甲厂 / 2025-03-01", "2025-04-01", "2套"])
    workbook.save(source)

    rows = _extract_source_rows(source, [])
    assert len(rows) == 1
    assert rows[0]["maker"] == "甲厂"
    assert rows[0]["date"] == "2025-04-01"


def test_multiple_proof_columns_are_not_duplicated(tmp_path: Path) -> None:
    source = tmp_path / "multi-proof.xlsx"
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(["设备名称", "型式检验报告编号", "产品认证证书编号"])
    sheet.append(["室内消火栓", "XF12345", "CCCF12345"])
    workbook.save(source)

    rows = _extract_source_rows(source, [])
    mapped, _ = equipment_processor._map_row(rows[0])
    assert mapped[5] == "XF12345；CCCF12345"
