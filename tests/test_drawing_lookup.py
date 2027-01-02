import csv
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import pypdfium2 as pdfium
from pypdf import PdfReader, PdfWriter
from pypdf.generic import DecodedStreamObject, NameObject, RectangleObject
from PIL import Image, ImageDraw

import drawing_lookup as lookup
from drawing_geometry import Plan, plan_geometry
from lookup_rules import (FIRE_LIFT, GAS, GENERATOR, PUMP, VALVE, WINDOW, combine_plans, consolidate,
                          lookup_terms, plan_groups, sheet_terms, window_schedule)
from room_geometry import Linework, room_layout
from lookup_report import mark_pdf, write_bundle
from workbench import run


def line(text, x=.22, y=.64, width=.1, height=.02):
    return dict(text=text, x=x, y=y, width=width, height=height)


class DrawingLookupTest(unittest.TestCase):
    def test_aliases_and_false_positives(self):
        cases = {
            "气体灭火系统": ["柜式七氟丙烷灭火装置", "氣體滅火系統", "IG-541", "七氣丙院灭火装置"],
            "防火窗": ["乙级防火窗", "FHC-1521", "防火玻璃窗", "FC-1215", "GFC1518", "ＦＣ乙-１２１５"],
            "消防水泵房": ["消防 水泵房", "消防水池及泵房", "消防泵房"],
            GENERATOR: ["发电机房", "柴油发电机房", "柴油发电机组房", "柴发机房", "柴发室", "柴油發電機房"],
            VALVE: ["湿式报警阀", "报警阀", "报警阀间", "湿式报警阀组", "预作用报警阀室", "干式报警阀", "濕式報警閥組"],
            "排烟风机房": ["排烟机房", "排烟风机房", "排风兼排烟机房"],
            "送风机房": ["送风机房", "送风机室"],
            "加压送风机房": ["加压送风机房", "正压送风机房", "加压风机房"],
            "补风机房": ["补风机房", "补风间"],
            FIRE_LIFT: ["消防电梯机房", "消防梯机房", "消防電梯機房", "消防电梯（兼客梯）机房", "消梯机房"],
        }
        for target, examples in cases.items():
            for text in examples:
                with self.subTest(label=text):
                    hits = lookup.page_hits({"ocr": [line(text)]}, list(cases))
                    self.assertEqual([item["term"] for item in hits], [target])
        for text in ["生活水泵房", "泵房控制室", "排烟风机", "排烟窗", "排风机房", "电梯机房", "防火门", "送风口",
                     "消防电梯", "消防电梯前室", "消防电梯井", "非消防电梯机房", "普通电梯机房", "SPFCTAL.TY", "FCU-01",
                     "柴发控制室", "发电机房控制室", "柴油发电机房烟井", "发电机房储油间", "发电机组",
                     "报警控制器", "报警周", "湿式", "无湿式报警阀", "比例式减压阀", "报警阀压力开关", "接自报警阀组"]:
            self.assertEqual(lookup.page_hits({"text": [line(text)]}, list(cases)), [])

    def test_generator_aliases_and_wrapped_labels(self):
        self.assertEqual(lookup_terms(["柴油发电机房", "柴发机房", GENERATOR]), [GENERATOR])
        for prefix, suffix in [("发电", "机房"), ("柴发", "机房"), ("柴油发电", "机房"),
                               ("柴油发电机", "房"), ("柴油", "发电机房"), ("柴油发电", "机组房")]:
            page = {"ocr": [line(prefix, .3, .55), line(suffix, .3, .52)]}
            hit, = lookup.page_hits(page, [GENERATOR])
            self.assertEqual(hit["term"], GENERATOR)
            self.assertAlmostEqual(hit["box"][3], .05)

    def test_notes_and_window_codes(self):
        for title, evidence in [("门窗表", "甲级防火窗"), ("首层平面图", "未设防火窗"),
                                ("通风平面图", "气体灭火后开启"), ("系统图", "消防水泵房")]:
            match, = lookup.page_hits({"text": [line(evidence)]}, list(lookup.PATTERNS), title)
            self.assertEqual(match["hint"], "说明或图表")
        window, = lookup.page_hits({"text": [line("FHC1215")]}, ["防火窗"])
        self.assertEqual(window["hint"], "图面标注")

    def test_vision_misread_lift_glyph_still_requires_fire_and_machine_room(self):
        for glyph in ["棉", "様"]:
            word = "电" + glyph
            page = {"ocr": [line("消防" + word + "机房", .1), line(word + "机房", .4),
                            line("消防" + word + "前室", .7)]}
            matched, = lookup.page_hits(page, [FIRE_LIFT])
            self.assertAlmostEqual(matched["box"][0], .1)
            self.assertFalse(lookup.page_hits({"text": page["ocr"]}, [FIRE_LIFT]))
            stacked = {"ocr": [line("消防", .2, .5), line(word + "机房", .2, .47)]}
            self.assertEqual(lookup.page_hits(stacked, [FIRE_LIFT])[0]["term"], FIRE_LIFT)

    def test_stacked_room_labels_are_joined_only_when_aligned(self):
        parts = [line("消防", .20, .5), line("水泵房", .2, .47),
                 line("排烟", .8, .5), line("风机房", .65, .47)]
        result, = lookup.page_hits({"ocr": parts}, list(lookup.PATTERNS))
        self.assertEqual(result["term"], "消防水泵房")
        self.assertAlmostEqual(result["box"][3], .05)
        parts = [line("加压", .20, .5), line("送风机房", .2, .47)]
        result, = lookup.page_hits({"ocr": parts}, list(lookup.PATTERNS))
        self.assertEqual(result["term"], "加压送风机房")
        for first, second in [("消防", "电梯机房"), ("消防电梯", "机房")]:
            page = {"ocr": [line(first, .7, .81), line(second, .7, .78)]}
            entry, = consolidate(lookup.page_hits(page, [FIRE_LIFT]), page, {"floor": "天面"}, Plan())
            self.assertEqual(entry["location"], "天面右上")
            self.assertEqual(entry["evidence"], FIRE_LIFT)

    def test_overlap_is_local_to_one_position_and_one_target(self):
        page = {"text": [line("消防泵房")],
                "ocr": [line("消防泵房", .221), line("消防泵房", .5), line("消防泵房", .502)]}
        hits = lookup.page_hits(page, ["消防水泵房"])
        self.assertEqual([row["method"] for row in hits], ["文字层", "OCR"])
        entries = consolidate(hits, page, {"floor": "负一层"}, Plan(north=0))
        self.assertEqual(entries[0]["location"], "负1层西北侧")
        self.assertEqual(lookup.floor_label("负一层消防平面图"), "负一层")
        self.assertEqual(lookup.floor_label("三～十二层平面图 第2版"), "三～十二层")

    def test_only_consult_applicable_plans(self):
        cases = [
            ("给排水", "负一层消火栓平面图", [GAS, VALVE]),
            ("给排水", "首层消防平面图", [GAS, VALVE]),
            ("待确认专业", "二层消防平面图", [GAS, VALVE]),
            ("给排水", "首层喷淋平面图", [VALVE]),
            ("给排水", "负一层自动喷水平面图", [VALVE]),
            ("给排水", "报警阀组系统原理图", []),
            ("给排水", "喷淋抗震支架平面图", []),
            ("给排水", "消防水泵房大样图", []),
            ("暖通", "屋面通风平面图", []),
            ("电气", "消防报警平面图", []),
            ("建筑", "总平面图", []),
            ("建筑", "首层平面图", [WINDOW, PUMP, GENERATOR, VALVE, "排烟风机房", "送风机房", "加压送风机房", "补风机房"]),
            ("装修", "二层平面布置图", [WINDOW, VALVE]),
        ]
        for discipline, title, expected in cases:
            with self.subTest(title=title):
                sheet = {"discipline": discipline, "title": title}
                self.assertEqual(sheet_terms(sheet, list(lookup.PATTERNS)), expected)

    def test_gas_requires_a_fire_plan_in_the_right_discipline(self):
        for trade in ["建筑", "装修", "电气", "暖通"]:
            for title in ["首层消防平面图", "二层消火栓平面图", "三层建筑平面图"]:
                self.assertEqual(sheet_terms({"discipline": trade, "title": title}, [GAS, "七氟丙烷气瓶"]), [])
        self.assertEqual(sheet_terms({"discipline": "消防", "title": "一层气体灭火平面图"},
                                     [GENERATOR, GAS]), [GAS])

    def test_alarm_valve_split_names_and_ocr_correction_require_alignment(self):
        for top, bottom in [("湿式", "报警阀"), ("湿式", "报警周"), ("报警", "阀间"), ("湿式报警", "阀组")]:
            page = {"ocr": [line(top, .3, .55), line(bottom, .3, .52)]}
            hit, = lookup.page_hits(page, [VALVE])
            self.assertEqual(hit["term"], VALVE)
            self.assertAlmostEqual(hit["box"][3], .05)
        self.assertFalse(lookup.page_hits({"ocr": [line("湿式", .15, .55), line("报警周", .65, .52)]}, [VALVE]))
        self.assertFalse(lookup.page_hits({"text": [line("湿式报警周")]}, [VALVE]))

    def test_alarm_valve_room_groups_nearby_equipment_only(self):
        page = {"text": [line("湿式报警阀组", .13, width=.02), line("报警阀间", .16, width=.02),
                         line("报警阀", .2, width=.02), line("报警阀间", .7, width=.02),
                         line("报警阀前设信号阀", .8), line("详见湿式报警阀组", .9)]}
        rooms = consolidate(lookup.page_hits(page, [VALVE]), page, {"floor": "负一层"}, Plan())
        self.assertEqual([len(r["marks"]) for r in rooms], [3, 1])
        self.assertEqual([r["location"] for r in rooms], ["负1层左侧", "负1层右侧"])

    def test_valve_merge_on_offset_plans_requires_two_matching_landmarks(self):
        def pair(code, label, x, building="A", floor="首层", offset=0):
            page = {"text": [line(label, x, .22, .02, .005), line("进风室", x + .06, .14, .03, .005),
                             line("控制室", x + .09 + offset, .29, .03, .005)]}
            hit, = consolidate(lookup.page_hits(page, [VALVE]), page, {"floor": floor}, Plan(1500, 1200))
            return {**hit, "code": code, "member": code + ".pdf", "building": building, "floor": floor}, code
        pairs = [pair("J1", "湿式报警阀", .57), pair("S1", "报警阀间", .72),
                 pair("J2", "报警阀", .45, offset=.05), pair("J3", "报警阀", .57, building="B"),
                 pair("J4", "报警阀", .57, floor="二层")]
        result = combine_plans(pairs)
        self.assertEqual(len(result), 4)
        first, image = result[0]
        self.assertEqual(image, "S1")
        self.assertEqual(first["related"], ["J1"])
        self.assertEqual(first["location"], "首层右下")
        self.assertNotIn("nearby", first)

    def test_custom_alarm_valve_aliases_use_one_preset_and_one_plan(self):
        with tempfile.TemporaryDirectory() as directory:
            job = Path(directory)
            config, state = self.make_fixture(job)
            state.update(terms=["湿式报警阀", "报警阀", VALVE], scope=["首层"])
            with patch.object(lookup, "read_pages", return_value=[{"ocr": [line("干式报警阀组")]}]):
                result = lookup.lookup(job, state, config, lambda _: None)
            self.assertEqual(result["terms"], [VALVE])
            self.assertEqual([m["term"] for m in result["matches"]], [VALVE])
            self.assertEqual(len(self.plans(job, result)), 1)

    def plans(self, job, result):
        filename, = result["artifacts"]
        self.assertTrue(filename.endswith(".zip"))
        with zipfile.ZipFile(job / filename) as bundle:
            self.assertIsNone(bundle.testzip())
            self.assertTrue(all(n.endswith("_标框.pdf") for n in bundle.namelist()))
            self.assertEqual(len(set(bundle.namelist())), result["counts"]["plans"])
            return {name: bundle.read(name) for name in bundle.namelist()}

    def render(self, raw, number=1):
        with pdfium.PdfDocument(raw) as pdf:
            bitmap = pdf[number-1].render(scale=2.)
            try:
                return bitmap.to_pil().convert("RGB")
            finally:
                bitmap.close()

    def test_fire_lift_roof_and_highest_plan_per_building_before_scope(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "清单.csv"
            with path.open("w", encoding="utf-8-sig", newline="") as handle:
                writer = csv.writer(handle)
                writer.writerow(["状态", "输出相对路径", "判断单体", "判断专业", "整理图名"])
                for building, titles in [
                    ("A", ["首层", "二层", "六层", "屋面层", "屋顶", "机房层"]),
                    ("B", ["六层", "八至十二层", "天面"]),
                    ("C", ["负一层", "顶层"]),
                ]:
                    for floor in titles:
                        writer.writerow(["已整理", building + floor + ".pdf", building, "建筑", floor + "平面图"])
                writer.writerow(["已整理", "电气.pdf", "A", "电气", "二十层及天面平面图"])
                writer.writerow(["已整理", "详图.pdf", "A", "建筑", "天面消防电梯机房详图"])
                writer.writerow(["已剔除", "旧版.pdf", "A", "建筑", "七层平面图"])
            rows = lookup.selected_rows(path, [], [FIRE_LIFT])
            self.assertEqual([(s["building"], s["floor"]) for s, _, _ in rows],
                             [("A", "六层"), ("A", "屋面层"), ("A", "屋顶"), ("A", "机房层"),
                              ("B", "八至十二层"), ("B", "天面"), ("C", "顶层")])
            self.assertFalse(lookup.selected_rows(path, ["A二层.pdf"], [FIRE_LIFT]))
            filtered = lookup.selected_rows(path, ["A二层.pdf"], [FIRE_LIFT, PUMP])
            self.assertEqual(filtered[0][2], [PUMP])

    def test_fire_lift_pdf_skips_generic_lifts_and_prioritizes_top_floor(self):
        with tempfile.TemporaryDirectory() as directory:
            job = Path(directory)
            config, state = self.make_fixture(job)
            state.update(terms=[FIRE_LIFT])
            manifest = Path(config["manifest"])
            lines = manifest.read_text(encoding="utf-8-sig").splitlines()
            manifest.write_text("\n".join(lines[:3]), encoding="utf-8-sig")
            page = {"ocr": [line("消防电梯机房", .13, .82), line("消防电梯前室", .42),
                            line("电梯机房", .52), line("详见消防电梯机房", .71), line("北↑")]}
            with patch.object(lookup, "read_pages", return_value=[page]) as reader:
                result = lookup.lookup(job, state, config, lambda _: None)
            reader.assert_called_once()
            self.assertEqual(result["counts"]["hits"], 1)
            self.assertEqual(len(self.plans(job, result)), 1)
            self.assertEqual(result["matches"][0]["location"], "二层西北侧")
            self.assertEqual(result["matches"][0]["term"], FIRE_LIFT)

    def test_one_record_per_room_even_with_repeated_room_names(self):
        page = {"ocr": [line("配电房", .72, .2, .04), line("配电房", .87, .22, .04),
                        line("七氟丙烷气瓶", .70, .23, .03), line("七氟丙烷气瓶", .76, .19, .03),
                        line("柜式七氟丙烷", .89, .19, .03), line("气体灭火后开启", .40, .60, .08)]}
        hits = lookup.page_hits(page, [GAS])
        rooms = consolidate(hits, page, {"floor": "首层"}, Plan())
        self.assertEqual([r["location"] for r in rooms], ["首层右下配电房"] * 2)
        self.assertEqual([len(r["marks"]) for r in rooms], [2, 1])
        self.assertTrue(all(r["direction"] == "图面" for r in rooms))
        rotated = consolidate(hits, page, {"floor": "首层"}, Plan(1400, 1000, 39))
        self.assertEqual(rotated[0]["location"], "首层东侧配电房")
        self.assertEqual(rotated[0]["direction"], "指北针")
        uncertain, = consolidate(hits[:1], {}, {"floor": "二层"}, Plan())
        self.assertIn("房名待核", uncertain["location"])

    def test_two_plans_of_same_room_keep_one_row_and_both_references(self):
        page = {"text": [line("综合电房", .11, .52, .05), line("七氟丙烷", .13, .48, .04)]}
        entry, = consolidate(lookup.page_hits(page, [GAS]), page, {"floor": "首层"}, Plan(north=0))
        pairs = [({**entry, "code": code, "member": code + ".pdf", "building": building, "floor": floor}, None)
                 for code, building, floor in [("S1", "A", "首层"), ("X1", "A", "一层"),
                                               ("S2", "A", "二层"), ("S3", "B", "首层")]]
        results = combine_plans(pairs)
        self.assertEqual(len(results), 3)
        self.assertEqual(results[0][0]["location"], "首层西侧综合电房")
        self.assertEqual(results[0][0]["related"], ["X1"])

    def test_contiguous_windows_and_separate_locations(self):
        page = {"text": [line("FC1215", x, .1, .012, .005) for x in (.08, .12, .1, .24)]}
        hits = lookup.page_hits(page, [WINDOW])
        first, second = consolidate(hits, page, {"floor": "首层"}, Plan())
        self.assertEqual([len(first["marks"]), len(second["marks"])], [3, 1])
        def pair(building, floor, number, entry=first):
            return ({**entry, "building": building, "floor": floor, "member": str(number), "code": str(number)}, None)
        grouped = combine_plans([pair("A", "首层", 1), pair("A", "二层", 2), pair("A", "四层", 4),
                                 pair("B", "二层", 5), pair("A", "二层", 6, second)])
        self.assertEqual(len(grouped), 4)
        self.assertEqual(grouped[0][0]["location"], "首层至二层左下")
        self.assertEqual(grouped[0][0]["related"], ["2"])

    def test_window_table_distinguishes_codes_from_notes(self):
        notes = [line("18.自闭式甲级防火窗装启闭装置。"), line("若设置防火窗应符合规范"), line("普通百叶窗")]
        self.assertEqual(window_schedule({"ocr": notes}), (False, set()))
        self.assertEqual(window_schedule({"text": [line("FC-1521")]}), (True, {"fc1521"}))
        page = {"text": [line("C1515", .16, .22), line("乙级防火窗", .27, .22), line("C1520", .16, .18)]}
        self.assertEqual(window_schedule(page), (True, {"c1515"}))
        # Two schedule blocks on one row, the code on the right is an ordinary window.
        page = {"text": [line("C1140", .37), line("FC甲2115", .60),
                         line("钢质防火窗", .68), line("C2417a", .72)]}
        self.assertEqual(window_schedule(page), (True, set()))

    def test_exterior_callout_follows_leader_into_room_and_one_plan_has_multiple_frames(self):
        def path(*points):
            return [(x, y, 0 if i else 2) for i, (x, y) in enumerate(points)]

        walls = [path((x, 80), (x, 400)) for x in (150, 155, 400, 405, 610, 615)]
        walls += [path((150, y), (615, y)) for y in (80, 85, 395, 400)]
        # Text and underline outside the left wall, with a separately drawn leader.
        leaders = [path((60, 300), (140, 300)), path((140, 300), (165, 319))]
        self.assertEqual(Linework(leaders).target([60, 300, 80, 10]), (165, 319))
        with tempfile.TemporaryDirectory() as directory:
            job = Path(directory)
            config, state = self.make_fixture(job)
            state.update(scope=["首层"], terms=[GAS, VALVE])
            manifest = Path(config["manifest"])
            manifest.write_text(manifest.read_text(encoding="utf-8-sig").replace(",建筑,", ",给排水,")
                                .replace("首层平面图", "首层消防平面图"),
                                encoding="utf-8-sig")
            page = {"ocr": [line("七氟丙烷气瓶", 60/800, .60), line("柜式七氟丙烷", .37, .22),
                            line("储油间", .03, .54), line("配电房", .30, .45),
                            line("配电房", .53, .47), line("七氟丙烷", .60, .26),
                            line("报警阀间", .6, .42)]}
            with patch("room_geometry._paths", return_value=walls + leaders), \
                    patch.object(lookup, "read_pages", return_value=[page]):
                result = lookup.lookup(job, state, config, lambda _: None)
            gas = [h for h in result["matches"] if h["term"] == GAS]
            self.assertEqual([len(h["marks"]) for h in gas], [2, 1])
            self.assertEqual([h["room"] for h in gas], ["配电房"] * 2)
            self.assertAlmostEqual(gas[0]["box"][0], 150/800, delta=.01)
            self.assertAlmostEqual(gas[0]["box"][2], 250/800, delta=.01)
            self.assertAlmostEqual(gas[0]["box"][3], 320/500, delta=.02)
            self.assertEqual(result["counts"]["estimated"], 0)
            self.assertEqual(result["counts"]["plans"], 1)
            plans = self.plans(job, result)
            self.assertEqual(list(plans), ["建筑/首层_标框.pdf"])
            with self.render(plans["建筑/首层_标框.pdf"]) as image:
                red = (234, 23, 28)
                for x in (.19, .50, .765):
                    self.assertTrue(any(image.getpixel((round((x+dx/800)*image.width), image.height//2)) == red
                                        for dx in range(-6, 7)))
                self.assertFalse(any(px == red for px in image.crop((0, 0, image.width//6, image.height)).get_flattened_data()))

    def test_raster_room_recovers_doors_and_keeps_recess(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "plan.pdf"
            im = Image.new("RGB", (800, 500), "white")
            ImageDraw.Draw(im).line([(170, 400), (80, 400), (80, 80), (470, 80),
                                     (470, 220), (300, 220), (300, 400), (200, 400)], fill="black", width=4)
            im.save(path)
            geometry = room_layout(path, 1)
            cell = geometry.room_at((130, 150))
            self.assertIsNotNone(cell)
            self.assertEqual(cell, geometry.room_at((390, 360)))
            self.assertFalse(geometry.contains(cell, [.48, .28, .04, .04]))
            self.assertGreaterEqual(len(geometry.outline(cell)), 6)

    def test_frames_stay_on_their_source_sheet_even_when_plans_align(self):
        base = {"discipline": "给排水", "floor": "首层", "building": "A", "page": 1, "member": "F.pdf",
                "outline": [[.3, .4], [.5, .4], [.5, .6], [.3, .6]]}
        fire = {**base, "term": GAS}
        valve = {**base, "term": VALVE, "hint": "房间定位", "focus": [.4, .5]}
        arch = {**valve, "discipline": "建筑", "member": "A.pdf"}
        pairs = [(fire, "F"), (arch, "A"), (valve, "F")]
        self.assertEqual(len(combine_plans(pairs)), 3)
        groups = list(plan_groups(pairs + [({**arch, "page": 2}, "A")]))
        self.assertEqual([key for key, _, _ in groups], [("F", 1), ("A", 1), ("A", 2)])
        self.assertEqual(groups[0][1], [fire, valve])
        self.assertEqual(groups[1][1], [arch])
        self.assertEqual(groups[1][2], [arch["outline"]])

    def make_fixture(self, folder):
        fields = ["状态", "输出相对路径", "判断单体", "判断专业", "整理图名", "整理图号", "原PDF页码"]
        with (folder / "清单.csv").open("w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(fields)
            for i, member in enumerate(["建筑/首层.pdf", "建筑/二层.pdf", "建筑/三层.dwg", "建筑/缺失.pdf"]):
                writer.writerow(["已整理", member.replace("/", "\\"), "1号楼", member[:2], member[3:5] + "平面图", f"J-{i+1}", ""])
            writer.writerow(["已剔除", "建筑/目录.pdf", "", "", "目录", "", ""])
        first = Image.new("RGB", (800, 500), "white")
        ImageDraw.Draw(first).rectangle((176, 170, 255, 180), fill="black")
        stream = io.BytesIO()
        first.save(stream, format="PDF", save_all=True, append_images=[Image.new("RGB", (800, 500), "white")])
        archives = []
        for name, member in (("分包一.zip", "建筑/首层.pdf"), ("分包二.zip", "建筑/二层.pdf")):
            archives.append(str(folder / name))
            with zipfile.ZipFile(folder / name, "w") as archive:
                archive.writestr(member, stream.getvalue())
        state = {"kind": "lookup", "status": "running", "project": "测试", "scope": [], "terms": list(lookup.PATTERNS)}
        (folder / "job.json").write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        return {"manifest": str(folder / "清单.csv"), "archives": archives}, state

    def test_unreadable_pdf_keeps_label_direction_without_room_geometry(self):
        with patch("builtins.open", side_effect=PermissionError("locked")):
            plan = plan_geometry("图纸.pdf", 1, {"ocr": [line("北↑")]})
            self.assertEqual(plan, Plan(north=0))
            self.assertIsNone(room_layout("图纸.pdf", 1))

    def test_north_requires_consistent_directions(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            config, _ = self.make_fixture(folder)
            with zipfile.ZipFile(config["archives"][0]) as archive:
                path = Path(archive.extract("建筑/首层.pdf", folder))
            self.assertEqual(plan_geometry(path, 1, {"ocr": [line("北 ↗")]}).north, 45)
            plan = plan_geometry(path, 1, {"ocr": [line("北↑"), line("指北针→")]})
            self.assertIsNone(plan.north)
            self.assertEqual(plan.sector([.78, .2, .03, .02]), "右下")

    def test_window_tables_control_only_their_own_building_even_with_floor_filter(self):
        with tempfile.TemporaryDirectory() as directory:
            job = Path(directory)
            config, state = self.make_fixture(job)
            state.update(terms=[WINDOW], scope=["首层"])
            with zipfile.ZipFile(config["archives"][0]) as archive:
                pdf = archive.read("建筑/首层.pdf")
            drawings = [(building, "建筑", "首层平面图") for building in "ABCDE"]
            drawings += [("A", "建筑", "门窗表"), ("B", "装修", "门窗表"), ("D", "建筑", "门窗大样图"),
                         ("E", "建筑", "门窗表")]
            with Path(config["manifest"]).open("w", encoding="utf-8-sig", newline="") as handle, \
                    zipfile.ZipFile(config["archives"][0], "w") as archive:
                writer = csv.writer(handle)
                writer.writerow(["状态", "输出相对路径", "判断单体", "判断专业", "整理图名"])
                for building, discipline, title in drawings:
                    member = building + title + ".pdf"
                    writer.writerow(["已整理", member, building, discipline, title])
                    archive.writestr(member, pdf)
            pages = [
                [{"ocr": [line("普通窗"), line("18.自闭式甲级防火窗装启闭装置。")]}],
                [{"ocr": [line("乙级防火窗 C1515")]}],
                [{"ocr": [line("普通窗")]}],
                [{"ocr": [line("普通窗")], "incomplete": True}],
                [{"ocr": [line("C1515")]}],
                [{"ocr": [line("FC-1122"), line("C1515", .7)]}],
                [{"ocr": [line("防火窗")]}],
                [{"ocr": [line("FC1122")]}],
            ]
            progress = []
            with patch.object(lookup, "read_pages", side_effect=pages):
                result = lookup.lookup(job, state, config, progress.append)
            self.assertEqual([p["title"] for p in progress[:4]], [d[2] for d in drawings[5:]])
            self.assertEqual(result["counts"], {"sheets": 8, "pages": 8, "hits": 4, "plans": 4, "estimated": 0, "unchecked": 1})
            self.assertEqual([m["building"] for m in result["matches"]], list("BCDE"))
            self.assertEqual([m["evidence"] for m in result["matches"]], ["C1515", "FC-1122", "防火窗", "FC1122"])
            self.assertEqual(len(self.plans(job, result)), 4)

    def test_negative_table_suppresses_window_but_keeps_room_on_same_page(self):
        with tempfile.TemporaryDirectory() as directory:
            job = Path(directory)
            config, state = self.make_fixture(job)
            state.update(terms=[WINDOW, PUMP], scope=["首层"])
            with Path(config["manifest"]).open("a", newline="", encoding="utf-8") as handle:
                csv.writer(handle).writerow(["已整理", "装修/窗表.pdf", "1号楼", "装修", "门窗表", "Z-1", ""])
            with zipfile.ZipFile(config["archives"][0], "a") as archive:
                archive.writestr("装修/窗表.pdf", archive.read("建筑/首层.pdf"))
            pages = [[{"text": [line("普通窗 C1234")]}],
                     [{"ocr": [line("FC1212"), line("消防泵房", .7)]}]]
            with patch.object(lookup, "read_pages", side_effect=pages):
                result = lookup.lookup(job, state, config, lambda _: None)
            self.assertEqual([m["term"] for m in result["matches"]], [PUMP])
            self.assertEqual(list(self.plans(job, result)), ["建筑/首层_标框.pdf"])

    def test_combined_sheet_keeps_plan_labels_and_ignores_reference_only_sheets(self):
        for title in ["一层平面图、屋面平面图、门窗表 第1版", "门窗表及首层平面图",
                      "首层平面图、门窗大样图", "首层平面图及楼梯大样"]:
            with self.subTest(title=title):
                self.assertEqual(sheet_terms({"discipline": "建筑", "title": title}, [GENERATOR]), [GENERATOR])
                room, = lookup.page_hits({"ocr": [line("发电机房")]}, [GENERATOR], title)
                self.assertEqual(room["hint"], "图面标注")
        mixed = "一层给排水及消防平面图、屋面给排水平面图、排水系统图"
        gas, note = lookup.page_hits({"ocr": [line("七氟丙烷"), line("详见气体灭火系统图", .7)]}, [GAS], mixed)
        self.assertEqual((gas["hint"], note["hint"]), ("图面标注", "说明或图表"))
        for title in ["门窗表", "门窗大样图", "发电机房系统图", "总平面图、门窗表"]:
            self.assertEqual(sheet_terms({"discipline": "建筑", "title": title}, [GENERATOR, WINDOW]), [])

    def test_schedule_and_plan_passes_on_one_pdf_share_codes_but_not_marks(self):
        for positive in (False, True):
            with self.subTest(positive=positive), tempfile.TemporaryDirectory() as directory:
                job = Path(directory)
                config, state = self.make_fixture(job)
                state.update(terms=[WINDOW, GENERATOR], scope=["首层"])
                manifest = Path(config["manifest"])
                title = "首层平面图、屋面平面图、门窗表"
                manifest.write_text(manifest.read_text(encoding="utf-8-sig").replace("首层平面图", title),
                                    encoding="utf-8-sig")
                rows = lookup.selected_rows(manifest, ["首层"], [GENERATOR])
                self.assertEqual([(schedule, terms) for _, schedule, terms in rows], [(False, [GENERATOR])])
                # Table evidence must never itself generate a frame.
                table = {"ocr": [line("乙级防火窗 C1515" if positive else "普通窗 C1515", .1)]}
                plan = {"ocr": [line("发电机房", .52), line("C1515" if positive else "FC1515", .8)]}
                with patch.object(lookup, "read_pages", side_effect=[[table], [plan]]) as reader:
                    result = lookup.lookup(job, state, config, lambda _: None)
                self.assertEqual(reader.call_count, 2)
                table_args, plan_args = [call.args for call in reader.call_args_list]
                self.assertEqual(table_args[2:4], ([], True))
                self.assertFalse(plan_args[3])
                self.assertIn(GENERATOR, plan_args[2])
                self.assertEqual(WINDOW in plan_args[2], positive)
                self.assertEqual(plan_args[4], {"c1515"} if positive else set())
                self.assertEqual((result["counts"]["sheets"], result["counts"]["pages"]), (1, 1))
                self.assertEqual([m["term"] for m in result["matches"]],
                                 [GENERATOR, WINDOW] if positive else [GENERATOR])
                self.assertEqual(list(self.plans(job, result)), ["建筑/首层_标框.pdf"])

    def test_marked_pdfs_from_multiple_zips_preserve_unmarked_pages(self):
        with tempfile.TemporaryDirectory() as directory:
            job = Path(directory).resolve()
            config, _ = self.make_fixture(job)
            pages = [[{"ocr": [line("消防泵房")]}, {"ocr": []}],
                     [{"ocr": [line("气体灭火后开启"), line("详见消防泵房")]}, {"text": [line("排烟机房")], "ocr": []}]]
            with patch.object(lookup, "read_pages", side_effect=pages):
                run(job, "process", config)
            result = json.loads((job / "job.json").read_text(encoding="utf-8"))
            self.assertEqual(result["status"], "partial", result)
            self.assertEqual(result["counts"], {"sheets": 4, "pages": 4, "hits": 2, "plans": 2, "estimated": 2, "unchecked": 3})
            self.assertEqual(result["matches"][-1]["page"], 2)
            self.assertEqual(len(result["artifacts"]), 1)
            plans = self.plans(job, result)
            self.assertEqual(list(plans), ["建筑/首层_标框.pdf", "建筑/二层_标框.pdf"])
            self.assertEqual(len(result["issues"]), 3)
            self.assertTrue(all(item["member"] and item["issue"] for item in result["issues"]))
            self.assertEqual(result["matches"][0]["term"], PUMP)
            self.assertEqual(result["matches"][0]["location"], "首层左侧")
            for index, (name, marked) in enumerate(plans.items(), 1):
                with zipfile.ZipFile(config["archives"][index-1]) as archive:
                    original = archive.read(name.replace("_标框", ""))
                self.assertTrue(marked.startswith(original))
                self.assertEqual(len(PdfReader(io.BytesIO(marked)).pages), 2)
                self.assertEqual(self.render(marked, 3-index).tobytes(), self.render(original, 3-index).tobytes())
                self.assertIn((234, 23, 28), self.render(marked, index).get_flattened_data())
            preview = lookup.preview_match(job, 0, job / "分包一.zip")
            self.assertTrue(preview.read_bytes().startswith(b"%PDF"))
            with patch.object(Path, "replace", side_effect=PermissionError("locked")):
                self.assertEqual(lookup.preview_match(job, 0, job / "分包一.zip"), preview)
                preview.write_bytes(b"unrelated PDF")
                with self.assertRaises(PermissionError):
                    lookup.preview_match(job, 0, job / "分包一.zip")
            with self.assertRaises(ValueError):
                lookup.preview_match(job, -1, job / "分包一.zip")

    def test_one_multipage_pdf_keeps_all_marks_in_one_copy(self):
        with tempfile.TemporaryDirectory() as directory:
            job = Path(directory)
            config, state = self.make_fixture(job)
            state.update(scope=["首层"], terms=[PUMP, VALVE])
            source = Path(config["archives"][0])
            before = source.read_bytes()
            pages = [{"ocr": [line("消防水泵房")]}, {"ocr": [line("报警阀间", .62)]}]
            with patch.object(lookup, "read_pages", return_value=pages):
                result = lookup.lookup(job, state, config, lambda _: None)
            self.assertEqual(source.read_bytes(), before)
            self.assertEqual(result["counts"]["hits"], 2)
            marked, = self.plans(job, result).values()
            for number in (1, 2):
                self.assertIn((234, 23, 28), self.render(marked, number).get_flattened_data())

    def test_vector_overlay_respects_rotation_crop_and_old_graphics_state(self):
        with tempfile.TemporaryDirectory() as directory:
            src, dst = (Path(directory) / name for name in ("src.pdf", "marked.pdf"))
            writer = PdfWriter()
            for angle in (0, 90, 180, 270):
                page = writer.add_blank_page(width=800, height=500)
                page.cropbox = RectangleObject([60, 40, 700, 440])
                page.rotate(angle)
                path = DecodedStreamObject()
                path.set_data(b"10 10 600 400 re S 2 0 0 2 200 50 cm")
                page[NameObject("/Contents")] = writer._add_object(path)
            writer.write(src)
            raw = src.read_bytes()
            outline = [[.12, .6], [.27, .6], [.27, .8], [.12, .8]]
            mark_pdf(src, dst, {i: [outline, outline] for i in range(1, 5)})
            self.assertEqual(src.read_bytes(), raw)
            self.assertTrue(dst.read_bytes().startswith(raw))
            result = PdfReader(dst)
            self.assertEqual(dst.read_bytes()[result._startxref:][:4], b"xref")
            self.assertEqual(result.trailer["/Prev"], PdfReader(src)._startxref)
            for i, page in enumerate(result.pages):
                self.assertEqual(page.rotation, 90*i)
                self.assertEqual(list(page.cropbox), [60, 40, 700, 440])
                self.assertEqual(len(page.images), 0)
                data = page.get_contents().get_data()
                self.assertIn(b"10 10 600 400 re S", data)
                self.assertEqual(data.count(b"\ns\n"), 1)
                image = self.render(dst.read_bytes(), i+1)
                x, y = round(.12 * image.width), round(.30 * image.height)
                self.assertIn((234, 23, 28), [image.getpixel((x+d, y)) for d in (-1, 0, 1)])
                self.assertEqual(image.getpixel((round(.2*image.width), y)), (255, 255, 255))

    def test_stream_index_is_preserved_for_stream_based_source(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            original, revised, marked = (root / n for n in ("original.pdf", "revision.pdf", "marked.pdf"))
            writer = PdfWriter()
            writer.add_blank_page(width=400, height=600)
            writer.write(original)
            update = PdfWriter(original, incremental=True)
            update.add_metadata({"/Title": "Building B"})
            update.write(revised)
            mark_pdf(revised, marked, {1: [[[.1, .2], [.4, .2], [.4, .6], [.1, .6]]]})
            doc = PdfReader(marked)
            self.assertTrue(marked.read_bytes().startswith(revised.read_bytes()))
            self.assertEqual(doc.metadata.title, "Building B")
            self.assertIn(b"/Type /XRef", marked.read_bytes()[doc._startxref:])
            self.assertIn((234, 23, 28), self.render(marked.read_bytes()).get_flattened_data())

    def test_bundle_skips_bad_source_and_sanitizes_archive_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            pages = []
            for i, name in enumerate(["../建筑/首层.pdf", "/建筑/首层.pdf", "坏图.pdf"]):
                pdf = root / f"{i}.pdf"
                if i < 2:
                    Image.new("RGB", (100, 100), "white").save(pdf)
                else:
                    pdf.write_bytes(b"Not a PDF")
                pages.append(((pdf, 1), [{"member": name}], [[[.1, .1], [.5, .1], [.5, .5], [.1, .5]]]))
            issues = []
            target = root / "result.zip"
            included, count = write_bundle(target, pages, issues)
            self.assertEqual((len(included), count, len(issues)), (2, 2, 1))
            with zipfile.ZipFile(target) as output:
                self.assertEqual(output.namelist(), ["建筑/首层_标框.pdf", "建筑/首层_标框_2.pdf"])

    def test_scope_and_no_hits(self):
        with tempfile.TemporaryDirectory() as directory:
            job = Path(directory)
            config, state = self.make_fixture(job)
            state["scope"] = ["首层"]
            with patch.object(lookup, "read_pages", return_value=[{"ocr": [line("生活水泵房")]}]) as reader:
                result = lookup.lookup(job, state, config, lambda _: None)
                reader.assert_called_once()
            self.assertEqual(result["status"], "completed")
            self.assertEqual(result["matches"], [])
            self.assertEqual(result["counts"]["sheets"], 1)
            self.assertEqual(result["artifacts"], [])
            self.assertEqual(result["counts"]["plans"], 0)
            state["scope"] = ["不存在的单体"]
            with self.assertRaisesRegex(ValueError, "没有已整理"):
                lookup.lookup(job, state, config, lambda _: None)


if __name__ == "__main__":
    unittest.main()
