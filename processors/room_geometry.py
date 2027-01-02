"""Locate an annotation's target and trace the enclosing walls in displayed PDF coordinates."""
from __future__ import annotations

import ctypes
import math
from collections import defaultdict

import cv2
import numpy as np
import pypdfium2 as pdfium
import pypdfium2.raw as pdf

from drawing_geometry import center


def _paths(page):
    left, bottom, _, _ = page.get_bbox()
    x, y = ctypes.c_float(), ctypes.c_float()
    for obj in page.get_objects(filter=[pdf.FPDF_PAGEOBJ_PATH], max_depth=1):
        count = pdf.FPDFPath_CountSegments(obj)
        if not 2 <= count <= 256 or obj.level:
            continue
        l, b, r, t = obj.get_bounds()
        if max(r - l, t - b) < 9 and count != 13:
            continue
        matrix = obj.get_matrix()
        points = []
        for i in range(count):
            seg = pdf.FPDFPath_GetPathSegment(obj, i)
            if not pdf.FPDFPathSegment_GetPoint(seg, x, y):
                break
            u, v = matrix.on_point(x.value, y.value)
            points.append((u - left, v - bottom, pdf.FPDFPathSegment_GetType(seg)))
        else:
            yield points


class Linework:
    """Keep callout elbows even when the CAD exporter split them into two paths."""

    def __init__(self, paths):
        self.axes = ([], [])
        self.leaders = defaultdict(set)
        self.circles = set()
        for points in paths:
            if len(points) == 13 and all(k == pdf.FPDF_SEGMENT_BEZIERTO for _, _, k in points[1:]):
                xs, ys, _ = zip(*points)
                w, h = max(xs) - min(xs), max(ys) - min(ys)
                if 3 <= w <= 32 and abs(w - h) < w * .1:
                    self.circles.add((round(min(xs) + w / 2), round(min(ys) + h / 2)))
            for (x, y, _), (u, v, kind) in zip(points, points[1:]):
                if kind != pdf.FPDF_SEGMENT_LINETO:
                    continue
                if abs(y - v) < .24 and abs(x - u) > 8:
                    self.axes[0].append(((y + v) / 2, min(x, u), max(x, u)))
                elif abs(x - u) < .24 and abs(y - v) > 8:
                    self.axes[1].append(((x + u) / 2, min(y, v), max(y, v)))
                if abs(y - v) > 2 and math.hypot(x - u, y - v) < 300:
                    self.leaders[round(x), round(y)].add((u, v))
                    self.leaders[round(u), round(v)].add((x, y))
        for lines in self.axes:
            lines.sort()

    def target(self, label):
        x, y, w, h = label
        choices = []
        for base, left, right in self.axes[0]:
            if base > y + .65 * h:
                break
            if base < y - h or not .45 * w < right - left < 1.9 * w:
                continue
            error = (abs(left - x) + abs(right - x - w)) / w
            if error > .68:
                continue
            for elbow in (left, right):
                for u, v in self.leaders.get((round(elbow), round(base)), ()):
                    symbol = (round(u), round(v)) in self.circles
                    if not symbol and (error > .26 or abs(base - y) > .5 * h or abs(u - elbow) < 1):
                        continue
                    choices.append((not symbol, error + abs(base - y) / h, math.hypot(u - elbow, v - base), (u, v)))
        return min(choices)[-1] if choices else None


