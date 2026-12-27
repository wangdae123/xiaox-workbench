import { execFile } from 'node:child_process';
import { promisify } from 'node:util';
import { basename, join, relative } from 'node:path';
import { tmpdir } from 'node:os';
import { lstat, realpath, mkdtemp, writeFile, rm } from 'node:fs/promises';
import { workspace } from '../jobs.js';
import { checkRoot, locate } from './files.js';
import { Notice } from './ilink.js';

const exec = promisify(execFile);
const helper = join(workspace, '.venv', 'finder_capture');
const reasons = {
  screen: '请在电脑上开启截屏并允许系统录屏',
  accessibility: '请在小 X 微信助手申请辅助功能权限',
  document: '未能核对访达窗口的目录',
  layout: '没有找到唯一的文件列表，请切换至列表视图并加宽窗口',
  viewMode: '访达未切换到列表视图',
  changed: '窗口内容已变动，请重新发送“文件夹截图 编号”',
  window: '无法核对文件夹窗口，请重新打开文件夹',
  scroll: '无法确认滚动位置',
  capture: '无法获取文件窗口，请检查截屏权限',
  locked: '请先解锁电脑',
  range: '页码超出范围',
  unavailable: '本机窗口截图组件不可用',
};

export async function finderPermission(operation = 'check') {
  if (process.platform !== 'darwin') return null;
  if (!['check', 'access', 'finder'].includes(operation)) throw new Notice('未知的窗口操作。');
  try {
    const { stdout } = await exec(helper, ['--' + operation], { timeout: 60000 });
    return JSON.parse(stdout);
  } catch { return { error: 'unavailable' }; }
}

export async function nativePage(path, windowId, page, signal) {
  const windows = process.platform === 'win32';
  const args = [path, String(windowId), String(page)];
  if (windows) args.unshift('-NoProfile', '-NonInteractive', '-STA', '-File', join(workspace, 'processors/explorer_capture.ps1'));
  try {
    const { stdout } = await exec(windows ? 'powershell.exe' : helper, args, {
      windowsHide: true, maxBuffer: 32 * 1024 ** 2, timeout: 45000, signal,
    });
    return JSON.parse(stdout.replace(/^\uFEFF/u, ''));
  } catch (error) {
    signal.throwIfAborted();
    return { error: error.code === 'ENOENT' ? 'unavailable' : 'capture' };
  }
}

// Exercise the actual window helper locally. Never use a user's project
// or call the WeChat transport for this permission check.
export async function testFolderWindow() {
  const path = await mkdtemp(join(await realpath(tmpdir()), 'XiaoX-'));
  try {
    const names = Array.from({ length: 80 }, (_, i) => '示例文件-' + String(i + 1).padStart(3, '0') + '.txt');
    await Promise.all(names.map(name => writeFile(join(path, name), '', { flag: 'wx' })));
    const root = { id: 'sample', path, send: true };
    const seen = new Set();
    const owner = {
      root: () => root, state: { roots: [root], preferences: { screen: true } },
      signal: AbortSignal.timeout(55000), send() {}, text() {}, log() {},
      listing() { throw new Notice('无法截取测试文件夹。'); },
    };
    const browser = new FolderBrowser(owner, async (...args) => {
      const shot = await nativePage(...args);
      if (shot.error) throw new Notice((reasons[shot.error] || reasons.window) + '。');
      return shot;
    });
    await browser.command({ action: 'folder', root: 1 }, 'local', '');
    const { pages } = browser.current;
    if (pages < 2 || pages > names.length) throw new Notice('测试窗口可见行数异常，请调整窗口大小。');
    for (let page = 1; page <= pages; page++) {
      if (page > 1) await browser.command({ action: 'turn', delta: 1 }, 'local', '');
      for (const item of owner.state.selection) if (item) seen.add(item.name);
    }
    await browser.command({ action: 'turn', delta: -1 }, 'local', '');
    if (names.some(name => !seen.has(name))) throw new Notice('示例文件没有全部截到，请检查窗口的排序和分组。');
    return '本机测试通过，' + pages + ' 页已覆盖全部 80 个示例文件，上翻正常。未发送到微信。';
  } finally {
    await rm(path, { recursive: true, force: true });
  }
}

