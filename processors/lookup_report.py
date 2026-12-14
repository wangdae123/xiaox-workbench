"""Render small PDF regions and pair each marked image with editable Word text."""
from __future__ import annotations

import re
from pathlib import Path

import pypdfium2 as pdfium
from PIL import ImageDraw
from docx import Document
from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt, RGBColor


class CropError(Exception):
    """One PDF page could not be rendered. Other drawings may still be usable."""


def evidence_images(path: Path, page_number: int, hits: list[dict], folder: Path, offset: int) -> list[Path]:
    try:
        return _render_regions(path, page_number, hits, folder, offset)
    except (pdfium.PdfiumError, ValueError, IndexError, OverflowError) as exc:
        raise CropError from exc


def _render_regions(path: Path, page_number: int, hits: list[dict], folder: Path, offset: int) -> list[Path]:
    images = []
    with pdfium.PdfDocument(path) as pdf:
        page = pdf[page_number - 1]
        width, height = page.get_size()
        for index, hit in enumerate(hits, offset):
            x, y, w, h = hit["box"]
            x, y, w, h = x * width, y * height, w * width, h * height
            # Crop in the displayed orientation. Both readers use the bottom left as origin.
            label_height = max(mark[3] for mark in hit["marks"]) * height
            area = min(width, max(w * 1.32, h * 1.85, label_height * 22, min(width, height) * 0.065))
            aspect = 1.65 if len(hit["marks"]) > 1 else 1.96
            tall = min(height, max(area / aspect, h * 1.45))
            left = min(width - area, max(0, x + (w - area) / 2))
            bottom = min(height - tall, max(0, y + (h - tall) / 2))
            scale = min(12, 1120 / area)
            crop = (left, bottom, max(0, width - left - area), max(0, height - bottom - tall))
            bitmap = page.render(scale=scale, crop=crop)
            try:
                image = bitmap.to_pil().convert("RGB")
            finally:
                bitmap.close()
            border = max(2, round(image.width / 240))
            pad = border * 2
            draw = ImageDraw.Draw(image)
            for mx, my, mw, mh in hit["marks"]:
                x0, x1 = (mx * width - left) * scale, ((mx + mw) * width - left) * scale
                y0, y1 = (bottom + tall - (my + mh) * height) * scale, (bottom + tall - my * height) * scale
                box = (max(0, x0 - pad), max(0, y0 - pad), min(image.width - 1, x1 + pad), min(image.height - 1, y1 + pad))
                draw.rectangle(box, outline="#D3212D", width=border)
            target = folder / f"region-{index}.png"
            image.save(target)
            images.append(target)
    return images


def clean(value: str) -> str:
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]", "", value)


def word_tag(parent, name, **attrs):
    node = OxmlElement("w:" + name)
    for key, value in attrs.items():
        node.set(qn("w:" + key), str(value))
    parent.append(node)
    return node


def prepare_document():
    document = Document()
    section = document.sections[0]
    section.page_width, section.page_height = Inches(8.5), Inches(11)
    section.left_margin = section.right_margin = section.top_margin = section.bottom_margin = Inches(1)
    for name, size in (("Normal", 12), ("Title", 18), ("Heading 1", 15), ("Footer", 10)):
        style = document.styles[name]
        style.font.name = "Times New Roman"
        style.font.size = Pt(size)
        style.font.color.rgb = RGBColor(0, 0, 0)
        fonts = style.element.rPr.rFonts
        for key in list(fonts.attrib):
            if "theme" in key.lower():
                del fonts.attrib[key]
        fonts.set(qn("w:eastAsia"), "Songti SC")
        style.paragraph_format.space_before = Pt(10 if name == "Heading 1" else 0)
        style.paragraph_format.space_after = Pt(6)
        style.paragraph_format.line_spacing = 1.1
        if name in ("Heading 1", "Title"):
            style.font.bold = True
            style.paragraph_format.keep_with_next = True
            for border in style.element.xpath("./w:pPr/w:pBdr"):
                border.getparent().remove(border)
    footer = section.footer.paragraphs[0]
    footer.alignment = WD_ALIGN_PARAGRAPH.CENTER
    word_tag(footer._p, "fldSimple", instr="PAGE")
    return document


