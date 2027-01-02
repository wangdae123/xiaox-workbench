"""Append printable vector outlines to copies of the original PDFs and package them."""
from __future__ import annotations

import re
import shutil
import tempfile
import zipfile
from collections import defaultdict
from contextlib import ExitStack
from pathlib import Path

from pypdf import PdfReader, PdfWriter
from pypdf.errors import PyPdfError
from pypdf.generic import (ArrayObject, DecodedStreamObject, DictionaryObject,
                           NameObject, NullObject, NumberObject)


def _frame_commands(page, outlines):
    # OCR uses the visible, rotated crop box. PDF drawing commands use the
    # unrotated page's user space, including its possibly nonzero origin.
    crop, media = page.cropbox, page.mediabox
    left, bottom = max(crop.left, media.left), max(crop.bottom, media.bottom)
    width = min(crop.right, media.right) - left
    height = min(crop.top, media.top) - bottom
    rotation = page.rotation % 360
    if rotation % 90 or min(width, height) <= 0:
        raise ValueError("图纸尺寸或旋转角度无效")

    def point(x, y):
        if not (0 <= x <= 1 and 0 <= y <= 1):
            raise ValueError("标框超出图纸范围")
        if rotation == 90:
            x, y = 1 - y, x
        elif rotation == 180:
            x, y = 1 - x, 1 - y
        elif rotation == 270:
            x, y = y, 1 - x
        return f"{left + x * width:.4f} {bottom + y * height:.4f}"

    stroke = max(1.5, min(6., max(width, height) / 600))
    commands = [f"q 1 j 1 J {stroke:.3f} w 0.918 0.09 0.11 RG"]
    seen = set()
    for outline in outlines:
        vertices = tuple(point(x, y) for x, y in outline)
        if vertices in seen:
            continue
        if len(set(vertices)) < 3:
            raise ValueError("标框范围无效")
        seen.add(vertices)
        commands.append(vertices[0] + " m")
        commands.extend(p + " l" for p in vertices[1:])
        commands.append("s")  # close and stroke without covering the interior
    commands.append("Q")
    return ("\n".join(commands) + "\n").encode("ascii")


def _save_copy(reader, writer, target):
    # PDFKit can fail to follow /Prev when a new xref stream points to
    # a classic xref table. Match the original revision's index format.
    previous = reader._startxref
    reader.stream.seek(previous)
    if reader.stream.read(4) != b"xref":
        writer.write(target)
        return
    reader.stream.seek(0)
    with target.open("wb") as out:
        shutil.copyfileobj(reader.stream, out)
        out.write(b"\n")
        entries = []
        for ref in writer.list_objects_in_increment():
            entries.append((ref.idnum, ref.generation, out.tell()))
            out.write(f"{ref.idnum} {ref.generation} obj\n".encode("ascii"))
            ref.get_object().write_to_stream(out)
            out.write(b"\nendobj\n")
        offset = out.tell()
        out.write(b"xref\n")
        for number, generation, position in sorted(entries):
            out.write(f"{number} 1\n{position:010d} {generation:05d} n \n".encode("ascii"))
        trailer = DictionaryObject({NameObject(k): reader.trailer.raw_get(k)
                                    for k in ("/Root", "/Info", "/ID") if k in reader.trailer})
        trailer[NameObject("/Size")] = NumberObject(max(reader.trailer["/Size"], max(entries)[0] + 1))
        trailer[NameObject("/Prev")] = NumberObject(previous)
        out.write(b"trailer\n")
        trailer.write_to_stream(out)
        out.write(f"\nstartxref\n{offset}\n%%EOF\n".encode("ascii"))


def mark_pdf(source: Path, target: Path, pages: dict) -> None:
    """Keep original streams, text, fonts and untouched pages in the PDF."""
    with ExitStack() as stack:
        stream_file = stack.enter_context(source.open("rb"))
        reader = stack.enter_context(PdfReader(stream_file))
        if reader.is_encrypted:
            raise ValueError("加密 PDF 不支持增量写入")
        writer = PdfWriter(reader, incremental=True)
        stack.callback(writer.close)

        def stream(data):
            obj = DecodedStreamObject()
            obj.set_data(data)
            return writer._add_object(obj)

        for number, outlines in pages.items():
            if not 1 <= number <= len(writer.pages):
                raise ValueError("找不到对应的 PDF 页")
            page = writer.pages[number - 1]
            commands = _frame_commands(page, outlines)
            key = NameObject("/Contents")
            contents = page.get(key)
            streams = ArrayObject()
            if contents is not None and not isinstance(contents.get_object(), NullObject):
                original = contents.get_object()
                # Isolate any original clipping or coordinate transforms. Never
                # decode or rewrite the potentially very large CAD streams.
                streams.append(stream(b"q\n"))
                streams.extend(original if isinstance(original, ArrayObject) else [contents])
                commands = b"\nQ\n" + commands
            streams.append(stream(commands))
            page[key] = streams
        _save_copy(reader, writer, target)


def _member_name(member, used):
    # Keep organized subfolders without forwarding unsafe or colliding ZIP paths.
    parts = [re.sub(r'[<>:"|?*\x00-\x1f]', "_", part).strip(" .")
             for part in member.replace("\\", "/").split("/")]
    prefix = "/".join(part for part in parts[:-1] if part)
    stem = parts[-1][:-4].encode("utf-8")[:225].decode("utf-8", "ignore") or "图纸"
    base = (prefix + "/" if prefix else "") + stem + "_标框"
    name = base + ".pdf"
    index = 1
    while name.casefold() in used:
        index += 1
        name = f"{base}_{index}.pdf"
    used.add(name.casefold())
    return name


def write_bundle(output: Path, groups, issues: list) -> tuple[list, int]:
    """Write one copy per base PDF, including all marked pages together."""
    drawings = defaultdict(list)
    for (source, page), hits, frames in groups:
        drawings[source].append((page, hits, frames))
    if not drawings:
        return [], 0

    included, used = [], set()
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        bundle, marked = Path(tmp) / "plans.zip", Path(tmp) / "marked.pdf"
        with zipfile.ZipFile(bundle, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for source, entries in drawings.items():
                base = entries[0][1][0]
                pages = {number: frames for number, _, frames in entries}
                try:
                    mark_pdf(source, marked, pages)
                except (PyPdfError, ValueError, IndexError, KeyError, NotImplementedError, RecursionError):
                    issues.append({**base, "issue": "无法在原 PDF 副本上标框，请核对原图"})
                    continue
                archive.write(marked, _member_name(base["member"], used))
                included.extend(hit for _, hits, _ in entries for hit in hits)
        if included:
            bundle.replace(output)
    return included, len(used)
