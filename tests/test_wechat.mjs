import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createHash } from 'node:crypto';
import { createReadStream } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { mkdir, mkdtemp, link as hardlink, readFile, readdir, realpath, rm, stat, symlink, truncate, writeFile } from 'node:fs/promises';
import { setTimeout as delay } from 'node:timers/promises';
import { Assistant } from '../panel/wechat/actions.js';
import { command, interpret } from '../panel/wechat/intent.js';
import { link, limit, bounded } from '../panel/wechat/ilink.js';
import { addFile, authorize, locate, readChosen, search, supported, withChosen } from '../panel/wechat/files.js';
import { accepts, service } from '../panel/wechat/service.js';

const account = { owner: 'me', bot: 'bot', token: 'private-token' };
const message = text => ({ message_type: 1, message_id: '01', from_user_id: 'me', to_user_id: 'bot',
  context_token: 'ctx', item_list: [{ type: 1, text_item: { text } }] });
const signal = new AbortController().signal;
async function fixture(t) {
  const temp = await realpath(await mkdtemp(join(tmpdir(), 'xiaox-wechat-test-')));
  t.after(() => rm(temp, { recursive: true, force: true }));
  const folders = ['甲', '乙', '收件箱'].map(s => join(temp, s));
  await Promise.all(folders.map(folder => mkdir(folder)));
  const dir = join(temp, 'storage');
  const roots = await Promise.all(folders.map(root => authorize(root, [], dir)));
  const inbox = { ...roots.pop(), id: 'inbox', model: false };
  const state = { roots, account, selection: [], tasks: [], preferences: { chat: true }, sequence: 0 };
  const texts = [], files = [];
  const api = { text: async (_, context, text) => texts.push(text),
    file: async (_, context, name, bytes, image) => files.push({ name, bytes, image }),
    download: async () => Buffer.from('received') };
  const assistant = new Assistant({ ctx: {}, state, inbox, signal, api, log() {}, async save() {} });
  const send = text => assistant.handle(message(text));
  return { assistant, send, state, dir, temp, roots, inbox, texts, files };
}

test('numbered menu shows short local help without acting on file or task numbers', async t => {
  const { assistant, state, send, texts, files } = await fixture(t);
  assistant.planner = async () => assert.fail('menu should not need the model');
  await send('菜单');
  const menu = texts.at(-1);
  const rows = menu.split('\n').filter(line => /^\d+\./u.test(line));
  assert.equal(rows.length, 7);
  assert.ok(menu.length < 180);
  for (const [index, row] of rows.entries()) {
    const number = String(index + 1);
    assert.ok(row.startsWith(number + '. '));
    await send(number);
    assert.equal(texts.at(-1).split('\n')[0], row.split('　')[0]);
    assert.match(texts.at(-1), /回复“菜单”返回/);
  }
  await send('9');
  assert.equal(texts.at(-1), menu);
  await send('菜单 1');
  assert.match(texts.at(-1), /整理图纸 1/);
  assert.match(texts.at(-1), /查图 3/);
  assert.match(texts.at(-1), /局部 4 1/);
  await send('任务');
  assert.match(texts.at(-1), /还没有微信任务/);
  assert.equal(command('1'), null);
  assert.deepEqual(files, []);
  assert.deepEqual(state.tasks, []);
});

test('accepts only private inbound messages from the QR owner', () => {
  assert.ok(accepts(account, message('菜单')));
  for (const change of [{ message_type: 2 }, { from_user_id: 'someone' }, { group_id: 'group' },
    { context_token: '' }, { to_user_id: 'other-bot' }])
    assert.equal(accepts(account, { ...message('菜单'), ...change }), false);
});

test('iLink wire format, 64-bit ids, encrypted uploads and safe download URLs', async () => {
  const messages = [];
  let encrypted;
  const api = link(signal, async (url, options) => {
    assert.equal(options.redirect, 'error');
    if (url instanceof URL) {
      assert.equal(options.headers?.Authorization, undefined);
      if (url.pathname.endsWith('upload')) {
        encrypted = options.body;
        return new Response(null, { headers: { 'x-encrypted-param': 'ticket' } });
      }
      return new Response(encrypted);
    }
    assert.equal(options.headers.Authorization, 'Bearer private-token');
    const data = JSON.parse(options.body);
    if (url.endsWith('getupdates')) return new Response('{"msgs":[{"message_id":9223372036854775807}]}');
    if (url.endsWith('getuploadurl')) {
      assert.equal(data.to_user_id, 'me');
      assert.equal(data.filesize, 16);
      return Response.json({ upload_param: 'upload' });
    }
    messages.push(data.msg);
    return Response.json({ ret: 0 });
  });
  assert.equal((await api.updates(account, '')).msgs[0].message_id, '9223372036854775807');
  for (const image of [false, true]) {
    const bytes = Buffer.from('test file');
    await api.file(account, 'ctx', 'sample.pdf', bytes, image);
    assert.notDeepEqual(encrypted, bytes);
    const msg = messages.at(-1);
    assert.equal(msg.context_token, 'ctx');
    assert.equal(msg.to_user_id, 'me');
    assert.equal(msg.item_list[0].type, image ? 2 : 4);
    assert.deepEqual(await bounded(api.download(msg.item_list[0])), bytes);
  }
  await assert.rejects(bounded(api.download({ type: 2, image_item: { media: { full_url: 'https://localhost/path' } } })), /地址/);
  await assert.rejects(api.updates({ ...account, baseurl: 'https://weixin.qq.com.evil.invalid' }, ''), /地址/);
  await assert.rejects(bounded([Buffer.alloc(8), Buffer.alloc(4)], 10), /限制/);
  await assert.rejects(api.file(account, 'ctx', 'big.pdf', { length: limit + 1 }), /限制/);
});

