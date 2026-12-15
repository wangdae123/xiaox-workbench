"""Select the drawings to consult and consolidate observations into site locations."""
from __future__ import annotations

import math
import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass, field
from statistics import median

from drawing_geometry import center, enclosing

GAS = "气体灭火系统"
WINDOW = "防火窗"
PUMP = "消防水泵房"
VALVE = "报警阀间"
FIRE_LIFT = "消防电梯机房"
ROOF_LEVEL = r"屋(?:面|顶)层?|天面层?|(?<!吊)顶层|机房层"
# Window IDs may have a rating before or after the number. A stray FC inside
# English prose (or a model in an HVAC drawing) is not a window.
FC = r"(?<![a-z])(?:[a-z]{0,3}fh?c[-—_()]?[甲乙丙]?[-—_()]?\d{1,6}[a-z]?[甲乙丙]?|fh?c[甲乙丙]?)(?![a-z0-9])"
PATTERNS = {
    GAS: r"气体灭火|气灭系统|七氟丙烷|七[气氟]丙[烷院]灭火|二氧化碳灭火|(?<![a-z])(?:ig-?(?:541|100|55|01)|fm-?200)(?!\d)",
    WINDOW: rf"防火窗|防火玻璃窗|{FC}",
    PUMP: r"消防(?:给水|供水|水)?泵房|消防水池(?:与|和|及|、)(?:消防)?水?泵房",
    VALVE: r"(?:湿式|干式|雨淋|预作用|干湿式)?报警阀组?[间室房]?",
    "排烟风机房": r"排烟(?:兼排风|排风)?风?机房|排风兼排烟风?机房|排烟风机室",
    "送风机房": r"(?<!加压)(?<!正压)送风风?机[房室]",
    "加压送风机房": r"(?:加压|正压)(?:送风风?|风)机[房室]",
    "补风机房": r"补风风?机[房室]|补风间",
    FIRE_LIFT: r"(?<!非)(?:消防(?:员)?电?梯|消梯|消防兼客梯)(?:兼(?:客|货)梯)?(?:#?\d+#?)?机[房室]",
}
TRADITIONAL = str.maketrans("氣體滅統風機間煙壓級補電綜變報閥濕組", "气体灭统风机间烟压级补电综变报阀湿组")


def normalize(text: str) -> str:
    return "".join(unicodedata.normalize("NFKC", text).casefold().translate(TRADITIONAL).split())


def lookup_terms(terms):
    """An additional keyword may be a synonym of a selected category."""
    return list(dict.fromkeys(VALVE if re.fullmatch(PATTERNS[VALVE], normalize(term)) else term
                              for term in terms))


def is_window_table(sheet):
    return bool(re.search(r"窗(?:编号|统计|明细|一览|汇总)?表|门窗一览", normalize(sheet["title"])))


def is_schedule(sheet):
    return sheet["discipline"] in ("建筑", "装修", "装饰") and (
        is_window_table(sheet) or bool(re.search(r"窗.{0,5}(?:大样|详图)", normalize(sheet["title"]))))


def is_plan(name):
    return bool(re.search(r"平面|楼层布置", name)) and not re.search(
        r"总平面|总图|立面图$|系统原理|抗震支|支吊架|室外|索引图|门窗表|楼梯大样", name)


def upper_floor(label):
    """The upper end of a numbered floor range, excluding basements."""
    values = []
    for part in re.split(r"[至到~～—、]|(?<=[层fF\d一二三四五六七八九十])-", label):
        number = floor_number(part)
        if number and number > 0:
            values.append(number)
    return max(values, default=None)


def top_floors(sheets):
    # Use the whole manifest before applying the user's scope. A filter on a
    # lower floor must not make that floor the top of the building.
    highest = {}
    for sheet in sheets:
        name = normalize(sheet["title"])
        if sheet["discipline"] != "建筑" or not is_plan(name) or re.search(ROOF_LEVEL, name):
            continue
        level = upper_floor(sheet["floor"])
        if level:
            building = sheet["building"]
            highest[building] = max(level, highest.get(building, 0))
    return highest


