import { execFile } from 'node:child_process';
import { existsSync } from 'node:fs';
import { open, readFile, statfs, unlink } from 'node:fs/promises';
import { homedir, release } from 'node:os';
import { isAbsolute, join } from 'node:path';
import { promisify } from 'node:util';
import zlib from 'node:zlib';
import { categories, scanLogs } from './diagnostics.js';

const exec = promisify(execFile);
const compress = promisify(zlib.deflateRaw);
// Some desktop hosts embed Node versions before zlib.crc32 was added.
const crcTable = Uint32Array.from({ length: 256 }, (_, n) => {
  for (let i = 0; i < 8; i++) n = n & 1 ? 0xedb88320 ^ (n >>> 1) : n >>> 1;
  return n;
});
function crc32(bytes) {
  if (zlib.crc32) return zlib.crc32(bytes);
  let crc = -1;
  for (const byte of bytes) crc = crcTable[(crc ^ byte) & 255] ^ (crc >>> 8);
  return ~crc >>> 0;
}
const windows = process.platform === 'win32';
const options = { timeout: 3500, windowsHide: true, maxBuffer: 65536 };

// A small classic ZIP with UTF-8 names. No dependency on a working Python or 7-Zip.
async function zip(entries, date) {
  const files = [], directory = [];
  let offset = 0;
  for (const [name, chunks] of entries) {
    const raw = Buffer.concat(chunks);
    const compressed = await compress(raw);
    const filename = Buffer.from(name);
    const local = Buffer.alloc(30);
    local.writeUInt32LE(0x04034b50);
    local.writeUInt16LE(20, 4);
    local.writeUInt16LE(0x800, 6);
    local.writeUInt16LE(8, 8);
    local.writeUInt16LE(date.getHours() << 11 | date.getMinutes() << 5 | date.getSeconds() >> 1, 10);
    local.writeUInt16LE((date.getFullYear() - 1980 & 127) << 9 | (date.getMonth() + 1) << 5 | date.getDate(), 12);
    local.writeUInt32LE(crc32(raw), 14);
    local.writeUInt32LE(compressed.length, 18);
    local.writeUInt32LE(raw.length, 22);
    local.writeUInt16LE(filename.length, 26);
    const entry = Buffer.alloc(46);
    entry.writeUInt32LE(0x02014b50);
    entry.writeUInt16LE(20, 4);
    local.copy(entry, 6, 4);
    entry.writeUInt32LE(offset, 42);
    files.push(local, filename, compressed);
    directory.push(entry, filename);
    offset += local.length + filename.length + compressed.length;
  }
  const end = Buffer.alloc(22);
  end.writeUInt32LE(0x06054b50);
  end.writeUInt16LE(entries.length, 8);
  end.writeUInt16LE(entries.length, 10);
  end.writeUInt32LE(directory.reduce((n, b) => n + b.length, 0), 12);
  end.writeUInt32LE(offset, 16);
  return Buffer.concat([...files, ...directory, end]);
}

async function probe(program, args) {
  try {
    const { stdout, stderr } = await exec(program, args, options);
    return (stdout + stderr).match(/\b\d+(?:\.\d+){1,4}\b/u)?.[0] ?? '可启动';
  } catch { return '未检测到或启动失败'; }
}

export async function diskVersion(root) {
  try {
    const { version } = JSON.parse(await readFile(join(root, 'panel/package.json'), 'utf8'));
    if (typeof version === 'string' && /^\d+\.\d+\.\d+$/u.test(version)) return version;
  } catch {}
  return null;
}

export async function environment(root, runtime, version) {
  const javaHome = windows
    ? (await readFile(join(root, '.venv/java-home.txt'), 'utf8').catch(() => '')).trim()
    : ['/opt/homebrew', '/usr/local'].map(p => join(p, 'opt/openjdk/libexec/openjdk.jdk/Contents/Home'))
      .find(p => existsSync(join(p, 'bin/java')));
  const home = (windows && javaHome) || process.env.JAVA_HOME || javaHome;
  const [disk, freeMB, python, java, git, ocr] = await Promise.all([
    diskVersion(root), statfs(root).then(s => Math.floor(s.bavail * s.bsize / 1048576)).catch(() => null),
    probe(runtime, ['-V']), probe(home ? join(home, windows ? 'bin/java.exe' : 'bin/java') : 'java', ['-version']),
    probe('git', ['--version']),
    windows ? probe(runtime, ['-I', '-c', "import importlib.metadata as m; print(m.version('rapidocr-onnxruntime'))"])
      : existsSync(join(root, 'processors/titleblock_reader')) ? '已安装本地识别器' : '未找到本地识别器',
  ]);
  return { version, diskVersion: disk, restartRequired: !!disk && disk !== version,
    installPending: existsSync(join(root, '.xiaox-install-pending')),
    platform: process.platform, os: release(), arch: process.arch, node: process.versions.node,
    offsetMinutes: -new Date().getTimezoneOffset(), freeMB, python, java, git, ocr };
}

