"""Fit horizontal PDF text replacements using the source font and cell geometry."""
import re
from dataclasses import dataclass

import pymupdf as pdf


class LayoutError(Exception):
    pass


FONT_ERROR = '原 PDF 的字体无法准确显示新文字。请提供包含所需字形的 PDF 或 Word 原稿。'
SPACE_ERROR = '新文字会超出表格或原排版范围，请缩短文字或提供 Word 原稿。'
CJK = {'Heiti': 'china-s', 'Song': 'china-ss', 'Fangti': 'china-t', 'Ming': 'china-ts',
       'Gothic': 'japan', 'Mincho': 'japan-s', 'Dotum': 'korea', 'Batang': 'korea-s'}


def family(name):
    # A resource may use the full name while extracted spans use the
    # PostScript name, e.g. Arial Regular vs ArialMT. Keep weight and slant.
    name = re.sub(r'^[A-Z]{6}\+', '', name)
    name = re.sub(r'(?:PS)?MT$|PS(?=-)', '', name)
    return re.sub(r'[\s_-]', '', name).lower().removesuffix('regular')


@dataclass
class Face:
    resource: str
    font: object = None
    buffer: bytes = None
    xref: int = 0

    def length(self, text, size):
        if self.font:
            return self.font.text_length(text, fontsize=size)
        return pdf.get_text_length(text, fontname=self.resource, fontsize=size)

    def install(self, page):
        if not self.xref:
            return self.resource
        # Redaction can discard the font resource when removing its last use.
        for ref, _, _, _, name, _, owner in page.get_fonts(full=True):
            if not owner and ref == self.xref and name == self.resource:
                return '/' + name
        alias = 'XiaoXFont' + str(self.xref)
        ref = page.insert_font(fontname=alias, fontbuffer=self.buffer)
        if not ref or page.parent.extract_font(ref)[3] != self.buffer:
            raise LayoutError(FONT_ERROR)
        return '/' + alias


def resolve_face(page, span, text, fonts):
    """Never use a substitute with a different typeface for a missing glyph."""
    name = family(span['font'])
    for ref, ext, subtype, base, resource, encoding, owner in page.get_fonts(full=True):
        if owner or name != family(base):
            continue
        if not re.fullmatch(r'[A-Za-z0-9_.+-]+', resource):
            continue
        if ext == 'n/a':
            if base in CJK and encoding.endswith('-H'):
                return Face(CJK[base])
            if base in pdf.Base14_fontdict.values() and text.isascii():
                return Face(base)
            continue
        if ext not in ('ttf', 'otf', 'cff', 'cid') or encoding not in ('Identity-H', 'WinAnsiEncoding'):
            continue
        if ref not in fonts:
            data = page.parent.extract_font(ref)[3]
            if not data:
                continue
            fonts[ref] = Face(resource, pdf.Font(fontbuffer=data), data, ref)
        face = fonts[ref]
        if not all(face.font.has_glyph(ord(c)) for c in set(text)):
            continue
        # Distinct subsets of the same family may occur on the same page.
        if all(face.font.has_glyph(ord(c)) for c in set(span['text'])):
            return Face(resource, face.font, face.buffer, ref)
    raise LayoutError(FONT_ERROR)


def vertical_rules(page):
    """Account for ruled cells, stroked rectangles and thin filled borders."""
    for drawing in page.get_cdrawings():
        half = (drawing.get('width') or 0) / 2
        for item in drawing['items']:
            if item[0] == 'l':
                (x0, y0), (x1, y1) = item[1:3]
                if abs(x1 - x0) <= .4 and abs(y1 - y0) >= 2:
                    yield (x0 + x1) / 2, min(y0, y1), max(y0, y1), half
            elif item[0] == 're':
                x0, y0, x1, y1 = item[1]
                if y1 - y0 >= 2:
                    yield x0, y0, y1, half
                    yield x1, y0, y1, half
            elif item[0] == 'qu':
                quad = pdf.Quad(item[1])
                for edge in ((quad.ul, quad.ll), (quad.ur, quad.lr)):
                    a, b = edge
                    if abs(a.x - b.x) <= .4:
                        yield a.x, min(a.y, b.y), max(a.y, b.y), half


