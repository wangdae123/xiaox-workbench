"""Local QR codes and bounded previews. Input is passed via stdin, never argv."""
import io
import json
import math
import os
import sys
from datetime import datetime
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps


def screen_permission(request=False):
    """Check the responsible Mac application's permission without recording pixels."""
    import ctypes
    library = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
    check = library.CGRequestScreenCaptureAccess if request else library.CGPreflightScreenCaptureAccess
    check.restype = ctypes.c_bool
    check.argtypes = []
    return check()


def listing_image(listing):
    """Render only authorized metadata. No Finder windows or desktop pixels."""
    rows = listing["rows"]
    if not 1 <= len(rows) <= 10:
        raise ValueError("列表行数无效")
    fonts = Path(os.environ.get("SystemRoot", "C:/Windows")) / "Fonts"
    candidates = (Path("/System/Library/Fonts/Hiragino Sans GB.ttc"),
                  Path("/System/Library/Fonts/STHeiti Light.ttc"),
                  fonts / "msyh.ttc", fonts / "simhei.ttf", fonts / "simsun.ttc")
    face = next((path for path in candidates if path.is_file()), None)
    if face is None:
        raise FileNotFoundError("无法生成文件列表截图，请先安装中文字体（如微软雅黑、黑体或宋体）。")
    heading, body, small = (ImageFont.truetype(str(face), size) for size in (44, 32, 25))
    image = Image.new("RGB", (1240, 264 + 128 * len(rows)), "white")
    canvas = ImageDraw.Draw(image)

    def fit(text, font, width):
        if font.getlength(text) <= width:
            return text
        end = text[-10:]
        keep = min(len(text) - 10, 80)
        while keep > 0 and font.getlength(text[:keep] + "…" + end) > width:
            keep -= 1
        return text[:keep] + "…" + end

    canvas.rectangle((0, 0, 1240, 156), fill="#1C304B")
    canvas.text((44, 23), fit(listing["title"], heading, 1140), font=heading, fill="white")
    canvas.text((46, 94), fit(listing["note"], small, 1140), font=small, fill="#CCDBEE")
    for index, row in enumerate(rows, 1):
        y = 160 + (index - 1) * 128
        size = row["size"]
        label = f"{size / 1048576:.1f} MB" if size >= 1048576 else f"{math.ceil(size / 1024)} KB"
        date = datetime.fromtimestamp(row["time"] / 1000).strftime("%Y-%m-%d %H:%M")
        canvas.text((44, y + 24), f"{index:02}", font=body, fill="#3465B8")
        canvas.text((128, y + 20), fit(row["name"], body, 870), font=body, fill="#17263F")
        canvas.text((1196, y + 22), label, anchor="ra", font=small, fill="#31496B")
        canvas.text((128, y + 74), fit(row["folder"], small, 745), font=small, fill="#576780")
        canvas.text((1196, y + 74), date, anchor="ra", font=small, fill="#576780")
        canvas.line((44, y + 127, 1196, y + 127), fill="#DBE4EF", width=2)
    footer = listing.get("footer", "回复“发送 1”获取本页第 1 份文件")
    canvas.text((44, image.height - 70), "小 X    ·    " + footer, font=small, fill="#3465B8")
    return image


def preview(data, options):
    outline = options.get("outline")
    if isinstance(data, bytes):
        data = io.BytesIO(data)
    is_pdf = data.read(5) == b"%PDF-"
    data.seek(0)
    if is_pdf or options.get("pdf"):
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
            bitmap = page.render(scale=scale)
            try:
                image = bitmap.to_pil().convert("RGB")
            finally:
                bitmap.close()
    else:
        with Image.open(data, formats=["PNG", "JPEG", "WEBP"]) as source:
            if source.width * source.height > 30_000_000:
                raise ValueError("图片过大")
            image = ImageOps.exif_transpose(source).convert("RGB")
    w, h = image.size
    if outline:
        # Lookup outlines use the visible PDF's lower-left origin, PIL uses top-left.
        points = [(round(x * (w - 1)), round((1 - y) * (h - 1))) for x, y in outline]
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
    if sys.argv[1:] in (["--check-screen"], ["--request-screen"]):
        print(int(screen_permission(sys.argv[1] == "--request-screen")))
        sys.exit(0)
    options = json.loads(sys.stdin.buffer.readline())
    if "qr" in options:
        import qrcode
        image = qrcode.make(options["qr"], box_size=7, border=4)
    elif options.get("listing"):
        image = listing_image(options["listing"])
    elif options.get("screen"):
        if sys.platform == "darwin":
            if not screen_permission():
                sys.exit(42)
            import subprocess
            import tempfile
            with tempfile.TemporaryDirectory() as temp:
                target = Path(temp) / "screen.png"
                subprocess.run(["/usr/sbin/screencapture", "-x", "-m", str(target)], check=True, timeout=15)
                with Image.open(target) as shot:
                    image = shot.convert("RGB")
        else:
            from PIL import ImageGrab
            image = ImageGrab.grab().convert("RGB")
        image.thumbnail((2400, 2400))
    else:
        import shutil
        import tempfile
        # PDFium seeks to individual pages. Spill large files to disk instead
        # of materializing a second copy of the entire input in Python.
        with tempfile.SpooledTemporaryFile(max_size=1024**2) as source:
            shutil.copyfileobj(sys.stdin.buffer, source, length=256 * 1024)
            source.seek(0)
            image = preview(source, options)
    image.save(sys.stdout.buffer, "PNG")
