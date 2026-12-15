"""One marked floor plan per Word page, preserving the drawing's own labels."""
from __future__ import annotations

from pathlib import Path

import pypdfium2 as pdfium
from PIL import Image, ImageDraw
from docx import Document
from docx.enum.section import WD_ORIENT, WD_SECTION
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Mm, Pt


class RenderError(Exception):
    """One PDF page could not be rendered. Other drawings may still be usable."""


def marked_plan(path: Path, page_number: int, outlines: list, target: Path) -> None:
    try:
        with pdfium.PdfDocument(path) as pdf:
            page = pdf[page_number - 1]
            bitmap = page.render(scale=min(4., 5400 / max(page.get_size())))
            try:
                image = bitmap.to_pil().convert("RGB")
            finally:
                bitmap.close()
    except (pdfium.PdfiumError, ValueError, IndexError, OverflowError) as exc:
        raise RenderError from exc

    draw = ImageDraw.Draw(image)
    stroke = max(3, round(max(image.size) / 480))
    frames = set()
    for outline in outlines:
        # OCR and wall coordinates use the lower left. Images start at the top left.
        points = tuple((round(x * (image.width - 1)), round((1-y) * (image.height - 1)))
                       for x, y in outline)
        frames.add(points + points[:1])
    for color, width in (("white", stroke + 2), ("#EA171C", stroke)):
        for polygon in frames:
            draw.line(polygon, fill=color, width=width, joint="curve")
    image.save(target, compress_level=3)


def write_report(path: Path, images: list[Path]) -> None:
    document = Document()
    style = document.styles["Normal"]
    style.font.size = Pt(1)
    style.paragraph_format.space_before = style.paragraph_format.space_after = Pt(0)
    style.paragraph_format.line_spacing = 1.
    for index, image in enumerate(images):
        with Image.open(image) as picture:
            w, h = picture.size
        section = document.add_section(WD_SECTION.NEW_PAGE) if index else document.sections[0]
        section.orientation = WD_ORIENT.LANDSCAPE if w > h else WD_ORIENT.PORTRAIT
        section.page_width, section.page_height = (Mm(420), Mm(297)) if w > h else (Mm(297), Mm(420))
        scale = min((section.page_width - Mm(14)) / w, (section.page_height - Mm(18)) / h)
        section.left_margin = section.right_margin = Mm(7)
        section.top_margin = int((section.page_height - h * scale) / 2) - Mm(1)
        section.bottom_margin = Mm(6)
        paragraph = document.add_paragraph()
        paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
        paragraph.add_run().add_picture(str(image), width=int(w * scale), height=int(h * scale))
    document.save(path)