async function fingerprint(root) {
  await checkRoot(root);
  const info = await lstat(root.path, { bigint: true });
  return [info.dev, info.ino, info.mtimeNs].join(':');
}

async function selectedRows(root, names) {
  // Keep the physical row numbers intact. A folder or a name we cannot
  // verify must never turn "发送 1" into a request for some other file.
  const entries = [];
  for (const name of names) {
    if (typeof name !== 'string' || !name || basename(name) !== name || name.startsWith('.') || /[\\/:]/u.test(name)) {
      entries.push(null);
      continue;
    }
    const path = join(root.path, name);
    const info = await lstat(path, { bigint: true }).catch(() => null);
    if (info?.isDirectory() && await realpath(path) === path) {
      entries.push({ folder: true, name, root: root.id, identity: info.dev + ':' + info.ino });
    } else {
      entries.push(await locate(root, name).catch(() => null));
    }
  }
  return entries;
}

export class FolderBrowser {
  constructor(owner, capture = nativePage) {
    this.owner = owner;
    this.capture = capture;
    this.clear();
  }

  clear() {
    this.current = null;
    this.series = null;
  }

  async command(intent, context, text) {
    const a = this.owner;
    const roots = a.state.roots;
    this.series = null;
    this.sending = false;
    let current = this.current;
    if (intent.action === 'folder' || (intent.action === 'allPages' && (!current || intent.root !== undefined))) {
      const named = roots.filter(r => text.normalize('NFC').includes(basename(r.path).normalize('NFC')));
      const root = intent.root !== undefined ? roots[intent.root - 1]
        : named.length === 1 ? named[0] : roots.length === 1 ? roots[0] : null;
      this.clear();
      if (!root) return a.text(context, roots.length
        ? '请选择授权文件夹，例如“文件夹截图 1”。\n' + roots.map((r, i) => (i + 1) + '. ' + basename(r.path)).join('\n')
        : '请先在电脑上添加文件夹。');
      current = { id: root.id, path: root.path, page: 0, parents: [] };
    }
    if (!current) throw new Notice('请先发送“文件夹截图 1”打开第一个授权目录。');
    if (intent.action === 'parent') {
      if (!current.parents.length) throw new Notice('当前已是授权目录，不能继续向上。');
      const parent = current.parents.at(-1);
      return this.show({ ...parent, window: 0 }, parent.page, context);
    }
    if (intent.action === 'enter') {
      const row = current.entries?.[intent.index - 1];
      if (!row) throw new Notice('无法核对此行，请先查找文件名。');
      if (!row.folder) return a.fileCommand({ action: 'send', index: intent.index }, context);
      const path = join(current.path, row.name);
      const info = await lstat(path, { bigint: true });
      if (!info.isDirectory() || row.identity !== info.dev + ':' + info.ino || await realpath(path) !== path)
        throw new Notice(reasons.changed);
      const child = { id: current.id, path, identity: row.identity, page: 0, parents: [...current.parents, current] };
      return this.show(child, 1, context);
    }
    const all = intent.action === 'allPages';
    const page = intent.page ?? current.page + (intent.delta ?? 1);
    if (!Number.isSafeInteger(page) || page < 1) throw new Notice('已经是第一页。');
    if (current.pages && page > current.pages) throw new Notice('已经是最后一页。');
    await this.show(current, page, context, all);
  }

  async more() {
    const context = this.series;
    if (!context) return;
    this.series = null;
    try { await this.show(this.current, this.current.page + 1, context, true); }
    catch (error) {
      this.owner.signal.throwIfAborted();
      const reason = error instanceof Notice ? error.message : '请核对授权和网络。';
      this.owner.log('连续截图已停止 · ' + reason);
      await this.owner.text(context, '连续截图已停止。' + reason);
    }
  }