def sheet_terms(sheet, terms, highest=None):
    name, discipline = normalize(sheet["title"]), sheet["discipline"]
    plan = is_plan(name)
    result = []
    for term in terms:
        if term == GAS:
            if (plan and re.search(r"消防|消火栓", name) and discipline not in ("电气", "暖通")
                    and not re.search(r"报警|照明|消防电|消防疏散|防火分区|消防车", name)):
                result.append(term)
        elif term == WINDOW:
            if plan and discipline in ("建筑", "装修", "装饰"):
                result.append(term)
        elif term == VALVE:
            if plan and (discipline in ("建筑", "装修", "装饰", "给排水", "消防") or
                         re.search(r"喷淋|自喷|喷水|雨淋|消火栓|报警阀|消防平面", name)):
                result.append(term)
        elif term == FIRE_LIFT:
            if discipline == "建筑" and plan and (re.search(ROOF_LEVEL, name) or
                    (highest is not None and upper_floor(sheet["floor"]) == highest)):
                result.append(term)
        elif term in PATTERNS or term.endswith(("机房", "泵房", "设备房")):
            if discipline == "建筑" and plan:
                result.append(term)
        else:
            result.append(term)
    return result


def is_note(text):
    return len(text) > 24 or bool(re.search(
        r"图例|不设|未设|取消|详见|控制器|控制盘|应采用|设计说明|灭火后|灭火前|联动|平面图|系统图|"
        r"无防火窗|无气体灭火|不得|无需|按规范|应设置|应设|启闭|说明|本工程|应为|要求|^\d+[.、](?!\d)", text))


def _window_id(value):
    return re.sub(r"[-—_()]", "", value)


# A schedule can define an ordinary-looking code (e.g. C1515) as a fire window.
WINDOW_ID = re.compile(r"(?<![a-z])(?:[a-z]{0,3}c|w)[-—_]?\d{2,6}[a-z]?(?![a-z0-9])")


def window_schedule(page):
    lines = page.get("text", []) + page.get("ocr", [])
    labels, numbers, codes = [], [], set()
    positive = False
    for line in lines:
        text = normalize(line["text"])
        if is_note(text) or re.search(r"如设|若设|当采用|未采用|无此窗|无此项|不含防火窗|不采用", text):
            continue
        tag = re.search(FC, text)
        if tag or WINDOW_ID.fullmatch(text):
            numbers.append((line, tag[0] if tag else text))
        if tag or re.search(r"防火窗|防火玻璃窗", text):
            positive = True
            codes.update(_window_id(m[0]) for m in WINDOW_ID.finditer(text))
            if not tag and not WINDOW_ID.search(text):
                labels.append(line)
    # On a sheet of window details several schedules can share the same
    # baseline. Use the preceding code in this block, never every code in the row.
    for label in labels:
        candidates = []
        for line, text in numbers:
            dx = label["x"] - line["x"]
            dy = abs(line["y"] + line["height"] / 2 - label["y"] - label["height"] / 2)
            if dy < .55 * max(line["height"], label["height"]) and abs(dx) < .24:
                candidates.append((dx < 0, abs(dx), text))
        if candidates:
            value = min(candidates)[2]
            if WINDOW_ID.fullmatch(value):
                codes.add(_window_id(value))
    return positive, codes


def window_match(text, approved):
    return any(_window_id(m[0]) in approved for m in WINDOW_ID.finditer(text))


@dataclass
class WindowIndex:
    """Window evidence is local to one building. Only a complete table can rule windows out."""
    has_table: bool = False
    incomplete: bool = False
    table_hit: bool = False
    codes: set[str] = field(default_factory=set)

    def read(self, page, table, incomplete):
        positive, codes = window_schedule(page)
        if table:
            self.has_table = True
            self.incomplete |= incomplete
            self.table_hit |= positive
        self.codes.update(codes)

    @property
    def excluded(self):
        return self.has_table and not self.incomplete and not self.table_hit


def _room_labels(page):
    rooms = []
    for line in page.get("text", []) + page.get("ocr", []):
        name = normalize(line["text"])
        if re.search(PATTERNS[GAS], name) and name.endswith("配电房"):
            # Vision may combine a bottle annotation and room name in one line.
            name = "配电房"
            line = {**line, "text": name}
        if (not 2 <= len(name) <= 16 or is_note(name) or
                not re.fullmatch(r"[\u4e00-\u9fff0-9a-z#()、-]*(?:电房|机房|室|间|库|库房|电所|设备房|电站|油房|气瓶房|钢瓶房|电池房|通信房|档案房|电源房|储瓶房)(?:[0-9a-z一二三]*|\([^)]+\))", name)
                or re.search(r"卫生间|楼梯间|前室|茶水间|清洁间|洗手间|工具间|测试间|电梯厅", name)):
            continue
        box = [line[k] for k in ("x", "y", "width", "height")]
        if not any(math.dist(center(box), center(b)) < .5 * box[3] for _, b in rooms):
            rooms.append((line["text"].strip(), box))
    return rooms


