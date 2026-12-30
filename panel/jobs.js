import { errorFacts, logEvent } from './diagnostics.js';
import { execFile, spawn } from 'node:child_process';
import { randomUUID } from 'node:crypto';
import { constants, existsSync } from 'node:fs';
import { access, copyFile, lstat, mkdir, readFile, readdir, realpath, rename, stat, unlink, writeFile } from 'node:fs/promises';
import { homedir } from 'node:os';
import { basename, delimiter, extname, isAbsolute, join, relative, resolve, sep } from 'node:path';
import { fileURLToPath } from 'node:url';
import { createInterface } from 'node:readline';
import { promisify } from 'node:util';

export const workspace = resolve(fileURLToPath(new URL('../', import.meta.url)));
const lookupEnabled = process.platform === 'darwin';
const groups = {
  drawings: { name: '03_drawings', extensions: new Set(['.zip', '.rar', '.7z', '.pdf']) },
  ...(lookupEnabled ? { lookup: { name: '04_drawing_lookup' } } : {}),
  equipment: { name: '02_equipment_lists', extensions: new Set(['.xls', '.xlsx', '.csv', '.doc', '.docx']) },
};
const ID = /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/u;
const running = new Map();
const trashing = new Set();
const activeStatuses = new Set(['copying', 'running', 'exporting']);
const windows = process.platform === 'win32';
const localRuntime = join(workspace, '.venv', windows ? 'Scripts/python.exe' : 'bin/python');
export const runtime = windows || existsSync(localRuntime) ? localRuntime : join(homedir(), '.local/share/agent-runtimes/python-office/bin/python');
const toolPaths = windows ? [join(process.env.ProgramFiles ?? 'C:\\Program Files', '7-Zip')] : ['/opt/homebrew/bin', '/usr/local/bin', '/usr/bin', '/bin'];
const workerEnv = { ...process.env, PATH: [...toolPaths, process.env.PATH ?? ''].join(delimiter), PYTHONUTF8: '1' };
const workbench = join(workspace, 'processors/workbench.py');
const windowsDesktop = join(workspace, 'processors/windows_desktop.py');
const exec = promisify(execFile);

function desktopAction(action, paths = []) {
  if (windows) return exec(runtime, ['-B', windowsDesktop, action, ...paths], { env: workerEnv, windowsHide: true });
  if (action === 'trash') return exec('/usr/bin/trash', paths);
  return exec('/usr/bin/open', action === 'reveal' ? ['-R', ...paths] : paths);
}

function within(root, target) {
  const part = relative(root, target);
  return part !== '..' && !part.startsWith(`..${sep}`) && !isAbsolute(part);
}

function batchDir(kind, id) {
  if (!Object.hasOwn(groups, kind) || typeof id !== 'string' || !ID.test(id)) throw Error('找不到这条小X任务。');
  return join(workspace, groups[kind].name, 'batches', id);
}

async function readJob(dir) {
  const ticket = running.get(dir);
  const state = JSON.parse(await readFile(join(dir, 'job.json'), 'utf8'));
  // A worker writes its final state before exiting. Only offer the next
  // operation (e.g. exporting a preview) after the queue releases this batch.
  if (ticket !== running.get(dir)) return readJob(dir);
  if (ticket) return { ...state, status: ticket.status };
  if (activeStatuses.has(state.status)) {
    return { ...state, status: state.status === 'exporting' ? 'preview' : 'failed', message: '上次运行中断，请重试或重新导入。' };
  }
  return state;
}

async function writeJob(dir, state) {
  const target = join(dir, 'job.json');
  const temp = `${target}.${randomUUID()}.tmp`;
  await writeFile(temp, JSON.stringify(state), { mode: 0o600 });
  await rename(temp, target);
}