test('multiple roots prevent traversal, aliasing, replacement, hidden paths and overwrites', async t => {
  const { temp, roots, dir, files, send, texts } = await fixture(t);
  const [first, second] = roots;
  const path = join(first.path, '原件.pdf');
  await writeFile(path, 'pdf');
  await writeFile(join(first.path, '.hidden.pdf'), 'private');
  const outside = join(temp, '其他.pdf');
  await writeFile(outside, 'private');
  await hardlink(outside, join(first.path, '别名.pdf'));
  if (process.platform !== 'win32') await symlink(outside, join(first.path, '链接.pdf'));
  assert.equal((await search(roots, 'pdf', signal)).matches.length, 1);
  await assert.rejects(authorize(temp, roots, dir));
  for (const name of ['../其他.pdf', '别名.pdf', '链接.pdf', '.hidden.pdf', '子目录/../原件.pdf'])
    await assert.rejects(locate(first, name));
  const entry = await locate(first, '原件.pdf');
  first.send = false;
  await send('查找 原件');
  await assert.rejects(send('发送 1'), /权限/);
  first.send = true;
  await send('发送 1');
  assert.equal(files.at(-1).bytes.toString(), 'pdf');
  second.write = true;
  await send('复制 1 到 2');
  const pin = texts.at(-1).match(/确认 (\d{6})/u)[1];
  await send('确认 ' + pin);
  assert.equal(await readFile(join(second.path, '原件.pdf'), 'utf8'), 'pdf');
  await assert.rejects(send('确认 ' + pin), /确认码/);
  await send('复制 1 到 2');
  await assert.rejects(send('确认 ' + texts.at(-1).match(/确认 (\d{6})/u)[1]), /未覆盖/);
  await writeFile(path, 'different');
  await assert.rejects(readChosen(first, entry));
  await assert.rejects(send('发送 1'));
  roots.shift();
  await assert.rejects(send('截图 1'), /撤销/);
});

test('untrusted attachment names and inbox authorization', async t => {
  const { assistant, send, state, files } = await fixture(t);
  for (const name of ['../file.pdf','..\\file.pdf','C:foo.pdf','.hidden.txt','NUL.txt','x.cmd','a.pdf:secret.txt'])
    assert.ok(!supported(name));
  const upload = file_name => assistant.handle({ ...message(''), item_list: [{ type: 4, file_item: { file_name } }] });
  await assert.rejects(upload('../file.pdf'));
  await upload('a.pdf');
  assert.equal(state.selection[0].root, 'inbox');
  await send('发送 1');
  assert.equal(files[0].bytes.toString(), 'received');
  await assert.rejects(send('极速整理 1'), /识别授权/);
});

test('screen requires explicit local option, one-time confirmation and can be cancelled', async t => {
  const { assistant, send, state, texts, files } = await fixture(t);
  assistant.preview = async options => { assert.ok(options.screen); return Buffer.from('local'); };
  await assert.rejects(send('电脑截屏'), /权限/);
  state.preferences.screen = true;
  await send('电脑截屏');
  const pin = texts.at(-1).match(/确认 (\d{6})/u)[1];
  await send('取消');
  await assert.rejects(send('确认 ' + pin));
  assert.equal(files.length, 0);
  await send('电脑截屏');
  await send('确认 ' + texts.at(-1).match(/确认 (\d{6})/u)[1]);
  assert.equal(files.length, 1);
});

test('edit instructions distinguish file selection, page and cell numbers from modification requests', async t => {
  assert.deepEqual(command('修改 2 把第1页的春江小学改为中学'), { action: 'edit', index: 2, instruction: '把第1页的春江小学改为中学' });
  assert.equal(command('请帮我把第1页的春江小学改成春江中学').index, undefined);
  assert.equal(command('继续修改 把B2改成8').instruction, '把B2改成8');
  assert.equal(command('润色 1').instruction, '润色');
  assert.equal(command('修改文件可以吗').action, 'answer');
  assert.equal(command('文件夹截图 1').action, 'folder');
  const { assistant, send, state, roots } = await fixture(t);
  await writeFile(join(roots[0].path, '原件.docx'), 'unused');
  state.selection = [await locate(roots[0], '原件.docx')];
  assistant.planner = async () => ({ action: 'edit', instruction: 'rewrite', index: 1 });
  await assert.rejects(send('这个文件有几页'), /请说明/);
  state.selection.push(state.selection[0]);
  await assert.rejects(send('请帮我把第1页的校名改成春江小学'), /编号/);
  roots[0].model = false;
  await assert.rejects(send('修改 1 更新日期'), /授权/);
  roots[0].model = true;
  await writeFile(join(roots[0].path, '原件.docx'), 'updated source');
  await assert.rejects(send('修改 1 更新日期'), /变动/);
});

