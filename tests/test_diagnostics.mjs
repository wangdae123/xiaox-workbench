import test from 'node:test';
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { randomUUID } from 'node:crypto';
import { appendFile, mkdir, mkdtemp, readFile, readdir, rm, stat, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { createStore, errorFacts, logEvent, scanLogs, startDiagnostics, windowMs } from '../panel/diagnostics.js';
import { buildReport, environment, saveReport } from '../panel/log-export.js';
import { createDrawingVision } from '../panel/drawing-vision.js';

async function temporary(t) {
  const dir = await mkdtemp(join(tmpdir(), 'xiaox-logs-'));
  t.after(() => rm(dir, { recursive: true, force: true, maxRetries: 3 }));
  return dir;
}
async function rows(store) {
  const records = [];
  await store.scan(row => records.push(row));
  return records;
}

test('48-hour cutoff applies within a file, on disk and on export, including after a restart', async t => {
  const dir = await temporary(t);
  let time = Date.parse('2026-12-30T14:32:00Z');
  const clock = () => time;
  const store = createStore(dir, { clock });
  store.record('begin', { index: 1 });
  time++;
  store.record('begin', { index: 2 });
  await store.clean();
  time += windowMs - 1;
  const restart = createStore(dir, { clock });
  assert.deepEqual((await rows(restart)).map(r => r.index), [2]);
  const file = join(dir, (await readdir(dir))[0]);
  assert.doesNotMatch(await readFile(file, 'utf8'), /"index":1/);
  time++;
  await restart.clean();
  assert.deepEqual(await readdir(dir), []);
});

test('size cap evicts old records and a broken last line does not prevent recovery', async t => {
  const dir = await temporary(t);
  const store = createStore(dir, { limit: 650 });
  for (let index = 1; index <= 16; index++) store.record('progress', { index });
  const records = await rows(store);
  assert.equal(records.at(-1).index, 16);
  assert.ok(records.length < 16);
  const path = join(dir, (await readdir(dir))[0]);
  assert.ok((await stat(path)).size <= 650);
  await appendFile(path, '{"event":');
  assert.deepEqual(await rows(store), records);
  const restarted = createStore(dir);
  restarted.record('startup', { version: '1.1.0' });
  assert.equal((await rows(restarted)).at(-1).event, 'startup');
});

test('only unfinished runs are marked interrupted, once', async t => {
  const dir = await temporary(t);
  const before = createStore(dir);
  const job = randomUUID(), run = randomUUID(), retry = randomUUID();
  before.record('begin', { job, run });
  before.record('finish', { job, run, status: 'preview' });
  before.record('begin', { job, run: retry });
  await before.clean();
  for (let i = 0; i < 2; i++) {
    const store = createStore(dir);
    const stop = store.start('1.1.0');
    await store.clean();
    const all = await rows(store);
    stop();
    assert.deepEqual(all.filter(r => r.event === 'interrupted').map(r => r.run), [retry]);
  }
});

test('report is a real ZIP with nine UTF-8 entries, strict redaction, AI retries and numeric diagnostics', async t => {
  const dir = await temporary(t);
  const log = join(dir, 'log');
  const stop = startDiagnostics(log, '1.1.0');
  t.after(stop);
  const secret = '项目机密-canary';
  const error = new Error(secret);
  error.stack = 'Error: ' + secret + '\n    at task (file:///Users/' + secret + '/panel/jobs.js:37:2)';
  logEvent('exception', { ...errorFacts(error), message: secret, code: secret, action: secret });
  logEvent('intent', { intent: 'find', text: secret, job: secret, account: secret });
  logEvent('drawing', { method: 'filename', index: 2, name: secret, project: secret });
  logEvent('finish', { status: 'failed', frames: [secret, 'processor.py:15'], rows: 3, raw: secret });
  logEvent('restart', { version: '1.1.0', diskVersion: '1.2.0', path: secret });
  const ctx = { get: name => name === 'deepseekAccount' ? { resolveToken: async () => secret } : null };
  let sent = 0;
  const vision = createDrawingVision(ctx, async () => ++sent === 1
    ? { status: 429, ok: false }
    : { status: 200, ok: true, async json() { return { content: [{ type: 'text', text: '{}' }] }; } },
  { retryDelayMs: 0 });
  await vision({ fields: ['title'], images: ['iVBORw0KGgo' + secret] });
  await scanLogs(() => {});
  const file = join(log, (await readdir(log))[0]);
  assert.ok(!(await readFile(file, 'utf8')).includes(secret));
  await appendFile(file, JSON.stringify({ time: new Date().toISOString(), event: 'input', path: secret }) + '\n');
  const env = await environment(dir, join(dir, 'no-python'), '1.1.0');
  assert.match(env.python, /未检测到/);
  const report = join(dir, '报告.zip');
  await writeFile(report, await buildReport(env));
  const python = process.platform === 'win32' ? 'python' : 'python3';
  const text = execFileSync(python, ['-X', 'utf8', '-c', [
    'import sys,zipfile,json',
    'with zipfile.ZipFile(sys.argv[1]) as z:',
    '    assert len(z.namelist()) == 9 and z.testzip() is None',
    '    for name in z.namelist():',
    '        data = z.read(name).decode("utf-8-sig")',
    '        if name.endswith(".jsonl"): [json.loads(line) for line in data.splitlines()]',
    '        print(name, data)',
  ].join('\n'), report], { encoding: 'utf8' });
  for (const value of ['任务失败  1', 'jobs.js:37:2', 'processor.py:15', '"retry":true', 'HTTP 429', '09_微信助手.jsonl']) {
    assert.ok(text.includes(value), value);
  }
  assert.ok(!text.includes(secret));
  assert.ok(!text.includes(dir));
});

test('one click saves, selects, avoids overwrites and falls back to Downloads', async t => {
  const root = await temporary(t);
  const desktop = join(root, '桌面'), downloads = join(root, '下载');
  await mkdir(downloads);
  const date = new Date(2026, 11, 30, 14, 32);
  let selected;
  const save = () => saveReport(Buffer.from('test'), [desktop, downloads], async path => { selected = path; }, date);
  const first = await save();
  assert.equal(first.name, '小X日志_2026年12月30日_14时32分.zip');
  assert.equal(first.folder, '下载文件夹');
  assert.equal(selected, join(downloads, first.name));
  await mkdir(desktop);
  const next = await save();
  assert.equal(next.folder, '桌面');
  assert.equal(selected, join(desktop, next.name));
  const old = selected;
  await writeFile(old, 'keep');
  assert.notEqual((await save()).name, next.name);
  assert.equal(await readFile(old, 'utf8'), 'keep');
  const result = await saveReport(Buffer.alloc(1), [desktop], async () => { throw Error(); });
  assert.equal(result.shown, false);
  assert.ok(await stat(join(desktop, result.name)));
});

test('unwritable diagnostics storage does not block work or exporting the environment', async t => {
  const dir = await temporary(t);
  const file = join(dir, 'blocked');
  await writeFile(file, 'untouched');
  const stop = startDiagnostics(file, '1.1.0');
  t.after(stop);
  logEvent('begin');
  const { dropped } = await scanLogs(() => {});
  assert.ok(dropped > 0);
  assert.equal(await readFile(file, 'utf8'), 'untouched');
});