def cell_bounds(page, span, spans, rules):
    rect = pdf.Rect(span['bbox'])
    mid = (rect.y0 + rect.y1) / 2
    left, right = 0, page.cropbox.width
    has_right = False
    for x, top, bottom, half in rules:
        if not top <= mid <= bottom:
            continue
        if x <= rect.x0 + .1:
            left = max(left, x + half)
        elif x >= rect.x1 - .1:
            right = min(right, x - half)
            has_right = True
        else:
            # A single extracted span can straddle multiple cells.
            raise LayoutError(SPACE_ERROR)
    for other in spans:
        if other is span:
            continue
        box = pdf.Rect(other['bbox'])
        if box.y0 < mid < box.y1:
            if box.x0 >= rect.x1 - .1:
                right = min(right, box.x0)
            if box.x1 <= rect.x0 + .1:
                left = max(left, box.x1)
    # In particular do not assume blank space is free if borders are raster
    # images. When no vector boundary is available stay in the original box.
    if not has_right:
        return rect.x0, min(right, rect.x1), 'left'
    a, b = rect.x0 - left, right - rect.x1
    padding = min(2, max(0, min(a, b)))
    if abs(a - b) <= 1.5:
        return left + padding, right - padding, 'center'
    if b <= 3 and a > b + 2:
        return left + padding, rect.x1, 'right'
    return rect.x0, right - min(2, max(0, b)), 'left'


@dataclass
class Replacement:
    cut: pdf.Rect
    point: pdf.Point
    value: str
    face: Face
    size: float
    original: dict
    left: float
    right: float

    def write(self, page):
        if self.value:
            page.insert_text(self.point, self.value, fontname=self.face.install(page), fontsize=self.size,
                             color=pdf.sRGB_to_pdf(self.original['color']),
                             fill_opacity=self.original.get('alpha', 255) / 255)

    def verify(self, written):
        if not self.value.strip():
            return
        # Match the actual location, not a copy of the same phrase elsewhere.
        for item in written:
            if (abs(item['origin'][1] - self.point.y) > .2 or abs(item['origin'][0] - self.point.x) > .2
                    or item['text'].strip() != self.value.strip()):
                continue
            if family(item['font']) != family(self.original['font']) or abs(item['size'] - self.size) > .15:
                raise LayoutError(FONT_ERROR)
            rect = pdf.Rect(item['bbox'])
            old = pdf.Rect(self.original['bbox'])
            if (rect.x0 < self.left - .2 or rect.x1 > self.right + .2 or
                    rect.y0 < old.y0 - .5 or rect.y1 > old.y1 + .5):
                raise LayoutError(SPACE_ERROR)
            return
        raise LayoutError('PDF 修改后的文字或位置校验失败，请缩短文字或提供 Word 原稿。')


def prepare(page, span, spans, value, rules, fonts):
    if not span['horizontal'] or '\n' in value or '\t' in value:
        raise LayoutError('PDF 暂支持横排单行修改。需要重新排版时请发 Word。')
    rect = pdf.Rect(span['bbox'])
    cut = pdf.Rect(rect.x0 + .1, rect.y0 + rect.height * .28,
                   rect.x1 - .1, rect.y1 - rect.height * .28)
    if cut.is_empty or any(cut.intersects(pdf.Rect(other['bbox'])) for other in spans if other is not span):
        raise LayoutError('文字存在重叠，无法安全替换。请提供 Word 原稿。')
    face = resolve_face(page, span, value, fonts)
    left, right, align = cell_bounds(page, span, spans, rules)
    size = span['size']
    width = face.length(value, size)
    available = right - left
    if width > available + .1:
        scale = available / width
        if scale < .92:
            raise LayoutError(SPACE_ERROR)
        size *= scale
        width = available
    point = pdf.Point(span['origin'])
    # Keep the original origin despite rounding in PDF width tables.
    if abs(width - rect.width) > .15:
        if align == 'center':
            point.x = (left + right - width) / 2
        elif align == 'right':
            point.x = right - width
    return Replacement(cut, point, value, face, size, span, left, right)


def apply(doc, blocks, changes):
    updates, fonts, rules = {}, {}, {}
    for key, value in changes.items():
        n, span, spans = blocks.targets[key]
        page = doc[n]
        if n not in rules:
            rules[n] = list(vertical_rules(page))
        updates.setdefault(n, []).append(prepare(page, span, spans, value, rules[n], fonts))
    for n, edits in updates.items():
        page = doc[n]
        for edit in edits:
            page.add_redact_annot(edit.cut, fill=False, cross_out=False)
        page.apply_redactions(images=0, graphics=0, text=0)
        for edit in edits:
            edit.write(page)
    result = doc.tobytes(garbage=2, deflate=True)
    with pdf.open(stream=result, filetype='pdf') as copy:
        if len(copy) != len(doc):
            raise LayoutError('PDF 页数发生变化，已停止回传。')
        for n, edits in updates.items():
            data = copy[n].get_text('dict', flags=pdf.TEXTFLAGS_DICT & ~pdf.TEXT_PRESERVE_IMAGES)
            written = [s for b in data['blocks'] for line in b.get('lines', []) for s in line['spans']]
            for edit in edits:
                edit.verify(written)
    return result