test('DSH interprets natural language without granting any agent tools or screen access', async () => {
  let result = { action: 'find', query: '教学楼' };
  const ctx = { get: name => {
    assert.equal(name, 'llm');
    return { listModels: async () => [{ id: 'deepseek-flash' }],
      async *stream(options) {
        assert.equal(options.tools, undefined);
        assert.equal(options.provider, 'deepseek-account');
        yield { type: 'text-delta', text: JSON.stringify(result) };
        yield { type: 'finish', reason: 'stop' };
      } };
  } };
  assert.deepEqual(await interpret(ctx, '找教学楼', {}, signal), result);
  for (const action of ['screen','copy','confirm','export','terminal','permission']) {
    result = { action };
    await assert.rejects(interpret(ctx, 'test', {}, signal));
  }
});

test('preview requires all classifications and job numbers are local to this binding', async t => {
  const { assistant, state, send, roots, texts } = await fixture(t);
  roots[0].send = true;
  let exported;
  const job = { kind: 'equipment', project: '样例', status: 'preview', unknown: [{ id: 5, name: '设备' }, { id: 8, name: '设备2' }],
    options: ['甲', '乙'], rows: [] };
  assistant.backend = { getJob: async () => job, exportJob: async args => { exported = args; } };
  await assistant.track({ ...job, id: 'test' }, [roots[0]], 'ctx');
  await assistant.tick();
  assert.match(texts.at(-1), /待分类 2 项/);
  await assert.rejects(send('导出 1 2'));
  await assert.rejects(send('导出 1 1,3'));
  await assert.rejects(send('结果 2'));
  assert.equal(exported, undefined);
  await send('导出 1 2,1');
  assert.deepEqual(exported, { id: 'test', systems: { 5: '乙', 8: '甲' } });
  roots[0].send = false;
  await assert.rejects(send('结果 1'), /关闭/);
});

test('binding, QR privacy, duplicate suppression, pause, persistence and unbind', async t => {
  const { dir, roots } = await fixture(t);
  const replies = [];
  let consumed = false;
  const transport = signal => ({
    qr: async () => ({ qrcode: 'private-code', qrcode_img_content: 'qr-url' }),
    poll: async () => ({ status: 'confirmed', ilink_user_id: 'me', ilink_bot_id: 'bot', bot_token: 'private-token' }),
    updates: async () => {
      if (consumed) return delay(10000, {}, { signal });
      consumed = true;
      return { msgs: [{ ...message('菜单'), message_id: 'old', create_time_ms: 1000 }, message('菜单'), message('菜单'), { ...message('菜单'), message_id: '02', from_user_id: 'other' }],
        get_updates_buf: 'cursor' };
    },
    text: async (_, context, text) => replies.push(text),
  });
  const create = () => service({}, { dir, transport, picker: async () => roots[0].path, preview: async () => Buffer.from('png') });
  const first = create();
  t.after(() => first.close());
  assert.equal((await first.command({ op: 'status' })).status, 'offline');
  const qr = await first.command({ op: 'connect' });
  assert.match(qr.qr, /^data:image/);
  assert.ok(!JSON.stringify(qr).includes('private-code'));
  for (let i = 0; i < 60 && !replies.length; i++) await delay(50);
  const value = await first.command({ op: 'add', path: '/' });
  assert.equal(value.roots[0].path, roots[0].path);
  assert.deepEqual(value.preferences, { chat: true, screen: true, inboxModel: true });
  for (const key of ['send', 'write', 'model']) assert.equal(value.roots[0][key], true);
  assert.equal(value.status, 'online');
  assert.ok(!JSON.stringify(value).includes('private-token'));
  assert.equal(replies.length, 1);
  assert.equal((await first.command({ op: 'pause' })).status, 'paused');
  first.close();
  const file = join(dir, 'state.json');
  if (process.platform !== 'win32') assert.equal((await stat(file)).mode & 0o777, 0o600);
  assert.equal(JSON.parse(await readFile(file, 'utf8')).cursor, 'cursor');
  const second = create();
  t.after(() => second.close());
  assert.equal((await second.command({ op: 'status' })).status, 'paused');
  assert.equal((await second.command({ op: 'resume' })).status, 'online');
  assert.equal((await second.command({ op: 'unbind' })).bound, false);
  assert.ok(!(await readFile(file, 'utf8')).includes('private-token'));
});

test('upgrade enables all features on selected folders without resuming or dropping the existing binding', async t => {
  const { state, dir } = await fixture(t);
  await mkdir(dir);
  const path = join(dir, 'state.json');
  const stored = { ...state, account: { ...account, bucket: 'local' }, paused: true, cursor: 'old-cursor', seen: ['one'], events: [],
    preferences: { chat: false, screen: false, inboxModel: false },
    roots: state.roots.map(r => ({ ...r, send: false, write: false, model: false })),
    tasks: [{ no: 1, roots: [state.roots[0].id] }] };
  await writeFile(path, JSON.stringify(stored));
  const bot = service({}, { dir, transport: () => assert.fail('paused account must not connect') });
  t.after(() => bot.close());
  const status = await bot.command({ op: 'status' });
  assert.equal(status.status, 'paused');
  assert.equal(status.bound, true);
  const expected = { ...stored, preferences: { chat: true, screen: true, inboxModel: true }, roots: state.roots };
  assert.deepEqual(JSON.parse(await readFile(path, 'utf8')), expected);
  for (const op of ['permission', 'option', 'test-folder']) {
    await assert.rejects(bot.command({ op, key: 'send', id: state.roots[0].id, enabled: false }), /未知/);
  }
  const after = await bot.command({ op: 'remove', id: stored.roots[0].id });
  assert.deepEqual(after.roots, [state.roots[1]]);
  assert.equal(after.status, 'paused');
  assert.deepEqual(JSON.parse(await readFile(path, 'utf8')).tasks, []);
});

