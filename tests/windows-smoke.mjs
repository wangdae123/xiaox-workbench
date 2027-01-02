import assert from 'node:assert/strict';
import { execFile } from 'node:child_process';
import { mkdtemp, readFile, readdir, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { isAbsolute, join } from 'node:path';
import { promisify } from 'node:util';
import { setTimeout } from 'node:timers/promises';
import { apply } from '../panel/index.js';
import { createJob, exportJob, getJob, listHistoricalFiles, workspace } from '../panel/jobs.js';

assert.equal(process.platform, 'win32');
const exec = promisify(execFile);
const python = join(workspace, '.venv', 'Scripts', 'python.exe');
const reader = join(workspace, 'processors', 'windows_pdf_reader.py');
const temp = await mkdtemp(join(tmpdir(), 'xiaox-安装-'));
const batchDirs = [];

async function waitFor(kind, id, status) {
  const deadline = Date.now() + 120_000;
  while (Date.now() < deadline) {
    const job = await getJob(kind, id);
    if (job.status === status) return job;
    assert.ok(!['paused', 'failed', 'partial'].includes(job.status), job.message || JSON.stringify(job.counts));
    if (job.status === 'preview' && status === 'completed' && job.message) assert.fail(job.message);
    await setTimeout(200);
  }
  assert.fail(`${kind} timed out while waiting for ${status}`);
}

try {
  const descriptor = JSON.parse(await readFile(join(workspace, 'panel', 'runtime.json'), 'utf8'));
  assert.equal(descriptor.workspace, workspace);
  const registered = new Map();
  apply({
    effect: callback => callback(),
    commands: { register(command) { registered.set(command.name, command.handler); return () => registered.delete(command.name); } },
  });
  const request = { agent: { session: { header: { cwd: workspace } } }, rawInput: '{"action":"update-status"}' };
  for (const name of ['firecheck-update', 'firecheck']) {
    const response = await registered.get(name)(request);
    assert.equal(response.kind, 'success', response.text);
    assert.equal(JSON.parse(response.text).phase, 'idle');
  }
  const downloads = await exec(python, ['-X', 'utf8', join(workspace, 'processors', 'windows_desktop.py'), 'downloads']);
  assert.ok(isAbsolute(downloads.stdout.trim()));

  const pdf = join(temp, '消火栓系统首层平面图.pdf');
  const multi = join(temp, '测试多页.pdf');
  const draw = [
    'from PIL import Image, ImageDraw, ImageFont',
    'import sys',
    'image = Image.new("RGB", (1000, 700), "white")',
    'ImageDraw.Draw(image).text((730, 590), "TEST 123", fill="black", font=ImageFont.load_default(size=42))',
    'image.save(sys.argv[1])',
    'image.save(sys.argv[2], save_all=True, append_images=[image])',
  ].join('\n');
  await exec(python, ['-X', 'utf8', '-c', draw, pdf, multi]);
  const ocr = await exec(python, ['-X', 'utf8', reader, 'title-region', pdf]);
  assert.ok(JSON.parse(ocr.stdout).some(line => line.text.replace(/\s+/gu, '').includes('TEST123')));
  const split = join(temp, '拆分页');
  assert.equal((await exec(python, ['-X', 'utf8', reader, 'split', multi, split])).stdout.trim(), '2');
  assert.deepEqual((await readdir(split)).sort(), ['1.pdf', '2.pdf']);

  const drawings = await createJob({ kind: 'drawings', project: '安装验收', files: [pdf] }, { allowExternal: true });
  batchDirs.push(join(workspace, '03_drawings', 'batches', drawings.id));
  const organized = await waitFor('drawings', drawings.id, 'completed');
  assert.ok(organized.artifacts.some(path => path.endsWith('.zip')));
  assert.ok(organized.artifacts.some(path => path.endsWith('.csv')));

  // Exercise the actual Windows child process and the asynchronous vision
  // bridge without a network connection or a previously cached PDF.
  const fastPdf = join(temp, 'scan123.pdf');
  await exec(python, ['-X', 'utf8', '-c', draw.replace('TEST 123', 'FAST 456'), fastPdf, multi]);
  const fast = await createJob({ kind: 'drawings', project: '极速验收', files: [fastPdf], drawingMode: 'fast' }, {
    allowExternal: true,
    readVision: async ({ images, requestId }) => {
      assert.ok(images[0].startsWith('iVBORw0KGgo'));
      assert.equal(requestId, 1);
      const fields = { title: '首层消防平面图', code: 'SS-01', building: '测试楼', discipline: '给排水' };
      return { fields: Object.fromEntries(Object.entries(fields).map(([key, value]) => [key, { value, evidence: value }])) };
    },
  });
  batchDirs.push(join(workspace, '03_drawings', 'batches', fast.id));
  const fastResult = await waitFor('drawings', fast.id, 'completed');
  assert.equal(fastResult.fastStats.fallback, 0);
  assert.equal(fastResult.reviewRows[0].整理图名, '首层消防平面图');

  // Use the installer venv, including RapidOCR's cv2 build. These offline
  // suites exercise PDFium tiles, room geometry and printable PDF overlays.
  const lookup = await exec(python, ['-B', '-X', 'utf8', '-m', 'unittest',
    'tests.test_lookup_vision', 'tests.test_drawing_lookup'], {
    cwd: workspace, env: { ...process.env, PYTHONPATH: join(workspace, 'processors') },
  });
  console.log(lookup.stderr.trim());

  const csv = join(temp, '设备.csv');
  await writeFile(csv, '设备名称,规格型号,数量,消防系统\n室内消火栓,SN65,2,消火栓系统\n');
  const equipment = await createJob({ kind: 'equipment', project: '安装验收', files: [csv] }, { allowExternal: true });
  const equipmentDir = join(workspace, '02_equipment_lists', 'batches', equipment.id);
  batchDirs.push(equipmentDir);
  const preview = await waitFor('equipment', equipment.id, 'preview');
  assert.equal(preview.rows[0][1], '室内消火栓');
  await exportJob({ id: equipment.id, systems: {} });
  const completed = await waitFor('equipment', equipment.id, 'completed');
  assert.equal(completed.artifacts.length, 1);
  const artifact = completed.artifacts[0];
  assert.match(artifact, /^02_equipment_lists\/output\/.*\.xls$/u);
  const bytes = await readFile(join(equipmentDir, artifact));
  assert.equal(bytes.subarray(0, 8).toString('hex'), 'd0cf11e0a1b11ae1');
  const history = await listHistoricalFiles();
  assert.ok(history.find(batch => batch.id === equipment.id)?.files.some(file => file.path === artifact));
  console.log('Windows install, PDF split, local OCR, drawing ZIP/CSV and native XLS passed.');
} finally {
  for (const dir of [...batchDirs, temp]) await rm(dir, { recursive: true, force: true, maxRetries: 3 });
}
