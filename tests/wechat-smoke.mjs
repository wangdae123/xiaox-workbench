// Real local workers, synthetic documents, no live network, no changes to the installed plugin.
import assert from 'node:assert/strict';
import { execFile } from 'node:child_process';
import { mkdir, mkdtemp, realpath, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { setTimeout as delay } from 'node:timers/promises';
import { promisify } from 'node:util';
import { Assistant } from '../panel/wechat/actions.js';
import { authorize, render } from '../panel/wechat/files.js';
import { createLookup, getJob, runtime, workbenchOverview, workspace } from '../panel/jobs.js';

const root = await realpath(await mkdtemp(join(tmpdir(), 'xiaox-wx-test-')));
const log = [];
const outputs = [];
const state = { preferences: {}, roots: [], sequence: 0, selection: [], tasks: [] };
const agent = new Assistant({
  ctx: { get: () => null }, state, signal: new AbortController().signal,
  inbox: { id: 'inbox', path: join(root, 'inbox') },
  api: {
    text: async (_, context, text) => log.push(text),
    file: async (_, context, name, bytes, image) => outputs.push({ name, bytes, image }),
  },
  log() {}, async save() {},
});
const send = text => agent.handle({ context_token: 'synthetic', item_list: [{ type: 1, text_item: { text } }] });
async function wait(status) {
  const task = state.tasks.at(-1);
  const start = Date.now();
  while (Date.now() - start < 120000) {
    const job = await getJob(task.kind, task.id);
    if (job.status === status) {
      await agent.tick();
      return;
    }
    assert.ok(!['paused', 'failed', 'partial'].includes(job.status), job.message || job.status);
    await delay(150);
  }
  assert.fail('等待批次超时');
}
try {
  await mkdir(agent.inbox.path);
  const folder = await authorize(root, [], join(workspace, 'private'));
  state.roots.push(folder);
  const qr = await render({ qr: 'https://example.org/local-test' });
  assert.equal(qr.toString('hex', 0, 8), '89504e470d0a1a0a');
  const pdf = join(root, '测试楼_建筑_首层平面图.pdf');
  await promisify(execFile)(runtime, ['-c', [
    'import sys',
    'from PIL import Image, ImageDraw',
    'im=Image.new("RGB",(480,360),"white")',
    'ImageDraw.Draw(im).rectangle((60,40,200,130),outline="black",width=4)',
    'im.save(sys.argv[1], "PDF")',
  ].join('\n'), pdf]);
  await send('查找 首层');
  await send('截图 1 1 右下');
  assert.equal(outputs[0].image, true);
  assert.equal(outputs[0].bytes.toString('hex', 0, 8), '89504e470d0a1a0a');
  await send('整理图纸 1');
  await wait('completed');
  assert.ok(outputs.some(o => o.name.endsWith('.zip') && o.bytes.toString('ascii', 0, 2) === 'PK'), log.join('\n'));
  assert.ok(outputs.some(o => o.name.endsWith('.csv')));
  await writeFile(join(root, '样例设备.csv'), '设备名称,规格型号,数量,消防系统\n室内消火栓,SN65,2,消火栓系统\n');
  await send('查找 样例设备');
  await send('设备清单 1');
  await wait('preview');
  assert.match(log.at(-1), /室内消火栓/);
  await send('导出 2');
  await wait('completed');
  assert.equal(outputs.at(-1).bytes.toString('hex', 0, 8), 'd0cf11e0a1b11ae1');

  // Keep the real batch, PDF renderer, geometry, ZIP and WeChat preview.
  // Only the model reply is synthetic. The room sits near the top left.
  agent.backend = { ...agent.backend, createLookup: args => createLookup(args, async request => {
    assert.deepEqual(request.targets, ['发电机房']);
    assert.ok(request.images[0].startsWith('iVBORw0KGgo'));
    return { complete: true, lines: [{ text: '柴油发电机房', box: [210, 210, 330, 260] }] };
  }) };
  await send('查图 1 发电机房');
  await wait('completed');
  const id = state.tasks.at(-1).id;
  const overview = await workbenchOverview({ lookup: id });
  assert.ok(overview.drawingBatches.some(batch => batch.id === state.tasks[0].id));
  const lookup = overview.current.lookup;
  assert.equal(lookup.id, id);
  assert.equal(lookup.counts.hits, 1);
  assert.equal(lookup.counts.estimated, 0);
  assert.match(lookup.artifacts[0], /^04_drawing_lookup\/output\/.*\.zip$/u);
  assert.match(outputs.at(-2).name, /标框图纸\.zip$/u);
  assert.equal(outputs.at(-2).bytes.toString('ascii', 0, 2), 'PK');
  const detail = outputs.at(-1);
  assert.equal(detail.name, '图纸局部.png', log.join('\n'));
  assert.equal(detail.bytes.toString('hex', 0, 8), '89504e470d0a1a0a');
  await send('局部 3 1');
  assert.notEqual(outputs.at(-1), detail);
  assert.deepEqual(outputs.at(-1).bytes, detail.bytes);
  console.log('Local QR, PDF crop, drawing ZIP/CSV, lookup, marked ZIP, detail, preview and XLS passed.');
} finally {
  const groups = { equipment: '02_equipment_lists', drawings: '03_drawings', lookup: '04_drawing_lookup' };
  for (const task of state.tasks) {
    await rm(join(workspace, groups[task.kind], 'batches', task.id), { recursive: true, force: true });
  }
  await rm(root, { recursive: true, force: true });
}
