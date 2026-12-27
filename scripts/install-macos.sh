#!/bin/bash
set -euo pipefail

root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
cd "$root"

if [[ "$(uname -s)" != Darwin ]]; then
  echo '小X 的安装脚本适用于 macOS。' >&2
  exit 1
fi

if ! xcrun --find swiftc >/dev/null 2>&1; then
  xcode-select --install || true
  echo '请在 macOS 安装窗口确认安装命令行工具，完成后重新运行此脚本。' >&2
  exit 1
fi

export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
packages=()
command -v python3.12 >/dev/null || packages+=(python@3.12)
command -v mvn >/dev/null || packages+=(maven)
command -v 7zz >/dev/null || command -v 7z >/dev/null || packages+=(sevenzip)
if [[ -n "${packages[*]-}" ]]; then
  if ! command -v brew >/dev/null; then
    echo '请从 https://brew.sh/ 安装 Homebrew，完成后重新运行此脚本。' >&2
    exit 1
  fi
  brew install "${packages[@]}"
fi

echo '正在准备小X的 Python 环境…'
python3.12 -m venv .venv
python="$root/.venv/bin/python"
"$python" -m pip --disable-pip-version-check install -r requirements-macos.txt

echo '正在准备图纸识别和设备清单导出…'
scratch="$(mktemp -d "${TMPDIR:-/tmp}/xiaox-install.XXXXXX")"
trap 'rm -f "$scratch/titleblock_reader" "$scratch/finder_capture"; rmdir "$scratch"' EXIT
xcrun swiftc -O -module-cache-path "$root/.venv/swift-module-cache" \
  processors/titleblock_reader.swift -o "$scratch/titleblock_reader"
mv -f "$scratch/titleblock_reader" processors/titleblock_reader
xcrun swiftc -O -module-cache-path "$root/.venv/swift-module-cache" \
  processors/finder_capture.swift -o "$scratch/finder_capture"
mv -f "$scratch/finder_capture" "$root/.venv/finder_capture"

PYTHONPATH="$root/processors" "$python" -B - <<'PY'
import json
from pathlib import Path
from tempfile import NamedTemporaryFile

from equipment_processor import _ensure_poi_classpath, _poi_java_env

env, _ = _poi_java_env()
_ensure_poi_classpath(env, offline=False)

panel = Path.cwd() / "panel"
with NamedTemporaryFile(
    mode="w", encoding="utf-8", dir=panel, prefix="runtime.json.", suffix=".tmp", delete=False,
) as descriptor:
    json.dump({"workspace": str(panel.parent)}, descriptor, ensure_ascii=False)
Path(descriptor.name).replace(panel / "runtime.json")
PY

printf '\n小X依赖安装完成。请在 DeepSeek Harness 中安装并启用以下插件目录：\n%s\n' "$root/panel"
