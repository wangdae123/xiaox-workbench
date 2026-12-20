import base64
import io
import json
import sys
import tempfile
import unittest
import zipfile
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageDraw

import fast_drawings
import processor
import workbench
from drawing_vision import DrawingFieldCache, VisionPipe
from fast_drawings import FastBatch, VisionUnavailable
from fast_pdf import handle


def answer(title, code="SS-01"):
    fields = {"title": title, "code": code, "discipline": "给排水", "building": "测试楼"}
    return {key: {"value": value, "evidence": value} for key, value in fields.items()}


def context(**kwargs):
    return dict({"source_building": "", "source_discipline": "", "filename_code": "",
                 "filename_title": "", "page_number": 0}, **kwargs)


def replies(*items):
    return io.StringIO("".join(json.dumps({"requestId": key, **reply}) + "\n" for key, reply in items))


class FastDrawingsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cache = self.enterContext(DrawingFieldCache(self.root / "cache.db"))
        self.progress = []
        self.batch = self.enterContext(FastBatch(VisionPipe(), self.cache, self.progress.append))
        self.output = self.enterContext(redirect_stdout(io.StringIO()))

    def page(self, name="scan1", rotation=None, multi=False):
        page = Image.new("RGB", (1200, 800), "white")
        ImageDraw.Draw(page).rectangle((919, 673, 1145, 735), fill="black")
        if rotation is not None:
            page = page.transpose(rotation)
        path = self.root / (name + ".pdf")
        page.save(path, save_all=True, append_images=[page] if multi else [])
        return path

    def test_reversed_replies_and_isolated_cache(self):
        a = self.batch.add(self.page(), "a", {}, context())
        b = self.batch.add(self.page("scan2"), "b", {}, context())
        stream = replies((2, {"fields": answer("二层消防平面图", "SS-02")}),
                         (1, {"fields": answer("首层消防平面图")}))
        with patch.object(sys, "stdin", stream), patch.object(processor, "_read_pdf_titleblock") as ocr:
            self.batch.run()
            ocr.assert_not_called()
        self.assertEqual((a["title"], b["title"]), ("首层消防平面图", "二层消防平面图"))
        self.assertEqual(self.cache.get("a", 0), {})
        self.assertEqual(self.cache.get("a", 0, fast=True)["code"], "SS-01")
        self.assertEqual(self.progress[-1]["completed"], 2)
        requests = list(map(json.loads, self.output.getvalue().splitlines()))
        self.assertEqual([r["requestId"] for r in requests], [1, 2])
        for request in requests:
            self.assertEqual(set(request), {"requestId", "fields", "images"})
            self.assertEqual(len(request["images"]), 2)
            self.assertTrue(all(x.startswith("iVBORw0KGgo") for x in request["images"]))

    def test_unreadable_or_conflicting_fire_title_retried_without_losing_code(self):
        target = self.batch.add(self.page(), "a", {}, context(filename_title="首层消防给水平面图",
                                                            filename_code="SS-01"))
        bad = answer("首层给水平面图")
        good = answer("首层消防给水平面图")
        stream = replies((1, {"fields": bad}), (2, {"fields": good}))
        with patch.object(sys, "stdin", stream):
            self.batch.run()
        self.assertEqual(target["title"], "首层消防给水平面图")
        self.assertEqual(target["code"], "SS-01")
        self.assertEqual(json.loads(self.output.getvalue().splitlines()[1])["fields"], ["title"])
        self.assertEqual(self.batch.stats["reviewed"], 1)

    def test_missing_evidence_uses_local_ocr_after_bounded_retries(self):
        target = self.batch.add(self.page(), "a", {}, context())
        invalid = answer("给水平面图")
        invalid["title"]["evidence"] = "看不清"
        stream = replies(*[(n, {"fields": invalid}) for n in (1, 2, 3)])
        local = dict(title="首层消火栓平面图", method="图签裁切OCR")
        with patch.object(sys, "stdin", stream), patch.object(processor, "_read_pdf_titleblock", return_value=local):
            self.batch.run()
        self.assertEqual(target["title"], local["title"])
        self.assertEqual(self.batch.stats["fallback"], 1)

    def test_possible_group_exclusion_is_checked_against_local_evidence(self):
        target = self.batch.add(self.page(), "a", {}, context(source_discipline="给排水"), grouped=True)
        stream = replies((1, {"fields": answer("首层给水平面图")}))
        local = dict(title="首层消防给水平面图", method="图签裁切OCR", code="SS-01")
        with patch.object(sys, "stdin", stream), patch.object(processor, "_read_pdf_titleblock", return_value=local):
            self.batch.run()
        self.assertEqual(target["title"], local["title"])
        self.assertEqual(self.batch.stats["fallback"], 1)

    def test_catalog_check_and_verified_cache_win_without_model_calls(self):
        a = self.batch.add(self.root / "1.pdf", "a", {}, context(page_number=1))
        b = self.batch.add(self.root / "2.pdf", "b",
                           dict(title="首层消防平面图", method="原图图签核对", code="SS-01",
                                code_method="原图图签核对", catalog_checked="1"),
                           context(page_number=2, source_discipline="给排水"))
        with patch.object(processor, "_read_pdf_catalog", return_value=True) as check:
            self.batch.run()
        check.assert_called_once()
        self.assertEqual(a["discard"], "图纸目录")
        self.assertEqual(b["method"], "原图图签核对")
        self.assertEqual(self.output.getvalue(), "")

    def test_cached_multisegment_filename_code_skips_rendering(self):
        target = self.batch.add(self.root / "x.pdf", "a", dict(title="首层平面图", method="图签裁切OCR"),
                                context(filename_code="J-D-02", source_discipline="建筑"))
        with patch.object(self.batch, "_pdf") as read:
            self.batch.run()
            read.assert_not_called()
        self.assertEqual(target["reused"], "1")
        self.assertNotIn("code", target)

    def test_disconnect_preserves_completed_fields_and_resume_skips_finished_page(self):
        state = dict(id="test", kind="drawings", project="测试", drawingMode="fast", status="running")
        inbox = self.root / "03_drawings/inbox"
        inbox.mkdir(parents=True)
        self.page().rename(inbox / "scan1.pdf")
        self.page("scan2", Image.Transpose.ROTATE_90).rename(inbox / "scan2.pdf")

        def run(stream):
            with patch.object(sys, "stdin", stream):
                return workbench.drawing_outputs(self.root, state, read_vision=VisionPipe(), cache_path=self.cache.path)

        initial = run(replies((1, {"fields": answer("首层消防平面图")}),
                              (2, {"unavailable": True, "reason": "网络断开"})))
        self.assertEqual(initial["status"], "paused")
        self.assertNotIn("artifacts", initial)
        result = run(replies((1, {"fields": answer("二层消防平面图", "SS-02")})))
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["fastStats"]["cached"], 1)
        self.assertEqual(result["vision"]["requests"], 1)
        with zipfile.ZipFile(self.root / result["artifacts"][0]) as z:
            self.assertEqual(len(z.namelist()), 2)
            self.assertIsNone(z.testzip())

    def test_wrong_id_stops_instead_of_mixing_pages(self):
        self.batch.add(self.page(), "a", {}, context())
        with patch.object(sys, "stdin", replies((99, {"fields": answer("首层平面图")}))):
            with self.assertRaises(VisionUnavailable):
                self.batch.run()
        self.assertFalse(self.cache.get("a", 0, fast=True))

    def test_limit_and_backoff(self):
        self.assertEqual(self.batch.limit, 4)
        for _ in range(90):
            self.batch._feedback({"fields": {}})
        self.assertEqual(self.batch.limit, 8)
        self.batch._feedback({"throttled": True})
        self.assertEqual(self.batch.limit, 4)
        for _ in range(5):
            self.batch._feedback({"failed": True})
        self.assertEqual(self.batch.limit, 2)

    def test_pdfium_split_and_rotated_crops_on_both_platforms(self):
        multi = self.page("合订", multi=True)
        with patch.object(fast_drawings.sys, "platform", "win32"):
            pages = self.batch.split(multi, self.root / "拆分")
            self.assertEqual(len(pages), 2)
            self.assertEqual(self.batch.split(pages[0], self.root / "single"), [])
        for turn, mode in [(Image.Transpose.ROTATE_90, "vision-right"),
                           (Image.Transpose.ROTATE_270, "vision-corner")]:
            path = self.page(str(turn), turn)
            data, = handle("crops", path, [mode], False)
            im = Image.open(io.BytesIO(base64.b64decode(data)))
            self.assertLess(im.convert("L").getextrema()[0], 20)
            self.assertLessEqual(im.width, 1801)
            self.assertLess(im.height, im.width)


if __name__ == "__main__":
    unittest.main()