def _closest_room(box, rooms, plan):
    x, y = center(box)
    candidates = []
    for name, room in rooms:
        rx, ry = center(room)
        dx, dy = abs(rx - x), abs(ry - y)
        distance = math.hypot(dx * plan.width, dy * plan.height)
        radius = max(.075 * min(plan.width, plan.height), 11 * room[3] * plan.height)
        if dx < .115 and dy < .095 and distance <= radius:
            candidates.append((distance, name, room))
    candidates.sort()
    if not candidates or (len(candidates) > 1 and candidates[1][0] < candidates[0][0] * 1.13):
        return None
    return candidates[0][1:]


def _continuous(a, b):
    x, y = center(a)
    u, v = center(b)
    # Only an aligned row / column of adjacent labels forms one run.
    return ((abs(y - v) <= min(.006, max(a[3], b[3])) and
             abs(x - u) <= min(.052, max(.018, (a[2] + b[2]) * 1.45))) or
            (abs(x - u) <= min(.006, max(a[2], b[2]) * .6) and
             abs(y - v) <= min(.04, max(.013, (a[3] + b[3]) * 1.8))))


def _nearby_rooms(focus, rooms, plan):
    """Room offsets in PDF points survive changes of margins and page size."""
    nearby = {}
    for name, box in rooms:
        key = normalize(name)
        if "报警阀" in key:
            continue
        x, y = center(box)
        dx, dy = (x - focus[0]) * plan.width, (y - focus[1]) * plan.height
        if math.hypot(dx, dy) < .22 * min(plan.width, plan.height):
            # Repeated names cannot serve as unique reference points.
            nearby[key] = None if key in nearby else (dx, dy, box[3] * plan.height)
    return {k: v for k, v in nearby.items() if v}


def _same_valve_location(first, second):
    a, b = first.get("nearby", {}), second.get("nearby", {})
    shared = a.keys() & b.keys()
    if len(shared) >= 2:
        return sum(math.dist(a[k][:2], b[k][:2]) <= 1.8 * max(a[k][2], b[k][2])
                   for k in shared) >= 2
    return (first["direction"] == second["direction"] and first["side"] == second["side"]
            and math.dist(first["focus"], second["focus"]) <= .008)


def _frame(box, dx, dy):
    x, y, w, h = box
    left, bottom = max(0., x - dx), max(0., y - dy)
    right, top = min(1., x + w + dx), min(1., y + h + dy)
    return [[left, bottom], [right, bottom], [right, top], [left, top]]


def _mark_area(hit, region, plan, layout):
    index = hit.pop("cell")
    if index is not None:
        outline = layout.outline(index)
        # Valve pipes can form a cell narrower than the actual room label.
        if hit["term"] == VALVE:
            bounds = enclosing([[x, y, 0, 0] for x, y in outline])
            if bounds[2] < hit["box"][2] * 1.3:
                margin = min(hit["box"][3] * plan.height, 18)
                outline = _frame(bounds, margin / plan.width, margin / plan.height)
    else:
        # If the walls cannot be traced, surround the cluster and room name
        # together. Keep this uncertainty in the panel, outside the document.
        window = hit["term"] == WINDOW
        if not window:
            hit["estimated"] = True
        label_height = max(min(b[2] * plan.width, b[3] * plan.height) for b in hit["marks"])
        margin = max(min(label_height, .025 * plan.height) * 3, min(plan.width, plan.height) * (.01 if window else .02))
        outline = _frame(region, margin / plan.width, margin / plan.height)
    hit["outline"] = outline
    hit["box"] = enclosing([[x, y, 0, 0] for x, y in outline])


