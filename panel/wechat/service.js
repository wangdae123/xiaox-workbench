import { errorFacts, logEvent } from '../diagnostics.js';
import { createHash, randomUUID } from 'node:crypto';
import { mkdir, readFile, readdir, rename, writeFile, realpath } from 'node:fs/promises';
import { homedir } from 'node:os';
import { dirname, join } from 'node:path';
import { setTimeout as delay } from 'node:timers/promises';
import { openDirectory, workspace } from '../jobs.js';
import { finderPermission } from './folder.js';
import { Assistant } from './actions.js';
import { link, Notice } from './ilink.js';
import { authorize, chooseDirectory, folderPermissions, render, screenPermission } from './files.js';

const storage = join(homedir(), '.xiaox-wechat', createHash('sha256').update(workspace).digest('hex').slice(0, 20));
const features = Object.freeze({ chat: true, screen: true, inboxModel: true });

// Older installations stored individual switches. Only upgrade directories the
// owner already chose. Keep the binding, pause state, cursor and tasks intact.
function enableFeatures(state) {
  let changed = false;
  function enable(target, defaults) {
    if (Object.keys(defaults).some(key => target[key] !== true)) {
      Object.assign(target, defaults);
      changed = true;
    }
  }
  enable(state.preferences, features);
  for (const root of state.roots) enable(root, folderPermissions);
  return changed;
}

const initial = () => ({
  account: null, paused: false, cursor: '', seen: [], roots: [], selection: [], tasks: [], sequence: 0,
  preferences: { ...features }, events: [],
});

export function accepts(account, message) {
  return message?.message_type === 1 && !message.group_id && !!message.context_token
    && message.from_user_id === account.owner && (!message.to_user_id || message.to_user_id === account.bot);
}

