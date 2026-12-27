import { spawn, execFile } from 'node:child_process';
import { constants, createWriteStream } from 'node:fs';
import { lstat, open, realpath, opendir } from 'node:fs/promises';
import { basename, extname, isAbsolute, join, parse, relative, sep } from 'node:path';
import { pipeline } from 'node:stream/promises';
import { homedir } from 'node:os';
import { promisify } from 'node:util';
import { randomUUID } from 'node:crypto';
import { runtime, workspace } from '../jobs.js';
import { Notice, bounded, limit } from './ilink.js';

const exec = promisify(execFile);
const previewScript = join(workspace, 'processors/wechat_preview.py');
export async function screenPermission(request = false) {
  if (process.platform !== 'darwin') return null;
  try {
    const { stdout } = await exec(runtime, ['-B', previewScript, request ? '--request-screen' : '--check-screen'],
      { timeout: request ? 60000 : 5000 });
    return stdout.trim() === '1' ? 'allowed' : 'denied';
  } catch { return 'unknown'; }
}
export async function chooseDirectory() {
  try {
    const { stdout } = process.platform === 'win32'
      ? await exec('powershell.exe', ['-NoProfile', '-STA', '-Command',
        '[Console]::OutputEncoding=[Text.Encoding]::UTF8; Add-Type -AssemblyName System.Windows.Forms; ' +
        '$d=New-Object Windows.Forms.FolderBrowserDialog; $d.ShowNewFolderButton=$false; ' +
        'if ($d.ShowDialog() -eq "OK") {Write-Output $d.SelectedPath}'], { windowsHide: true })
      : await exec('/usr/bin/osascript', ['-e', 'POSIX path of (choose folder with prompt "选择允许微信助手查找文件的目录")']);
    return stdout.trimEnd();
  } catch (error) {
    if (error.stderr?.includes('(-128)')) return '';
    throw new Notice('无法打开系统文件夹选择器。');
  }
}

export function render(options, bytes = Buffer.alloc(0), signal) {
  return new Promise((resolve, reject) => {
    const child = spawn(runtime, ['-B', previewScript], {
      windowsHide: true, timeout: 45000, signal, stdio: ['pipe', 'pipe', 'ignore'],
    });
    function failed(code) {
      let message = '无法生成文件截图，请检查页码和格式。';
      if (options.qr) message = '无法生成二维码，请检查小 X 的 Python 和 qrcode 依赖。';
      if (options.listing) message = '无法生成列表截图，请检查电脑中的中文字体和小 X 的 Python 环境。';
      if (options.screen) message = code === 42
        ? 'macOS 尚未授权录屏。请在电脑的小 X → 微信助手 → 申请截屏权限中操作，授权后完全退出并重开 DSH。'
        : '电脑截屏失败，请确认电脑已解锁，并检查屏幕录制权限。';
      reject(new Notice(message));
    }
    child.once('error', failed);
    child.stdin.on('error', failed);
    const chunks = [];
    child.stdout.on('data', chunk => chunks.push(chunk));
    child.once('close', code => code === 0 && chunks.length ? resolve(Buffer.concat(chunks)) : failed(code));
    child.stdin.write(JSON.stringify(options) + '\n');
    child.stdin.end(bytes);
  });
}