def consolidate(matches, page, sheet, plan, layout=None):
    """Assign equipment to enclosed rooms before grouping observations."""
    rooms = _room_labels(page) if any(m["term"] in (GAS, VALVE) for m in matches) else []
    valve_rooms = [(m["evidence"], m["box"]) for m in matches if m["term"] == VALVE
                   and m["hint"] != "说明或图表" and re.search(r"报警阀组?[间室房]", normalize(m["evidence"]))]
    groups = []
    room_names = {}
    if layout:
        for name, box in rooms:
            if (cell := layout.label_room(box)) is not None:
                room_names.setdefault(cell, (name, box))
    for hit in matches:
        term, box = hit["term"], hit["box"]
        if hit["hint"] == "说明或图表":
            continue
        if term in PATTERNS and re.search(r"排烟井|风井|屋面板|顶部|控制室|疏散|配电箱|供电|管道|参见|设计|详图|大样|见图|引自|接至|穿过|通往|上方|下方", normalize(hit["evidence"])):
            continue
        cell, point = None, center(box)
        if layout and term != WINDOW:
            cell, point = layout.locate(box, term in (GAS, VALVE))
        anchor = None
        if term in (GAS, VALVE):
            if cell is not None and term == GAS:
                anchor = room_names.get(cell)
                if not anchor:
                    anchor = next(((n, b) for n, b in rooms if layout.contains(cell, b)), None)
            else:
                names = rooms if term == GAS else valve_rooms
                if cell is not None:
                    names = [(n, b) for n, b in names if layout.label_room(b) == cell]
                anchor = _closest_room([*point, 0, 0], names, plan)
                if anchor and cell is None and layout:
                    cell = layout.label_room(anchor[1])
        connected = []
        for group in groups:
            if term != group["term"]:
                continue
            if cell is not None or group["cell"] is not None:
                if cell == group["cell"]:
                    connected.append(group)
            elif term in (GAS, VALVE) and anchor and group["anchor"] == anchor:
                connected.append(group)
            elif term == WINDOW and any(_continuous(box, old) for old in group["marks"]):
                connected.append(group)
            elif term in (GAS, VALVE) and not anchor and not group["anchor"] and any(
                    math.dist(point, old) < .025 for old in group["points"]):
                connected.append(group)
        if not connected:
            groups.append({**hit, "anchor": anchor, "marks": [box], "cell": cell, "points": [point]})
            continue
        merged = connected[0]
        merged["marks"].append(box)
        merged["points"].append(point)
        if "七氟丙烷" in hit["evidence"]:
            merged["evidence"] = hit["evidence"]
        for extra in connected[1:]:
            merged["marks"].extend(extra["marks"])
            merged["points"].extend(extra["points"])
            groups.remove(extra)
    for hit in groups:
        anchor = hit.pop("anchor")
        room = anchor[0] if anchor and hit["term"] == GAS else ""
        points = hit.pop("points")
        targets = [box if center(box) == point else [*point, 0, 0]
                   for box, point in zip(hit["marks"], points, strict=True)]
        region = enclosing(targets + ([anchor[1]] if anchor else []))
        _mark_area(hit, region, plan, layout)
        focus = region if hit["term"] == VALVE else hit["box"]
        if anchor:
            focus = anchor[1]
        hit["focus"] = center(focus)
        if hit["term"] == VALVE:
            hit["nearby"] = _nearby_rooms(hit["focus"], rooms, plan)
        hit["room"] = room
        hit["side"] = plan.sector(focus)
        hit["direction"] = "指北针" if plan.north is not None else "图面"
        hit["location"] = floor_display(sheet["floor"]) + hit["side"] + room
        if hit["term"] == GAS and not room:
            hit["location"] += "（房名待核）"
        hit["hint"] = "房间定位" if anchor else "图面位置"
    return groups


def floor_display(label):
    number = floor_number(label)
    return f"负{-number}层" if number and number < 0 else label or "楼层待核，"


def floor_number(label):
    if label in ("首层", "一层", "1层", "1F"):
        return 1
    m = re.fullmatch(r"(负|地下|B|-|地上|第)?([0-9一二三四五六七八九十]+)(?:层|F)", label.upper())
    if not m:
        return None
    number = m[2]
    if number.isdigit():
        value = int(number)
    else:
        nums = "〇一二三四五六七八九"
        tens, sep, ones = number.partition("十")
        if len(tens) > 1 or len(ones) > 1 or "十" in ones:
            return None
        value = ((nums.index(tens) if tens else 1) * 10 + nums.index(ones)) if sep else nums.index(tens)
    return -value if m[1] in ("负", "地下", "B", "-") else value


