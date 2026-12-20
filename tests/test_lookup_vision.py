"""Exercise the Mac lookup protocol without sending test data over a network."""
import base64
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

if sys.platform == "win32":
    raise unittest.SkipTest("图纸查找仅在 Mac 版提供")

from PIL import Image, ImageDraw
from drawing_vision import VisionPipe
from drawing_lookup import page_hits
from lookup_rules import GENERATOR, WINDOW
from lookup_vision import ModelUnavailable, read_pages


class LookupVisionTest(unittest.TestCase):
    def read(self, replies, *, size=(460, 320), schedule=False, blank=False):
        messages = io.StringIO()
        answers = io.StringIO("".join(json.dumps(item) + "\n" for item in replies))
        progress = []
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "图纸.pdf"
            image = Image.new("L", size, 255)
            if not blank:
                ImageDraw.Draw(image).line((8, size[1]//2, size[0]-8, size[1]//2), 0, width=5)
            image.save(path, "PDF")
            with patch.object(sys, "stdin", answers), patch.object(sys, "stdout", messages), \
                    patch("subprocess.run", side_effect=AssertionError("native OCR invoked")):
                page, = read_pages(path, VisionPipe(), [] if schedule else [GENERATOR],
                                   schedule, set(), progress.append)
        return page, [json.loads(line) for line in messages.getvalue().splitlines()], progress

    def test_independent_tiles_return_in_reverse_order_and_overlap(self):
        # 2400 px wide, 1310 px per tile with a 220 px overlap. Same label near the seam.
        boxes = [(2, [50, 230, 118, 265]), (1, [882, 230, 950, 265])]
        replies = [{"requestId": key, "complete": True, "lines": [{"text": "柴发机房", "box": box}]}
                   for key, box in boxes]
        page, requests, progress = self.read(replies, size=(800, 400))
        self.assertEqual([r["requestId"] for r in requests], [1, 2])
        self.assertEqual(requests[0]["targets"], [GENERATOR])
        self.assertEqual(progress[-1], {"page": 1, "done": 2, "tiles": 2, "requests": 2})
        hit, = page_hits(page, [GENERATOR])
        self.assertAlmostEqual(hit["box"][0], .481, delta=.001)
        self.assertAlmostEqual(hit["box"][1], .735)
        self.assertEqual(hit["method"], "DeepSeek Flash")

    def test_invalid_box_gets_a_larger_crop_and_empty_success_is_valid(self):
        page, requests, _ = self.read([
            {"requestId": 1, "complete": True, "lines": [{"text": GENERATOR, "box": [12, 10, 1120, 50]}]},
            {"requestId": 2, "complete": True, "lines": []},
        ], schedule=True)
        self.assertEqual([r["detail"] for r in requests], [False, True])
        self.assertEqual(requests[0]["targets"], [WINDOW])
        widths = [Image.open(io.BytesIO(base64.b64decode(r["images"][0]))).width for r in requests]
        self.assertGreater(widths[1], widths[0])
        self.assertFalse(page["incomplete"])
        self.assertTrue(page["modelRead"])
        self.assertFalse(page["ocr"])

    def test_repeated_incomplete_ocr_is_flagged_for_review(self):
        page, requests, _ = self.read([{"requestId": i, "complete": False, "lines": []} for i in [1, 2]])
        self.assertEqual(len(requests), 2)
        self.assertTrue(page["incomplete"])
        self.assertIn("复核", page["issue"])

    def test_interruption_preserves_valid_boxes_and_flags_unread_tiles(self):
        label = {"text": GENERATOR, "box": [10, 50, 300, 100]}
        for complete, size in [(True, (800, 400)), (False, (460, 320))]:
            page, _, _ = self.read([{"requestId": 1, "complete": complete, "lines": [label]},
                                    {"requestId": 2, "unavailable": True}], size=size)
            self.assertTrue(page["stopped"])
            self.assertTrue(page["incomplete"])
            self.assertEqual(page["ocr"][0]["text"], GENERATOR)
        page, _, _ = self.read([{"requestId": 1, "complete": False, "lines": [label]},
                                {"requestId": 2, "failed": True}])
        self.assertTrue(page["incomplete"])
        self.assertEqual(page["ocr"][0]["text"], GENERATOR)

    def test_unavailable_or_broken_pipe_cannot_fall_back_to_local_reading(self):
        for replies in [[], [{"requestId": 1, "unavailable": True}], [{"requestId": 87}]]:
            with self.assertRaises(ModelUnavailable):
                self.read(replies)
        with self.assertRaises(ModelUnavailable):
            read_pages(None, None, [GENERATOR], False, set(), None)

    def test_white_sheet_needs_no_requests(self):
        page, requests, _ = self.read([], blank=True)
        self.assertFalse(requests)
        self.assertFalse(page["ocr"])