export async function buildReport(env, scan = scanLogs) {
  const logs = categories.map(() => ({ parts: [], text: '' }));
  const totals = new Map();
  const pending = new Set();
  const count = (key, n = 1) => totals.set(key, (totals.get(key) ?? 0) + n);
  let latest = '';
  const { now, dropped } = await scan(row => {
    const log = logs[categories.indexOf(row.group)];
    log.text += JSON.stringify(row) + '\n';
    if (log.text.length >= 65536) { log.parts.push(Buffer.from(log.text)); log.text = ''; }
    if (row.event === 'startup') count('插件启动');
    if (row.event === 'begin') { count('任务启动'); pending.add(row.run); }
    if (row.event === 'finish' || row.event === 'interrupted') pending.delete(row.run);
    if (row.event === 'finish') count(({ completed: '已完成', partial: '部分完成', failed: '任务失败',
      paused: '已暂停', preview: '已预览', stopped: '已停止', review: '待复核' })[row.status] ?? '其他');
    if (row.event === 'drawing' && row.method === 'filename') count('按文件名整理');
    if (row.event === 'timeout') count('AI 请求超时');
    if (row.event === 'network') count('视觉请求异常');
    if (row.event === 'wechat-ai' && !row.ok) count('微信助手 AI 请求未成功');
    if (row.event === 'mapped' && row.unknown) count('待确认设备分类', row.unknown);
    if (row.event === 'reader' && !row.ok) count('本地识别器不可用');
    if (row.event === 'http' && row.http >= 400) count('HTTP ' + row.http);
    if (row.event === 'vision' && !row.ok) count('视觉请求未成功');
    if (row.event === 'interrupted') count('上次任务未正常结束');
    if (row.event === 'update-error') count('更新失败');
    if (row.event === 'wechat-error') count('微信助手异常');
    if (row.event === 'client-error') count('界面操作异常');
    if (row.event === 'exception') {
      count('异常记录');
      latest = [row.time, row.kind, row.action, row.type, row.code, row.reason, row.frames?.at(-1), row.job].filter(Boolean).join(' ');
    }
  });
  const date = new Date(now);
  const summary = [
    '小 X 诊断摘要 · 最近 48 小时', '导出时间  ' + date.toLocaleString('zh-CN', { hour12: false }) + '（本机时间）',
    '运行版本 v' + env.version + '   磁盘版本 ' + (env.diskVersion ?? '未知'),
    [env.platform, env.os, env.arch].join(' ') + '   可用空间 ' + (env.freeMB ?? '未知') + ' MB',
    'Python ' + env.python + '   Java ' + env.java + '   Git ' + env.git + '   OCR ' + env.ocr,
    env.restartRequired && '运行版本与磁盘版本不同，请检查是否已重启 DSH。',
    env.installPending && '依赖安装尚未完成。',
    ...Array.from(totals, ([label, n]) => label + '  ' + n),
    pending.size && '未见结束记录的任务  ' + pending.size + '（可能仍在运行）',
    latest && '最近异常  ' + latest,
    dropped && '日志写入或维护异常，记录可能不完整。次数 ' + dropped,
    '按 job 关联同一批次，按 run 区分重试。时间线采用 UTC。',
  ].filter(Boolean).join('\r\n');
  return zip([
    ['01_诊断摘要.txt', [Buffer.from('\ufeff' + summary)]],
    ['02_电脑环境.json', [Buffer.from(JSON.stringify(env, null, 2))]],
    ...logs.map(({ parts, text }, i) => ['0' + (i + 3) + '_' + categories[i] + '.jsonl', [...parts, Buffer.from(text)]]),
  ], date);
}

async function destinations() {
  const defaults = [join(homedir(), 'Desktop'), join(homedir(), 'Downloads')];
  if (!windows) return defaults;
  try {
    const script = '[Console]::OutputEncoding=[Text.Encoding]::UTF8; ' +
      '[Environment]::GetFolderPath("DesktopDirectory"); ' +
      '(Get-ItemProperty "HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\Explorer\\User Shell Folders")."{374DE290-123F-4565-9164-39C4925E467B}"';
    const { stdout } = await exec('powershell.exe', ['-NoProfile', '-NonInteractive', '-Command', script], options);
    const paths = stdout.split(/\r?\n/u);
    return defaults.map((d, i) => paths[i] && isAbsolute(paths[i]) ? paths[i] : d);
  } catch { return defaults; }
}

async function reveal(path) {
  if (windows) await exec('explorer.exe', ['/select,', path], { ...options, windowsHide: false });
  else await exec('/usr/bin/open', ['-R', path], options);
}

export async function saveReport(bytes, folders, show = reveal, date = new Date()) {
  const pad = n => String(n).padStart(2, '0');
  const stem = '小X日志_' + date.getFullYear() + '年' + pad(date.getMonth() + 1) + '月' + pad(date.getDate())
    + '日_' + pad(date.getHours()) + '时' + pad(date.getMinutes()) + '分';
  for (const [index, folder] of folders.entries()) {
    for (let n = 1; n <= 100; n++) {
      const name = stem + (n === 1 ? '' : ' (' + n + ')') + '.zip';
      const path = join(folder, name);
      let file;
      try {
        file = await open(path, 'wx', 0o600);
        try { await file.writeFile(bytes); } finally { await file.close(); }
      } catch (error) {
        if (file) await unlink(path).catch(() => {});
        if (error.code === 'EEXIST') continue;
        break;
      }
      const shown = await show(path).then(() => true, () => false);
      return { name, folder: index ? '下载文件夹' : '桌面', shown };
    }
  }
  throw Error('无法保存日志，请检查桌面和下载文件夹的权限及剩余空间。');
}

let exporting;
export function exportLogs(root, runtime, version) {
  exporting ??= Promise.all([environment(root, runtime, version), destinations()])
    .then(async ([env, folders]) => saveReport(await buildReport(env), folders))
    .finally(() => { exporting = undefined; });
  return exporting;
}
