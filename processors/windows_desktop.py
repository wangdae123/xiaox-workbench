"""Windows shell integrations for the workbench."""
import os
import subprocess
import sys
import winreg
from pathlib import Path

from send2trash import send2trash


def downloads_path() -> str:
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders",
        ) as folders:
            path, _ = winreg.QueryValueEx(folders, "{374DE290-123F-4565-9164-39C4925E467B}")
            if Path(os.path.expandvars(path)).is_absolute():
                return os.path.expandvars(path)
    except FileNotFoundError:
        pass
    return str(Path.home() / "Downloads")


if __name__ == "__main__":
    action, *paths = sys.argv[1:]
    if action == "open":
        os.startfile(paths[0])
    elif action == "reveal":
        subprocess.Popen([str(Path(os.environ["SystemRoot"]) / "explorer.exe"), "/select,", paths[0]])
    elif action == "trash":
        send2trash(paths)
    elif action == "downloads":
        print(downloads_path())
    else:
        raise SystemExit("未知的 Windows 文件操作。")