  async show(current, page, context, all = false) {
    const a = this.owner;
    const root = a.root(current.id);
    if (!root.send) throw new Notice('请在电脑上为这个目录开启“允许发送”。');
    const before = await fingerprint(root);
    const folder = { ...root, path: current.path, identity: current.identity ?? root.identity };
    const version = await fingerprint(folder);
    if (current.version && version !== current.version) throw new Notice(reasons.changed);
    a.signal.throwIfAborted();
    let result = { error: 'screen' };
    if (a.state.preferences.screen && !current.fallback) {
      result = await this.capture(folder.path, current.window ?? 0, page, a.signal);
    }
    if (result.error) {
      if (result.error === 'range' || result.error === 'changed' || current.window || current.parents.length)
        throw new Notice((reasons[result.error] || reasons.window) + '。可改发“列表截图”。');
      if (!current.fallback) {
        const reason = reasons[result.error] ?? reasons.window;
        a.log('窗口截图不可用 · ' + reason);
        await a.text(context, reason + '。本次改用列表图片，仅显示支持的文件。');
      }
      const listing = await a.listing({ root: a.state.roots.indexOf(root) + 1, page, direct: true }, context, '');
      if (!listing) return;
      this.current = { ...current, fallback: true, page, pages: listing.pages, entries: a.state.selection, version };
    } else {
      const { first, last, count, pages, names, window } = result;
      if (![first, last, count, pages, window].every(Number.isSafeInteger) || window <= 0 ||
          result.page !== page || pages < page || last > count || last < first || first < (count ? 1 : 0) ||
          (page === 1 && first > 1) || (page === pages && last !== count) ||
          !Array.isArray(names) || names.length !== (count ? last - first + 1 : 0) ||
          (current.window && (current.window !== window || pages !== current.pages || count !== current.count)) ||
          (current.page && page === current.page + 1 && (first > current.last + 1 || last <= current.last)) ||
          (page === current.page - 1 && (last < current.first - 1 || first >= current.first)))
        throw new Notice(reasons.scroll + '，请重新发送文件夹截图。');
      const image = Buffer.from(result.png ?? '', 'base64');
      if (image.toString('hex', 0, 8) !== '89504e470d0a1a0a') throw new Notice(reasons.capture);
      // Sorting or grouping can change while the folder timestamp stays the same.
      if (current.window && current.names) {
        for (let row = Math.max(first, current.first); row <= Math.min(last, current.last); row++) {
          if (names[row - first] !== current.names[row - current.first]) throw new Notice(reasons.changed);
        }
      }
      const entries = await selectedRows(folder, names);
      if (await fingerprint(root) !== before || await fingerprint(folder) !== version || !a.root(root.id).send ||
          !a.state.preferences.screen) throw new Notice(reasons.changed);
      await a.send(context, '文件夹截图_' + page + '.png', image, true);
      this.current = { ...current, first, last, count, page, pages, names, entries, window, version };
      a.state.selection = entries.map(e => e && !e.folder ? { ...e, name: join(relative(root.path, current.path), e.name) } : null);
    }
    const view = this.current;
    const remaining = view.page < view.pages;
    const range = view.fallback ? '列表图片' : view.count ? '第 ' + view.first + '～' + view.last + ' 项，共 ' + view.count + ' 项' : '空文件夹';
    if (!all || !remaining || !this.sending) {
      const tip = all ? (remaining ? '正在发送剩余页，回复“停止截图”可中止。' : '已发到最后一页。')
        : [page > 1 ? '上一页' : '', remaining ? '下一页 / 全部截图' : '已到末页', view.parents.length ? '返回上一级' : ''].filter(Boolean).join(' · ');
      await a.text(context, basename(folder.path) + ' · 第 ' + page + '/' + view.pages + ' 页 · ' + range + '\n' + tip);
    }
    if (all && remaining) this.series = context;
    this.sending = !!this.series;
  }
}