async function fileInputs(paths, entry, allowExternal) {
  if (!Array.isArray(paths) || !paths.length || paths.length > 100) throw Error('请选择 1 至 100 个文件。');
  const inputs = new Map();
  for (const path of paths) {
    if (typeof path !== 'string' || !path || path.includes('\0')) throw Error('文件路径无效。');
    const absolute = resolve(workspace, path);
    const source = await realpath(absolute);
    if (!allowExternal && !within(workspace, source)) throw Error('请使用小X工作区中的文件。');
    const name = basename(absolute);
    if (!entry.extensions.has(extname(name).toLowerCase())) throw Error(`此工作流不支持 ${name}。`);
    const info = await stat(source);
    if (!info.isFile() || !info.size) throw Error(`请选择非空文件：${name}`);
    inputs.set(source, { path: source, name, bytes: info.size });
  }
  return [...inputs.values()];
}

async function stage(dir, group, inputs, stageInput) {
  const inbox = join(dir, group.name, 'inbox');
  await mkdir(inbox, { recursive: true, mode: 0o700 });
  for (const input of inputs) {
    const extension = extname(input.name);
    const stem = basename(input.name, extension);
    let index = 1;
    for (;;) {
      const name = index === 1 ? input.name : `${stem} (${index})${extension}`;
      try {
        if (stageInput) {
          await stageInput(input.path, join(inbox, name));
        } else {
          await copyFile(input.path, join(inbox, name), constants.COPYFILE_EXCL);
        }
        break;
      } catch (error) {
        if (error.code !== 'EEXIST') throw error;
        index += 1;
      }
    }
  }
}

function startWorker(dir, operation, options, readVision, trace) {
  return new Promise((done, reject) => {
    const child = spawn(runtime, ['-B', workbench, dir, operation], {
      cwd: workspace,
      env: { ...workerEnv, XIAOX_DIAGNOSTICS: '1', FIRECHECK_VISION_PIPE: readVision ? '1' : '' },
      windowsHide: true,
      stdio: ['pipe', readVision ? 'pipe' : 'ignore', 'pipe'],
    });
    running.get(dir).worker = child;
    let message = '';
    let outcome = { status: 'failed' };
    const errors = createInterface({ input: child.stderr });
    errors.on('line', line => {
      if (!line.startsWith('XIAOX_LOG ')) {
        message = (message + line + '\n').slice(-3500);
        return;
      }
      try {
        const { event, ...facts } = JSON.parse(line.slice(10));
        if (event === 'result') outcome = facts;
        else logEvent(event, { ...facts, ...trace });
      } catch { /* Ignore damaged telemetry, preserve worker output. */ }
    });
    child.stdin.on('error', error => { if (error.code !== 'EPIPE') reject(error); });
    child.once('error', reject);
    child.once('close', code => code === 0 ? done(outcome)
      : reject(Object.assign(Error(message.trim() || '处理程序中断。'), { exit: code })));
    if (!readVision) {
      child.stdin.end(JSON.stringify(options));
      return;
    }
    const controller = new AbortController();
    const lines = createInterface({ input: child.stdout });
    child.once('close', () => { controller.abort(); lines.close(); });
    lines.on('line', async line => {
      let result, requestId;
      try {
        const request = JSON.parse(line);
        requestId = request.requestId;
        const context = { ...trace, request: randomUUID() };
        const started = Date.now();
        result = await readVision(request, controller.signal, context);
        const reason = result.reason ?? '';
        logEvent('vision', { ...context, ms: Date.now() - started, ok: !result.failed && !result.unavailable,
          reason: /超时/u.test(reason) ? 'timeout' : /凭据|登录|密钥/u.test(reason) ? 'auth'
            : /网络/u.test(reason) ? 'network' : result.unavailable ? 'unavailable' : result.failed ? 'rejected' : undefined });
      } catch (error) {
        logEvent('exception', { ...trace, ...errorFacts(error) });
        result = { unavailable: true };
      }
      if (requestId !== undefined) result = { ...result, requestId };
      if (!controller.signal.aborted && child.stdin.writable) child.stdin.write(JSON.stringify(result) + '\n');
    });
    child.stdin.write(JSON.stringify(options) + '\n');
  });
}

