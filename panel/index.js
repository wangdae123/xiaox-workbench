import { service as wechatService } from './wechat/service.js';
import { readFile, realpath, rename, writeFile } from 'node:fs/promises';
import { fileURLToPath } from 'node:url';
import { createDrawingVision, createLookupVision } from './drawing-vision.js';
import { createUpdater } from './update.js';
import {
  createJob, createLookup, downloadArtifact, exportJob, getJob, getPhase, hasActiveJobs, jobSources, listHistoricalFiles, listJobs,
  openArtifact, openSource, retryDrawingJob, stopJobs, trashEmptyBatch, trashHistoricalFiles, workbenchOverview, workspace,
} from './jobs.js';

export const inject = ['commands'];

const runtimeDescriptor = fileURLToPath(new URL('./runtime.json', import.meta.url));
const updateOperations = new Set(['update', 'update-status']);
const fileOperations = new Set(['start', 'lookup', 'retry-drawings', 'export', 'trash-files', 'trash-empty-batch', 'source', 'reveal', 'download']);
let fileOperationsInFlight = 0;
const updater = createUpdater(workspace, { isBusy: () => fileOperationsInFlight > 0 || hasActiveJobs() });

async function syncRuntimeDescriptor() {
  const expected = JSON.stringify({ workspace });
  try {
    const existing = await readFile(runtimeDescriptor, 'utf8').catch(() => '');
    if (existing === expected) return;
    const temp = `${runtimeDescriptor}.${process.pid}.tmp`;
    await writeFile(temp, expected, { mode: 0o600 });
    await rename(temp, runtimeDescriptor);
  } catch {
    // Non-fatal if plugin directory is read-only.
  }
}

async function handleCommand(ctx, { agent, rawInput }, wechat, updateOnly = false) {
  let workingOnFiles = false;
  try {
    if (rawInput.length > 500_000) throw Error('请求过长。');
    const args = rawInput.trim() ? JSON.parse(rawInput) : { action: updateOnly ? 'update-status' : 'list' };
    if (updateOnly && !updateOperations.has(args.action)) throw Error('未知的小X更新操作。');
    if (args.action === 'workspace') {
      return { kind: 'success', text: JSON.stringify({ workspace }) };
    }
    const cwd = agent.session.header.cwd;
    if (!cwd || await realpath(cwd) !== await realpath(workspace)) {
      throw Error('小X 操作需要从 firecheck 工作区发起。');
    }
    if (fileOperations.has(args.action)) {
      updater.assertReady();
      workingOnFiles = true;
      fileOperationsInFlight += 1;
    }
    let payload;
    switch (args.action) {
      case 'wechat': payload = await wechat.command(args); break;
      case 'update': payload = updater.start(); break;
      case 'update-status': payload = updater.status(); break;
      case 'list': payload = await listJobs(); break;
      case 'overview': payload = await workbenchOverview(args.tracked); break;
      case 'files': payload = await listHistoricalFiles(); break;
      case 'trash-files': payload = await trashHistoricalFiles(args); break;
      case 'trash-empty-batch': payload = await trashEmptyBatch(args); break;
      case 'get': payload = await getJob(args.kind, args.id); break;
      case 'phase': payload = await getPhase(args.kind, args.id); break;
      case 'sources': payload = await jobSources(args.kind, args.id); break;
      case 'start': payload = await createJob(args, { allowExternal: true, readVision: createDrawingVision(ctx) }); break;
      case 'lookup': payload = await createLookup(args, createLookupVision(ctx)); break;
      case 'retry-drawings': payload = await retryDrawingJob(args.id, createDrawingVision(ctx), args.drawingMode); break;
      case 'export': payload = await exportJob(args); break;
      case 'reveal': await openArtifact(args); payload = { opened: true }; break;
      case 'download': payload = await downloadArtifact(args); break;
      case 'source': await openSource(args.id, args.index, args.kind); payload = { opened: true }; break;
      default: throw Error('未知的小X操作。');
    }
    return { kind: 'success', text: JSON.stringify(payload) };
  } catch (error) {
    return { kind: 'error', text: error instanceof Error ? error.message : String(error) };
  } finally {
    if (workingOnFiles) fileOperationsInFlight -= 1;
  }
}

export function apply(ctx) {
  syncRuntimeDescriptor();
  ctx.effect(() => {
    const wechat = wechatService(ctx, {
      guard: () => updater.assertReady(),
      active: delta => { fileOperationsInFlight += delta; },
    });
    const unregister = ctx.commands.register({
      name: 'firecheck',
      description: '小X批次操作及结果查询',
      input: { hint: '{"action":"list"}' },
      recordInput: false,
      handler: request => handleCommand(ctx, request, wechat),
    });
    const unregisterUpdate = ctx.commands.register({
      name: 'firecheck-update',
      description: '小X更新及状态查询',
      input: { hint: '{"action":"update-status"}' },
      recordInput: false,
      handler: request => handleCommand(ctx, request, wechat, true),
    });
    return () => {
      wechat.close();
      unregisterUpdate();
      unregister();
      stopJobs();
    };
  }, '小X');
}