def _kernel(length, vertical):
    size = (max(1, int(length) // 2 * 2 + 1), 1)
    return cv2.getStructuringElement(cv2.MORPH_RECT, size[::-1] if vertical else size)


def _walls(page, drawing, scale):
    width, height = page.get_size()
    # Paired lines are the two faces of a wall. Fill only their common span,
    # then bridge door openings in the direction of that wall.
    walls = np.zeros((int(height * scale) + 1, int(width * scale) + 1), np.uint8)
    for vertical, lines in enumerate(drawing.axes):
        band = np.zeros_like(walls)
        for i, (offset, start, end) in enumerate(lines):
            j = i + 1
            while j < len(lines) and lines[j][0] <= offset + 9.1:
                other, a, b = lines[j]
                j += 1
                if other - offset < 2.3 or min(b, end) - max(a, start) <= 7:
                    continue
                p = round(max(a, start) * scale), round(offset * scale)
                q = round(min(b, end) * scale), round(other * scale)
                cv2.rectangle(band, p[::-1] if vertical else p, q[::-1] if vertical else q, 255, -1)
        band = cv2.morphologyEx(band, cv2.MORPH_CLOSE, _kernel(58 * scale, vertical))
        walls |= cv2.dilate(band, _kernel(14 * scale, vertical))
    if cv2.countNonZero(walls) > walls.size * .002:
        return walls

    # Scanned, rotated, flattened or single-line plans have no usable pairs.
    bitmap = page.render(scale=scale, grayscale=True)
    try:
        ink = cv2.threshold(bitmap.to_numpy().reshape(bitmap.height, bitmap.width)[::-1],
                            200, 255, cv2.THRESH_BINARY_INV)[1]
    finally:
        bitmap.close()
    walls = np.zeros_like(ink)
    for vertical in (False, True):
        band = cv2.morphologyEx(ink, cv2.MORPH_OPEN, _kernel(24 * scale, vertical))
        walls |= cv2.morphologyEx(band, cv2.MORPH_CLOSE, _kernel(42 * scale, vertical))
    return walls


class RoomLayout:
    def __init__(self, page):
        self.width, self.height = page.get_size()
        self.scale = min(1.25, 4800 / max(self.width, self.height))
        self.lines = Linework(_paths(page) if not page.get_rotation() else ())
        walls = _walls(page, self.lines, self.scale)
        _, self.labels, self.stats, _ = cv2.connectedComponentsWithStats(255 - walls, connectivity=4)
        self.outlines = {}

    def room_at(self, point, radius=0):
        x, y = point
        scale = self.scale
        cx, cy = round(x * scale), round(y * scale)
        r = round(radius * scale)
        height, width = self.labels.shape
        if not (0 <= cx < width and 0 <= cy < height):
            return None
        area = self.labels[max(0, cy-r):cy+r+1, max(0, cx-r):cx+r+1]
        candidates = []
        for index in np.unique(area):
            if not index:
                continue
            a, b, w, h, size = map(int, self.stats[index])
            if (not a or not b or a + w >= width or b + h >= height or min(w, h) < 15 * scale
                    or size < 600 * scale**2 or w * h > .35 * width * height or size < .38 * w * h):
                continue
            if self.labels[cy, cx] == index:
                return int(index)
            ys, xs = np.nonzero(area == index)
            dist = np.min((xs - min(cx, r))**2 + (ys - min(cy, r))**2)
            if dist <= r*r:
                candidates.append((dist, -size, int(index)))
        return min(candidates)[-1] if candidates else None

    def label_room(self, box):
        x, y = center(box)
        return self.room_at((x * self.width, y * self.height))

    def locate(self, box, follow_leader):
        label = [value * length for value, length in zip(box, (self.width, self.height) * 2)]
        tip = self.lines.target(label) if follow_leader and min(label[2:]) > 0 else None
        point = tip or center(label)
        return self.room_at(point, 9 if tip else 5), (point[0] / self.width, point[1] / self.height)

    def outline(self, index):
        """Keep recesses in non-rectangular rooms, e.g. a control room beside a substation."""
        if index in self.outlines:
            return self.outlines[index]
        x, y, w, h, size = map(int, self.stats[index])
        pad = max(1, round(3 * self.scale))
        if size > .89 * w * h or min(w, h) < 60 * self.scale:
            points = [(x-pad, y-pad), (x+w+pad, y-pad), (x+w+pad, y+h+pad), (x-pad, y+h+pad)]
        else:
            mask = (self.labels[y:y+h, x:x+w] == index).astype(np.uint8)
            # Close narrow intrusions from callouts, equipment and pipes while
            # retaining full-size alcoves. Snap nearly parallel edges to the wall.
            span = int(min(65 * self.scale, .28 * min(w, h))) // 2 * 2 + 1
            mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((span, span), np.uint8))
            mask = cv2.dilate(np.pad(mask, pad), np.ones((2*pad+1, 2*pad+1), np.uint8))
            contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            epsilon = min(15 * self.scale, max(w, h) * .05)
            vertices = cv2.approxPolyDP(max(contours, key=cv2.contourArea), epsilon, True)[:, 0]
            for i, pt in enumerate(vertices):
                prev = vertices[i-1]
                axis = int(np.argmin(abs(pt - prev)))
                if abs(pt[axis] - prev[axis]) <= 6 * self.scale:
                    pt[axis] = prev[axis] = (pt[axis] + prev[axis]) // 2
            points = [(int(u) + x-pad, int(v) + y-pad) for u, v in vertices]
        self.outlines[index] = [[max(0., min(1., a / (self.width * self.scale))),
                                 max(0., min(1., b / (self.height * self.scale)))] for a, b in points]
        return self.outlines[index]

    def contains(self, index, box):
        return cv2.pointPolygonTest(np.asarray(self.outline(index), np.float32), center(box), False) >= 0


def room_layout(path, number):
    try:
        with open(path, "rb") as source, pdfium.PdfDocument(source) as document:
            return RoomLayout(document[number - 1])
    except (OSError, pdfium.PdfiumError, IndexError, ValueError, cv2.error):
        return None