function queue(dir, state, operation, options, prepare, readVision, sourceDir) {
  if (running.has(dir)) throw Error('该批次正在运行。');
  if (trashing.has(dir)) throw Error('正在删除该批次的文件，请稍后重试。');
  const workerStatus = operation === 'export' ? 'exporting' : 'running';
  const ticket = { status: prepare ? 'copying' : workerStatus, sourceDir };
  running.set(dir, ticket);
  const started = Date.now();
  const trace = { job: state.id, kind: state.kind, operation, run: randomUUID(), mode: state.drawingMode };
  logEvent('begin', { ...trace, files: state.files?.length });
  if (prepare) state.files?.forEach(({ name, bytes }, i) => {
    logEvent('input', { ...trace, index: i + 1, bytes, format: extname(name).slice(1).toLowerCase() });
  });
  ticket.done = (async () => {
    try {
      if (prepare) await prepare();
      if (ticket.stopping) throw Error('插件已关闭，任务已停止。');
      await writeJob(dir, { ...state, status: workerStatus });
      ticket.status = workerStatus;
      logEvent('worker', { ...trace, ms: Date.now() - started });
      const outcome = await startWorker(dir, operation, options, readVision, trace);
      logEvent('finish', { ...outcome, ...trace, ms: Date.now() - started });
    } catch (error) {
      logEvent('exception', { ...trace, ...errorFacts(error), exit: error.exit });
      logEvent('finish', { ...trace, status: ticket.stopping ? 'stopped' : 'failed', ms: Date.now() - started });
      try {
        await writeJob(dir, { ...state, status: operation === 'export' ? 'preview' : 'failed', message: String(error.message) });
      } catch (writeError) {
        logEvent('exception', { ...trace, ...errorFacts(writeError) });
        console.error('小X无法更新任务状态', writeError);
      }
    } finally {
      running.delete(dir);
    }
  })();
}

export async function createJob({ kind, project, files, drawingMode = 'standard' }, { allowExternal = false, readVision, stageInput } = {}) {
  if (!Object.hasOwn(groups, kind) || !groups[kind].extensions) throw Error('请选择业务类型。');
  if (kind === 'drawings' && !['standard', 'fast'].includes(drawingMode)) throw Error('请选择图纸处理模式。');
  const title = typeof project === 'string' ? project.trim() : '';
  if (!title || title.length > 100 || /^\.+$/u.test(title) || /[\x00-\x1f/\\]/u.test(title)) throw Error('请填写有效的项目名，长度不超过 100 字。');
  await access(runtime, constants.X_OK).catch(() => {
    throw Object.assign(Error(`找不到小X的 Python 环境，请先运行 scripts/install-${windows ? 'windows.ps1' : 'macos.sh'}。`), { reason: 'missing-python' });
  });
  const group = groups[kind];
  const inputs = await fileInputs(files, group, allowExternal);
  const id = randomUUID();
  const dir = batchDir(kind, id);
  await mkdir(dir, { recursive: true, mode: 0o700 });
  const state = { id, kind, project: title, status: 'copying', createdAt: new Date().toISOString(), files: inputs.map(({ name, bytes }) => ({ name, bytes })) };
  if (kind === 'drawings') state.drawingMode = drawingMode;
  await writeJob(dir, state);
  queue(dir, state, 'process', {}, () => stage(dir, group, inputs, stageInput), kind === 'drawings' ? readVision : undefined);
  return state;
}

function lookupWords(value) {
  if (typeof value !== 'string' || value.length > 1000) throw Error('请缩短查找词或图纸范围。');
  const words = [...new Set(value.split(/[,，、;；\n]+/u).map(word => word.trim()).filter(Boolean))];
  if (words.length > 50) throw Error('每次最多填写 50 个词。');
  return words;
}

function readingDrawings(dir) {
  return [...running.values()].some(ticket => ticket.sourceDir === dir);
}

