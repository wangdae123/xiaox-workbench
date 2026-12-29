// Only synthetic attachments in a private temporary inbox. No iLink client.
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { mkdtemp, readFile, readdir, realpath, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';
import { Assistant } from '../panel/wechat/actions.js';
import { runtime, workspace } from '../panel/jobs.js';

function example(kind, input) {
  const result = spawnSync(runtime, ['-B', join(workspace, 'tests/test_wechat_document.py'), ...(kind ? [kind] : [])], {
    input, env: { ...process.env, PYTHONPATH: join(workspace, 'processors') }, windowsHide: true,
  });
  assert.equal(result.status, 0, result.stderr?.toString());
  return kind ? result.stdout : JSON.parse(result.stdout).blocks;
}

export async function smoke(ctx) {
  const path = await realpath(await mkdtemp(join(tmpdir(), 'xiaox-edit-test-')));
  const outputs = [], replies = [];
  let source;
  const state = { selection: [], preferences: { chat: true }, roots: [], tasks: [] };
  const api = {
    download: async () => source,
    text: async (_, context, message) => replies.push(message),
    file: async (_, context, name, data) => outputs.push({ name, data }),
  };
  const a = new Assistant({ ctx, state, api, signal: new AbortController().signal, async save() {}, log() {},
    inbox: { id: 'inbox', path, write: true, send: true, model: true } });
  const chat = (text, file) => a.handle({ context_token: 'local', item_list: [
    ...(file ? [{ type: 4, file_item: { file_name: file } }] : []), { type: 1, text_item: { text } },
  ] });
  try {
    source = example('docx');
    await chat('', '测试.docx');
    const original = state.selection[0];
    await chat('修改 1 把春江小学改成春江中学');
    assert.deepEqual(await readFile(join(path, original.name)), source);
    assert.equal(outputs.at(-1).name, '测试_修改版.docx');
    assert.equal(example(null, outputs.at(-1).data).W1, '项目名称：春江中学');
    await chat('继续修改 把工期30天改成工期45天');
    const revised = example(null, outputs.at(-1).data);
    assert.equal(revised.W1, '项目名称：春江中学');
    assert.equal(revised.W2, '工期45天');
    assert.equal(outputs.at(-1).name, '测试_修改版2.docx');
    source = example('xlsx');
    await chat('修改 1 把 B2 改成 8，在 D2 写入公式 =B2*C2', '报价.xlsx');
    const cells = example(null, outputs.at(-1).data);
    assert.equal(cells['S1!B2'], '8');
    assert.equal(cells['S1!D2'], '=B2*C2');
    source = example('pdf');
    await chat('', '文字.pdf');
    await chat('修改 1 只把第1页的春江小学全部改成春江中学');
    assert.equal(outputs.at(-1).name, '文字_修改版.pdf');
    assert.ok(Object.values(example(null, outputs.at(-1).data)).includes('春江中学消防工程'));
    assert.equal(outputs.length, 4);
    if (!ctx.mock) return;
    const last = state.selection[0];
    ctx.fail = true;
    await assert.rejects(chat('修改 1 把中学改成小学'), /未收到完整/);
    assert.equal(state.selection[0], last);
    assert.equal(outputs.length, 4);
    ctx.fail = false;
    const send = api.file;
    api.file = async () => { throw Error('network'); };
    await assert.rejects(chat('修改 1 把中学改成小学'), /发送 1/);
    assert.notEqual(state.selection[0], last);
    api.file = send;
    await chat('发送 1');
    assert.ok(Object.values(example(null, outputs.at(-1).data)).includes('春江小学消防工程'));

    source = example('docx');
    await chat('', '二号.docx');
    const before = outputs.length;
    const count = (await readdir(path)).length;
    await assert.rejects(chat('继续修改 把工期改成45天'), /上一版.*文字.*当前选中.*二号/);
    ctx.override = [{ id: 'W1', old: '小学', new: '中学' }, { id: 'W2', old: '30', new: '99' }];
    await assert.rejects(chat('修改 1 只把春江小学改为春江中学，工期不变'), /范围/);
    ctx.override = [{ id: 'W2', old: '30', new: '45' }];
    await chat('润色 1');
    assert.match(replies.at(-1), /拟修改 1 处.*\n.*工期30天.*工期45天/);
    const pin = () => replies.at(-1).match(/确认 (\d{6})/u)[1];
    const cancelled = pin();
    await chat('取消');
    await assert.rejects(chat('确认 ' + cancelled), /确认码/);
    await chat('润色 1');
    const confirmed = pin();
    assert.equal(outputs.length, before);
    assert.equal((await readdir(path)).length, count);
    ctx.fail = true;
    await chat('确认 ' + confirmed);
    assert.equal(outputs.length, before + 1);
    assert.equal(example(null, outputs.at(-1).data).W2, '工期45天');
    await assert.rejects(chat('确认 ' + confirmed), /确认码/);
  } finally {
    await rm(path, { recursive: true, force: true });
  }
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const calls = [];
  const ctx = { mock: true, get: key => key === 'llm' && ({
    listModels: async () => [{ id: 'deepseek-flash' }],
    async *stream(options) {
      assert.equal(options.tools, undefined);
      assert.ok(options.provider === 'deepseek-account' || (ctx.fail && options.provider === 'deepseek-official'));
      const input = JSON.parse(options.messages[0].content[0].text);
      if (!input.blocks) {
        yield { type: 'text-delta', text: '{"action":"edit"}' };
        return;
      }
      calls.push(input.kind);
      assert.ok(!JSON.stringify(input).includes('private'));
      if (ctx.fail) return;
      if (input.instruction.includes('第1页')) {
        assert.deepEqual(Object.keys(input.blocks), ['P1.1', 'P1.2']);
        assert.ok(!JSON.stringify(input).includes('第二页正文'));
      }
      const edits = ctx.override ?? (input.kind === 'xlsx' ? [{ id: 'S1!B2', old: '3', new: '8' }, { id: 'S1!D2', old: '', new: '=B2*C2' }]
        : input.kind === 'docx' ? input.previous ? [{ id: 'W2', old: '30', new: '45' }] : [{ id: 'W1', old: '小学', new: '中学' }]
        : [{ id: Object.keys(input.blocks).find(id => input.blocks[id].includes('春江')),
          old: input.previous ? '中学' : '小学', new: input.previous ? '小学' : '中学' }]);
      yield { type: 'text-delta', text: JSON.stringify({ edits }) };
    },
  }) };
  await smoke(ctx);
  assert.deepEqual(calls, ['docx','docx','xlsx','pdf','pdf','pdf','pdf','docx','docx','docx']);
  console.log('DOCX, XLSX, PDF, follow-up, no-model refusal and recovery passed.');
}