test('inbox reports visible files and opens only the bound folder without deleting anything', async t => {
  const { state, dir, temp } = await fixture(t);
  await mkdir(dir);
  const path = join(dir, 'sample', '微信收件箱');
  await writeFile(join(dir, 'state.json'), JSON.stringify({
    ...state, account: { ...account, bucket: 'sample' }, events: [], paused: true,
  }));
  const opened = [];
  const bot = service({}, { dir, openFolder: async target => opened.push(target) });
  t.after(() => bot.close());
  const initial = await bot.command({ op: 'open-inbox', path: temp });
  assert.equal(initial.inboxCount, 0);
  assert.equal(initial.status, 'paused');
  assert.deepEqual(opened, [path]);
  await writeFile(join(path, 'sample.pdf'), 'local copy');
  await writeFile(join(path, '.DS_Store'), 'metadata');
  await mkdir(join(path, 'subfolder'));
  const next = await bot.command({ op: 'open-inbox' });
  assert.equal(next.inboxCount, 1);
  assert.ok(!JSON.stringify(next).includes('sample.pdf'));
  assert.equal(await readFile(join(path, 'sample.pdf'), 'utf8'), 'local copy');
  await rm(join(path, 'sample.pdf'));
  assert.equal((await bot.command({ op: 'status' })).inboxCount, 0);
  if (process.platform !== 'win32') {
    await rm(path, { recursive: true });
    await symlink(temp, path);
    await assert.rejects(bot.command({ op: 'open-inbox' }), /无法打开/);
    assert.equal(opened.length, 2);
  }
  await bot.command({ op: 'unbind' });
  await assert.rejects(bot.command({ op: 'open-inbox' }), /绑定/);
});

test('long jobs post one halfway update and suppress repeat delivery after completion', async t => {
  const { assistant, state, roots, texts, send } = await fixture(t);
  roots[0].send = true;
  roots[0].model = true;
  const job = { id: 'draw1', project: '样例', kind: 'drawings', status: 'running', progress: { completed: 5, total: 10 } };
  assistant.backend = {
    getJob: async () => job,
    createLookup: async args => {
      assert.equal(args.sourceId, 'draw1');
      assert.equal(args.terms, '发电机房');
      return { ...job, id: 'lookup1', kind: 'lookup', status: 'running' };
    },
  };
  await assistant.track(job, [roots[0]], 'ctx');
  await assistant.tick();
  await assistant.tick();
  assert.equal(texts.length, 2);
  job.status = 'completed';
  job.progress = null;
  await assistant.tick();
  await assistant.tick();
  assert.equal(texts.length, 3);
  roots[0].model = false;
  await assert.rejects(send('查图 1 发电机房'), /识别授权/);
  roots[0].model = true;
  await send('查图 1 发电机房');
  assert.equal(state.tasks[1].id, 'lookup1');
  assert.deepEqual(state.tasks[1].roots, state.tasks[0].roots);
});

test('an upload failure retains results and allows an explicit resend', async t => {
  const { assistant, roots, texts, files, send } = await fixture(t);
  const path = join(roots[0].path, 'result.zip');
  await writeFile(path, 'test');
  roots[0].send = true;
  const job = { id: 'batch', project: '样例', kind: 'drawings', status: 'completed', artifacts: ['result.zip'] };
  assistant.backend = { getJob: async () => job, artifactPath: async () => path };
  const upload = assistant.api.file;
  assistant.api.file = async () => { throw Error('private upload URL'); };
  await assistant.track(job, [roots[0]], 'ctx');
  await assistant.tick();
  assert.match(texts.at(-1), /结果 1/);
  assert.ok(!texts.at(-1).includes('private'));
  assistant.api.file = upload;
  await send('结果 1');
  assert.equal(files[0].name, 'result.zip');
});

test('screen aliases always require a current confirmation, ambiguous requests do not capture', async t => {
  const { assistant, send, state, texts, files } = await fixture(t);
  state.preferences.screen = true;
  let captures = 0;
  assistant.preview = async ({ screen }) => { assert.equal(screen, true); captures++; return Buffer.from('mock'); };
  await send('发截图给我');
  assert.match(texts.at(-1), /列表截图/);
  for (const text of ['电脑截图', '发张电脑屏幕截图给我', '帮我把当前桌面截个图发来', '截屏']) {
    await send(text);
    assert.match(texts.at(-1), /60 秒/);
  }
  assert.equal(captures, 0);
  await send(texts.at(-1).match(/确认 (\d{6})/u)[1]);
  assert.equal(captures, 1);
  assert.equal(files[0].image, true);
  await assert.rejects(send('确认 123456'), /无效/);
});