export async function createLookup({ sourceId, terms, scope = '' }, readVision) {
  if (!lookupEnabled) throw Error('图纸查找仅适用于 Mac 版。');
  const sourceDir = batchDir('drawings', sourceId);
  const targets = lookupWords(terms);
  const filters = lookupWords(scope);
  if (!targets.length) throw Error('请填写要查找的设备或部位名称。');
  return withIdleBatch(sourceDir, async canonical => {
    const source = await readJob(sourceDir);
    if (source.kind !== 'drawings' || !['completed', 'partial'].includes(source.status)) {
      throw Error('请先完成图纸整理。');
    }
    const archives = [];
    let manifest;
    for (const path of source.artifacts ?? []) {
      if (!safeRelativePath(path) || !path.startsWith('03_drawings/output/')) continue;
      const file = await findManagedFile(sourceDir, path, canonical);
      if (!file) throw Error('原批次的整理结果已不完整，请重新整理图纸。');
      if (path.endsWith('.zip')) archives.push(file.target);
      if (path.endsWith('.csv')) manifest = file.target;
    }
    if (!archives.length || !manifest) throw Error('该批次缺少整理后的 ZIP 或 CSV。');
    const id = randomUUID();
    const dir = batchDir('lookup', id);
    const state = { id, kind: 'lookup', project: source.project, sourceId, sourcePartial: source.status === 'partial',
      terms: targets, scope: filters, status: 'running', createdAt: new Date().toISOString() };
    await mkdir(dir, { recursive: true, mode: 0o700 });
    await writeJob(dir, state);
    queue(dir, state, 'process', { archives, manifest }, undefined, readVision, sourceDir);
    return state;
  });
}

export async function getJob(kind, id) {
  const dir = batchDir(kind, id);
  const state = await readJob(dir);
  if (!state.artifacts?.length || activeStatuses.has(state.status)) return state;
  const canonical = await canonicalBatchDir(dir);
  const files = await Promise.all(state.artifacts.map(artifact => findManagedFile(dir, artifact, canonical)));
  return { ...state, artifacts: state.artifacts.filter((_, index) => files[index]) };
}

export async function retryDrawingJob(id, readVision, drawingMode) {
  const dir = batchDir('drawings', id);
  const state = await readJob(dir);
  const resumable = state.drawingMode === 'fast' && ['paused', 'failed'].includes(state.status) && !state.artifacts?.length;
  if (state.kind !== 'drawings' || (!resumable && state.status !== 'review')) throw Error('这批图纸已处理或已在运行。');
  if (resumable) {
    if (!['standard', 'fast'].includes(drawingMode)) throw Error('请选择图纸处理模式。');
    state.drawingMode = drawingMode;
    state.message = '';
    delete state.progress;
    delete state.fastStats;
  }
  await jobSources('drawings', id);
  await unlink(join(dir, groups.drawings.name, 'state', 'retained_drawings.json')).catch(error => {
    if (error.code !== 'ENOENT') throw error;
  });
  queue(dir, state, 'process', {}, undefined, readVision);
  return { ...state, status: 'running', message: '', artifacts: [], reviewRows: [] };
}

export async function getPhase(kind, id) {
  const job = await readJob(batchDir(kind, id));
  return { status: job.status };
}

export async function jobSources(kind, id) {
  if (kind === 'lookup') throw Error('请从图纸整理批次重新发起查找。');
  const group = groups[kind];
  const dir = batchDir(kind, id);
  const state = await readJob(dir);
  const files = [];
  for (const child of ['inbox', 'archive/解压失败']) {
    const folder = join(dir, group.name, child);
    const entries = await readdir(folder, { withFileTypes: true }).catch(error => {
      if (error.code === 'ENOENT') return [];
      throw error;
    });
    for (const entry of entries) {
      if (entry.isFile() && group.extensions.has(extname(entry.name).toLowerCase())) {
        const path = join(folder, entry.name);
        files.push({ name: entry.name, path, bytes: (await stat(path)).size });
      }
    }
  }
  if (files.length !== state.files.length) throw Error('这批原件不完整，请重新选取原文件。');
  return files;
}

async function collectJobs() {
  const jobs = [];
  for (const [kind, group] of Object.entries(groups)) {
    const folder = join(workspace, group.name, 'batches');
    const dirs = await readdir(folder, { withFileTypes: true }).catch(error => {
      if (error.code === 'ENOENT') return [];
      throw error;
    });
    for (const dir of dirs) {
      if (!dir.isDirectory() || !ID.test(dir.name)) continue;
      try {
        const { project, createdAt, status } = await readJob(join(folder, dir.name));
        jobs.push({ id: dir.name, kind, project, createdAt, status });
      } catch (error) {
        if (error.code !== 'ENOENT') throw error;
      }
    }
  }
  return jobs.sort((a, b) => b.createdAt.localeCompare(a.createdAt));
}

