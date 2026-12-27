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
import { getJob, runtime, workspace } from '../panel/jobs.js';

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
  state.roots.push({ ...folder, send: true, model: true });
  const qr = await render({ qr: 'https://example.org/local-test' });
  assert.equal(qr.toString('hex', 0, 8), '89504e470d0a1a0a');
  const pdf = join(root, '测试楼_建筑_首层平面图.pdf');
  await promisify(execFile)(runtime, ['-c', [
    'import sys',
    'from PIL import Image, ImageDraw',
    'im=Image.new("RGB",(900,600),"white")',
    'ImageDraw.Draw(im).rectangle((250,300,800,500),outline="black",width=4)',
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
  console.log('Local QR, PDF crop, drawing ZIP/CSV, preview and XLS passed.');
} finally {
  for (const task of state.tasks) {
    const group = task.kind === 'equipment' ? '02_equipment_lists' : '03_drawings';
    await rm(join(workspace, group, 'batches', task.id), { recursive: true, force: true });
  }
  await rm(root, { recursive: true, force: true });
}