test('authorized folder pages and current selection produce metadata only, no screen or archive contents', async t => {
  const { assistant, send, roots, texts, files, state, temp } = await fixture(t);
  const root = roots[0];
  for (let i = 1; i <= 11; i++) await writeFile(join(root.path, '模拟图纸' + i + '.zip'), 'private content');
  await writeFile(join(root.path, '.hidden.pdf'), 'hidden');
  let rendered;
  assistant.preview = async (options, bytes) => {
    assert.equal(bytes, undefined);
    assert.deepEqual(Object.keys(options), ['listing']);
    assert.ok(!JSON.stringify(options).includes(temp));
    assert.ok(!JSON.stringify(options).includes('private content'));
    rendered = options.listing;
    return Buffer.from('png');
  };
  await send('列表截图');
  assert.match(texts.at(-1), /请选择授权/);
  root.send = false;
  await assert.rejects(send('文件夹截图 1'), /允许发送/);
  root.send = true;
  await send('第一个文件夹截图');
  assert.equal(rendered.rows.length, 10);
  assert.ok(!rendered.rows.some(row => row.name.includes('.hidden')));
  assert.match(rendered.note, /下一页/);
  await send('文件夹截图 1 2');
  assert.equal(rendered.rows.length, 1);
  assert.equal(rendered.rows[0].name, state.selection[0].name);
  await send('查找 模拟图纸3');
  await send('把刚才的文件列表截图发给我');
  assert.equal(rendered.rows[0].name, '模拟图纸3.zip');
  assert.equal(files.length, 3);
  assert.ok(files.every(f => f.image));
  root.send = false;
  await assert.rejects(send('列表截图'), /未允许/);
  root.send = true;
  await writeFile(join(root.path, '模拟图纸3.zip'), 'new contents');
  await assert.rejects(send('列表截图'), /变动/);
});

test('image delivery failures do not leak provider internals or look like capture failures', async t => {
  const { assistant, send, roots } = await fixture(t);
  roots[0].send = true;
  await writeFile(join(roots[0].path, '测试.pdf'), 'sample');
  assistant.preview = async () => Buffer.from('png');
  assistant.api.file = async () => { throw Error('private cdn URL'); };
  await assert.rejects(send('目录截图 1'), /截图已生成，但微信未确认/);
});

function pageImage(page, window = 123) {
  const first = 1 + (page - 1) * 2;
  return { window, page, pages: 4, count: 10, first, last: first + 3, png: 'iVBORw0KGgo=',
    names: Array.from({ length: 4 }, (_, i) => '样例' + (first + i) + '.pdf') };
}

test('real window is preferred, manual page boundaries, row selection, all remaining pages and stop', async t => {
  const { assistant, send, state, roots, files, texts } = await fixture(t);
  const root = roots[0];
  const calls = [];
  state.preferences.screen = true;
  assistant.preview = () => assert.fail('unexpected fallback');
  assistant.planner = () => assert.fail('unexpected model call');
  assistant.browser.capture = async (path, id, page) => {
    assert.equal(path, root.path);
    calls.push([id, page]);
    return pageImage(page);
  };
  await writeFile(join(root.path, '样例4.pdf'), '4');
  root.send = false;
  await assert.rejects(send('文件夹截图 1'), /允许发送/);
  assert.deepEqual(calls, []);
  root.send = true;
  await send('文件夹截图 1');
  await assert.rejects(send('上一页'), /第一页/);
  await send('下一页');
  await assert.rejects(send('发送 1'), /核对/);
  await send('发送 2');
  assert.equal(files.at(-1).bytes.toString(), '4');
  await send('上一页');
  await send('全部截图');
  assert.equal(assistant.browser.series, 'ctx');
  await send('停止截图');
  await assistant.browser.more();
  assert.match(texts.at(-1), /已停止/);
  assert.deepEqual(calls, [[0, 1], [123, 2], [123, 1], [123, 2]]);
  await send('全部截图');
  await assistant.browser.more();
  assert.equal(assistant.browser.series, null);
  assert.equal(assistant.browser.current.page, 4);
  assert.match(texts.at(-1), /最后一页/);
  await assert.rejects(send('下一页'), /最后一页/);
  assert.equal(files.filter(f => f.image).length, 6);
  await send('全部截图 1');
  assert.deepEqual(calls.at(-1), [0, 1]);
  assert.equal(assistant.browser.series, 'ctx');
  await send('停止截图');
});

test('window navigation checks folder identity, rejects non-files and restores the parent page', async t => {
  const { assistant, send, state, roots, files } = await fixture(t);
  const root = roots[0];
  root.send = state.preferences.screen = true;
  const dir = join(root.path, '子文件夹');
  await mkdir(dir);
  await writeFile(join(dir, '图纸.pdf'), 'data');
  assistant.browser.capture = async path => ({ ...pageImage(1), window: path === dir ? 777 : 123,
    names: path === dir ? ['图纸.pdf', '', '', ''] : ['子文件夹', '..', '../图纸.pdf', '.private'] });
  await send('文件夹截图 1');
  await assert.rejects(send('返回上一级'), /授权目录/);
  for (const i of [2, 3, 4]) await assert.rejects(send('打开第' + i + '个'), /核对/);
  await send('打开第 1 个');
  assert.equal(assistant.browser.current.path, dir);
  await send('打开 1');
  assert.equal(files.at(-1).bytes.toString(), 'data');
  await send('返回上一级');
  assert.equal(assistant.browser.current.path, root.path);
  await send('查找 图纸');
  await assert.rejects(send('下一页'), /请先/);
});