export async function listJobs() {
  return (await collectJobs()).slice(0, 40);
}

export async function workbenchOverview(tracked = {}) {
  const jobs = await collectJobs();
  const entries = await Promise.all(Object.keys(groups).map(async kind => {
    const current = jobs.find(job => job.kind === kind && activeStatuses.has(job.status))
      ?? jobs.find(job => job.kind === kind && job.id === tracked?.[kind]);
    const details = current ? await getJob(kind, current.id).catch(error => {
      if (error.code === 'ENOENT') return null;
      throw error;
    }) : null;
    return [kind, details];
  }));
  return {
    history: jobs.slice(0, 40),
    ...(lookupEnabled ? {
      drawingBatches: jobs.filter(job => job.kind === 'drawings' && ['completed', 'partial'].includes(job.status)),
    } : {}),
    current: Object.fromEntries(entries),
    running: jobs.some(job => activeStatuses.has(job.status)),
  };
}

async function canonicalBatchDir(dir) {
  const root = await realpath(workspace);
  const expected = join(root, relative(workspace, dir));
  if (await realpath(dir) !== expected) throw Error('无法验证该批次的目录。');
  return expected;
}

async function findManagedFile(dir, path, canonical = undefined) {
  if (typeof path !== 'string') return null;
  const target = resolve(dir, path);
  if (isAbsolute(path) || target === dir || !within(dir, target)) return null;
  const info = await lstat(target, { bigint: true }).catch(error => {
    if (error.code === 'ENOENT') return null;
    throw error;
  });
  if (!info?.isFile()) return null;
  const root = canonical ?? await canonicalBatchDir(dir);
  if (await realpath(target).catch(error => {
    if (error.code === 'ENOENT') return null;
    throw error;
  }) !== join(root, relative(dir, target))) return null;
  return { target, bytes: Number(info.size), version: `${info.ino}:${info.mtimeNs}:${info.size}` };
}

function managedFolders(kind) {
  const group = groups[kind].name;
  return {
    [`${group}/inbox`]: '原件副本',
    [`${group}/archive`]: '原件副本',
    [`${group}/output`]: '整理结果',
    ...(kind === 'drawings' || kind === 'lookup' ? { review: '原图预览' } : {}),
  };
}

function safeRelativePath(path) {
  return typeof path === 'string' && !path.includes('\0')
    && (!windows || !/[\\:]/u.test(path))
    && path.split('/').every(segment => segment && !segment.startsWith('.'));
}

async function collectManagedFiles(dir, canonical, folder, category) {
  const target = join(dir, folder);
  const actual = await realpath(target).catch(error => {
    if (error.code === 'ENOENT') return null;
    throw error;
  });
  if (actual !== join(canonical, folder)) return [];
  const entries = await readdir(target, { withFileTypes: true }).catch(error => {
    if (error.code === 'ENOENT' || error.code === 'ENOTDIR') return [];
    throw error;
  });
  const files = [];
  for (const entry of entries) {
    if (entry.name.startsWith('.')) continue;
    if (entry.isDirectory() && entry.name.startsWith('equipment-poi-') && folder.endsWith('/output')) continue;
    const path = `${folder}/${entry.name}`;
    if (entry.isDirectory()) {
      files.push(...await collectManagedFiles(dir, canonical, path, category));
    } else if (entry.isFile()) {
      const file = await findManagedFile(dir, path, canonical);
      if (file) files.push({ path, name: entry.name, category, bytes: file.bytes, version: file.version });
    }
  }
  return files;
}

