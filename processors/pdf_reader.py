import sys
from pathlib import Path


def reader_command() -> list[str]:
    if sys.platform == "win32":
        return [sys.executable, "-X", "utf8", str(Path(__file__).with_name("windows_pdf_reader.py"))]
    return [str(Path(__file__).with_name("titleblock_reader"))]