test('capture fails closed on gaps, changed windows, stale directory, failed delivery or revoked permission', async t => {
  const { assistant, send, state, roots, files } = await fixture(t);
  const root = roots[0];
  root.send = state.preferences.screen = true;
  assistant.browser.capture = async () => pageImage(1);
  await send('文件夹截图 1');
  for (const bad of [{ ...pageImage(2), first: 6, last: 9 }, pageImage(2, 456),
    { ...pageImage(2), names: ['重排.pdf', '样例4.pdf', '样例5.pdf', '样例6.pdf'] }, { error: 'changed' },
    { ...pageImage(2), png: 'bad' }, { ...pageImage(2), first: 1, last: 4 }]) {
    assistant.browser.capture = async () => bad;
    await assert.rejects(send('下一页'));
    assert.equal(assistant.browser.current.page, 1);
  }
  assistant.browser.capture = async () => pageImage(2);
  const file = assistant.api.file;
  assistant.api.file = async () => { throw Error('failed'); };
  await assert.rejects(send('全部截图'), /未确认/);
  assert.equal(assistant.browser.series, null);
  assistant.api.file = file;
  root.send = false;
  await assert.rejects(send('下一页'), /允许发送/);
  root.send = true;
  assistant.browser.capture = async () => {
    await writeFile(join(root.path, '新增文件.txt'), 'new');
    return pageImage(2);
  };
  await assert.rejects(send('下一页'), /变动/);
  assert.equal(files.length, 1);
});

test('denied accessibility falls back to a clearly labelled, pageable local listing', async t => {
  const { assistant, send, state, roots, files, texts } = await fixture(t);
  const root = roots[0];
  root.send = state.preferences.screen = true;
  for (let i = 1; i <= 11; i++) await writeFile(join(root.path, i + '.txt'), 'x');
  let n = 0;
  assistant.browser.capture = async () => { n++; return { error: 'accessibility' }; };
  assistant.preview = async options => {
    assert.ok(options.listing && !options.screen);
    return Buffer.from('list');
  };
  await send('文件夹截图 1');
  await send('下一页');
  await send('上一页');
  assert.match(texts[0], /辅助功能.*列表图片/);
  assert.equal(n, 1);
  assert.equal(files.length, 3);
});

test('service schedules one remaining page at a time even during long polling', async t => {
  const { state, dir, roots, assistant, files } = await fixture(t);
  roots[0].send = state.preferences.screen = true;
  await mkdir(dir);
  await writeFile(join(dir, 'state.json'), JSON.stringify({ ...state, account: { ...account, bucket: 'test' }, events: [], seen: [] }));
  let sent = false;
  const transport = signal => ({ ...assistant.api, updates: async () => {
    if (sent) return delay(15000, {}, { signal });
    sent = true;
    return { msgs: [message('文件夹截图 1'), { ...message('全部截图'), message_id: '02' }] };
  } });
  const bot = service({}, { dir, transport, capture: async (path, id, page) => pageImage(page) });
  t.after(() => bot.close());
  for (let i = 0; i < 100 && files.length < 4; i++) await delay(50);
  assert.deepEqual(files.map(f => f.name), [1, 2, 3, 4].map(p => '文件夹截图_' + p + '.png'));
});

test('large drawing transfer streams both ways, checks sizes and stages for processing', async t => {
  const { assistant, roots, inbox, state, temp, send } = await fixture(t);
  const name = '测试项目.zip';
  const source = join(roots[0].path, name);
  const full = process.env.XIAOX_TEST_GIB === '1';
  const size = full ? limit : 33 * 1024 ** 2 + 3;
  assert.equal(limit, 1073741824);
  await writeFile(source, 'test fixture');
  await truncate(source, size);
  const entry = await locate(roots[0], name);
  let ticket, content, sent, staged;
  const encryptedSize = size + 16 - size % 16;
  const api = link(signal, async (url, options) => {
    if (url instanceof URL) {
      if (url.pathname.endsWith('/upload')) {
        assert.equal(options.duplex, 'half');
        assert.equal(options.headers['Content-Length'], String(encryptedSize));
        assert.ok(!Buffer.isBuffer(options.body));
        let wire = 0;
        const incoming = (async function* () {
          for await (const chunk of options.body) {
            assert.ok(chunk.length <= 256 * 1024);
            wire += chunk.length;
            // Include a split inside an AES block.
            if (wire === chunk.length) {
              yield chunk.subarray(0, 7);
              yield chunk.subarray(7);
            } else yield chunk;
          }
        })();
        content = new Response(incoming, { headers: { 'content-length': String(encryptedSize) } });
        await assistant.handle({ ...message(''), item_list: [{ type: 4, file_item: { file_name: name, len: String(size),
          media: { aes_key: Buffer.from(ticket.aeskey).toString('base64'), encrypt_query_param: 'test' } } }] });
        assert.equal(wire, encryptedSize);
        return new Response(null, { headers: { 'x-encrypted-param': 'reply' } });
      }
      return content;
    }
    const data = JSON.parse(options.body);
    if (url.endsWith('getuploadurl')) {
      ticket = data;
      assert.equal(ticket.rawsize, size);
      assert.equal(ticket.filesize, encryptedSize);
      return Response.json({ upload_param: 'upload' });
    }
    if (data.msg.item_list[0].type === 4) sent = data.msg.item_list[0];
    return Response.json({ ret: 0 });
  });
  assistant.api = api;
  inbox.model = true;
  state.selection = [entry];
  await send('发送 1');
  assert.equal(sent.file_item.len, String(size));
  const received = state.selection[0];
  assert.equal(received.root, inbox.id);
  assert.equal(received.size, size);
  assistant.backend = { createJob: async (args, options) => {
    staged = join(temp, 'staged.zip');
    await options.stageInput(args.files[0], staged);
    return { id: 'synthetic', kind: args.kind, project: '测试', status: 'running' };
  } };
  await send('整理图纸 1');
  assert.equal((await stat(staged)).size, size);
  const digest = createHash('md5');
  for await (const data of createReadStream(staged)) digest.update(data);
  assert.equal(digest.digest('hex'), ticket.rawfilemd5);
  if (full) t.diagnostic('Peak RSS ' + Math.ceil(process.resourceUsage().maxRSS / 1024) + ' MiB');
});

