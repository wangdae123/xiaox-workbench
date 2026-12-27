"""Local QR codes and bounded previews. Input is passed via stdin, never argv."""
import io
import json
import math
import sys

from PIL import Image, ImageDraw, ImageOps


def preview(data, options):
    outline = options.get("outline")
    if data.startswith(b"%PDF-") or options.get("pdf"):
        import pypdfium2 as pdfium
        with pdfium.PdfDocument(data) as document:
            number = options.get("page", 1)
            if type(number) is not int or not 1 <= number <= len(document):
                raise ValueError("页码超出范围")
            page = document[number - 1]
            w, h = page.get_size()
            scale = min(4, 4800 / max(w, h))
            if not math.isfinite(scale) or min(w, h) <= 0:
                raise ValueError("尺寸无效")
            image = page.render(scale=scale).to_pil().convert("RGB")
    else:
        with Image.open(io.BytesIO(data), formats=["PNG", "JPEG", "WEBP"]) as source:
            if source.width * source.height > 30_000_000:
                raise ValueError("图片过大")
            image = ImageOps.exif_transpose(source).convert("RGB")
    w, h = image.size
    if outline:
        points = [(round(x * w), round(y * h)) for x, y in outline]
        ImageDraw.Draw(image).line(points + [points[0]], fill="#e42021", width=max(3, w // 900))
        xs, ys = zip(*points)
        padding = max(180, max(max(xs) - min(xs), max(ys) - min(ys)) // 2)
        image = image.crop((max(0, min(xs)-padding), max(0, min(ys)-padding),
                            min(w, max(xs)+padding), min(h, max(ys)+padding)))
    elif options.get("region"):
        x, y = {"左上": (0, 0), "右上": (1, 0), "左下": (0, 1), "右下": (1, 1),
                "中间": (.5, .5)}[options["region"]]
        left, top = int(x * w / 2), int(y * h / 2)
        image = image.crop((left, top, left + w // 2, top + h // 2))
    image.thumbnail((2400, 2400))
    return image


if __name__ == "__main__":
    options = json.loads(sys.stdin.buffer.readline())
    if "qr" in options:
        import qrcode
        image = qrcode.make(options["qr"], box_size=7, border=4)
    elif options.get("screen"):
        from PIL import ImageGrab
        image = ImageGrab.grab().convert("RGB")
        image.thumbnail((2400, 2400))
    else:
        image = preview(sys.stdin.buffer.read(), options)
    image.save(sys.stdout.buffer, "PNG")