def combine_plans(pairs):
    """Collapse duplicate sheets and matching window stacks, preserving all drawing references."""
    result = []

    def priority(pair):
        hit = pair[0]
        # Prefer the sheet that explicitly labels the room over a valve callout.
        return floor_number(hit["floor"]) or 0, hit["term"] == VALVE and hit["hint"] != "房间定位"

    for hit, source in sorted(pairs, key=priority):
        floor = floor_number(hit["floor"])
        for prev, _ in result:
            if (prev["term"] != hit["term"] or prev["building"] != hit["building"]
                    or not hit["floor"] or prev["member"] == hit["member"]):
                continue
            prior = floor_number(prev.get("lastFloor", prev["floor"]))
            same = hit["floor"] == prev.get("lastFloor", prev["floor"]) or (floor is not None and prior == floor)
            gap = math.dist(prev["focus"], hit["focus"])
            if hit["term"] == VALVE:
                if not same or not _same_valve_location(prev, hit):
                    continue
            elif prev["side"] != hit["side"] or prev["direction"] != hit["direction"]:
                continue
            elif hit["term"] == WINDOW:
                consecutive = floor is not None and prior is not None and (floor - prior == 1 or (prior, floor) == (-1, 1))
                if not (same or consecutive) or gap > .006 or normalize(hit["evidence"]) != normalize(prev["evidence"]):
                    continue
                if not same:
                    prev["lastFloor"] = hit["floor"]
                    prev["location"] = floor_display(prev["floor"]) + "至" + floor_display(hit["floor"]) + prev["side"]
            elif hit["term"] == GAS:
                if not same or not hit["room"] or normalize(hit["room"]) != normalize(prev["room"]) or gap > .025:
                    continue
            elif not same or gap > .008 or normalize(hit["evidence"]) != normalize(prev["evidence"]):
                continue
            prev.setdefault("related", []).append(hit["code"] or hit["title"])
            break
        else:
            result.append((hit, source))
    for hit, _ in result:
        hit.pop("nearby", None)
    return result


def landmarks(page, plan):
    """Unique room labels in PDF points, excluding legends and title blocks."""
    labels = {}
    for name, box in _room_labels(page):
        x, y = center(box)
        if x < .05 or x > .92 or y < .10 or y > .95:
            continue
        key = normalize(name)
        labels[key] = None if key in labels else (x * plan.width, y * plan.height)
    return plan, {key: point for key, point in labels.items() if point}


def _project(group, source, target):
    """Only transfer outlines when dispersed room names verify a common translation."""
    src, a = source
    dest, b = target
    keys = a.keys() & b.keys()
    if len(keys) < 3:
        return None
    dx, dy = (median(b[k][i] - a[k][i] for k in keys) for i in (0, 1))
    agreed = [a[k] for k in keys if math.dist((a[k][0] + dx, a[k][1] + dy), b[k]) <= 5]
    if len(agreed) < max(3, .7 * len(keys)):
        return None
    xs, ys = zip(*agreed)
    if min(max(xs) - min(xs), max(ys) - min(ys)) < .08 * min(src.width, src.height):
        return None
    frames = []
    for hit in group:
        x, y = center(hit["box"])
        if min(math.dist((x * src.width, y * src.height), p) for p in agreed) > .25 * min(src.width, src.height):
            return None
        points = [[(u * src.width + dx) / dest.width, (v * src.height + dy) / dest.height]
                  for u, v in hit["outline"]]
        if not all(0 <= v <= 1 for point in points for v in point):
            return None
        frames.append(points)
    return frames


def plan_groups(pairs, references):
    """Keep the original source for panel previews, even for transferred marks."""
    pages = defaultdict(list)
    for hit, path in pairs:
        pages[path, hit["page"]].append(hit)
    floors = defaultdict(list)
    for key, group in sorted(pages.items(), key=lambda item: -len(item[1])):
        first = group[0]
        level = floor_number(first["floor"]) or first["floor"]
        floor = first["building"], level
        for target, hits, frames in floors[floor]:
            if (not all(floor) or key[0] == target[0] or first["discipline"] == hits[0]["discipline"]
                    or "、" in first["floor"]):
                continue
            projected = _project(group, references[key], references[target])
            if projected:
                hits.extend(group)
                frames.extend(projected)
                break
        else:
            floors[floor].append((key, group, [hit["outline"] for hit in group]))
    for floor in sorted(floors, key=lambda item: (item[0], item[1] if isinstance(item[1], int) else 10000)):
        yield from floors[floor]
