"""Select the drawings to consult and consolidate observations into site locations."""
from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import dataclass, field

from drawing_geometry import center, enclosing

GAS = "气体灭火系统"
WINDOW = "防火窗"
PUMP = "消防水泵房"
FIRE_LIFT = "消防电梯机房"
ROOF_LEVEL = r"屋(?:面|顶)层?|天面层?|(?<!吊)顶层|机房层"
# Window IDs may have a rating before or after the number. A stray FC inside
# English prose (or a model in an HVAC drawing) is not a window.
FC = r"(?<![a-z])(?:[a-z]{0,3}fh?c[-—_()]?[甲乙丙]?[-—_()]?\d{1,6}[a-z]?[甲乙丙]?|fh?c[甲乙丙]?)(?![a-z0-9])"
PATTERNS = {
    GAS: r"气体灭火|气灭系统|七氟丙烷|七[气氟]丙[烷院]灭火|二氧化碳灭火|(?<![a-z])(?:ig-?(?:541|100|55|01)|fm-?200)(?!\d)",
    WINDOW: rf"防火窗|防火玻璃窗|{FC}",
    PUMP: r"消防(?:给水|供水|水)?泵房|消防水池(?:与|和|及|、)(?:消防)?水?泵房",
    "排烟风机房": r"排烟(?:兼排风|排风)?风?机房|排风兼排烟风?机房|排烟风机室",
    "送风机房": r"(?<!加压)(?<!正压)送风风?机[房室]",
    "加压送风机房": r"(?:加压|正压)(?:送风风?|风)机[房室]",
    "补风机房": r"补风风?机[房室]|补风间",
    FIRE_LIFT: r"(?<!非)(?:消防(?:员)?电?梯|消梯|消防兼客梯)(?:兼(?:客|货)梯)?(?:#?\d+#?)?机[房室]",
}
TRADITIONAL = str.maketrans("氣體滅統風機間煙壓級補電綜變", "气体灭统风机间烟压级补电综变")


def normalize(text: str) -> str:
    return "".join(unicodedata.normalize("NFKC", text).casefold().translate(TRADITIONAL).split())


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
    labels, codes = [], set()
    for line in lines:
        text = normalize(line["text"])
        if is_note(text) or re.search(r"如设|若设|当采用|未采用|无此窗|无此项|不含防火窗|不采用", text):
            continue
        if re.search(PATTERNS[WINDOW], text):
            labels.append(line)
            codes.update(_window_id(m[0]) for m in WINDOW_ID.finditer(text))
    for line in lines:
        text = normalize(line["text"])
        if not WINDOW_ID.fullmatch(text):
            continue
        mid = line["y"] + line["height"] / 2
        for label in labels:
            dy = abs(mid - label["y"] - label["height"] / 2)
            if dy < .55 * max(line["height"], label["height"]) and abs(line["x"] - label["x"]) < .24:
                codes.add(_window_id(text))
    return bool(labels), codes


def window_match(text, approved):
    return any(_window_id(m[0]) in approved for m in WINDOW_ID.finditer(text))


@dataclass
class WindowIndex:
    """Window evidence is local to one building. Only a complete table can rule windows out."""
    has_table: bool = False
    incomplete: bool = False
    table_hit: bool = False
    detail_hit: bool = False
    codes: set[str] = field(default_factory=set)

    def read(self, page, table, incomplete):
        positive, codes = window_schedule(page)
        if table:
            self.has_table = True
            self.incomplete |= incomplete
            self.table_hit |= positive
        else:
            self.detail_hit |= positive
        self.codes.update(codes)

    @property
    def excluded(self):
        return self.has_table and not self.incomplete and not self.table_hit


def _room_labels(page):
    rooms = []
    for line in page.get("text", []) + page.get("ocr", []):
        name = normalize(line["text"])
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


def consolidate(matches, page, sheet, plan):
    """Merge by the actual room label, not by the room name or page quadrant."""
    rooms = _room_labels(page) if any(m["term"] == GAS for m in matches) else []
    groups = []
    for hit in matches:
        term, box = hit["term"], hit["box"]
        if hit["hint"] == "说明或图表":
            continue
        if term in PATTERNS and re.search(r"排烟井|风井|屋面板|顶部|控制室|疏散|配电箱|供电|管道|参见|设计|详图|大样|见图|引自|接至|穿过|通往|上方|下方", normalize(hit["evidence"])):
            continue
        anchor = _closest_room(box, rooms, plan) if term == GAS else None
        connected = []
        for group in groups:
            if term != group["term"]:
                continue
            if term == GAS and anchor and group["anchor"] == anchor:
                connected.append(group)
            elif term == WINDOW and any(_continuous(box, old) for old in group["marks"]):
                connected.append(group)
            elif term == GAS and not anchor and not group["anchor"] and any(
                    math.dist(center(box), center(old)) < .025 for old in group["marks"]):
                connected.append(group)
        if not connected:
            groups.append({**hit, "anchor": anchor, "marks": [box]})
            continue
        merged = connected[0]
        merged["marks"].append(box)
        if "七氟丙烷" in hit["evidence"]:
            merged["evidence"] = hit["evidence"]
        for extra in connected[1:]:
            merged["marks"].extend(extra["marks"])
            groups.remove(extra)
    for hit in groups:
        anchor = hit.pop("anchor")
        room = anchor[0] if anchor else ""
        region = enclosing(hit["marks"] + ([anchor[1]] if anchor else []))
        focus = anchor[1] if anchor else region
        hit["box"] = region
        hit["focus"] = center(focus)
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
    for hit, image in sorted(pairs, key=lambda pair: floor_number(pair[0]["floor"]) or 0):
        floor = floor_number(hit["floor"])
        for prev, _ in result:
            if (prev["term"] != hit["term"] or prev["building"] != hit["building"]
                    or not hit["floor"] or prev["member"] == hit["member"]
                    or prev["side"] != hit["side"] or prev["direction"] != hit["direction"]):
                continue
            prior = floor_number(prev.get("lastFloor", prev["floor"]))
            same = hit["floor"] == prev.get("lastFloor", prev["floor"]) or (floor is not None and prior == floor)
            gap = math.dist(prev["focus"], hit["focus"])
            if hit["term"] == WINDOW:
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
            result.append((hit, image))
    return result