export async function isEmptyBatch(dir, kind) {
  // Only batch bookkeeping, disposable processing/staging temps, and Finder metadata
  // may remain when moving a folder as a unit.
  const group = groups[kind].name;
  const metadata = new Set([
    'job.json', 'job.writing', 'equipment-preview.json', 'verified-titleblocks.json',
    `${group}/state/pending_drawings_batch.json`,
    `${group}/state/retained_drawings.json`,
  ]);
  const disposableDirs = new Set(kind === 'drawings' ? [`${group}/processing`] : []);
  async function check(folder = '') {
    const entries = await readdir(join(dir, folder), { withFileTypes: true });
    for (const entry of entries) {
      const path = folder ? `${folder}/${entry.name}` : entry.name;
      if (entry.isDirectory()) {
        if (disposableDirs.has(path)) continue;
        if (kind === 'equipment' && folder === `${group}/output` && entry.name.startsWith('equipment-poi-')) continue;
        if (!await check(path)) return false;
      } else if (
        !entry.isFile()
        || (
          entry.name !== '.DS_Store'
          && !metadata.has(path)
          && !(folder === '' && entry.name.startsWith('job.json.') && entry.name.endsWith('.tmp'))
        )
      ) {
        return false;
      }
    }
    return true;
  }
  return check();
}

export async function listHistoricalFiles() {
  const batches = [];
  for (const job of await collectJobs()) {
    const dir = batchDir(job.kind, job.id);
    if (activeStatuses.has(job.status) || running.has(dir) || readingDrawings(dir) || trashing.has(dir)) continue;
    try {
      const canonical = await canonicalBatchDir(dir);
      const files = [];
      for (const [folder, category] of Object.entries(managedFolders(job.kind))) {
        files.push(...await collectManagedFiles(dir, canonical, folder, category));
      }
      if (files.length || await isEmptyBatch(dir, job.kind)) batches.push({ ...job, files });
    } catch (error) {
      if (error.code !== 'ENOENT') throw error;
    }
  }
  return batches;
}

async function withIdleBatch(dir, action) {
  if (running.has(dir) || readingDrawings(dir) || trashing.has(dir)) throw Error('该批次正在使用，请稍后重试。');
  trashing.add(dir);
  try {
    const canonical = await canonicalBatchDir(dir);
    const state = await readJob(dir);
    if (activeStatuses.has(state.status)) throw Error('该批次正在处理，请稍后重试。');
    return await action(canonical);
  } finally {
    trashing.delete(dir);
  }
}

export async function trashHistoricalFiles({ kind, id, files }) {
  const dir = batchDir(kind, id);
  const folders = Object.keys(managedFolders(kind));
  if (!Array.isArray(files) || !files.length || files.length > 50 || files.some(file =>
    !safeRelativePath(file?.path) || typeof file.version !== 'string'
    || !folders.some(folder => file.path.startsWith(`${folder}/`)))) {
    throw Error('请选择小X历史批次中的文件。');
  }
  return withIdleBatch(dir, async canonical => {
    const deleted = [];
    const failed = [];
    const targets = new Map();
    for (const { path, version } of files) {
      const file = await findManagedFile(dir, path, canonical);
      if (!file || version !== file.version) {
        failed.push({ path, message: '文件已移动或发生变化，请刷新后重新选择。' });
      } else {
        targets.set(path, file.target);
      }
    }
    if (targets.size) {
      await desktopAction('trash', [...targets.values()]).catch(() => {});
      for (const [path, target] of targets) {
        try {
          await lstat(target);
          failed.push({ path, message: '无法移到废纸篓。' });
        } catch (error) {
          if (error.code === 'ENOENT') deleted.push(path);
          else failed.push({ path, message: '无法确认删除结果，请刷新。' });
        }
      }
    }
    return { deleted, failed };
  });
}

export async function trashEmptyBatch({ kind, id }) {
  const dir = batchDir(kind, id);
  return withIdleBatch(dir, async canonical => {
    if (!await isEmptyBatch(canonical, kind)) throw Error('批次里仍有文件，已保留文件夹。');
    await desktopAction('trash', [canonical]).catch(() => {
      throw Error('无法将该批次文件夹移到废纸篓。');
    });
    return { removed: true };
  });
}

export async function exportJob({ id, systems }) {
  const dir = batchDir('equipment', id);
  const state = await readJob(dir);
  if (state.status !== 'preview') throw Error('请等待设备清单预览就绪。');
  if (!systems || Array.isArray(systems) || typeof systems !== 'object') throw Error('设备分类表无效。');
  const expected = (state.unknown ?? []).map(row => String(row.id));
  if (Object.keys(systems).length !== expected.length || expected.some(key => !state.options.includes(systems[key]))) {
    throw Error('请先选完所有待确认的消防系统。');
  }
  queue(dir, state, 'export', { systems });
  return { ...state, status: 'exporting' };
}

