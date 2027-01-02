"""Page geometry for locating labels on engineering plans. Coordinates start at bottom left."""
from __future__ import annotations

import ctypes
import math
import re
from dataclasses import dataclass

import pypdfium2 as pdfium
import pypdfium2.raw as pdf


def center(box):
    x, y, w, h = box
    return x + w / 2, y + h / 2


def enclosing(boxes):
    left = min(b[0] for b in boxes)
    bottom = min(b[1] for b in boxes)
    return [left, bottom, max(b[0] + b[2] for b in boxes) - left,
            max(b[1] + b[3] for b in boxes) - bottom]


@dataclass
class Plan:
    width: float = 1
    height: float = 1
    north: float | None = None  # degrees clockwise from the top of the displayed sheet

    def sector(self, box):
        x, y = center(box)
        if self.north is None:
            cells = ("左下", "中下", "右下", "左侧", "中部", "右侧", "左上", "中上", "右上")
            return cells[min(2, max(0, int(y * 3))) * 3 + min(2, max(0, int(x * 3)))]
        if max(abs(x - .5), abs(y - .5)) < .10:
            return "中部"
        bearing = math.degrees(math.atan2((x - .5) * self.width, (y - .5) * self.height))
        return ("北", "东北", "东", "东南", "南", "西南", "西", "西北")[int(((bearing - self.north + 22.5) % 360) // 45)] + "侧"


def _triangle(obj, count):
    # A standard CAD north symbol is a slender filled triangle spanning a circle.
    matrix = obj.get_matrix()
    points = []
    for index in range(count):
        seg = pdf.FPDFPath_GetPathSegment(obj, index)
        x, y = ctypes.c_float(), ctypes.c_float()
        if not pdf.FPDFPathSegment_GetPoint(seg, x, y):
            return None
        pt = matrix.on_point(x.value, y.value)
        if pt not in points:
            points.append(pt)
    if len(points) != 3:
        return None
    a, b, tip = min(((points[i - 2], points[i - 1], points[i]) for i in range(3)),
                    key=lambda triple: math.dist(triple[0], triple[1]))
    base = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
    length = math.dist(tip, base)
    if not length or not .045 < math.dist(a, b) / length < .26:
        return None
    if abs(math.dist(tip, a) - math.dist(tip, b)) > length * .035:
        return None
    return base, tip, length


def _north_vectors(page):
    circles, pointers = [], []
    for obj in page.get_objects(filter=[pdf.FPDF_PAGEOBJ_PATH]):
        if obj.level:
            continue  # do not mix the local coordinates of nested PDF forms
        count = pdf.FPDFPath_CountSegments(obj)
        if count not in (3, 4, 13):
            continue
        l, b, r, t = obj.get_bounds()
        w, h = r - l, t - b
        if not 24 <= max(w, h) <= 220:
            continue
        if count == 13:
            if abs(w - h) < w * .04 and all(pdf.FPDFPathSegment_GetType(
                    pdf.FPDFPath_GetPathSegment(obj, i)) == pdf.FPDF_SEGMENT_BEZIERTO for i in (1, 4, 7, 10)):
                circles.append(((l + r) / 2, (b + t) / 2, (w + h) / 2))
        elif arrow := _triangle(obj, count):
            pointers.append(arrow)
    angles = []
    for base, tip, length in pointers:
        mid = ((tip[0] + base[0]) / 2, (tip[1] + base[1]) / 2)
        if any(abs(diameter - length) < diameter * .08 and math.dist(mid, (x, y)) < diameter * .04
               for x, y, diameter in circles):
            angle = math.degrees(math.atan2(tip[0] - base[0], tip[1] - base[1]))
            angles.append((angle + page.get_rotation()) % 360)
    return angles


def plan_geometry(path, number, data):
    """Only use explicit north evidence. Page rotation alone cannot establish north."""
    angles = []
    for line in data.get("text", []) + data.get("ocr", []):
        match = re.fullmatch(r"(?:北|正北|指北针|北向)[:：]?([↑↗→↘↓↙←↖])", re.sub(r"\s", "", line["text"]))
        if match:
            angles.append("↑↗→↘↓↙←↖".index(match[1]) * 45)
    plan = Plan()
    try:
        with open(path, "rb") as source, pdfium.PdfDocument(source) as document:
            page = document[number - 1]
            plan.width, plan.height = page.get_size()
            angles.extend(_north_vectors(page))
    except (OSError, pdfium.PdfiumError, IndexError, ValueError):
        pass
    if angles and all(abs((angle - angles[0] + 180) % 360 - 180) < 6 for angle in angles):
        plan.north = angles[0]
    return plan
