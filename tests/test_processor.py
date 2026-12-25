import csv
import json
import shutil
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path

import processor


class BuildingSeparationTests(unittest.TestCase):
    def test_titleblock_labels_do_not_create_buildings(self):
        for label in ("PROJECT", "项目名称", "名称", "建设单位", "设计阶段"):
            self.assertEqual(processor._titleblock_building(label), "")
        self.assertEqual(processor._parse_member_context("车间一审图章PDF图纸/建筑图.pdf")[0], "车间一")

    def test_generic_archive_wrappers_are_not_buildings(self):
        for value in (
            "消防图纸（已盖审图站章）",
            "2026.9.2消防图纸（已盖审图站章）(1)",
            "建筑施工图（已盖章）",
            "消防资料",
        ):
            with self.subTest(value=value):
                self.assertTrue(processor._is_noise_building_part(value))

        building, discipline = processor._parse_member_context(
            "消防图纸（已盖审图站章）/建筑/厂房一_9_J-08_首层平面图.pdf"
        )
        self.assertEqual((building, discipline), ("", "建筑"))

    def test_project_suffix_does_not_hide_building(self):
        for building, project in (
            ("N29", "南方职业学院睦洲校区N29N30"),
            ("N30", "南方职业学院睦洲校区N29N30"),
            ("N30", "南方职业学院-N29-N30"),
            ("23#厂房", "万马19#厂房、22#厂房、23#厂房"),
            ("综合楼", "学校教学楼、综合楼"),
            ("东区食堂", "学校东区食堂"),
        ):
            with self.subTest(building=building, project=project):
                self.assertFalse(processor._is_project_level_building(building, project))

    def test_explicit_project_wrappers_still_collapse(self):
        for building, project in (
            ("综合医疗中心", "综合医疗中心"),
            ("综合医疗中心", "土建-综合医疗中心"),
            ("综合医疗中心", "装修—综合医疗中心"),
            ("综合医疗中心", "施工图_建筑-综合医疗中心"),
            ("N30", "Ｎ３０"),
        ):
            with self.subTest(building=building, project=project):
                self.assertTrue(processor._is_project_level_building(building, project))
        self.assertFalse(processor._is_project_level_building("", "项目"))
        self.assertFalse(processor._is_project_level_building("N30", ""))

    def test_numeric_folder_aliases_remain_separate(self):
        stem = "建筑_万马（19#厂房、22#厂房、23#厂房）"
        aliases = processor._numeric_building_aliases(stem)
        self.assertEqual(processor._parse_zip_stem(stem), ("", "建筑"))
        for number in ("19", "22", "23"):
            building, discipline = processor._parse_member_context(
                f"{number}/建筑/首层平面图.pdf", aliases
            )
            self.assertEqual((building, discipline), (f"{number}#厂房", "建筑"))

    def test_nested_discipline_folders_override_the_package_wrapper(self):
        for discipline in ("装修", "电气", "给排水", "暖通"):
            path = f"商业1-装修PDF图纸/商业1_{discipline}_商业1/建筑会签资料/图纸一.pdf"
            with self.subTest(path=path):
                self.assertEqual(processor._parse_member_context(path)[1], discipline)
        self.assertEqual(processor._parse_member_context("装修/商业1_电气_商业1/图纸一.pdf")[1], "电气")

    def test_two_buildings_keep_all_four_disciplines(self):
        titles = {
            "建筑": "首层平面图",
            "电气": "首层火灾自动报警平面图",
            "给排水": "首层消防给水平面图",
            "暖通": "首层防排烟平面图",
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            processor.ensure_user_workspace(root)
            paths = processor.drawing_paths(root)
            expected_content = {}
            archives = []
            for building in ("N29", "N30"):
                for discipline, title in titles.items():
                    stem = f"教学综合用房{building}_{discipline}_教学综合用房{building} (1)"
                    self.assertEqual(processor._parse_zip_stem(stem), (building, discipline))
                    archive = paths["inbox"] / f"{stem}.zip"
                    content = f"{building}/{discipline}".encode("utf-8")
                    expected_content[(building, discipline)] = content
                    with zipfile.ZipFile(archive, "w") as output:
                        output.writestr(f"教学综合用房{building}_1_J-01_{title}.pdf", content)
                        output.writestr(f"教学综合用房{building}_2_J-02_图纸目录.pdf", b"index")
                    archives.append(archive.name)
            paths["state_file"].write_text(json.dumps({
                "batch_id": "test-building-separation",
                "project_name": "南方职业学院睦洲校区N29N30",
                "files": archives,
            }), encoding="utf-8")

            result = processor.process_pending_batch(root)

            self.assertEqual(result.input_count, 8)
            self.assertEqual(result.organized_count, 8)
            self.assertEqual(result.removed_count, 8)
            self.assertEqual(result.review_count, 0)
            self.assertEqual(result.failed_count, 0)
            with zipfile.ZipFile(result.output_zip) as output:
                self.assertEqual(len(output.namelist()), 8)
                for name in output.namelist():
                    parts = Path(name).parts
                    self.assertEqual(len(parts), 3)
                    self.assertEqual(output.read(name), expected_content.pop(parts[:2]))
            self.assertEqual(expected_content, {})
            with result.manifest_csv.open(encoding="utf-8-sig", newline="") as source:
                rows = list(csv.DictReader(source))
            for row in rows:
                building = "N29" if "N29" in row["原始压缩包"] else "N30"
                self.assertEqual(row["判断单体"], building)
            self.assertEqual(len(list(paths["inbox"].iterdir())), result.input_count)
            self.assertEqual(processor.pending_inbox_files(paths["inbox"]), [])
            self.assertFalse(list(paths["processing"].iterdir()))

    def test_single_building_still_omits_building_level(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            processor.ensure_user_workspace(root)
            paths = processor.drawing_paths(root)
            archive = paths["inbox"] / "教学综合用房N30_建筑.zip"
            with zipfile.ZipFile(archive, "w") as output:
                output.writestr("教学综合用房N30_1_J-01_首层平面图.pdf", b"drawing")
            paths["state_file"].write_text(json.dumps({
                "project_name": "学院N30",
                "files": [archive.name],
            }), encoding="utf-8")
            result = processor.process_pending_batch(root)
            with zipfile.ZipFile(result.output_zip) as output:
                self.assertEqual(len(output.namelist()), 1)
                self.assertEqual(Path(output.namelist()[0]).parts[:-1], ("建筑",))

    def test_package_discipline_does_not_override_its_drawings(self):
        self.assertEqual(processor._drawing_discipline(
            "地下室-装修电气.pdf", "-1F空调平面图（左上）", "", "装修",
        ), "电气")
        self.assertEqual(processor._drawing_discipline(
            "扫描件.pdf", "-1F平面图", "", "装修", code="电施-13",
        ), "电气")
        self.assertEqual(processor._drawing_discipline(
            "扫描件.pdf", "-1F平面图", "", "装修",
        ), "装修")


class DrawingNameCleanupTests(unittest.TestCase):
    def test_fire_plan_deduplication_stays_within_indoor_or_outdoor_scope(self):
        for name in (
            "SZ03 室外给水总平面图 A1.pdf",
            "室外给排水总平面图.pdf",
        ):
            with self.subTest(name=name):
                self.assertEqual(
                    processor._delete_reason(
                        name,
                        "给排水",
                        name,
                        plumbing_has_fire_plan=True,
                    ),
                    "",
                )
                self.assertIn(
                    "存在消防平面图",
                    processor._delete_reason(
                        name,
                        "给排水",
                        name,
                        plumbing_has_outdoor_fire_plan=True,
                    ),
                )

        ordinary_plan = "首层给排水平面图.pdf"
        self.assertIn(
            "存在消防平面图",
            processor._delete_reason(
                ordinary_plan,
                "给排水",
                ordinary_plan,
                plumbing_has_fire_plan=True,
            ),
        )
        self.assertEqual(
            processor._delete_reason(
                ordinary_plan,
                "给排水",
                ordinary_plan,
                plumbing_has_outdoor_fire_plan=True,
            ),
            "",
        )
        drainage_plan = "室外排水总平面图.pdf"
        self.assertEqual(
            processor._delete_reason(
                drainage_plan,
                "给排水",
                drainage_plan,
                plumbing_has_fire_plan=True,
            ),
            "排水",
        )

        indoor_flags = processor._drawing_group_flags(["首层消防给水平面图.pdf"])
        outdoor_flags = processor._drawing_group_flags(["室外消防给水总平面图.pdf"])
        self.assertEqual((indoor_flags[0], indoor_flags[7]), (True, False))
        self.assertEqual((outdoor_flags[0], outdoor_flags[7]), (False, True))

    def test_fire_review_approval_document_is_removed(self):
        name = "附件2-佛山市高明区燊新机械施工队消防设计文件审查合格意见.pdf"
        self.assertEqual(
            processor._delete_reason(name, drawing_title=name),
            "审查合格意见",
        )

    def test_standard_explanations_and_legends_do_not_require_review(self):
        cases = {
            "Z-DS-FSM01_火灾自动报警系统说明（一）.pdf": "火灾自动报警系统说明（一）.pdf",
            "Z-DS-FXT01_图例说明.pdf": "图例说明.pdf",
            "2_00-01_综合医疗中心空调与通风设计、施工说明（一）.pdf": "空调与通风设计、施工说明（一）.pdf",
            "5_00-04_综合医疗中心空调图例.pdf": "空调图例.pdf",
            "25_ZS-SM02_建筑给排水及消防安装通用说明（一）.pdf": "给排水及消防安装通用说明（一）.pdf",
            "Z-ZS-SM01_电气设计、施工统一说明（一）.pdf": "电气设计、施工统一说明（一）.pdf",
            "Z-ZS-SM04_电气安装工程安全生产专篇.pdf": "电气安装工程安全生产专篇.pdf",
            "Z-ZS-ZJX01_消防应急照明和疏散指示系统总构架图.pdf": "消防应急照明和疏散指示系统总构架图.pdf",
        }
        for original, expected in cases.items():
            with self.subTest(original=original):
                _building, _code, renamed, status = processor._parse_original_name(original)
                self.assertEqual(renamed, expected)
                self.assertEqual(status, "")


class HotelDrawingRegressionTests(unittest.TestCase):
    def test_regions_are_not_buildings(self):
        for region in ("消防", "通用", "厨房", "1F 4F公区", "7-18F总平", "11F电梯厅、过道", "大床房K2", "套房DS", "K1 D1样板间"):
            with self.subTest(region=region):
                self.assertEqual(processor._compact_building_name(region), "")
        self.assertEqual(processor._compact_building_name("东区食堂"), "东区食堂")

    def test_complete_structured_titles_and_floors(self):
        cases = (
            ("消防", "消防设计总说明", ""),
            ("消防", "14F-15层应急照明平面图", "14"),
            ("7-18F总平", "客房13F排烟平面图", "13"),
            ("4F", "4F公共区域消防布置图", "04"),
            ("消防", "13层报警平面图", "13"),
            ("消防", "7-8F消防布置图", "07"),
        )
        for group, title, floor in cases:
            with self.subTest(title=title):
                original = f"{group}_2_SM-01_{title}.pdf"
                _, _, renamed, status = processor._parse_original_name(original)
                self.assertEqual(renamed, title + ".pdf")
                self.assertEqual(processor._floor_code(title), floor)
                output = processor._sort_prefixed_name(renamed, "电气")
                self.assertEqual(processor._title_integrity_reason(original, renamed, output), "")
        self.assertIn("原图标题信息丢失", processor._title_integrity_reason("消防_2_SM-01_消防设计总说明.pdf", "设计总说明.pdf", "设计总说明.pdf"))
        self.assertIn("编号与标题楼层不一致", processor._title_integrity_reason("消防_2_SM-01_13层报警平面图.pdf", "13层报警平面图.pdf", "B01_13层报警平面图.pdf"))

    def test_sprinkler_system_is_not_ordinary_water(self):
        self.assertEqual(processor._delete_reason("喷淋给水管道系统图.pdf", "给排水", "喷淋给水管道系统图.pdf", plumbing_has_fire_system_diagram=True), "")
        self.assertIn("剔除普通给排水系统图", processor._delete_reason("给水系统图.pdf", "给排水", "给水系统图.pdf", plumbing_has_fire_system_diagram=True))


class PlumbingReplacementScopeTests(unittest.TestCase):
    def test_sprinklers_and_supports_are_not_replacement_plans(self):
        for title in ("一层喷淋平面图", "一层消防抗震支吊架平面图", "消防给水平面图抗震支架",
                      "消火栓平面图抗震支架", "消火栓系统原理图"):
            self.assertFalse(processor._is_fire_plumbing_plan(title))
        for title in ("一层消防给水平面图", "一层消防平面图", "一层消火栓平面图", "三至八层消火栓、喷淋平面图",
                      "室外消火栓总平面图"):
            self.assertTrue(processor._is_fire_plumbing_plan(title))

    def test_only_real_title_in_same_plumbing_group_can_replace(self):
        names = [
            "给排水/A楼_1_S-01_一层消火栓、喷淋平面图.pdf",
            "给排水/A楼_2_S-02_一层给排水平面图.pdf",
            "给排水/B楼_2_S-02_一层给排水平面图.pdf",
            "另一分组/给排水/A楼_2_S-02_一层给排水平面图.pdf",
            "电气/A楼_1_D-01_一层消防平面图.pdf",
            "结构/给排水/B楼_1_S-01_一层消防平面图.pdf",
            "给排水/消防平面图_3_S-03_一层给排水平面图.pdf",
        ]
        scopes = processor._plumbing_plan_scopes(names, "", "", {})
        for index, expected in ((1, (True, False)), (2, (False, False)), (3, (False, False)), (4, (False, False))):
            key = processor._plumbing_plan_group_key(names[index], "", "", {})
            self.assertEqual(scopes.get(key, (False, False)), expected)
        flags = processor._drawing_group_flags([names[5], names[6], "给排水/一层喷淋平面图.pdf"])
        self.assertFalse(flags[0])


class HospitalBuildingRegressionTests(unittest.TestCase):
    def test_metadata_and_wrappers_cannot_create_buildings(self):
        self.assertTrue(processor._is_noise_building_part("第7版162KB"))
        self.assertTrue(processor._is_noise_building_part("2(1)"))
        self.assertEqual(processor._parse_zip_stem("项目—综合医疗中心_建筑_ 2(1)"), ("综合医疗中心", "建筑"))
        self.assertEqual(processor._parse_member_context("默认_185_NT-185_更改施工图送申表 变更-第7版162KB/更改施工图送申表.pdf"), ("", ""))

    def test_remove_only_confirmed_building_and_preserve_area(self):
        title = "综合医疗中心 (A 区 ) 首层防烟排烟平面图"
        cleaned = processor._strip_confirmed_building(title, "综合医疗中心")
        self.assertEqual(cleaned, "(A 区 ) 首层防烟排烟平面图")
        self.assertEqual(processor._strip_confirmed_building("综合医疗中心十四层防烟排烟平面图", "综合医疗中心"), "十四层防烟排烟平面图")
        self.assertEqual(processor._strip_confirmed_building("消防设计总说明", "消防"), "消防设计总说明")
        self.assertEqual(processor._strip_confirmed_building("学生宿舍A三、五层应急照明平面图", "学生宿舍"), "学生宿舍A三、五层应急照明平面图")
        self.assertEqual(processor._title_integrity_reason("默认_1_N-01_" + title + ".pdf", cleaned + ".pdf", "F01_" + cleaned + ".pdf", "综合医疗中心"), "")

    def test_supplement_and_nested_form_do_not_add_building_level(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            processor.ensure_user_workspace(root)
            paths = processor.drawing_paths(root)
            with zipfile.ZipFile(paths["inbox"] / "项目—综合医疗中心_建筑_ 2(1).zip", "w") as archive:
                archive.writestr("默认_1_J-01_综合医疗中心首层平面图.pdf", b"plan")
            with zipfile.ZipFile(paths["inbox"] / "项目—综合医疗中心_暖通_all.zip", "w") as archive:
                archive.writestr("默认_185_NT-185_更改施工图送申表 变更-第7版162KB/更改施工图送申表.pdf", b"form")
                archive.writestr("默认_1_N-01_综合医疗中心 (A 区 ) 首层防烟排烟平面图.pdf", b"smoke")
            paths["state_file"].write_text(json.dumps({"project_name": "三甲医院土建"}), encoding="utf-8")
            result = processor.process_pending_batch(root)
            self.assertEqual((result.organized_count, result.removed_count, result.review_count), (2, 1, 0))
            with zipfile.ZipFile(result.output_zip) as output:
                self.assertTrue(all(len(Path(name).parts) == 2 for name in output.namelist()))
                self.assertFalse(any("综合医疗中心" in name or "送申表" in name for name in output.namelist()))
                self.assertTrue(any("(A 区 )" in name for name in output.namelist()))


class DormitoryWrapperRegressionTests(unittest.TestCase):
    def test_format_and_general_plan_are_not_new_buildings(self):
        self.assertEqual(processor._compact_building_name("宿舍楼 PDF"), "宿舍楼")
        self.assertEqual(processor._parse_zip_stem("宏盛宿舍楼 PDF"), ("宏盛宿舍楼", ""))
        self.assertEqual(processor._parse_member_context("宿舍楼 PDF/给排水_总图/总图_1_S-01_室外给水总平面图.pdf"), ("宿舍楼", "给排水"))
        self.assertEqual(processor._compact_building_name("总图"), "")

    def test_domestic_combined_water_is_removed_but_living_areas_are_kept(self):
        for title in ("生活给排水系统原理图1.pdf", "生活给水排水平面图.pdf"):
            self.assertIn("生活", processor._delete_reason(title, "给排水", title))
        self.assertEqual(processor._delete_reason("生活区首层平面图.pdf", "建筑", "生活区首层平面图.pdf"), "")
        self.assertEqual(processor._delete_reason("生活给排水及消防平面图.pdf", "给排水", "生活给排水及消防平面图.pdf"), "")


class NestedArchiveFailureTests(unittest.TestCase):
    def test_skip_excluded_nested_archive_and_preserve_failed_input(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            processor.ensure_user_workspace(root)
            paths = processor.drawing_paths(root)
            with zipfile.ZipFile(paths["inbox"] / "建筑.zip", "w") as archive:
                archive.writestr("节能/默认_1_J-01_节能说明.rar", b"invalid")
                archive.writestr("建筑/首层平面图.pdf", b"drawing")
            failed = paths["inbox"] / "损坏.zip"
            failed.write_bytes(b"invalid zip")
            result = processor.process_pending_batch(root)
            self.assertEqual((result.input_count, result.failed_count, result.organized_count), (2, 1, 1))
            preserved = paths["drawings"] / "archive" / "解压失败" / failed.name
            self.assertEqual(preserved.read_bytes(), b"invalid zip")


class TitleblockProcessingTests(unittest.TestCase):
    def test_compact_export_names_preserve_sheet_code_and_title(self):
        for code, title, discipline in (
            ("XSS-01", "消防设计说明", "给排水"),
            ("RD-01", "弱电设计总说明", "电气"),
            ("SS-05", "四-七层给排水平面图", "给排水"),
            ("DS-03", "配电系统图", "电气"),
        ):
            with self.subTest(code=code):
                _, found, name, _ = processor._parse_original_name(f"{code}-{title}.pdf")
                self.assertEqual((found, name), (code, f"{title}.pdf"))
                self.assertEqual(processor._discipline_from_code(found), discipline)

    def test_unlabeled_title_cell_requires_matching_metadata_column(self):
        def line(text, x, y, width):
            return {"text": text, "x": x, "y": y, "width": width, "height": 0.04}

        title = line("三层平面图", 0.53, 0.23, 0.12)
        body = line("一层平面图", 0.12, 0.30, 0.20)
        project = line("工程名称", 0.51, 0.38, 0.07)
        drawing = line("图号", 0.74, 0.21, 0.05)
        date = line("日期", 0.74, 0.15, 0.05)
        self.assertEqual(processor._unlabeled_title_cell([body, project, title, drawing, date]), "三层平面图")
        self.assertEqual(processor._unlabeled_title_cell([body, project, title, drawing]), "")
        self.assertEqual(processor._unlabeled_title_cell([body, project, title, drawing, date,
                                                         line("二层平面图", 0.53, 0.29, 0.12)]), "")

    def test_exported_design_codes_and_department_folders_resolve_distribution_drawings(self):
        for code, discipline in (
            ("Q1370G1-E0030-2008", "电气"), ("Q1370G1-T0030-2502", "电气"),
            ("Q1370G1-P0030-S2301", "给排水"), ("Q1370G1-M0030-S2009", "暖通"),
            ("Q1370G1-A0030-2002", "建筑"), ("Q1370G1-E0030-F-", "电气"),
        ):
            self.assertEqual(processor._discipline_from_code(code), discipline)
        self.assertEqual(processor._discipline_from_code("文字提到 E0030"), "")
        self.assertEqual(processor._parse_member_context("改造门诊楼图纸/0030-改造门诊楼电施/图纸.pdf")[1], "电气")
        self.assertEqual(processor._parse_member_context("改造门诊楼图纸/0030-改造门诊楼电施2/图纸.pdf")[1], "电气")
        self.assertEqual(processor._parse_original_name("Q1370G1-E0030-2008-_配电箱系统图（八）.pdf")[1:3],
                         ("Q1370G1-E0030-2008", "配电箱系统图（八）.pdf"))
        self.assertEqual(processor._discipline_from_text("配电箱系统图（八）"), "电气")
        self.assertEqual(processor._discipline_from_text("一层配电平面图"), "电气")
        self.assertFalse(processor._drawing_group_flags([], confirmed_titles=["配电系统图", "光纤到户系统图"])[6])

    def test_exported_distribution_plans_receive_emergency_lighting_filter(self):
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            processor.ensure_user_workspace(root)
            paths = processor.drawing_paths(root)
            titles = {
                "Q1370G1-E0030-2008-_配电箱系统图（八）.pdf": "配电箱系统图（八）",
                "Q1370G1-E0030-2101-_一层配电平面图.pdf": "一层配电平面图",
                "Q1370G1-E0030-2113-_一层应急照明平面图.pdf": "一层应急照明平面图",
            }
            with zipfile.ZipFile(paths["inbox"] / "改造门诊楼图纸.zip", "w") as archive:
                for filename in titles:
                    archive.writestr(f"0030-改造门诊楼电施/{filename}", b"sheet")
            with patch.object(processor, "_split_pdf_pages", return_value=[]), patch.object(
                processor, "_read_pdf_titleblock", side_effect=lambda path, _: {"title": titles[path.name], "discipline": "SCALE"}
            ):
                result = processor.process_pending_batch(root, read_titleblocks=True, require_resolved_disciplines=True,
                                                         require_review_free=True)
            self.assertEqual((result.organized_count, result.removed_count, result.review_count), (2, 1, 0))
            with zipfile.ZipFile(result.output_zip) as archive:
                self.assertEqual(set(archive.namelist()), {"电气/配电箱系统图（八）.pdf", "电气/Y01_一层应急照明平面图.pdf"})

    def test_sheet_codes_and_mixed_floor_titles_remain_usable(self):
        for code, expected in (
            ("BJ-08A", "电气"), ("DQ-11B", "电气"), ("DKZ-03", "电气"),
            ("XS-015A", "给排水"), ("SKZ-15", "给排水"), ("NT-20", "暖通"),
            ("EL-TY-01", "电气"), ("JZ-01a", "建筑"), ("建设单位", ""),
        ):
            self.assertEqual(processor._discipline_from_code(code), expected)
        _, code, title, _ = processor._parse_original_name("69_BJ-08E_十六、十八~二十层报警平面图 变更-第9版491KB.pdf")
        self.assertEqual(code, "BJ-08E")
        self.assertEqual(processor._single_sheet_filename_title(code, title), "十六、十八~二十层报警平面图")
        self.assertEqual(processor._floor_code(title), "16")
        self.assertEqual(processor._floor_code("十、十一、十三、十七及二十一层报警平面图"), "10")
        self.assertEqual(processor._delete_reason("光纤到户系统图", "电气"), "光纤")
        self.assertEqual(processor._delete_reason("消防设备光纤传输系统图", "电气"), "")
        self.assertEqual(processor._delete_reason("电气火灾监控系统图", "电气"), "")
        project_key = processor._pdf_building_key("2#办公楼及2#商业")
        self.assertEqual(processor._pdf_building_key("地块一_2#办公楼及2#商业"), project_key)
        self.assertEqual(processor._pdf_building_key("2#办公及2#业"), project_key)
        self.assertNotEqual(processor._pdf_building_key("3#办公楼及3#商业"), project_key)

    def test_missing_ocr_uses_real_single_sheet_title_and_preserves_version(self):
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            processor.ensure_user_workspace(root)
            paths = processor.drawing_paths(root)
            with zipfile.ZipFile(paths["inbox"] / "审图最终版.zip", "w") as archive:
                archive.writestr("10_BJ-09_二十五层报警平面图 第2版402KB.pdf", b"alarm")
                archive.writestr("41_DQ-14_光纤到户系统图 第2版568KB.pdf", b"fiber")
            with patch.object(processor, "_split_pdf_pages", return_value=[]), patch.object(
                processor, "_read_pdf_titleblock", return_value={"code": "图纸规格"}
            ):
                result = processor.process_pending_batch(root, read_titleblocks=True, require_resolved_disciplines=True)
            self.assertEqual((result.organized_count, result.removed_count, result.review_count), (1, 1, 0))
            with zipfile.ZipFile(result.output_zip) as archive:
                self.assertEqual(archive.namelist(), ["电气/B25_二十五层报警平面图 第2版402KB.pdf"])

    def test_unknown_discipline_does_not_publish_or_consume_original(self):
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            processor.ensure_user_workspace(root)
            paths = processor.drawing_paths(root)
            original = paths["inbox"] / "项目.zip"
            with zipfile.ZipFile(original, "w") as archive:
                archive.writestr("001.pdf", b"test")
            with patch.object(processor, "_split_pdf_pages", return_value=[]), patch.object(
                processor, "_read_pdf_titleblock", return_value={}
            ), self.assertRaisesRegex(ValueError, "未发送成品"):
                processor.process_pending_batch(root, read_titleblocks=True, require_resolved_disciplines=True)
            self.assertTrue(original.is_file())
            self.assertFalse(list(paths["output"].glob("*.zip")))

    def test_verified_titleblock_requires_matching_pdf_content(self):
        import hashlib
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            processor.ensure_user_workspace(root)
            paths = processor.drawing_paths(root)
            member = "建筑/图纸.pdf"
            changed_member = "建筑/替换图纸.pdf"
            with zipfile.ZipFile(paths["inbox"] / "项目.zip", "w") as archive:
                archive.writestr(member, b"verified")
                archive.writestr(changed_member, b"changed")
            verified = {"sha256": hashlib.sha256(b"verified").hexdigest(), "title": "首层平面图", "code": "3"}
            with patch.object(processor, "_split_pdf_pages", return_value=[]), patch.object(
                processor, "_read_pdf_titleblock", return_value={"title": "二层平面图"}
            ) as ocr:
                result = processor.process_pending_batch(
                    root, read_titleblocks=True, verified_titleblocks={member: verified, changed_member: verified}
                )
            self.assertEqual(ocr.call_count, 1)
            with result.manifest_csv.open(encoding="utf-8-sig") as source:
                rows = {row["原始路径"]: row for row in csv.DictReader(source)}
            self.assertEqual(rows[member]["命名依据"], "原图图签核对")
            self.assertEqual(rows[member]["图签图名"], "首层平面图")
            self.assertEqual(rows[changed_member]["图签图名"], "二层平面图")

    def test_automatic_batch_resolves_only_the_unreliable_fields(self):
        from unittest.mock import Mock, patch

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            processor.ensure_user_workspace(root)
            paths = processor.drawing_paths(root)
            with zipfile.ZipFile(paths["inbox"] / "项目.zip", "w") as archive:
                for member in (
                    "建筑/(A2)1-14立面.pdf", "建筑/(A2)二层平面.pdf", "消防/XSS-02-首层消火栓给水平面图.pdf",
                    "无标签/001.pdf", "坏文件.pdf",
                ):
                    archive.writestr(member, b"pdf")

            def split(path, _):
                if path.name == "坏文件.pdf":
                    raise ValueError("invalid PDF")
                return []

            records = {
                "(A2)1-14立面.pdf": {"code": "12", "discipline": "建施"},
                "(A2)二层平面.pdf": {"title": "二层平面图", "method": "本地OCR"},
                "XSS-02-首层消火栓给水平面图.pdf": {"title": "首层消火栓给水平面图", "code": "9", "method": "本地OCR"},
            }

            def model(path, fields):
                if path.name.startswith("(A2)1-14"):
                    self.assertNotIn("code", fields)
                    self.assertNotIn("discipline", fields)
                    return {"title": {"value": "1-14立面图", "evidence": "①-⑭立面图"}}
                return {}

            reader = Mock(side_effect=model)
            with patch.object(processor, "_split_pdf_pages", side_effect=split), patch.object(
                processor, "_read_pdf_titleblock", side_effect=lambda path: records.get(path.name, {})
            ):
                result = processor.process_pending_batch(
                    root, read_titleblocks=True, automatic=True, read_vision=reader,
                )
            self.assertEqual(result.review_count, 0)
            self.assertEqual(result.failed_count, 1)
            self.assertEqual(result.organized_count, 4)
            with result.manifest_csv.open(encoding="utf-8-sig") as source:
                rows = {row["原始文件名"]: row for row in csv.DictReader(source)}
            self.assertEqual(rows["(A2)1-14立面.pdf"]["命名依据"], "DeepSeek Flash 图签")
            self.assertEqual(rows["(A2)1-14立面.pdf"]["整理图号"], "12")
            self.assertEqual(rows["(A2)二层平面.pdf"]["命名依据"], "本地OCR")
            fire = rows["XSS-02-首层消火栓给水平面图.pdf"]
            self.assertEqual(fire["命名依据"], "本地OCR")
            self.assertEqual(fire["整理图号"], "XSS-02")
            self.assertFalse(fire["图签图号"])
            self.assertEqual(rows["001.pdf"]["输出相对路径"], "其他图纸/图纸_001.pdf")
            self.assertEqual(rows["坏文件.pdf"]["状态"], "处理失败")
            self.assertNotIn("(A2)二层平面.pdf", [call.args[0].name for call in reader.call_args_list])

    def test_combined_pdf_classifies_site_plan_and_excludes_termite_ocr_alias(self):
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            processor.ensure_user_workspace(root)
            paths = processor.drawing_paths(root)
            with zipfile.ZipFile(paths["inbox"] / "项目.zip", "w") as archive:
                archive.writestr("项目/图纸目录.pdf", b"combined")
                archive.writestr("项目/给排水/消防总平面图.pdf", b"fire")

            def split(path, destination):
                if path.name != "图纸目录.pdf":
                    return []
                destination.mkdir(parents=True)
                pages = [destination / "1.pdf", destination / "2.pdf"]
                for page in pages:
                    page.write_bytes(b"split page")
                return pages

            titles = {
                "1.pdf": "自蚁防治工程施工图说明",
                "2.pdf": "总平面图",
                "消防总平面图.pdf": "消防总平面图",
            }
            with patch.object(processor, "_split_pdf_pages", side_effect=split), patch.object(
                processor, "_read_pdf_titleblock", side_effect=lambda path: {"title": titles[path.name]}
            ):
                result = processor.process_pending_batch(root, read_titleblocks=True, automatic=True)

            self.assertEqual((result.organized_count, result.removed_count, result.review_count), (2, 1, 0))
            with zipfile.ZipFile(result.output_zip) as archive:
                self.assertEqual(set(archive.namelist()), {"建筑/总平面图.pdf", "给排水/消防总平面图.pdf"})
            with result.manifest_csv.open(encoding="utf-8-sig") as source:
                rows = {row["整理图名"]: row for row in csv.DictReader(source)}
            self.assertEqual(rows["自蚁防治工程施工图说明"]["说明"], "白蚁")
            self.assertEqual(rows["自蚁防治工程施工图说明"]["状态"], "已剔除")
            self.assertEqual(processor._delete_reason("消防给水平面图、白蚁防治详图"), "")

    def test_notice_header_recognizes_fire_water_revision_and_ignores_scan_name(self):
        def line(text, x, y, width):
            return {"text": text, "x": x, "y": y, "width": width, "height": 0.04}

        fields = processor._notice_header_fields([
            line("设计更改通知单", 0.36, 0.82, 0.27),
            line("编号：XSS-01", 0.08, 0.76, 0.16),
            line("图别", 0.74, 0.65, 0.07),
            line("消水改", 0.83, 0.65, 0.09),
        ])
        self.assertEqual(fields, {"title": "设计更改通知单", "code": "XSS-01", "discipline": "消水改"})
        self.assertEqual(processor._discipline_from_text(fields["discipline"]), "给排水")
        name = "扫描全能王 2026-11-02 12.15.pdf"
        self.assertEqual(processor._filename_drawing_title(name, name), "")

    def test_narrow_title_column_uses_printed_fields(self):
        def line(text, x, y):
            return {"text": text, "x": x, "y": y, "width": 0.05, "height": 0.02}

        readings = [
            line("STATUS", 0.01, 0.19), line("DRAWING TYPE", 0.01, 0.12),
            line("建筑工程防水专篇", 0.21, 0.30), line("建筑", 0.21, 0.12),
            line("1-ZSM03", 0.57, 0.06), line("出图章", 0.05, 0.60),
        ]
        self.assertEqual(processor._narrow_title_fields(readings),
                         {"title": "建筑工程防水专篇", "discipline": "建筑", "code": "1-ZSM03"})
        self.assertFalse(processor._valid_titleblock_title("出 图 章"))
        self.assertTrue(processor._valid_titleblock_title("建筑机电工程抗震专项设计（暖通）"))

    def test_unknown_pages_follow_their_single_discipline_pdf(self):
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            processor.ensure_user_workspace(root)
            paths = processor.drawing_paths(root)
            with zipfile.ZipFile(paths["inbox"] / "项目.zip", "w") as archive:
                for name in ("图纸目录.pdf", "多专业合订.pdf", "通知单.pdf"):
                    archive.writestr("项目/" + name, b"pdf")

            def split(path, dest):
                definitions = {
                    "图纸目录.pdf": ("建筑说明", "门窗"),
                    "多专业合订.pdf": ("建筑平面", "消防平面", "无专业的详图"),
                }
                if path.name not in definitions:
                    return []
                dest.mkdir(parents=True)
                pages = [dest / f"{name}.pdf" for name in definitions[path.name]]
                for page in pages:
                    page.write_bytes(b"page")
                return pages

            records = {
                "建筑说明": {"title": "建筑设计说明", "discipline": "建施"},
                "门窗": {"title": "门窗表、门窗大样"},
                "建筑平面": {"title": "首层平面图", "discipline": "建筑"},
                "消防平面": {"title": "消防总平面图", "discipline": "消水施"},
                "无专业的详图": {"title": "详图二"},
                "通知单": {"title": "设计更改通知单", "discipline": "消水改"},
            }
            with patch.object(processor, "_split_pdf_pages", side_effect=split), patch.object(
                processor, "_read_pdf_titleblock", side_effect=lambda path: records[path.stem]
            ):
                result = processor.process_pending_batch(root, read_titleblocks=True, automatic=True)

            with zipfile.ZipFile(result.output_zip) as archive:
                self.assertIn("建筑/门窗表、门窗大样.pdf", archive.namelist())
                self.assertIn("给排水/设计更改通知单.pdf", archive.namelist())
                self.assertIn("其他图纸/详图二.pdf", archive.namelist())

    def test_continuous_pdf_must_confirm_cover_in_the_document(self):
        from unittest.mock import patch

        cover = "建筑消防设计说明书\n工程名称：项目"
        path = Path("01_JZ-45_消防设计专篇 第6版819KB.pdf")
        with patch.object(processor.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, cover)):
            self.assertEqual(processor._continuous_pdf_title(path), "建筑消防设计说明书")
            self.assertEqual(processor._continuous_pdf_title(Path("一层消防平面图.pdf")), "")
        with patch.object(processor.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "一层消防平面图")):
            self.assertEqual(processor._continuous_pdf_title(path), "")
        with patch.object(processor.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "消防设计专篇封面\n19#厂房")):
            self.assertEqual(processor._continuous_pdf_title(Path("19#厂房--消防专篇.pdf")), "消防设计专篇")
        cover = "建筑、消防设计专篇\n工程名称：研发楼\n建设单位：甲公司"
        with patch.object(processor.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, cover)):
            self.assertEqual(processor._continuous_pdf_title(path), "建筑消防设计专篇")
        sheet = "首层消防平面图\n参见消防设计专篇\n工程名称：研发楼\n建设单位：甲公司"
        with patch.object(processor.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, sheet)):
            self.assertEqual(processor._continuous_pdf_title(path), "")
        with patch.object(processor.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "第1页\n照 度 计 算 书\n1.房间参数")):
            self.assertEqual(processor._continuous_pdf_title(Path("商业1_13_DQ-13_照度计算书.pdf")), "照度计算书")

    def test_fire_design_description_volume_is_preserved_before_splitting(self):
        from unittest.mock import patch

        name = "教学楼_50_JZ-50_消防设计说明（3号教学楼） 第2版1009KB.pdf"
        cover = "消 防 设 计 说 明 专 篇\n（3 号教学楼）\n项目名称：学校\n建设单位：学校"
        original = b"original complete PDF"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            processor.ensure_user_workspace(root)
            paths = processor.drawing_paths(root)
            with zipfile.ZipFile(paths["inbox"] / "教学楼_建筑.zip", "w") as archive:
                archive.writestr(name, original)
            with patch.object(processor.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, cover)), \
                    patch.object(processor, "_split_pdf_pages") as split:
                result = processor.process_pending_batch(root, read_titleblocks=True, automatic=True)
            split.assert_not_called()
            self.assertEqual((result.organized_count, result.removed_count), (1, 0))
            with zipfile.ZipFile(result.output_zip) as archive:
                output, = archive.namelist()
                self.assertTrue(output.endswith("消防设计说明专篇（3号教学楼） 第2版1009KB.pdf"))
                self.assertEqual(archive.read(output), original)

        sheet = "首层消防平面图\n参见消防设计说明专篇\n项目名称：学校\n建设单位：学校"
        with patch.object(processor.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, sheet)):
            self.assertEqual(processor._continuous_pdf_title(Path(name)), "")

    def test_full_drawing_folder_preserves_nonnumeric_and_numbered_buildings(self):
        for label in ("门卫", "车间1", "车间2"):
            path = f"项目-{label}～全图/建筑_项目——{label}/第1张.pdf"
            self.assertEqual(processor._parse_member_context(path), (label, "建筑"))

    def test_numbered_single_sheet_accepts_notice_and_enlarged_plan_titles(self):
        self.assertEqual(
            processor._single_sheet_filename_title("JZ-25", "建1号-修改通知 变更-第2版458KB.pdf"), "建1号-修改通知",
        )
        self.assertEqual(
            processor._single_sheet_filename_title("JS-13", "楼梯、电梯平面放大图一 变更-第3版770KB.pdf"),
            "楼梯、电梯平面放大图一",
        )
        self.assertEqual(
            processor._single_sheet_filename_title("JS-01", "规划总平面图 变更-第2版1382KB.pdf"), "规划总平面图",
        )
        self.assertEqual(processor._single_sheet_filename_title("", "修改通知.pdf"), "")

    def test_composite_sheet_keeps_fire_panel_and_axes(self):
        title = "四层给排水消防平面图屋顶层排水平面图"
        self.assertTrue(processor._more_complete_sheet_title(title, "屋顶层排水平面图"))
        self.assertTrue(processor._more_complete_sheet_title("C-A立面图A-C立面图1-1剖面图", "1-1剖面图"))
        self.assertFalse(processor._more_complete_sheet_title(title, "三层消防平面图"))
        self.assertEqual(processor._delete_reason(title, "给排水"), "")
        self.assertEqual(processor._sort_prefixed_name(title + ".pdf", "给排水"), "X04_" + title + ".pdf")
        self.assertTrue(processor._more_complete_sheet_title("给排水系统图", "排水系统图", "图面图名OCR"))
        self.assertFalse(processor._more_complete_sheet_title("给排水系统图", "排水系统图", "图签文字"))
        self.assertTrue(processor._more_complete_sheet_title("LT1 平面大样图", "LT1三层平面图", "图面图名OCR"))
        self.assertFalse(processor._more_complete_sheet_title("LT1 平面大样图", "LT10三层平面图", "图面图名OCR"))
        self.assertEqual(processor._discipline_from_code("01-JS-T-00"), "建筑")
        self.assertEqual(processor._discipline_from_code("TS-06"), "暖通")
        groups = {}
        for filename, number in (
            ("一层通风平面图、一层第二排窗通风平面图.pdf", "01"),
            ("二层通风平面图、三层通风平面图.pdf", "02"),
            ("四层通风平面图.pdf", "04"),
        ):
            self.assertEqual(processor._sort_prefixed_name(filename, "暖通", groups), f"Q{number}_{filename}")
        self.assertEqual(processor._sort_prefixed_name("四层消火栓线路平面图.pdf", "电气"), "B04_四层消火栓线路平面图.pdf")

    def test_administrative_pdf_is_excluded_before_any_split(self):
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            processor.ensure_user_workspace(root)
            paths = processor.drawing_paths(root)
            for name in ("附件2.消防设计文件审查合格意见书.pdf", "建设工程消防设计概况表.pdf"):
                (paths["inbox"] / name).write_bytes(b"administrative document")
            with patch.object(processor, "_split_pdf_pages") as split:
                result = processor.process_pending_batch(root, read_titleblocks=True, require_review_free=True)
            split.assert_not_called()
            self.assertEqual((result.organized_count, result.removed_count, result.review_count), (0, 2, 0))

    def test_name_review_blocks_delivery_without_removing_source(self):
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            processor.ensure_user_workspace(root)
            paths = processor.drawing_paths(root)
            src = paths["inbox"] / "图纸.zip"
            with zipfile.ZipFile(src, "w") as archive:
                archive.writestr("建筑/001.pdf", b"scan")
            with patch.object(processor, "_split_pdf_pages", return_value=[]), patch.object(
                processor, "_read_pdf_titleblock", return_value={}
            ), self.assertRaisesRegex(ValueError, "1 份图纸尚未通过核对"):
                processor.process_pending_batch(root, read_titleblocks=True, require_review_free=True)
            self.assertTrue(src.is_file())
            self.assertFalse(list(paths["output"].glob("*.zip")))

    def test_listed_floors_sort_with_single_floors_of_the_same_plan_type(self):
        groups = {}
        cases = (
            ("首层给排水平面图", "Q01"),
            ("二层给排水平面图", "Q02"),
            ("三、四层给排水平面图", "Q03"),
            ("五、六、七层给排水平面图", "Q05"),
            ("10,11,12层给排水平面图", "Q10"),
            ("屋面层给排水平面图 第1版291KB", "Q98"),
            ("天面层给排水平面图", "Q98"),
            ("屋顶层给排水平面图", "Q98"),
            ("三、四层给水布置图", "R03"),
        )
        for title, prefix in cases:
            with self.subTest(title=title):
                self.assertEqual(
                    processor._sort_prefixed_name(f"{title}.pdf", "给排水", groups),
                    f"{prefix}_{title}.pdf",
                )

    def test_page_heading_prefers_clear_title_and_rejects_competing_views(self):
        def line(text, size, y=0.8):
            return {"text": text, "height": size, "y": y, "x": 0.3, "width": 0.4}

        heading = line("建筑施工图设计总说明（二）", 0.08)
        note = line("详见首层平面图", 0.03)
        self.assertEqual(processor._drawing_heading([heading, note], top=True), "建筑施工图设计总说明(二)")
        views = [line("首层平面图", 0.05), line("二层平面图", 0.05)]
        self.assertEqual(processor._drawing_heading(views, top=False), "")
        self.assertEqual(processor._drawing_heading([line("-层应急照明平面图", 0.08)], top=False), "")
        self.assertEqual(processor._drawing_heading([line(",四层应急照明平面图", 0.08)], top=False), "")

    def test_directory_header_is_not_a_drawing_named_in_a_row(self):
        def line(text, x, y):
            return {"text": text, "x": x, "y": y, "width": 0.14, "height": 0.025}

        directory = [
            line("图 纸 目 录", 0.17, 0.85), line("图纸目录", 0.63, 0.85),
            line("1-7轴立面图", 0.33, 0.69),
        ]
        self.assertTrue(processor._has_directory_layout(directory))
        self.assertFalse(processor._has_directory_layout(directory[1:]))
        self.assertFalse(processor._has_directory_layout([
            line("电气设计说明", 0.2, 0.88), line("详见图纸目录", 0.19, 0.80),
        ]))
        scanned_directory = [
            line("工程名称", 0.08, 0.54), line("工程名称", 0.8, 0.55),
            line("设计阶段", 0.08, 0.43), line("设计阶段", 0.8, 0.42),
            line("A2", 0.3, 0.12),
        ]
        self.assertTrue(processor._has_directory_layout(scanned_directory))
        self.assertFalse(processor._has_directory_layout(scanned_directory[1:]))

    def test_entire_page_layout_precedes_crop_model(self):
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as directory:
            page = Path(directory) / "1.pdf"

            def reader_command(args, **kwargs):
                if len(args) == 4:
                    Path(args[3]).touch()
                return subprocess.CompletedProcess(args, 0, b"[]")

            def vision(image):
                self.assertTrue(image.name.endswith(".整页.png"))
                return {"page_type": "cover"}

            with patch.object(processor.subprocess, "run", side_effect=reader_command):
                record = processor._read_pdf_titleblock(page, vision)
            self.assertEqual(record, {"title": "封面", "method": "整页版式识别", "discard": "封面"})
            self.assertFalse(list(page.parent.iterdir()))

    def test_titleblocks_drive_buildings_filenames_and_deletion(self):
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            processor.ensure_user_workspace(root)
            paths = processor.drawing_paths(root)
            source = paths["inbox"] / "项目图纸.zip"
            records = {
                "生活给排水平面图.pdf": {"title": "首层消防给水平面图", "building": "一号楼", "discipline": "给排水"},
                "001.pdf": {"title": "首层给排水平面图", "building": "一号楼", "discipline": "给排水"},
                "002.pdf": {"title": "首层给排水平面图", "building": "二号楼", "discipline": "给排水"},
                "003.pdf": {"title": "生活给排水系统图", "building": "二号楼", "discipline": "给排水"},
                "生活给排水系统图.pdf": {},
                "004.pdf": {"title": "首层配电平面图", "building": "一号楼", "discipline": "电气", "method": "图面图名OCR"},
                "005.pdf": {"title": "首层应急照明平面图", "building": "一号楼", "discipline": "电气", "method": "图面上方标题OCR"},
                "006.pdf": {"title": "卫生间大样图", "building": "一号楼", "discipline": "建筑", "method": "图面图名OCR"},
            }
            with zipfile.ZipFile(source, "w") as output:
                for name in records:
                    output.writestr("错误包装/给排水/" + name, b"drawing")
            with patch.object(processor, "_split_pdf_pages", return_value=[]), patch.object(
                processor, "_read_pdf_titleblock", side_effect=lambda path, reader: records[path.name]
            ):
                result = processor.process_pending_batch(root, read_titleblocks=True)
            with result.manifest_csv.open(encoding="utf-8-sig") as manifest:
                rows = {row["原始文件名"]: row for row in csv.DictReader(manifest)}
            self.assertEqual(result.removed_count, 4)
            self.assertIn("配电平面图", rows["004.pdf"]["剔除关键词或待复核原因"])
            self.assertEqual(rows["005.pdf"]["状态"], "已整理")
            self.assertEqual(rows["006.pdf"]["剔除关键词或待复核原因"], "卫生")
            self.assertTrue(rows["生活给排水平面图.pdf"]["输出相对路径"].startswith("一号楼/给排水/"))
            self.assertEqual(rows["生活给排水平面图.pdf"]["图签图名"], "首层消防给水平面图")
            self.assertTrue(rows["002.pdf"]["输出相对路径"].startswith("二号楼/给排水/"))
            self.assertEqual(rows["生活给排水系统图.pdf"]["输出文件名"], "生活给排水系统图.pdf")
            self.assertNotEqual(rows["生活给排水系统图.pdf"]["状态"], "已整理")

    def test_labeled_text_only_and_conflicting_titles(self):
        fields = processor._titleblock_fields([
            {"text": "工程名称：某厂区", "x": 0, "y": 0, "width": 1, "height": 1},
            {"text": "图 名：二层消防给水平面图 图 号：S-02", "x": 0, "y": 0, "width": 1, "height": 1},
        ])
        self.assertEqual(fields, {"title": "二层消防给水平面图", "code": "S-02"})

    def test_split_pages_use_each_title_and_keep_source_page_number(self):
        from unittest.mock import patch

        def split(path, destination):
            if path.name == "损坏.pdf":
                raise ValueError("无法拆分")
            destination.mkdir(parents=True)
            pages = [destination / f"{number}.pdf" for number in (1, 2)]
            for page in pages:
                page.write_bytes(page.name.encode())
            return pages

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            processor.ensure_user_workspace(root)
            paths = processor.drawing_paths(root)
            # A bundle's filename must not discard its other pages before reading them.
            (paths["inbox"] / "目录.pdf").write_bytes(b"bundle")
            (paths["inbox"] / "损坏.pdf").write_bytes(b"original")
            with patch.object(processor, "_split_pdf_pages", side_effect=split), patch.object(
                processor, "_read_pdf_titleblock",
                side_effect=[{"title": "首层平面图", "discipline": "建筑"}, {}],
            ):
                result = processor.process_pending_batch(root, read_titleblocks=True)
            with result.manifest_csv.open(encoding="utf-8-sig") as manifest:
                rows = list(csv.DictReader(manifest))
            with zipfile.ZipFile(result.output_zip) as output:
                self.assertEqual(len(output.namelist()), 3)
                self.assertEqual(output.read("建筑/J01_首层平面图.pdf"), b"1.pdf")
                self.assertTrue(any(name.endswith("/目录_第002页.pdf") for name in output.namelist()))
                preserved = next(name for name in output.namelist() if name.endswith("/损坏.pdf"))
                self.assertEqual(output.read(preserved), b"original")
            pages = [row for row in rows if row["原始文件名"] == "目录.pdf"]
            self.assertEqual([row["原PDF页码"] for row in pages], ["1", "2"])
            self.assertEqual(next(row["状态"] for row in rows if row["原始文件名"] == "损坏.pdf"), "待复核PDF拆分")

    def test_title_conflict_keeps_valid_local_ocr_when_vision_unavailable(self):
        local = {"title": "首层消防给水平面图", "method": "本地OCR"}
        resolved = processor._resolve_pdf_fields(
            Path("生活给排水平面图.pdf"),
            local,
            filename_title="生活给排水平面图",
            filename_code="",
            source_discipline="给排水",
            source_building="",
            page_number=0,
            read_vision=lambda path, fields: {},
        )
        self.assertEqual(resolved.get("title"), "首层消防给水平面图")
        self.assertEqual(resolved.get("method"), "本地OCR")

    def test_flash_can_correct_a_faint_sideways_title(self):
        title = "-1F插座平面图（左上）"

        def read_vision(path, fields):
            self.assertIn("title", fields)
            return {"title": {"value": title, "evidence": title}}

        result = processor._resolve_pdf_fields(
            Path("14.pdf"), {"title": "-1F編摩平面图（左上）", "method": processor._SIDEWAYS_FOCUS_METHOD},
            filename_title="", filename_code="", source_discipline="电气", source_building="",
            page_number=14, read_vision=read_vision,
        )
        self.assertEqual(result["title"], title)
        self.assertEqual(result["method"], processor._FLASH_METHOD)

    def test_floor_code_handles_space_separated_arabic_and_chinese_floors(self):
        self.assertEqual(processor._floor_code("3 5层平面图"), "03")
        self.assertEqual(processor._floor_code("三 五层平面布置图"), "03")
        self.assertEqual(processor._floor_code("10 12层平面图"), "10")
        self.assertEqual(processor._floor_code("车间1 3层平面图"), "03")
        self.assertEqual(processor._floor_code("19 2层平面图"), "02")

    def test_shared_subproject_numbers_are_removed_before_naming_and_grouping(self):
        self.assertEqual(processor._titleblock_building("教师公寓-2、-3"), "教师公寓")
        self.assertEqual(processor._titleblock_building("－3"), "")
        self.assertEqual(processor._strip_confirmed_building(
            "教师公寓-2、教师公寓-3、三~十二层平面图", "教师公寓",
        ), "三~十二层平面图")
        self.assertEqual(processor._strip_confirmed_building("公寓A区二至五层平面图", "公寓"), "A区二至五层平面图")

    def test_numbered_single_sheet_keeps_complete_floor_when_ocr_or_flash_disagrees(self):
        expected = "三至十二层火灾自动报警平面图"
        wrong = "教师公寓-2、-3 二层火灾自动报警平面图"

        def read_vision(path, fields):
            self.assertIn("title", fields)
            return {"title": {"value": "十二层火灾自动报警平面图", "evidence": "十二层火灾自动报警平面图"}}

        result = processor._resolve_pdf_fields(
            Path("sheet.pdf"), {"title": wrong, "method": processor._FLASH_METHOD},
            filename_title=expected, filename_code="DX-GN-03", source_discipline="电气",
            source_building="教师公寓", page_number=0, read_vision=read_vision,
        )
        self.assertEqual(result["title"], expected)
        self.assertEqual(result["method"], processor._FILENAME_METHOD)
        self.assertTrue(processor._single_sheet_plan_floor_conflict(expected, "三至五层火灾自动报警平面图", "DX-GN-03"))
        self.assertFalse(processor._single_sheet_plan_floor_conflict(expected, "三至十二层局部火灾自动报警平面图", "DX-GN-03"))

    def test_processing_dir_cleaned_on_exception_and_no_empty_zip(self):
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            processor.ensure_user_workspace(root)
            paths = processor.drawing_paths(root)
            (paths["inbox"] / "建设工程消防设计概况表.pdf").write_bytes(b"admin")
            result = processor.process_pending_batch(root, read_titleblocks=True, automatic=True)
            self.assertEqual(result.organized_count, 0)
            self.assertEqual(result.output_zips, ())
            self.assertFalse(list(paths["output"].glob("*.zip")))
            self.assertEqual(list(paths["processing"].iterdir()), [])

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            processor.ensure_user_workspace(root)
            paths = processor.drawing_paths(root)
            with zipfile.ZipFile(paths["inbox"] / "项目.zip", "w") as archive:
                archive.writestr("建筑/首层平面图.pdf", b"pdf")
            with patch.object(processor, "_split_pdf_pages", side_effect=RuntimeError("boom")):
                with self.assertRaisesRegex(RuntimeError, "boom"):
                    processor.process_pending_batch(root, read_titleblocks=True, automatic=True)
            self.assertEqual(list(paths["processing"].iterdir()), [])

    def test_shared_titleblock_uses_the_explicit_source_building(self):
        for label in ("学生宿舍B3、B4、B5", "广州软件学院江门校区学生宿舍B5", "学生宿舎 B5"):
            with self.subTest(label=label):
                self.assertEqual(processor._building_from_titleblock_and_source(label, "学生宿舍B5"), "学生宿舍B5")
        self.assertEqual(processor._building_from_titleblock_and_source("学生宿舍B4", "学生宿舍B5"), "学生宿舍B4")

    def test_numbered_source_titles_preserve_elevation_axes_and_notice_identity(self):
        for source, code, recognized, method, expected in (
            ("B5-12+B5-1+立面图", "JB5-L-02", "B5-1~B5-7立面图", processor._FLASH_METHOD, "B5-12至B5-1立面图"),
            ("学生公寓B5变更通知1", "G-N-001", "N-P-1首层通风平面图", "图面图名OCR", "设计变更通知单1"),
        ):
            with self.subTest(code=code):
                result = processor._resolve_pdf_fields(
                    Path("sheet.pdf"), {"title": recognized, "method": method},
                    filename_title=processor._filename_drawing_title("sheet.pdf", f"{source}.pdf"),
                    filename_code=code, source_discipline="暖通", source_building="学生宿舍B5",
                    page_number=0, read_vision=lambda path, fields: {"title": {"value": recognized, "evidence": recognized}},
                )
                self.assertEqual(result["title"], expected)
        self.assertTrue(processor._pdf_prescreen_reason("通风图纸目录 变更-第4版487KB.pdf"))
        self.assertFalse(processor._pdf_prescreen_reason("通风防排烟设计和施工说明A.pdf"))

    def test_preflight_blocks_traversal_and_oversized_external_archive(self):
        from unittest.mock import patch

        with patch.object(processor, "_external_archive_entries", return_value=[("../evil.pdf", 10, False)]):
            with self.assertRaisesRegex(RuntimeError, "不安全路径"):
                processor._preflight_external_archive(Path("bad.7z"), {"files": 0, "bytes": 0})
        with patch.object(
            processor, "_external_archive_entries",
            return_value=[("big.pdf", processor.MAX_EXPANDED_BYTES + 1, False)],
        ):
            with self.assertRaisesRegex(RuntimeError, "100GB"):
                processor._preflight_external_archive(Path("bomb.7z"), {"files": 0, "bytes": 0})

    def test_encrypted_7z_fails_fast_without_hanging(self):
        seven_zip = shutil.which("7zz") or shutil.which("7z")
        if not seven_zip:
            self.skipTest("7zz not available")
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            sample = folder / "a.pdf"
            sample.write_bytes(b"%PDF-1.4\n")
            encrypted = folder / "secret.7z"
            subprocess.run(
                [seven_zip, "a", "-psecret123", "-mhe=on", str(encrypted), str(sample)],
                stdin=subprocess.DEVNULL, capture_output=True, check=True, timeout=15,
            )
            with self.assertRaises(RuntimeError):
                processor._extract_external_archive(encrypted, folder / "out")

    def test_vision_pipe_landscape_prefers_corner_and_title_first(self):
        import io
        from unittest.mock import patch
        import drawing_vision

        sent_rounds = []

        def fake_run(args, **kwargs):
            # Simulate landscape: write all except vision-notice and vision-right.
            idx = 3
            while idx + 1 < len(args):
                mode, out = args[idx], Path(args[idx + 1])
                idx += 2
                if mode not in {"vision-notice", "vision-right"}:
                    out.write_bytes(b"\x89PNG\r\n\x1a\n" + mode.encode())
            return subprocess.CompletedProcess(args, 0, b"", b"")

        def fake_print(line, flush=False):
            payload = json.loads(line)
            sent_rounds.append([base64.b64decode(img)[8:].decode() for img in payload["images"]])

        import base64
        pipe = drawing_vision.VisionPipe()
        replies = io.StringIO('{"fields":{}}\n{"fields":{"title":{"value":"一层平面图","evidence":"一层平面图"}}}\n')
        with patch.object(drawing_vision.subprocess, "run", side_effect=fake_run), \
             patch("builtins.print", side_effect=fake_print), \
             patch.object(drawing_vision.sys, "stdin", replies):
            result = pipe(Path("sheet.pdf"), ["title"])
        self.assertEqual(sent_rounds, [["vision-corner", "vision-title"], ["vision-column", "vision-heading"]])
        self.assertIn("title", result)

    def test_low_confidence_or_fire_dropping_ocr_does_not_delete_fire_drawing_on_vision_failure(self):
        from unittest.mock import patch

        for method in ("图面图名OCR", "本地OCR"):
            with self.subTest(method=method), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                processor.ensure_user_workspace(root)
                paths = processor.drawing_paths(root)
                with zipfile.ZipFile(paths["inbox"] / "给排水.zip", "w") as archive:
                    archive.writestr("给排水/首层消防给水平面图.pdf", b"p1")
                    archive.writestr("给排水/二层消防给水平面图.pdf", b"p2")
                    archive.writestr("给排水/首层平面图.pdf", b"p3")

                ocr_map = {
                    "首层消防给水平面图.pdf": {"title": "首层给水平面图", "method": method},
                    "二层消防给水平面图.pdf": {"title": "二层消防给水平面图", "method": "图签裁切OCR"},
                    "首层平面图.pdf": {"title": "卫生间大样图", "method": "本地OCR"},
                }
                with patch.object(processor, "_split_pdf_pages", return_value=[]), patch.object(
                    processor, "_read_pdf_titleblock", side_effect=lambda p: ocr_map[p.name]
                ):
                    result = processor.process_pending_batch(
                        root, read_titleblocks=True, automatic=True, read_vision=lambda p, f: {},
                    )
                self.assertEqual(result.removed_count, 0)
                self.assertEqual(result.organized_count, 3)
                with zipfile.ZipFile(result.output_zip) as archive:
                    names = archive.namelist()
                self.assertTrue(any("首层消防给水平面图" in n for n in names), names)

    def test_bsdtar_only_enforces_budget_before_extracting_to_disk(self):
        from unittest.mock import patch

        seven_zip = shutil.which("7zz") or shutil.which("7z")
        bsdtar = shutil.which("bsdtar")
        if not seven_zip or not bsdtar:
            self.skipTest("7zz and bsdtar required")
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            sample = folder / "sample.pdf"
            sample.write_bytes(b"%PDF-1.4\n" + b"0" * 512)
            archive = folder / "tiny.7z"
            subprocess.run(
                [seven_zip, "a", str(archive), str(sample)],
                stdin=subprocess.DEVNULL, capture_output=True, check=True, timeout=15,
            )
            dest = folder / "out"
            real_which = shutil.which

            def bsdtar_only(cmd):
                return real_which(cmd) if cmd == "bsdtar" else None

            with patch.object(processor.shutil, "which", side_effect=bsdtar_only), \
                 patch.object(processor, "MAX_EXPANDED_BYTES", 1):
                with self.assertRaisesRegex(RuntimeError, "100GB"):
                    processor._extract_archive_tree(archive, dest)
            self.assertFalse(dest.exists() and any(dest.rglob("*")))

        with patch.object(processor, "_external_archive_entries", return_value=None):
            with self.assertRaisesRegex(RuntimeError, "无法在解压前读取压缩包目录"):
                processor._preflight_external_archive(Path("unreadable.7z"), {"files": 0, "bytes": 0})

    def test_source_preview_does_not_cache_corrupt_7z_output(self):
        from unittest.mock import patch
        import workbench

        with tempfile.TemporaryDirectory() as directory:
            job = Path(directory)
            inbox = job / "03_drawings" / "inbox"
            inbox.mkdir(parents=True)
            (inbox / "bad.7z").write_bytes(b"corrupt")
            (job / "job.json").write_text(json.dumps({
                "reviewRows": [{"原始压缩包": "bad.7z", "原始文件名": "a.pdf", "原始路径": "a.pdf"}],
            }), encoding="utf-8")

            def fake_7z(args, **kwargs):
                out_arg = next(a for a in args if a.startswith("-o"))
                Path(out_arg[2:], "a.pdf").write_bytes(b"corrupt partial bytes")
                return subprocess.CompletedProcess(args, 2, b"", b"CRC Failed")

            with patch.object(workbench.shutil, "which", return_value="/opt/homebrew/bin/7zz"), \
                 patch.object(processor, "_external_archive_entries", return_value=[("a.pdf", 43, False)]), \
                 patch.object(workbench.subprocess, "run", side_effect=fake_7z), \
                 patch.object(processor, "_extract_archive_tree", side_effect=RuntimeError("CRC Failed")):
                with self.assertRaisesRegex(RuntimeError, "CRC Failed"):
                    workbench.source_preview(job, 0)
            self.assertFalse(any((job / "review").rglob("a.pdf")))

    def test_source_preview_enforces_budget_before_extracting_7z_and_zip(self):
        from unittest.mock import patch
        import workbench

        seven_zip = shutil.which("7zz") or shutil.which("7z")
        if not seven_zip:
            self.skipTest("7zz required")
        with tempfile.TemporaryDirectory() as directory:
            job = Path(directory)
            inbox = job / "03_drawings" / "inbox"
            inbox.mkdir(parents=True)
            pdf_src = job / "a.pdf"
            pdf_src.write_bytes(b"%PDF-1.4\n" + b"x" * 34)  # 43 bytes
            archive_7z = inbox / "ok.7z"
            subprocess.run(
                [seven_zip, "a", str(archive_7z), "a.pdf"],
                cwd=job, stdin=subprocess.DEVNULL, capture_output=True, check=True, timeout=15,
            )
            archive_zip = inbox / "ok.zip"
            with zipfile.ZipFile(archive_zip, "w") as zf:
                zf.write(pdf_src, "a.pdf")
            (job / "job.json").write_text(json.dumps({
                "reviewRows": [
                    {"原始压缩包": "ok.7z", "原始文件名": "a.pdf", "原始路径": "a.pdf"},
                    {"原始压缩包": "ok.zip", "原始文件名": "a.pdf", "原始路径": "a.pdf"},
                ],
            }), encoding="utf-8")

            with patch.object(processor, "MAX_EXPANDED_BYTES", 1):
                with self.assertRaisesRegex(RuntimeError, "100GB"):
                    workbench.source_preview(job, 0)
                with self.assertRaisesRegex(RuntimeError, "100GB"):
                    workbench.source_preview(job, 1)
            self.assertFalse(any((job / "review").rglob("a.pdf")))

    def test_flash_dropping_fire_word_and_stale_v1_cache_do_not_delete_fire_drawing(self):
        import hashlib
        import sqlite3
        from unittest.mock import patch
        import drawing_vision

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            processor.ensure_user_workspace(root)
            paths = processor.drawing_paths(root)
            p1_bytes = b"fire-floor-1"
            with zipfile.ZipFile(paths["inbox"] / "给排水.zip", "w") as archive:
                archive.writestr("给排水/首层消防给水平面图.pdf", p1_bytes)
                archive.writestr("给排水/二层消防给水平面图.pdf", b"fire-floor-2")

            cache_db = root / "cache.sqlite3"
            digest1 = hashlib.sha256(p1_bytes).hexdigest()
            with drawing_vision.DrawingFieldCache(cache_db) as cache:
                self.assertEqual(cache.revision, 3)
                # Inject stale v1 cache entry that dropped "消防"
                cache.connection.execute(
                    "INSERT INTO pdf_fields VALUES (?, ?, ?, ?)",
                    (digest1, 0, 1, json.dumps({"title": "首层给水平面图", "method": "DeepSeek Flash 图签"}, ensure_ascii=False)),
                )
                self.assertEqual(cache.get(digest1, 0), {})

                def fake_vision(path, fields):
                    if path.name == "首层消防给水平面图.pdf":
                        return {"title": {"value": "首层给水平面图", "evidence": "首层给水平面图"}}
                    return {}

                ocr_map = {
                    "首层消防给水平面图.pdf": {"title": "首层给水平面图", "method": "图签裁切OCR"},
                    "二层消防给水平面图.pdf": {"title": "二层消防给水平面图", "method": "图签裁切OCR"},
                }
                with patch.object(processor, "_split_pdf_pages", return_value=[]), patch.object(
                    processor, "_read_pdf_titleblock", side_effect=lambda p: ocr_map[p.name]
                ):
                    result = processor.process_pending_batch(
                        root, read_titleblocks=True, automatic=True,
                        read_vision=fake_vision, drawing_cache=cache,
                    )
                self.assertEqual(result.removed_count, 0)
                self.assertEqual(result.organized_count, 2)
                with zipfile.ZipFile(result.output_zip) as out_zip:
                    self.assertTrue(any("首层消防给水平面图" in n for n in out_zip.namelist()), out_zip.namelist())

        # Also test deletion-point defense-in-depth even if a rev-2 cache already has the dropped-fire Flash title
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            processor.ensure_user_workspace(root)
            paths = processor.drawing_paths(root)
            p1_bytes = b"fire-floor-1-v2"
            with zipfile.ZipFile(paths["inbox"] / "给排水.zip", "w") as archive:
                archive.writestr("给排水/首层消防给水平面图.pdf", p1_bytes)
                archive.writestr("给排水/二层消防给水平面图.pdf", b"fire-floor-2-v2")
            cache_db = root / "cache2.sqlite3"
            digest1 = hashlib.sha256(p1_bytes).hexdigest()
            with drawing_vision.DrawingFieldCache(cache_db) as cache:
                cache.put(digest1, 0, {"title": "首层给水平面图", "method": "DeepSeek Flash 图签"})
                with patch.object(processor, "_split_pdf_pages", return_value=[]), patch.object(
                    processor, "_read_pdf_titleblock",
                    return_value={"title": "二层消防给水平面图", "method": "图签裁切OCR"},
                ):
                    result = processor.process_pending_batch(
                        root, read_titleblocks=True, automatic=True, drawing_cache=cache,
                    )
                self.assertEqual(result.removed_count, 0)
                self.assertEqual(result.organized_count, 2)

    def test_vision_pipe_continues_for_missing_building_after_title_found(self):
        import io
        from unittest.mock import patch
        import drawing_vision

        sent_fields = []

        def fake_run(args, **kwargs):
            idx = 3
            while idx + 1 < len(args):
                mode, out = args[idx], Path(args[idx + 1])
                idx += 2
                if mode not in {"vision-notice", "vision-right"}:
                    out.write_bytes(b"\x89PNG\r\n\x1a\n" + mode.encode())
            return subprocess.CompletedProcess(args, 0, b"", b"")

        def fake_print(line, flush=False):
            sent_fields.append(json.loads(line)["fields"])

        pipe = drawing_vision.VisionPipe()
        replies = io.StringIO(
            '{"fields":{"title":{"value":"首层平面图","evidence":"首层平面图"}}}\n'
            '{"fields":{"building":{"value":"2号楼","evidence":"2号楼"}}}\n'
        )
        with patch.object(drawing_vision.subprocess, "run", side_effect=fake_run), \
             patch("builtins.print", side_effect=fake_print), \
             patch.object(drawing_vision.sys, "stdin", replies):
            result = pipe(Path("sheet.pdf"), ["title", "building"])
        self.assertEqual(pipe.requests, 2)
        self.assertEqual(sent_fields, [["title", "building"], ["building"]])
        self.assertEqual(result["title"]["value"], "首层平面图")
        self.assertEqual(result["building"]["value"], "2号楼")

    def test_flash_dropping_emergency_or_smoke_word_does_not_delete_sheet(self):
        import hashlib
        from unittest.mock import patch
        import drawing_vision

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            processor.ensure_user_workspace(root)
            paths = processor.drawing_paths(root)
            e1_bytes = b"em-1"
            with zipfile.ZipFile(paths["inbox"] / "电气.zip", "w") as archive:
                archive.writestr("电气/首层应急照明平面图.pdf", e1_bytes)
                archive.writestr("电气/二层应急照明平面图.pdf", b"em-2")
            with zipfile.ZipFile(paths["inbox"] / "暖通.zip", "w") as archive:
                archive.writestr("暖通/首层防排烟平面图.pdf", b"h1")
                archive.writestr("暖通/二层防排烟平面图.pdf", b"h2")

            def fake_vision(path, fields):
                if path.name == "首层应急照明平面图.pdf":
                    return {"title": {"value": "首层照明平面图", "evidence": "首层照明平面图"}}
                if path.name == "首层防排烟平面图.pdf":
                    return {"title": {"value": "首层通风平面图", "evidence": "首层通风平面图"}}
                return {}

            ocr_map = {
                "首层应急照明平面图.pdf": {"title": "首层照明平面图", "method": "图签裁切OCR"},
                "二层应急照明平面图.pdf": {"title": "二层应急照明平面图", "method": "图签裁切OCR"},
                "首层防排烟平面图.pdf": {"title": "首层通风平面图", "method": "图签裁切OCR"},
                "二层防排烟平面图.pdf": {"title": "二层防排烟平面图", "method": "图签裁切OCR"},
            }
            with patch.object(processor, "_split_pdf_pages", return_value=[]), patch.object(
                processor, "_read_pdf_titleblock", side_effect=lambda p: ocr_map[p.name]
            ):
                result = processor.process_pending_batch(
                    root, read_titleblocks=True, automatic=True, read_vision=fake_vision,
                )
            self.assertEqual(result.removed_count, 0)
            self.assertEqual(result.organized_count, 4)
            with zipfile.ZipFile(result.output_zip) as out_zip:
                names = out_zip.namelist()
            self.assertTrue(any("首层应急照明平面图" in n for n in names), names)
            self.assertTrue(any("首层防排烟平面图" in n for n in names), names)

            # Even if cache already has a dropped-"应急" Flash title, final deletion guard preserves it
            cache_db = root / "cache.sqlite3"
            digest = hashlib.sha256(e1_bytes).hexdigest()
            with drawing_vision.DrawingFieldCache(cache_db) as cache:
                cache.put(digest, 0, {"title": "首层照明平面图", "method": "DeepSeek Flash 图签"})
                root2 = Path(directory) / "run2"
                processor.ensure_user_workspace(root2)
                paths2 = processor.drawing_paths(root2)
                with zipfile.ZipFile(paths2["inbox"] / "电气.zip", "w") as archive:
                    archive.writestr("电气/首层应急照明平面图.pdf", e1_bytes)
                    archive.writestr("电气/二层应急照明平面图.pdf", b"em-2")
                with patch.object(processor, "_split_pdf_pages", return_value=[]), patch.object(
                    processor, "_read_pdf_titleblock",
                    return_value={"title": "二层应急照明平面图", "method": "图签裁切OCR"},
                ):
                    result2 = processor.process_pending_batch(
                        root2, read_titleblocks=True, automatic=True, drawing_cache=cache,
                    )
                self.assertEqual(result2.removed_count, 0)
                self.assertEqual(result2.organized_count, 2)

    def test_source_preview_7z_exact_dotfile_and_literal_wildcard_extraction(self):
        from unittest.mock import patch
        import workbench

        seven_zip = shutil.which("7zz") or shutil.which("7z")
        if not seven_zip:
            self.skipTest("7zz required")
        with tempfile.TemporaryDirectory() as directory:
            job = Path(directory)
            inbox = job / "03_drawings" / "inbox"
            inbox.mkdir(parents=True)
            stage = job / "src"
            stage.mkdir()
            (stage / ".plan.pdf").write_bytes(b"%PDF-HIDDEN")
            (stage / "plan.pdf").write_bytes(b"%PDF-VISIBLE")
            (stage / "a?.pdf").write_bytes(b"%PDF-Q")
            (stage / "a1.pdf").write_bytes(b"X" * 500)
            arc = inbox / "edge.7z"
            subprocess.run(
                [seven_zip, "a", "-spd", "--", str(arc), ".plan.pdf", "plan.pdf", "a?.pdf", "a1.pdf"],
                cwd=stage, stdin=subprocess.DEVNULL, capture_output=True, check=True, timeout=15,
            )
            (job / "job.json").write_text(json.dumps({
                "reviewRows": [
                    {"原始压缩包": "edge.7z", "原始文件名": "plan.pdf", "原始路径": "plan.pdf"},
                    {"原始压缩包": "edge.7z", "原始文件名": "a?.pdf", "原始路径": "a?.pdf"},
                ],
            }), encoding="utf-8")

            preview_plan = workbench.source_preview(job, 0)
            self.assertEqual(preview_plan.read_bytes(), b"%PDF-VISIBLE")

            with patch.object(processor, "MAX_EXPANDED_BYTES", 50):
                preview_q = workbench.source_preview(job, 1)
            self.assertEqual(preview_q.read_bytes(), b"%PDF-Q")
            self.assertFalse(any(p.name == "a1.pdf" for p in (job / "review").rglob("*")))

    def test_source_preview_ignores_legacy_unversioned_cached_preview(self):
        import workbench

        seven_zip = shutil.which("7zz") or shutil.which("7z")
        if not seven_zip:
            self.skipTest("7zz required")
        with tempfile.TemporaryDirectory() as directory:
            job = Path(directory)
            inbox = job / "03_drawings" / "inbox"
            inbox.mkdir(parents=True)
            stage = job / "src"
            stage.mkdir()
            (stage / ".plan.pdf").write_bytes(b"%PDF-HIDDEN")
            (stage / "plan.pdf").write_bytes(b"%PDF-VISIBLE")
            arc = inbox / "edge.7z"
            subprocess.run(
                [seven_zip, "a", "-spd", "--", str(arc), ".plan.pdf", "plan.pdf"],
                cwd=stage, stdin=subprocess.DEVNULL, capture_output=True, check=True, timeout=15,
            )
            legacy_dir = job / "review" / "01"
            legacy_dir.mkdir(parents=True)
            legacy_file = legacy_dir / "plan.pdf"
            legacy_file.write_bytes(b"%PDF-HIDDEN")
            (job / "job.json").write_text(json.dumps({
                "reviewRows": [
                    {"原始压缩包": "edge.7z", "原始文件名": "plan.pdf", "原始路径": "plan.pdf"},
                ],
            }), encoding="utf-8")

            preview = workbench.source_preview(job, 0)
            self.assertEqual(preview.read_bytes(), b"%PDF-VISIBLE")
            self.assertIn("v2", preview.parts)
            self.assertFalse(legacy_file.exists())

    def test_generic_filename_does_not_block_confirmed_group_deletion(self):
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            processor.ensure_user_workspace(root)
            paths = processor.drawing_paths(root)
            with zipfile.ZipFile(paths["inbox"] / "电气.zip", "w") as archive:
                archive.writestr("电气/首层平面图.pdf", b"normal-lighting")
                archive.writestr("电气/二层应急照明平面图.pdf", b"emergency")

            ocr_map = {
                "首层平面图.pdf": {"title": "首层照明平面图", "method": "图签裁切OCR"},
                "二层应急照明平面图.pdf": {"title": "二层应急照明平面图", "method": "图签裁切OCR"},
            }

            def fake_vision(path, fields):
                if path.name == "首层平面图.pdf":
                    return {"title": {"value": "首层照明平面图", "evidence": "首层照明平面图"}}
                return {}

            with patch.object(processor, "_split_pdf_pages", return_value=[]), patch.object(
                processor, "_read_pdf_titleblock", side_effect=lambda p: ocr_map[p.name]
            ):
                result = processor.process_pending_batch(
                    root, read_titleblocks=True, automatic=True, read_vision=fake_vision,
                )
            self.assertEqual(result.removed_count, 1)
            self.assertEqual(result.organized_count, 1)
            with zipfile.ZipFile(result.output_zip) as out_zip:
                self.assertEqual(out_zip.namelist(), ["电气/Y02_二层应急照明平面图.pdf"])

    def test_vision_pipe_continues_after_invalid_evidence_and_tracks_partial_failures(self):
        import base64
        import io
        from unittest.mock import patch
        import drawing_vision

        def fake_run(args, **kwargs):
            idx = 3
            while idx + 1 < len(args):
                mode, out = args[idx], Path(args[idx + 1])
                idx += 2
                if mode not in {"vision-notice", "vision-right"}:
                    out.write_bytes(b"\x89PNG\r\n\x1a\n" + mode.encode())
            return subprocess.CompletedProcess(args, 0, b"", b"")

        # Round 1 returns mismatched evidence -> must continue to Round 2!
        pipe = drawing_vision.VisionPipe()
        replies = io.StringIO(
            '{"fields":{"title":{"value":"错图名","evidence":"完全无关文字"}}}\n'
            '{"fields":{"title":{"value":"首层平面图","evidence":"首层平面图"}}}\n'
        )
        with patch.object(drawing_vision.subprocess, "run", side_effect=fake_run), \
             patch("builtins.print"), \
             patch.object(drawing_vision.sys, "stdin", replies):
            result = pipe(Path("sheet.pdf"), ["title"])
        self.assertEqual(pipe.requests, 2)
        self.assertEqual(result["title"]["value"], "首层平面图")
        self.assertFalse(pipe.last_call_failed)

        # Partial transient failure (below circuit breaker) must still be recorded!
        pipe2 = drawing_vision.VisionPipe()
        replies2 = io.StringIO(
            '{"fields":{},"failed":true,"reason":"HTTP 503"}\n'
            '{"fields":{},"failed":true,"reason":"HTTP 503"}\n'
        )
        with patch.object(drawing_vision.subprocess, "run", side_effect=fake_run), \
             patch("builtins.print"), \
             patch.object(drawing_vision.sys, "stdin", replies2):
            result2 = pipe2(Path("sheet2.pdf"), ["title"])
        self.assertEqual(result2, {})
        self.assertFalse(pipe2.shared_unavailable)
        self.assertEqual(pipe2.failed_pages, 1)
        self.assertEqual(pipe2.failed_requests, 2)
        self.assertEqual(pipe2.last_failure_reason, "HTTP 503")
        self.assertTrue(pipe2.last_call_failed)


if __name__ == "__main__":
    unittest.main()