export async function openDirectory(path) {
  if (await realpath(path) !== path || !(await stat(path)).isDirectory()) throw Error('文件夹不可用。');
  await desktopAction('open', [path]);
}

export async function openArtifact({ kind, id, artifact }) {
  const dir = batchDir(kind, id);
  if (artifact === undefined) await readJob(dir);
  const target = artifact === undefined ? await canonicalBatchDir(dir) : await artifactTarget(dir, artifact);
  await desktopAction(artifact === undefined ? 'open' : 'reveal', [target]).catch(() => {
    throw Error('无法在文件管理器中打开。');
  });
}

async function artifactTarget(dir, artifact) {
  const state = await readJob(dir);
  if (typeof artifact !== 'string' || !(state.artifacts ?? []).includes(artifact)) {
    throw Error('此文件不属于当前批次的处理结果。');
  }
  const file = await findManagedFile(dir, artifact);
  if (!file) throw Error('找不到此结果文件，可能已被移到废纸篓。');
  return file.target;
}

export async function downloadArtifact({ kind, id, artifact }) {
  const dir = batchDir(kind, id);
  const target = await artifactTarget(dir, artifact);
  const downloads = windows
    ? (await desktopAction('downloads')).stdout.trim()
    : join(homedir(), 'Downloads');
  await mkdir(downloads, { recursive: true, mode: 0o700 });
  const extension = extname(target);
  const stem = basename(target, extension);
  for (let number = 1; ; number += 1) {
    const name = number === 1 ? basename(target) : `${stem} (${number})${extension}`;
    try {
      await copyFile(target, join(downloads, name), constants.COPYFILE_EXCL);
      return { name };
    } catch (error) {
      if (error.code !== 'EEXIST') throw Error('无法保存到「下载」文件夹，请检查文件是否仍在原处以及文件夹权限。');
    }
  }
}

export async function sourcePath(id, index, kind = 'drawings') {
  if (!['drawings', 'lookup'].includes(kind)) throw Error('不支持此批次的图纸预览。');
  const dir = batchDir(kind, id);
  const options = { index };
  if (kind === 'lookup') {
    await canonicalBatchDir(dir);
    const state = await readJob(dir);
    const row = Number.isInteger(index) && state.matches?.[index];
    if (!row || basename(row.archive) !== row.archive) throw Error('找不到对应的图面线索。');
    const source = batchDir('drawings', state.sourceId);
    options.archive = await artifactTarget(source, '03_drawings/output/' + row.archive);
  }
  const proc = spawn(runtime, ['-B', workbench, dir, 'source'], {
    cwd: workspace,
    env: workerEnv,
    windowsHide: true,
    stdio: ['pipe', 'pipe', 'pipe'],
    timeout: 90_000,
  });
  const output = await new Promise((done, reject) => {
    let stdout = '';
    let stderr = '';
    proc.stdout.on('data', data => { stdout += String(data); });
    proc.stderr.on('data', data => { stderr = (stderr + String(data)).slice(-3500); });
    proc.once('error', reject);
    proc.stdin.on('error', reject);
    proc.once('close', code => code === 0 ? done(stdout) : reject(Error(stderr.trim() || '无法预览原图。')));
    proc.stdin.end(JSON.stringify(options));
  });
  const target = await realpath(JSON.parse(output));
  if (!within(await realpath(dir), target)) throw Error('无法定位该批次的 PDF。');
  return target;
}

export async function artifactPath(kind, id, artifact) {
  const dir = batchDir(kind, id);
  await canonicalBatchDir(dir);
  return artifactTarget(dir, artifact);
}

export async function openSource(id, index, kind = 'drawings') {
  const target = await sourcePath(id, index, kind);
  await desktopAction('open', [target]).catch(() => { throw Error('无法打开原图 PDF。'); });
}

export function stopJobs() {
  for (const ticket of running.values()) {
    ticket.stopping = true;
    ticket.worker?.kill();
  }
}

export function hasActiveJobs() {
  return running.size > 0 || trashing.size > 0;
}