test('oversize, changed and interrupted transfers do not publish partial files', async t => {
  const { roots, inbox } = await fixture(t);
  const media = { encrypt_query_param: 'test', aes_key: Buffer.alloc(16).toString('base64') };
  const name = '大图纸.pdf';
  const item = { type: 4, file_item: { media, file_name: name, len: String(limit + 1) } };
  let requests = 0;
  const api = link(signal, async () => {
    requests++;
    return new Response(null, { headers: { 'content-length': String(limit + 17) } });
  });
  const receive = async () => addFile(inbox, name, api.download(item), signal);
  await assert.rejects(receive(), /1 GiB/);
  assert.equal(requests, 0);
  delete item.file_item.len;
  await assert.rejects(receive(), /1 GiB/);
  assert.equal(requests, 1);
  async function* broken() {
    yield Buffer.alloc(1234);
    throw Error('interrupted');
  }
  await assert.rejects(addFile(inbox, name, broken(), signal), /interrupted/);
  const controller = new AbortController();
  async function* stopped() {
    yield Buffer.alloc(100);
    controller.abort();
    yield Buffer.alloc(100);
  }
  await assert.rejects(addFile(inbox, name, stopped(), controller.signal));
  assert.deepEqual(await readdir(inbox.path), []);
  const file = join(roots[0].path, name);
  await writeFile(file, Buffer.alloc(2 * 1024 ** 2));
  const entry = await locate(roots[0], name);
  await assert.rejects(withChosen(roots[0], entry, signal, async body => {
    for await (const _ of body.read()) await truncate(file, 0);
  }), /变动/);
});

test('unacknowledged search, inbox and folder lists invalidate numbers across restart', async t => {
  const { assistant, roots, send, state, files, inbox } = await fixture(t);
  state.preferences.screen = true;
  for (const name of ['甲.pdf', '乙.pdf', '样例1.pdf', '样例3.pdf'])
    await writeFile(join(roots[0].path, name), name);
  let disk;
  assistant.save = async () => { disk = structuredClone(state); };
  await send('查找 甲.pdf');
  assert.equal(disk.selection[0].name, '甲.pdf');
  const text = assistant.api.text;
  assistant.api.text = async () => {
    assert.deepEqual(disk.selection, []);
    throw Error('timeout');
  };
  await assert.rejects(send('查找 乙.pdf'), /重新查找/);
  const restarted = new Assistant({ state: disk, inbox, signal, api: assistant.api, log() {}, async save() {} });
  for (const instruction of ['发送 1', '修改 1 改工期', '整理图纸 1', '复制 1 到 2', '截图 1'])
    await assert.rejects(restarted.handle(message(instruction)), /重新查找/);
  assert.equal(files.length, 0);
  await assert.rejects(assistant.handle({ ...message(''), item_list: [
    { type: 4, file_item: { file_name: '收件.pdf' } }] }), /重新查找/);
  assert.deepEqual(state.selection, []);
  assistant.api.text = text;
  assistant.browser.capture = async (_, id, page) => pageImage(page);
  await send('文件夹截图 1');
  const upload = assistant.api.file;
  assistant.api.file = async () => { throw Error('network'); };
  await assert.rejects(send('下一页'), /未确认/);
  await assert.rejects(send('打开第1个'), /重新查找/);
  assert.deepEqual(disk.selection, []);
  assistant.api.file = upload;
  await send('查找 乙.pdf');
  await send('发送 1');
  assert.equal(files.at(-1).name, '乙.pdf');
});

