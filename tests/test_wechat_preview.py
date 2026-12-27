import io

import pytest
from PIL import Image

from wechat_preview import preview


def test_pdf_crop_and_lookup_outline():
    pdf = io.BytesIO()
    Image.new("RGB", (650, 500), "white").save(pdf, format="PDF", resolution=72)
    full = preview(pdf.getvalue(), {"page": 1})
    detail = preview(pdf.getvalue(), {"page": 1, "outline": [[.4, .4], [.55, .4], [.55, .5], [.4, .5]]})
    assert detail.width < full.width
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
