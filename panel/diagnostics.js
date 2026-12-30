import { randomUUID } from 'node:crypto';
import { appendFile, lstat, mkdir, readFile, readdir, rename, unlink, writeFile } from 'node:fs/promises';
import { join } from 'node:path';

export const windowMs = 48 * 3600_000;
const hour = 3600_000;
const chunkLimit = 1024 * 1024;
const groups = {
  操作记录: 'startup click navigation client-error command response',
  任务记录: 'begin worker progress finish interrupted',
  处理详情: 'input extract extracted recognize reader drawing equipment classification mapped xls validate package',
  异常记录: 'exception',
  网络与AI: 'http network timeout vision wechat-ai',
  更新记录: 'checking installing dependencies latest restart update-error',
  微信助手: 'connection receive intent sent handled wechat-error tracked',
};
export const categories = Object.keys(groups);
const events = new Map(Object.entries(groups).flatMap(([group, list]) => list.split(' ').map(e => [e, group])));
const choices = {
  kind: 'drawings equipment lookup',
  mode: 'fast standard',
  operation: 'process export',
  action: 'start lookup retry-drawings export trash-files trash-empty-batch source reveal download sources get update wechat overview files list phase update-status export-logs workspace',
  page: 'home drawings equipment lookup history files wechat',
  op: 'connect pin unbind open-inbox request-access request-screen check-screen pause resume add remove status',
  intent: 'help edit chooseScreenshot folder turn allPages enter parent listing cancel answer roots copy screen confirm tasks lookup result status detail review export find send image drawings equipment',
  status: 'preview completed partial paused review failed stopped running copying exporting error online offline retry expired waiting scanned pin',
  format: 'pdf rar zip 7z doc docx xls xlsx csv',
  method: 'filename text ocr flash verified automatic other supplied inferred unknown',
  reason: 'auth timeout network format unavailable rejected missing-python invalid-file',
  type: 'Error TypeError RangeError SyntaxError AbortError TimeoutError Notice OSError PermissionError FileNotFoundError IsADirectoryError NotADirectoryError FileExistsError UnicodeDecodeError ModuleNotFoundError ImportError BadZipFile ValueError RuntimeError KeyError IndexError AttributeError AssertionError TimeoutExpired CalledProcessError MemoryError JSONDecodeError VisionUnavailable ModelUnavailable',
  code: 'ENOENT EACCES EPERM ENOSPC EIO ENOTDIR EISDIR EBUSY EPIPE EEXIST ECONNRESET ENOTFOUND ETIMEDOUT ECONNREFUSED',
};
const enums = Object.entries(choices).map(([key, list]) => [key, new Set(list.split(' '))]);
const numbers = ('ms index systemIndex bytes files pageNumber total completed cached reviewed fallback requests inflight limit source organized excluded failed rows quantity date proof certificate sheets pages hits plans estimated unchecked unknown notes selected outputs failedPages failedRequests attempt http exit errno').split(' ');
const flags = 'ok reused discard conflict retry aborted local'.split(' ');
const framePattern = /^(?:index|jobs|client|diagnostics|log-export|update|drawing-vision|actions|service|files|document|intent|folder|ilink)\.js:\d{1,7}(?::\d{1,5})?$|^(?:workbench|equipment_processor|processor|drawing_lookup|drawing_vision|pdf_reader|fast_drawings|fast_pdf|windows_pdf_reader|lookup_vision|lookup_report)\.py:\d{1,7}$/u;

// Only typed facts cross this boundary, both on disk and when reading an older log.
// Never serialize messages, command arguments, worker stderr or arbitrary stack lines.
export function sanitize(event, data = {}) {
  if (!events.has(event)) return;
  const row = { group: events.get(event), event };
  for (const [key, allowed] of enums) {
    if (allowed.has(data[key])) row[key] = data[key];
  }
  for (const key of numbers) if (Number.isSafeInteger(data[key]) && data[key] >= 0) row[key] = data[key];
  for (const key of flags) if (typeof data[key] === 'boolean') row[key] = data[key];
  for (const key of ['job', 'run', 'session', 'request']) {
    if (typeof data[key] === 'string' && /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/u.test(data[key])) row[key] = data[key];
  }
  for (const key of ['version', 'diskVersion']) {
    if (typeof data[key] === 'string' && /^\d{1,5}\.\d{1,5}\.\d{1,5}$/u.test(data[key])) row[key] = data[key];
  }
  if (Array.isArray(data.frames)) row.frames = data.frames.filter(f => typeof f === 'string' && framePattern.test(f)).slice(-8);
  return row;
}

export function errorFacts(error) {
  const frames = String(error?.stack ?? '').split('\n').slice(1).map(line =>
    line.match(/[\\/]([\w-]+\.js:\d+:\d+)\)?$/u)?.[1]);
  return { type: error?.name, code: error?.code, reason: error?.reason, frames };
}

function* lines(text, now) {
  for (const line of text.split('\n')) {
    if (!line || line.length > 4096) continue;
    try {
      const data = JSON.parse(line);
      const time = Date.parse(data.time);
      if (!(time > now - windowMs && time <= now)) continue;
      const safe = sanitize(data.event, data);
      if (safe) yield { time: new Date(time).toISOString(), ...safe };
    } catch { /* A crash may leave a partial final line. */ }
  }
}