def results_table(document):
    table = document.add_table(rows=1, cols=2)
    table.autofit = False
    widths = (Inches(2.37), Inches(4.13))
    borders = word_tag(table._tbl.tblPr, "tblBorders")
    for edge in ("top", "bottom", "left", "right", "insideH", "insideV"):
        word_tag(borders, edge, val="single", sz=5, color="D9D9D9")
    margins = word_tag(table._tbl.tblPr, "tblCellMar")
    for edge in ("top", "bottom", "left", "right"):
        word_tag(margins, edge, w=90, type="dxa")
    row = table.rows[0]
    word_tag(row._tr.get_or_add_trPr(), "tblHeader")
    for i, cell in enumerate(row.cells):
        table.columns[i].width = cell.width = widths[i]
        word_tag(cell._tc.get_or_add_tcPr(), "shd", fill="E5EBF1")
        para = cell.paragraphs[0]
        para.paragraph_format.keep_with_next = True
        para.paragraph_format.space_after = Pt(0)
        para.add_run(("查找对象与图纸出处", "原图局部（红框标出对应文字）")[i]).bold = True
    return table


def append_record(table, number, entry, image):
    row = table.add_row()
    word_tag(row._tr.get_or_add_trPr(), "cantSplit")
    left, right = row.cells
    for i, cell in enumerate(row.cells):
        cell.width = table.columns[i].width
        cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
    first = left.paragraphs[0]
    first.paragraph_format.space_after = Pt(4)
    first.add_run(f"{number:02d}  " + clean(entry["term"])).bold = True
    location = left.add_paragraph()
    location.add_run(clean(entry["location"])).bold = True
    building = "  ".join(filter(None, [entry["building"], entry["discipline"]]))
    page = f"第 {entry['page']} 页"
    if entry["originalPage"]:
        page += f"（原第 {entry['originalPage']} 页）"
    name = re.sub(r"(?<=版)\s*\d+(?:\.\d+)?[KMG]B$", "", entry["title"], flags=re.I)
    evidence = entry["evidence"]
    lines = [building, name, "  ".join(filter(None, [entry["code"], page]))]
    if entry.get("related"):
        lines.append("另见 " + "、".join(dict.fromkeys(entry["related"])))
    if (entry["method"] == "文字层" or entry["term"] == "防火窗") and len(evidence) <= 40 and evidence != entry["term"]:
        lines.append("图中文字“" + evidence + "”")
    for value in lines:
        if value:
            p = left.add_paragraph()
            p.paragraph_format.space_after = Pt(2)
            p.add_run(clean(value)).font.size = Pt(10.5)
    para = right.paragraphs[0]
    para.alignment = WD_ALIGN_PARAGRAPH.CENTER
    para.paragraph_format.space_after = Pt(0)
    para.paragraph_format.line_spacing = 1
    picture = para.add_run().add_picture(str(image), width=Inches(3.94))
    if picture.height > Inches(2.45):
        picture.width = int(picture.width * Inches(2.45) / picture.height)
        picture.height = Inches(2.45)
    picture._inline.docPr.set("descr", clean(f"{entry['term']}，{entry['title']}，{entry['location']}"))


def write_report(path: Path, state: dict, pairs: list[tuple], log: list[dict]) -> None:
    document = prepare_document()
    document.add_heading("消防设备与特殊部位现场对照", 0)
    project = clean(state["project"])
    document.add_paragraph(project).runs[0].bold = True
    scope = clean("、".join(state["scope"]))
    files = len({entry["member"] for entry in log})
    scope_text = f"按“{scope}”筛选，" if scope else ""
    document.add_paragraph(f"本次{scope_text}查阅 {files} 份图纸。方位按指北针判断，无法确认北向时按图面上下左右描述。同一房间的气体灭火装置合并列出。")
    if state.get("sourcePartial"):
        document.add_paragraph("来源批次仅部分完成，本次只查阅已整理的图纸。")
    found = {hit["term"] for hit, _ in pairs}
    missing = [term for term in state["terms"] if term not in found]
    if missing:
        document.add_paragraph(clean("、".join(missing)) + "未找到可定位的文字标注，请复查图例和编号。")
    if pairs:
        document.add_heading("现场位置", level=1)
        table = results_table(document)
    elif not missing:
        document.add_paragraph("本次查阅范围内没有需要列出的现场位置。")
    for number, (entry, image) in enumerate(pairs, 1):
        append_record(table, number, entry, image)
    issues = [item for item in log if item["issue"]]
    if issues:
        document.add_heading("需人工查阅的图纸", level=1)
        for item in issues:
            page = f"第 {item['page']} 页" if item.get("page") else ""
            document.add_paragraph(clean("  ".join(filter(None, (item["member"], page, item["issue"])))))
    document.save(path)
