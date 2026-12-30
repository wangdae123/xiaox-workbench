"""Run real workers in an isolated copy. Never read the developer's own batches."""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from zipfile import ZipFile

import pytest


@pytest.mark.skipif(sys.platform != "darwin", reason="Uses the macOS venv layout and Finder command")
def test_worker_log_export(tmp_path):
    root = Path(__file__).resolve().parents[1]
    shutil.copytree(root / "panel", tmp_path / "panel", ignore=shutil.ignore_patterns("runtime.json"))
    (tmp_path / "processors").mkdir()
    for name in ("workbench.py", "equipment_processor.py", "diagnostic_events.py"):
        shutil.copy(root / "processors" / name, tmp_path / "processors")
    (tmp_path / ".venv").symlink_to(Path(sys.executable).parent.parent, target_is_directory=True)
    (tmp_path / "Desktop").mkdir()
    (tmp_path / "隐私样本.csv").write_text("设备名称,数量\n室内消火栓,2\n", encoding="utf-8-sig")
    (tmp_path / "损坏样本.xlsx").write_bytes(b"broken")
    script = r"""
import assert from 'node:assert/strict';
import children from 'node:child_process';
import { syncBuiltinESMExports } from 'node:module';
import { promisify } from 'node:util';
import { setTimeout as delay } from 'node:timers/promises';
import { join } from 'node:path';
const execute = promisify(children.execFile);
let selected;
children.execFile = async (program, args, opts, callback) => {
  if (program === '/usr/bin/open') {
    selected = args;
    callback(null, '', '');
    return;
  }
  try { callback(null, await execute(program, args, opts)); }
  catch (error) { callback(error); }
};
syncBuiltinESMExports();
const { apply } = await import('./panel/index.js');
const { workspace, hasActiveJobs } = await import('./panel/jobs.js');
let handler, close;
apply({
  commands: { register(command) {
    if (command.name === 'firecheck') handler = command.handler;
    return () => {};
  } },
  effect(fn) { close = fn(); },
});
async function run(args) {
  const response = await handler({ agent: { session: { header: { cwd: workspace } } }, rawInput: JSON.stringify(args) });
  assert.equal(response.kind, 'success', response.text);
  return JSON.parse(response.text);
}
for (const [name, status] of [['隐私样本.csv', 'preview'], ['损坏样本.xlsx', 'failed']]) {
  const task = await run({ action: 'start', kind: 'equipment', project: '机密项目', files: [name] });
  while (hasActiveJobs()) await delay(20);
  assert.equal((await run({ action: 'get', id: task.id, kind: task.kind })).status, status);
}
const result = await run({ action: 'export-logs' });
assert.deepEqual(selected, ['-R', join(workspace, 'Desktop', result.name)]);
close();
"""
    subprocess.run(["node", "--input-type=module", "-e", script], check=True, cwd=tmp_path,
                   env={**os.environ, "HOME": str(tmp_path)}, timeout=30)
    report, = (tmp_path / "Desktop").glob("*.zip")
    with ZipFile(report) as archive:
        content = "".join(archive.read(name).decode() for name in archive.namelist())
        for text in ("机密项目", "隐私样本", "损坏样本", "室内消火栓", str(tmp_path)):
            assert text not in content
        details = [json.loads(line) for line in archive.read("05_处理详情.jsonl").splitlines()]
        assert any(row["event"] == "mapped" and row["rows"] == 1 for row in details)
        assert any(row["event"] == "classification" and row["method"] == "inferred" for row in details)
        tasks = [json.loads(line) for line in archive.read("04_任务记录.jsonl").splitlines()]
        assert [row["status"] for row in tasks if row["event"] == "finish"] == ["preview", "failed"]
        error, = [json.loads(line) for line in archive.read("06_异常记录.jsonl").splitlines()]
        assert error["run"] == tasks[-1]["run"]
        assert any(frame.startswith("equipment_processor.py:") for frame in error["frames"])