test('offline roots do not block other roots or inbox and cannot trigger implicit sending', async t => {
  const { assistant, roots, inbox, files, texts, send } = await fixture(t);
  const old = roots[1].path;
  roots[1].path = join(old, 'offline');
  await writeFile(join(roots[0].path, '学校.pdf'), 'doc');
  await writeFile(join(inbox.path, '收件.pdf'), 'doc');
  assistant.planner = async () => ({ action: 'send', query: '学校', latest: true });
  await send('帮我发最新的学校文件');
  assert.equal(files.length, 0);
  assert.match(texts.at(-1), /目录不可用.*\n.*学校.pdf/);
  await send('发送 1');
  await send('查找 收件');
  assert.match(texts.at(-1), /目录不可用.*\n.*收件.pdf/);
  await assert.rejects(send('查找 不存在'), /目录不可用/);
  roots[1].path = old;
  await send('帮我发最新的学校文件');
  assert.deepEqual(files.map(f => f.name), ['学校.pdf', '学校.pdf']);
});

test('manual delivery completes the automatic round, retry only sends missing artifacts', async t => {
  const { assistant, roots, state, files, send } = await fixture(t);
  const paths = ['out.zip', 'out.csv'];
  for (const name of paths) await writeFile(join(roots[0].path, name), name);
  const job = { id: 'task', kind: 'drawings', status: 'completed', artifacts: paths };
  assistant.backend = { getJob: async () => job, artifactPath: async (_, id, name) => join(roots[0].path, name) };
  await assistant.track(job, [roots[0]], 'ctx');
  await send('结果 1');
  await assistant.tick();
  assert.deepEqual(files.map(f => f.name), paths);
  const upload = assistant.api.file;
  assistant.api.file = async (...args) => {
    if (args[2] === 'out.csv') throw Error('failed');
    return upload(...args);
  };
  await send('结果 1');
  assert.equal(state.tasks[0].watching, true);
  assistant.api.file = upload;
  state.tasks = structuredClone(state.tasks);
  state.tasks[0].retry.at = 0;
  await assistant.tick();
  await assistant.tick();
  assert.deepEqual(files.map(f => f.name), [...paths, ...paths]);
  assert.equal(state.tasks[0].watching, false);
});

test('temporary read and notification failures back off, persist and recover separately', async t => {
  const { assistant, roots, state, send, texts } = await fixture(t);
  const job = { id: 'task', kind: 'drawings', status: 'running' };
  let reads = 0;
  assistant.backend = { getJob: async () => { reads++; throw Error('transient'); } };
  await assistant.track(job, [roots[0]], 'ctx');
  await assistant.tick();
  await assistant.tick();
  assert.equal(reads, 1);
  state.tasks = structuredClone(state.tasks);
  const task = state.tasks[0];
  assert.equal(task.watching, true);
  assert.equal(task.retry.phase, 'read');
  assistant.backend.getJob = async () => job;
  await send('进度 1');
  assert.equal(task.retry, undefined);
  job.status = 'completed';
  const text = assistant.api.text;
  assistant.api.text = async () => { throw Error('offline'); };
  await assistant.tick();
  assert.equal(task.retry.phase, 'delivery');
  assert.equal(task.watching, true);
  assistant.api.text = text;
  task.retry.at = 0;
  await assistant.tick();
  assert.match(texts.at(-1), /已完成/);
  assert.equal(task.watching, false);
  task.watching = true;
  assistant.backend.getJob = async () => { throw Object.assign(Error(), { code: 'ENOENT' }); };
  for (let i = 0; i < 3; i++) {
    await assistant.tick();
    task.retry.at = 0;
  }
  assert.equal(task.watching, false);
  assert.match(task.label, /找不到/);
  task.watching = true;
  roots[0].send = false;
  await assistant.tick();
  assert.equal(task.watching, false);
});

test('service persists invalid numbering on a failed reply and rejects stale pre-upgrade selections', async t => {
  const { state, dir, roots, assistant, files, texts } = await fixture(t);
  await mkdir(dir);
  const path = join(dir, 'state.json');
  for (const name of ['甲.pdf', '乙.pdf']) await writeFile(join(roots[0].path, name), name);
  const selection = [await locate(roots[0], '乙.pdf')];
  await writeFile(path, JSON.stringify({ ...state, account: { ...account, bucket: 'test' }, selection, events: [], seen: [] }));
  const run = async (commands, cursor) => {
    let sent = false;
    const transport = signal => ({ ...assistant.api,
      text: async (_, context, text) => {
        if (text.includes('乙.pdf')) throw Error('network');
        texts.push(text);
      },
      updates: async () => {
        if (sent) return delay(15000, {}, { signal });
        sent = true;
        return { msgs: commands.map((cmd, i) => ({ ...message(cmd), message_id: cursor + i })), get_updates_buf: cursor };
      },
    });
    const bot = service({}, { dir, transport });
    try {
      for (let i = 0; i < 100; i++) {
        const saved = JSON.parse(await readFile(path, 'utf8'));
        if (saved.cursor === cursor) return saved;
        await delay(25);
      }
      assert.fail('No cursor saved');
    } finally { bot.close(); }
  };
  const saved = await run(['发送 1', '查找 甲.pdf', '查找 乙.pdf', '发送 1'], 'one');
  assert.ok(texts.some(text => text.includes('甲.pdf')));
  assert.deepEqual(saved.selection, []);
  assert.equal(saved.selectionUncertain, true);
  await run(['发送 1', '修改 1 校名', '整理图纸 1'], 'two');
  assert.equal(files.length, 0);
  assert.match(texts.at(-1), /重新查找/);
  await run(['查找 甲.pdf', '发送 1'], 'three');
  assert.deepEqual(files.map(f => f.name), ['甲.pdf']);
});