function contains(root, path) {
  const part = relative(root, path);
  return !isAbsolute(part) && part !== '..' && !part.startsWith('..' + sep);
}
const denied = () => new Notice('授权失效或文件已变动，请重新查找。');
const safePart = name => name && !name.startsWith('.') && !/[\\/:*?"<>|\x00-\x1f]|[. ]$/u.test(name)
  && !/^(?:con|prn|aux|nul|com\d|lpt\d)(?:\.|$)/iu.test(name);
const types = new Set(['.pdf', '.zip', '.rar', '.7z', '.xlsx', '.xls', '.csv', '.doc', '.docx', '.ppt',
  '.pptx', '.png', '.webp', '.jpeg', '.jpg', '.txt', '.dwg', '.dxf']);
export function supported(name) {
  return safePart(name) && types.has(extname(name).toLowerCase()) && Buffer.byteLength(name) <= 220;
}

export const folderPermissions = Object.freeze({ send: true, write: true, model: true });

export async function authorize(path, existing, storage) {
  const root = await realpath(path);
  const info = await lstat(root, { bigint: true });
  const excluded = [storage, workspace, join(homedir(), '.dsh'), ...existing.map(r => r.path)];
  if (!info.isDirectory() || root === parse(root).root || root === homedir() || root.startsWith('\\\\')
    || root.split(sep).some(s => s.startsWith('.'))
    || excluded.some(p => contains(p, root) || contains(root, p)))
    throw new Notice('请选独立的项目子目录，避开系统根目录、隐藏目录、小 X 工作区和已授权目录。');
  return { id: randomUUID(), path: root, identity: info.dev + ':' + info.ino, ...folderPermissions };
}

export async function checkRoot(root) {
  const info = await lstat(root.path, { bigint: true });
  if (!info.isDirectory() || await realpath(root.path) !== root.path ||
      (root.identity && root.identity !== info.dev + ':' + info.ino)) throw denied();
}

// Only relative names returned by our own search are accepted. Check junctions and hardlinks too.
export async function locate(root, name) {
  await checkRoot(root);
  if (!name.split(sep).every(safePart) || !supported(basename(name))) throw denied();
  const path = join(root.path, name);
  if (!contains(root.path, path) || await realpath(path) !== path) throw denied();
  const info = await lstat(path, { bigint: true });
  if (!info.isFile() || info.nlink !== 1n) throw denied();
  return { root: root.id, name, version: [info.dev, info.ino, info.size, info.mtimeNs].join(':'),
    size: Number(info.size), time: Number(info.mtimeMs) };
}

async function useFile(path, version, processFile) {
  if (await realpath(path) !== path) throw denied();
  const handle = await open(path, constants.O_RDONLY | (constants.O_NOFOLLOW ?? 0) | (constants.O_NONBLOCK ?? 0));
  try {
    const info = await handle.stat({ bigint: true });
    if (!info.isFile() || info.nlink !== 1n || await realpath(path) !== path ||
        (version && version !== [info.dev, info.ino, info.size, info.mtimeNs].join(':'))) throw denied();
    return await processFile(handle, Number(info.size));
  } finally { await handle.close(); }
}

export function readSafe(path, version) {
  return useFile(path, version, (handle, size) => {
    if (size > limit) throw new Notice('文件超过 32 MiB，请在电脑上处理或选取单个小文件。');
    return bounded(handle.createReadStream({ autoClose: false }));
  });
}

// Stage large local drawing archives without buffering them or sending them through iLink.
export async function stageChosen(root, entry, destination) {
  if (root.id !== entry.root || (await locate(root, entry.name)).version !== entry.version) throw denied();
  await useFile(join(root.path, entry.name), entry.version, async (handle, size) => {
    if (!size || size > 1024 ** 3) throw new Notice('单份本机资料不可超过 1 GiB。');
    await pipeline(handle.createReadStream({ autoClose: false, end: size - 1 }),
      createWriteStream(destination, { flags: 'wx', mode: 0o600 }));
    if ((await locate(root, entry.name)).version !== entry.version) throw denied();
  });
}

export async function readChosen(root, entry) {
  if (root.id !== entry.root || (await locate(root, entry.name)).version !== entry.version) throw denied();
  return readSafe(join(root.path, entry.name), entry.version);
}

export async function addFile(root, name, bytes, signal) {
  if (!root.write || !supported(name) || !bytes.length || bytes.length > limit) throw denied();
  await checkRoot(root);
  signal.throwIfAborted();
  const path = join(root.path, name);
  const file = await open(path, 'wx', 0o600).catch(error => {
    if (error.code === 'EEXIST') throw new Notice('已有同名文件，未覆盖。');
    throw error;
  });
  try {
    if (await realpath(path) !== path) throw denied();
    await file.writeFile(bytes, { signal });
  } finally { await file.close(); }
  return locate(root, name);
}

export async function search(roots, query, signal, recursive = true) {
  const matches = [];
  const words = query.normalize('NFC').toLowerCase().split(/\s+/u).filter(Boolean);
  let count = 0;
  for (const root of roots) {
    await checkRoot(root);
    const dirs = [''];
    while (dirs.length && count < 10000) {
      const dir = dirs.pop();
      const path = join(root.path, dir);
      if (await realpath(path).catch(() => '') !== path) continue;
      const listing = await opendir(path).catch(() => null);
      if (!listing) continue;
      for await (const item of listing) {
        signal.throwIfAborted();
        if (++count > 10000) break;
        if (!safePart(item.name) || item.isSymbolicLink()) continue;
        const name = join(dir, item.name);
        if (recursive && item.isDirectory() && name.split(sep).length <= 10) dirs.push(name);
        if (!item.isFile() || !supported(item.name)) continue;
        const label = join(basename(root.path), name).normalize('NFC').toLowerCase();
        if (!words.every(word => label.includes(word))) continue;
        const entry = await locate(root, name).catch(() => null);
        if (entry) matches.push(entry);
      }
    }
  }
  return { matches: matches.sort((a, b) => b.time - a.time), truncated: count >= 10000 };
}
