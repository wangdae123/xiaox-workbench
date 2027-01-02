import io
from pathlib import Path

import pytest
from PIL import Image

from wechat_preview import listing_image, preview


def test_pdf_crop_and_lookup_outline():
    pdf = io.BytesIO()
    sheet = Image.new("RGB", (650, 500), "white")
    sheet.paste("black", (300, 85, 340, 115))
    sheet.save(pdf, format="PDF", resolution=72)
    full = preview(pdf.getvalue(), {"page": 1})
    detail = preview(pdf.getvalue(), {"page": 1, "outline": [[.4, .75], [.6, .75], [.6, .85], [.4, .85]]})
    assert detail.width < full.width
    assert max(detail.getpixel((detail.width // 2, detail.height // 2))) < 20
    assert any(r > 200 and g < 60 and b < 60 for r, g, b in detail.get_flattened_data())
    with pytest.raises(ValueError):
        preview(pdf.getvalue(), {"page": 2})


def test_image_region():
    source = Image.new("RGB", (800, 400), "white")
    source.paste("blue", (400, 200, 800, 400))
    stream = io.BytesIO()
    source.save(stream, format="PNG")
    bottom = preview(stream.getvalue(), {"region": "右下"})
    assert bottom.size == (400, 200)
    assert bottom.getpixel((0, 0)) == (0, 0, 255)


def test_listing_explains_missing_chinese_fonts(monkeypatch):
    monkeypatch.setattr(Path, "is_file", lambda self: False)
    with pytest.raises(FileNotFoundError, match="安装中文字体"):
        listing_image({"rows": [{}]})


def test_listing_uses_metadata_only(monkeypatch):
    import sys
    if sys.platform not in ("darwin", "win32"):
        pytest.skip("Requires a system Chinese font")
    from PIL import ImageGrab
    monkeypatch.setattr(ImageGrab, "grab", lambda: pytest.fail("must not capture a screen"))
    row = {"name": "教学楼" * 30 + ".zip", "folder": "样例资料/", "time": 1700000000000, "size": 210000000}
    result = listing_image({"rows": [row] * 10, "title": "文件列表", "note": "第 1 页"})
    assert result.size == (1240, 1544)
    assert result.getpixel((1, 1)) != result.getpixel((1, 300))
    with pytest.raises(ValueError):
        listing_image({"rows": [row] * 11})