export function createStore(dir, { clock = Date.now, limit = 100 * chunkLimit } = {}) {
  const session = randomUUID();
  let queue = Promise.resolve();
  let chunks = [];
  let size = 0;
  let dropped = 0;
  let initialized = false;
  let writablePath;
  let serial = 0;
  function schedule(fn) {
    const result = queue.then(fn);
    queue = result.catch(() => { initialized = false; writablePath = undefined; dropped++; });
    return result;
  }
  async function trim(extra) {
    while (chunks.length && size + extra > limit) {
      await unlink(chunks[0].path);
      size -= chunks.shift().bytes;
    }
  }
  async function maintain() {
    const now = clock();
    const cutoff = now - windowMs;
    await mkdir(dir, { recursive: true, mode: 0o700 });
    if (!(await lstat(dir)).isDirectory()) throw Error('日志目录不可用');
    chunks = [];
    size = 0;
    for (const name of (await readdir(dir)).sort()) {
      if (!/^\d{13}-\d{16}-[a-f0-9-]{36}\.jsonl(?:\.tmp)?$/u.test(name)) continue;
      const path = join(dir, name);
      const info = await lstat(path);
      if (!info.isFile() || info.nlink !== 1) continue;
      const start = Number(name.slice(0, 13));
      let bytes = info.size;
      if (name.endsWith('.tmp') || start + hour <= cutoff || start > now || bytes > chunkLimit) {
        await unlink(path);
        continue;
      }
      if (start <= cutoff) {
        const content = Array.from(lines(await readFile(path, 'utf8'), now), row => JSON.stringify(row) + '\n').join('');
        if (!content) { await unlink(path); continue; }
        if (Buffer.byteLength(content) !== bytes) {
          await writeFile(path + '.tmp', content, { mode: 0o600, flag: 'wx' });
          await rename(path + '.tmp', path);
          bytes = Buffer.byteLength(content);
        }
      }
      serial = Math.max(serial, Number(name.slice(14, 30)));
      chunks.push({ path, start, bytes });
      size += bytes;
    }
    await trim(0);
    initialized = true;
  }
  async function visit(accept) {
    await maintain();
    const now = clock();
    for (const chunk of chunks) {
      for (const row of lines(await readFile(chunk.path, 'utf8'), now)) accept(row);
    }
    return { dropped, now };
  }
  function encode(event, data, time) {
    const safe = sanitize(event, { ...data, session });
    if (!safe || !Number.isSafeInteger(time) || time <= clock() - windowMs || time > clock()) return;
    const line = JSON.stringify({ time: new Date(time).toISOString(), ...safe }) + '\n';
    return { start: Math.floor(time / hour) * hour, line, bytes: Buffer.byteLength(line) };
  }
  async function write({ start, line, bytes }) {
    if (!initialized) await maintain();
    if (bytes > limit) { dropped++; return; }
    await trim(bytes);
    let chunk = chunks.at(-1);
    // Never append to a file left behind by a crash. Its last line may be truncated.
    if (chunk?.start !== start || chunk.path !== writablePath || chunk.bytes + bytes > chunkLimit) {
      // Keep chunks in write order even across multiple rotations in one hour.
      serial = Math.max(clock() * 1000, serial + 1);
      const path = join(dir, [start, serial, randomUUID()].join('-') + '.jsonl');
      await writeFile(path, line, { mode: 0o600, flag: 'wx' });
      writablePath = path;
      chunk = { path, start, bytes: 0 };
      chunks.push(chunk);
    } else {
      await appendFile(chunk.path, line);
    }
    chunk.bytes += bytes;
    size += bytes;
  }
  // Coalesce bursts of Python rows while a previous disk write is still pending.
  let batch;
  function record(event, data = {}, time = clock()) {
    const next = encode(event, data, time);
    if (!next) return;
    if (batch?.start === next.start && batch.bytes + next.bytes <= Math.min(limit, 32768)) {
      batch.line += next.line;
      batch.bytes += next.bytes;
      return;
    }
    batch = next;
    schedule(() => {
      if (batch === next) batch = undefined;
      return write(next);
    });
  }
  function scan(accept) {
    batch = undefined;
    return schedule(() => visit(accept));
  }
  function start(version) {
    const pending = new Map();
    schedule(async () => {
      await visit(row => {
        if (row.event === 'begin' && row.run) pending.set(row.run, row);
        if (['finish', 'interrupted'].includes(row.event)) pending.delete(row.run);
      });
      for (const { job, kind, run } of pending.values()) {
        await write(encode('interrupted', { job, kind, run }, clock()));
      }
    });
    record('startup', { version });
    const timer = setInterval(() => schedule(maintain), 60_000);
    timer.unref();
    return () => clearInterval(timer);
  }
  return { record, start, scan, clean: () => schedule(maintain) };
}

let active;
export function startDiagnostics(dir, version) {
  active = createStore(dir);
  const stop = active.start(version);
  const store = active;
  return () => { stop(); if (active === store) active = undefined; };
}
export function logEvent(...args) { active?.record(...args); }
export async function scanLogs(accept) {
  try { return await active.scan(accept); }
  catch { return { now: Date.now(), dropped: 1 }; }
}