export function service(ctx, { dir = storage, transport = link, picker = chooseDirectory, preview = render,
  guard = () => {}, active = () => {}, backend, capture, openFolder = openDirectory } = {}) {
  let state = initial();
  let status = 'offline';
  function connection(next) {
    if (next !== status) logEvent('connection', { status: next });
    status = next;
  }
  let screenAccess = null;
  let finderAccess = null;
  let qr = '';
  let controller;
  let pin;
  let closed = false;
  let chain = Promise.resolve();
  let failed = false;
  const path = join(dir, 'state.json');
  const log = text => {
    state.events.unshift({ time: Date.now(), text });
    state.events.length = Math.min(40, state.events.length);
  };
  function serialize(fn) {
    const result = chain.then(fn);
    chain = result.catch(() => {});
    return result;
  }
  function stop(next) {
    controller?.abort();
    controller = undefined;
    qr = '';
    pin = undefined;
    connection(next);
  }
  async function save() {
    try {
      await mkdir(dir, { mode: 0o700, recursive: true });
      if (await realpath(dir) !== dir) throw Error('Unsafe directory');
      const temp = path + '.' + randomUUID() + '.tmp';
      await writeFile(temp, JSON.stringify(state), { flag: 'wx', mode: 0o600 });
      await rename(temp, path);
    } catch {
      failed = true;
      stop('error');
      throw new Notice('无法保存微信设置，已停止服务。请检查本机存储权限。');
    }
  }
  // Resolve only the local binding's inbox. Never use a path from the client or WeChat.
  function inboxPath() {
    const bucket = state.account?.bucket;
    if (typeof bucket !== 'string' || !/^[a-zA-Z0-9_-]+$/u.test(bucket)) throw new Notice('收件箱位置无效。');
    return join(dir, bucket, '微信收件箱');
  }
  async function ensureInbox(path) {
    for (const folder of [dirname(path), path]) {
      await mkdir(folder, { mode: 0o700, recursive: true });
      if (await realpath(folder) !== folder) throw new Notice('收件箱位置已变动。');
    }
  }
  async function inboxCount() {
    if (!state.account) return null;
    try {
      const path = inboxPath();
      if (await realpath(path) !== path) return null;
      const files = await readdir(path, { withFileTypes: true });
      return files.filter(file => file.isFile() && !file.name.startsWith('.')).length;
    } catch (error) {
      return error.code === 'ENOENT' ? 0 : null;
    }
  }
  function start() {
    if (closed || failed || !state.account || state.paused) return;
    stop('online');
    controller = new AbortController();
    const { signal } = controller;
    const api = transport(signal);
    const inbox = { id: 'inbox', write: true, send: true, model: state.preferences.inboxModel,
      path: inboxPath() };
    const assistant = new Assistant({ ctx, state, inbox, signal, api, save, log, backend, preview, capture });
    async function run(fn) {
      await serialize(async () => {
        signal.throwIfAborted();
        guard();
        active(1);
        try { await fn(); } finally { active(-1); }
      });
    }
    async function receive(response) {
      for (const message of response.msgs ?? []) {
        signal.throwIfAborted();
        if (!accepts(state.account, message)) continue;
        // Ignore delayed commands from before the current binding or sent while paused.
        if (message.create_time_ms && Number(message.create_time_ms) < state.acceptAfter) continue;
        const key = String(message.message_id || message.client_id ||
          createHash('sha256').update(JSON.stringify(message)).digest('hex'));
        if (state.seen.includes(key)) continue;
        // Reserve before executing. On crash don't run remote work a second time.
        state.seen = [...state.seen.slice(-511), key];
        await save();
        try {
          signal.throwIfAborted();
          const start = Date.now();
          logEvent('receive');
          await assistant.handle(message);
          logEvent('handled', { ms: Date.now() - start });
        } catch (error) {
          signal.throwIfAborted();
          logEvent('wechat-error', errorFacts(error));
          const text = error instanceof Notice ? error.message : '操作或回传未完成，请检查文件、网络或回复“任务”查询。';
          log(text);
          await assistant.text(message.context_token, text).catch(() => log('微信回复失败'));
        }
        await save();
      }
      if (response.get_updates_buf && response.get_updates_buf !== state.cursor) {
        state.cursor = response.get_updates_buf;
        await save();
      }
    }
    async function poll() {
      let misses = 0;
      while (!signal.aborted) {
        try {
          const response = await api.updates(state.account, state.cursor);
          signal.throwIfAborted();
          connection('online');
          await run(() => receive(response));
          misses = 0;
        } catch (error) {
          signal.throwIfAborted();
          logEvent('wechat-error', errorFacts(error));
          if (error.expired) { stop('expired'); return; }
          connection('retry');
          misses++;
        }
        await delay(misses ? Math.min(30000, 1000 * 2 ** Math.min(misses, 5)) : 400, null, { signal });
      }
    }
    // Release the queue between pages so a stop message can run before the next capture.
    async function pages() {
      while (!signal.aborted) {
        await delay(950, null, { signal });
        if (!assistant.browser.series) continue;
        await run(async () => {
          if (!assistant.browser.series) return;
          try { await assistant.browser.more(); }
          catch {
            signal.throwIfAborted();
            assistant.browser.series = null;
            log('连续截图中断，请检查微信连接。');
          }
          await save();
        });
      }
    }
    async function watch() {
      while (!signal.aborted) {
        await delay(3000, null, { signal });
        if (state.tasks.some(t => t.watching)) await run(() => assistant.tick()).catch(() => {});
      }
    }
    (async () => {
      await ensureInbox(inbox.path);
      signal.throwIfAborted();
      await Promise.all([poll(), watch(), pages()]);
    })().catch(() => { if (!signal.aborted) stop('error'); });
  }

  async function login(api, code, signal) {
    const until = Date.now() + 240000;
    let host;
    while (Date.now() < until) {
      await delay(1000, null, { signal });
      if (status === 'pin' && !pin) continue;
      const digits = pin;
      pin = undefined;
      let info;
      try { info = await api.poll(code, host, digits); }
      catch (error) {
        signal.throwIfAborted();
        if (error.name === 'TimeoutError') continue;
        throw error;
      }
      signal.throwIfAborted();
      if (String(info.status).includes('need_verifycode')) { connection('pin'); continue; }
      if (info.status === 'scaned_but_redirect' && info.redirect_host) host = 'https://' + info.redirect_host;
      if (info.status === 'confirmed') {
        if (!info.ilink_user_id || !info.ilink_bot_id || !info.bot_token) throw Error('Missing binding');
        return serialize(async () => {
          signal.throwIfAborted();
          if (state.account && info.ilink_user_id !== state.account.owner) {
            stop('mismatch');
            return;
          }
          const same = state.account?.bot === info.ilink_bot_id;
          state.account = { token: info.bot_token, owner: info.ilink_user_id, bot: info.ilink_bot_id,
            baseurl: info.baseurl, bucket: state.account?.bucket ?? randomUUID() };
          if (!same) {
            state.cursor = '';
            state.seen = [];
            state.acceptAfter = Date.now() - 5000;
          }
          state.paused = false;
          log('已绑定本人微信');
          await save();
          start();
        });
      }
      if (['expired','verify_code_blocked','binded_redirect'].includes(info.status)) break;
      connection(info.status === 'wait' ? 'waiting' : 'scanned');
    }
    stop('expired');
  }

  serialize(async () => {
    try {
      const stored = JSON.parse(await readFile(path, 'utf8'));
      if (await realpath(path) !== path || !Array.isArray(stored.roots) || !stored.preferences) throw Error('Bad state');
      state = stored;
      // Pre-upgrade versions saved numbers even on a failed reply.
      const unverified = state.selection?.length && state.selectionUncertain !== false;
      if (unverified) {
        state.selection = [];
        state.selectionUncertain = true;
      }
      if (enableFeatures(state) || unverified) await save();
      if (state.paused) connection('paused');
      else start();
    } catch (error) {
      if (error.code !== 'ENOENT') { failed = true; stop('error'); }
    }
  });

  const ready = chain;
  async function snapshot() {
    return { status, qr, screenAccess, finderAccess, bound: !!state.account, roots: state.roots, preferences: state.preferences, events: state.events,
      inboxCount: await inboxCount() };
  }
  async function change(args) {
    if (failed || closed) throw new Notice('微信服务不可用，请检查配置并重启 DSH。');
    if (args.op === 'connect') {
      if (state.account && !['expired','mismatch','error'].includes(status)) throw new Notice('请先解除当前绑定。');
      stop('loading');
      controller = new AbortController();
      const { signal } = controller;
      const api = transport(signal);
      try {
        const result = await api.qr();
        if (!result.qrcode || !result.qrcode_img_content || result.qrcode_img_content.length > 2500) throw Error('QR');
        qr = 'data:image/png;base64,' + (await preview({ qr: result.qrcode_img_content }, undefined, signal)).toString('base64');
        signal.throwIfAborted();
        connection('waiting');
        login(api, result.qrcode, signal).catch(() => { if (!signal.aborted) stop('error'); });
      } catch (error) {
        stop('error');
        throw error;
      }
      return;
    }
    if (args.op === 'pin') {
      if (status !== 'pin' || !/^\d{4,10}$/u.test(args.pin)) throw new Notice('请填写手机显示的数字。');
      pin = String(args.pin);
      return;
    }
    if (args.op === 'unbind') {
      stop('offline');
      state = initial();
      await save();
      return;
    }
    if (!state.account) throw new Notice('请先扫码绑定微信。');
    if (args.op === 'open-inbox') {
      const path = inboxPath();
      try {
        await ensureInbox(path);
        await openFolder(path);
      } catch { throw new Notice('无法打开微信收件箱，请检查本机文件夹权限。'); }
      return;
    }
    if (args.op === 'request-access') {
      if (process.platform !== 'darwin') throw new Notice('访达仅适用于 Mac。');
      const result = await finderPermission('access');
      finderAccess = result.access ?? 'unknown';
      if (result.error) throw new Notice(result.error === 'accessibility'
        ? '请先在系统设置 → 隐私与安全性 → 辅助功能中允许 DeepSeek Harness。'
        : '无法检测访达，请检查本机截图组件和系统授权。');
      return;
    }
    if (args.op === 'request-screen' || args.op === 'check-screen') {
      screenAccess = await screenPermission(args.op === 'request-screen');
      finderAccess = (await finderPermission())?.access ?? null;
      return;
    }
    switch (args.op) {
      case 'pause': case 'resume':
        if (args.op === 'resume' && state.paused) state.acceptAfter = Date.now();
        state.paused = args.op === 'pause';
        log(state.paused ? '已暂停微信助手' : '已恢复微信助手');
        break;
      case 'add': {
        const selected = await picker();
        if (closed) return;
        if (!selected) return;
        const root = await authorize(selected, state.roots, dir);
        state.roots.push(root);
        log('已添加目录 · ' + root.path);
        break;
      }
      case 'remove': {
        const root = state.roots.find(r => r.id === args.id);
        if (!root) throw new Notice('请重新选择目录。');
        state.roots = state.roots.filter(r => r !== root);
        state.tasks = state.tasks.filter(t => !t.roots.includes(root.id));
        state.selection = [];
        log('已移除目录 · ' + root.path);
        break;
      }
      default: throw new Notice('未知的微信操作。');
    }
    stop(state.paused ? 'paused' : 'offline');
    await save();
    start();
  }
  return {
    async command(args) {
      if (args.op === 'status') {
        await ready;
        if (process.platform === 'darwin' && state.account && state.preferences.screen) {
          if (!screenAccess) screenAccess = await screenPermission();
          if (finderAccess !== true) finderAccess = (await finderPermission()).access ?? 'unknown';
        }
        return snapshot();
      }
      if (['pause', 'unbind', 'remove'].includes(args.op)) controller?.abort();
      return serialize(async () => {
        try { await change(args); }
        catch (error) {
          if (controller?.signal.aborted) start();
          if (error instanceof Notice) throw error;
          throw new Notice('操作未完成，请检查微信连接、目录权限和本机依赖。');
        }
        return snapshot();
      });
    },
    close() { closed = true; stop('offline'); },
  };
}
