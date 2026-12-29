import { basename, extname, join } from 'node:path';
import { randomInt, randomUUID } from 'node:crypto';
import * as jobs from '../jobs.js';
import { createDrawingVision, createLookupVision } from '../drawing-vision.js';
import { command, help, interpret } from './intent.js';
import { addFile, locate, render, search, stageChosen, supported, withChosen, withTransfer } from './files.js';
import { editDocument } from './document.js';
import { FolderBrowser } from './folder.js';
import { Notice, documentLimit, limit } from './ilink.js';

const titles = { drawings: '图纸整理', lookup: '图纸查找', equipment: '设备清单' };
const phases = { copying: '导入中', running: '处理中', exporting: '导出中', preview: '等待确认',
  paused: '已暂停，请在电脑上继续', partial: '部分完成，请复核', completed: '已完成', failed: '失败，请查看电脑端详情' };
const busy = new Set(['copying', 'running', 'exporting']);
const kinds = { drawings: /\.(pdf|zip|rar|7z)$/iu, equipment: /\.(xlsx?|docx?|csv)$/iu };
function requireThat(ok, message = '参数无效，请回复“菜单”查看用法。') {
  if (!ok) throw new Notice(message);
}
function at(entries, number) {
  requireThat(Number.isInteger(number) && number > 0 && number <= entries.length, '编号无效，请先查询列表。');
  requireThat(entries[number - 1], '无法核对此行，请回复“查找 文件名”后再操作。');
  return entries[number - 1];
}

export function summary(job) {
  const stats = job.progress;
  const progress = stats?.total ? ' ' + (stats.completed ?? stats.index ?? 0) + '/' + stats.total : '';
  const counts = job.counts;
  const quantity = counts ? ({ drawings: '整理 ' + counts.organized + ' 张', equipment: '共 ' + counts.rows + ' 项',
    lookup: '找到 ' + counts.hits + ' 处' })[job.kind] : '';
  return [job.project, titles[job.kind], (phases[job.status] ?? job.status) + progress, quantity].filter(Boolean).join(' · ');
}

function review(task, job, page = 1) {
  const unknown = job.unknown ?? [];
  const pages = Math.max(1, Math.ceil(unknown.length / 15));
  requireThat(Number.isInteger(page) && page >= 1 && page <= pages, '预览页码不存在。');
  const start = (page - 1) * 15;
  return [summary(job), ...(job.rows ?? []).slice(0, 3).map(row => row.slice(0, 3).join(' / ').slice(0, 80)),
    ...(unknown.length ? ['待分类 ' + unknown.length + ' 项（第 ' + page + '/' + pages + ' 页）',
      ...unknown.slice(start, start + 15).map((r, i) => (start + i + 1) + '. ' + [r.name, r.model].join(' ').slice(0, 52)),
      '系统选项：' + job.options.map((s, i) => (i + 1) + ' ' + s).join('、'),
      ...(pages > page ? ['下一页回复“预览 ' + task.no + ' ' + (page + 1) + '”'] : []),
      '按全部待分类项的顺序回复“导出 ' + task.no + ' ' + Array(Math.min(3, unknown.length)).fill('1').join(',') + '”，将 1 换为所选系统编号。']
      : ['确认后回复“导出 ' + task.no + '”生成 XLS。'])].join('\n');
}

export class Assistant {
  constructor({ ctx, state, inbox, api, signal, save, log, backend = jobs, planner = interpret, preview = render, capture }) {
    this.browser = new FolderBrowser(this, capture);
    Object.assign(this, { ctx, state, inbox, api, signal, save, log, backend, planner, preview });
  }

  root(id) {
    const root = id === this.inbox.id ? this.inbox : this.state.roots.find(r => r.id === id);
    requireThat(root, '文件夹授权已撤销。');
    return root;
  }

  text(context, text) {
    this.signal.throwIfAborted();
    return this.api.text(this.state.account, context, text);
  }

  async send(context, name, bytes, image = false) {
    this.signal.throwIfAborted();
    try {
      await this.api.file(this.state.account, context, name, bytes, image);
    } catch (error) {
      this.signal.throwIfAborted();
      if (!image || error instanceof Notice) throw error;
      throw new Notice('截图已生成，但微信未确认收到图片。请稍后重试，或检查电脑端的微信连接。');
    }
    this.log('已发送 · ' + name);
  }

  async handle(message) {
    this.signal.throwIfAborted();
    const context = message.context_token;
    const items = message.item_list ?? [];
    const inMenu = this.inMenu;
    this.inMenu = false;
    const files = items.filter(i => i.type === 4 || i.type === 2);
    const text = items.map(i => i.text_item?.text || i.voice_item?.text || '').join(' ').trim();
    if (files.length) {
      this.browser.clear();
      requireThat(files.length <= 5, '请每次发送不超过 5 个附件。');
      const entries = [];
      this.state.selection = [];
      this.pending = null;
      for (const item of files) {
        const name = item.type === 2 ? '微信图片.jpg' : item.file_item?.file_name;
        requireThat(typeof name === 'string' && supported(name), '不支持这个文件名或格式。');
        const chunks = await this.api.download(item);
        entries.push(await addFile(this.inbox, randomUUID().slice(0, 8) + '_' + name, chunks, this.signal));
        this.log('已收取 · ' + name);
      }
      this.state.selection = entries;
      if (!text) {
        const hints = [];
        const drawing = entries.findIndex(e => kinds.drawings.test(e.name)) + 1;
        const equipment = entries.findIndex(e => kinds.equipment.test(e.name)) + 1;
        const editable = entries.findIndex(e => e.size <= documentLimit && /\.(docx|xlsx|pdf)$/iu.test(e.name)) + 1;
        if (drawing) hints.push('回复“整理图纸 ' + drawing + '”或“极速整理 ' + drawing + '”。');
        if (equipment) hints.push('回复“设备清单 ' + equipment + '”生成清单。');
        if (editable) hints.push('回复“修改 ' + editable + ' 具体要求”可用 DeepSeek 编辑正文，另存并发回。');
        return this.text(context, ['已保存至微信收件箱。', this.list(), ...hints].join('\n'));
      }
    }
    requireThat(text && text.length <= 3000, '请发送文字或可处理的文件。');
    const local = this.pending && /^\d{6}$/u.test(text) ? { action: 'confirm', pin: text } : command(text, inMenu);
    let intent = local;
    if (!intent) {
      requireThat(this.state.preferences.chat, '自然语言暂不可用，请回复“菜单”使用本地指令。');
      const history = this.state.tasks.slice(-6).map(({ no, kind }) => ({ no, kind }));
      intent = await this.planner(this.ctx, text, { history, fileCount: this.state.selection.length,
        previous: this.previous }, this.signal);
      this.previous = text.slice(0, 200);
    }
    this.signal.throwIfAborted();
    if (intent.action !== 'confirm') this.pending = null;
    const reply = msg => this.text(context, msg);
    switch (intent.action) {
      case 'help':
        this.inMenu = true;
        return reply(intent.text ?? help);
      case 'edit': return editDocument(this, local ?? {}, text, context);
      case 'chooseScreenshot': return reply('要截哪一项？请回复“电脑截图”“列表截图”或“文件夹截图 1”。要看第 1 份 PDF 或图片，请回复“截图 1”。');
      case 'folder': case 'turn': case 'allPages': case 'enter': case 'parent':
        return this.browser.command(intent, context, text);
      case 'listing': return this.listing(intent, context, text);
      case 'cancel': {
        const active = this.browser.series;
        this.browser.series = null;
        return reply(active ? '已停止连续截图。' : '已取消待确认操作。');
      }
      case 'answer': return reply('DSH · ' + String(intent.text || help));
      case 'roots': return reply(this.state.roots.map((r, i) => (i + 1) + '. ' + basename(r.path)
        + (r.write ? '（允许新增）' : '')).join('\n') || '请先在电脑上添加文件夹。');
      case 'copy':
      case 'screen': return this.ask(intent, reply);
      case 'confirm': return this.confirm(intent.pin, context);
      case 'tasks': return reply(this.state.tasks.slice(-12).reverse().map(t => t.no + '. ' + t.label).join('\n') || '还没有微信任务。');
      case 'lookup': case 'result': case 'status': case 'detail': case 'review': case 'export':
        return this.taskCommand(intent, context);
      case 'find': case 'send': case 'image': case 'drawings': case 'equipment':
        return this.fileCommand(intent, context);
      default: throw new Notice('未知指令，请回复“菜单”。');
    }
  }

  list() {
    return this.state.selection.map((item, i) => (i + 1) + '. ' + basename(this.root(item.root).path)
      + '/' + item.name.slice(-106) + ' · ' + new Date(item.time).toLocaleDateString('zh-CN')).join('\n');
  }

  async listing(intent, context, text) {
    const { roots, selection } = this.state;
    let entries = selection.filter(Boolean);
    let pages = 1;
    let title = '当前文件列表';
    let note = '最近一次查找或接收的文件';
    if (intent.root !== undefined || intent.folder || !entries.length) {
      const named = roots.filter(r => text.normalize('NFC').includes(basename(r.path).normalize('NFC')));
      const root = intent.root !== undefined ? at(roots, intent.root)
        : named.length === 1 ? named[0] : roots.length === 1 ? roots[0] : null;
      if (!root) return this.text(context, roots.length
        ? '请选择授权文件夹，例如“文件夹截图 1”。\n' + roots.map((r, i) => (i + 1) + '. ' + basename(r.path)).join('\n')
        : '请先在电脑上添加文件夹，或回复“查找 关键词”查找收件箱文件。');
      requireThat(root.send, '此目录不允许发送，请重新添加文件夹。');
      const { matches, truncated } = await search([root], '', this.signal, !intent.direct);
      requireThat(matches.length, '该目录下没有可列出的支持格式文件。');
      const page = intent.page ?? 1;
      const total = Math.ceil(matches.length / 10);
      pages = total;
      requireThat(page >= 1 && page <= total, '页码无效，共 ' + total + ' 页。');
      entries = matches.slice((page - 1) * 10, page * 10);
      title = basename(root.path);
      note = (intent.direct ? '当前目录' : '含子目录') + ' · 按修改时间排序 · ' + (truncated ? '已扫描部分目录 · ' : '') + '第 ' + page + ' / ' + total + ' 页';
      if (page < total) note += '   回复“下一页”继续';
    }
    const rows = [];
    for (const entry of entries) {
      const root = this.root(entry.root);
      requireThat(root.send, '列表含未允许发送的目录，请改用“文件夹截图 编号”选择已授权的目录。');
      const current = await locate(root, entry.name).catch(() => null);
      requireThat(current && current.version === entry.version, '文件列表有变动，请重新查找或回复“文件夹截图 编号”。');
      rows.push({ name: basename(entry.name), folder: basename(root.path) + '/' + entry.name.slice(0, -basename(entry.name).length),
        size: entry.size, time: entry.time });
    }
    const image = await this.preview({ listing: { title, note, rows } }, undefined, this.signal);
    await this.send(context, '文件列表.png', image, true);
    this.state.selection = entries;
    if (!intent.direct) this.browser.clear();
    return { pages };
  }

  ask(intent, reply) {
    const operation = intent.action === 'copy';
    const entry = operation && at(this.state.selection, intent.index);
    const dest = operation && at(this.state.roots, intent.to);
    requireThat(operation ? dest.write && this.root(entry.root).send : this.state.preferences.screen,
      operation ? '文件夹权限不可用，请检查授权目录。' : '电脑截屏权限不可用，请检查系统授权。');
    const pin = String(randomInt(100000, 1000000));
    this.pending = { entry, dest, pin, until: Date.now() + 60000 };
    if (!operation) this.log('电脑截屏 · 等待微信确认');
    return reply((operation ? '将 ' + entry.name + ' 复制到 ' + basename(dest.path) + '，保留原件。'
      : '将截取电脑当前屏幕，可能包含私人信息。') + '60 秒内回复“确认 ' + pin + '”，或回复“取消”。');
  }

  async confirm(pin, context) {
    const request = this.pending;
    this.pending = null;
    requireThat(request && request.pin === pin && Date.now() <= request.until, '确认码无效或已过期。');
    if (!request.entry) {
      requireThat(this.state.preferences.screen);
      return this.send(context, '电脑截屏.png', await this.preview({ screen: true }, undefined, this.signal), true);
    }
    const source = this.root(request.entry.root);
    requireThat(source.send);
    const dest = this.root(request.dest.id);
    const name = basename(request.entry.name);
    await withChosen(source, request.entry, this.signal, data =>
      addFile(dest, name, Buffer.isBuffer(data) ? data : data.read(), this.signal));
    this.log('已复制 · ' + name);
    return this.text(context, '已复制到 ' + basename(dest.path) + '。');
  }

  async fileCommand(intent, context) {
    const { action, query } = intent;
    const processing = Object.hasOwn(kinds, action);
    let indices = intent.indices ?? [intent.index ?? (this.state.selection.length === 1 ? 1 : undefined)];
    if (query || action === 'find') {
      this.browser.clear();
      requireThat(typeof query === 'string' && query.trim() && query.length <= 150, '请说明要查找的文件名。');
      this.state.selection = [];
      const { matches, truncated } = await search([...this.state.roots, this.inbox], query, this.signal);
      const result = processing ? matches.filter(m => kinds[action].test(m.name)) : matches;
      this.state.selection = result.slice(0, 10);
      requireThat(result.length, '未找到符合条件的文件。' + (truncated ? '扫描已达上限，请缩小授权范围。' : ''));
      if (action === 'find' || (result.length > 1 && intent.latest !== true) || truncated)
        return this.text(context, (truncated ? '只扫描了前 1 万项。' : '') + '按修改时间列出前 10 个匹配文件：\n'
          + this.list() + '\n请回复操作和编号，如“发送 1”或“整理图纸 1,2”。');
      indices = [1];
    }
    requireThat(Array.isArray(indices) && indices.length >= 1 && indices.length <= 10);
    const entries = indices.map(n => at(this.state.selection, n));
    const roots = entries.map(e => this.root(e.root));
    requireThat(roots.every(r => r.send), '目录发送权限不可用，请重新添加文件夹。');
    this.signal.throwIfAborted();
    const entry = entries[0];
    if (!processing) {
      requireThat(entries.length === 1, '一次请选择一个文件。');
      if (action === 'send')
        return withChosen(roots[0], entry, this.signal, data => this.send(context, basename(entry.name), data));
      requireThat(/\.(pdf|png|jpe?g|webp)$/iu.test(entry.name), '可截图 PDF、PNG、JPEG 和 WebP。');
      const image = await withChosen(roots[0], entry, this.signal, data =>
        this.preview({ page: intent.page ?? 1, region: intent.region, pdf: /\.pdf$/iu.test(entry.name) }, data, this.signal));
      return this.send(context, '文件截图.png', image, true);
    }
    requireThat(entries.every(e => kinds[action].test(e.name)), '所选文件的格式不适用于此任务。');
    requireThat(entries.every(e => e.size && e.size <= limit), '请使用非空且不超过 1 GiB 的本机资料。');
    if (action === 'drawings') this.checkModel(roots);
    const files = entries.map((e, i) => join(roots[i].path, e.name));
    const project = basename(entry.name, extname(entry.name)).replace(/^[a-f0-9]{8}_/u, '').slice(0, 96);
    const job = await this.backend.createJob({ kind: action, project, files, drawingMode: intent.fast === true ? 'fast' : 'standard' }, {
      allowExternal: true,
      stageInput: (path, destination) => {
        const i = files.indexOf(path);
        requireThat(i !== -1, '文件已变动。');
        return stageChosen(roots[i], entries[i], destination);
      },
      readVision: action === 'drawings' ? createDrawingVision(this.ctx) : undefined,
    });
    return this.track(job, roots, context);
  }

  checkModel(roots) {
    requireThat(roots.every(r => r.model), '图纸识别授权不可用，请检查授权目录。');
  }

  async track(job, roots, context) {
    const task = { id: job.id, kind: job.kind, no: ++this.state.sequence, roots: [...new Set(roots.map(r => r.id))],
      label: summary(job), context, watching: true };
    this.state.tasks.push(task);
    // Keep active and pending classification tasks even beyond the history window.
    const recent = this.state.tasks.slice(-100);
    this.state.tasks = this.state.tasks.filter(t => t.watching || t.pendingReview || recent.includes(t));
    this.log('任务 ' + task.no + ' · ' + job.project);
    await this.save();
    return this.text(context, '任务 ' + task.no + ' · ' + task.label + '\n回复“进度 ' + task.no + '”查询。');
  }

  async taskCommand(intent, context) {
    const task = this.state.tasks.find(t => t.no === intent.index);
    requireThat(task, '找不到这个微信任务，请回复“任务”。');
    const roots = task.roots.map(id => this.root(id));
    requireThat(roots.every(r => r.send), '原目录的微信发送权限已关闭。');
    const job = await this.backend.getJob(task.kind, task.id);
    this.signal.throwIfAborted();
    task.label = summary(job);
    task.context = context;
    if (intent.action === 'lookup') {
      this.checkModel(roots);
      requireThat(process.platform === 'darwin', '图纸查找目前仅支持 Mac。');
      requireThat(job.kind === 'drawings' && ['completed', 'partial'].includes(job.status), '请选择已完成的图纸整理任务。');
      requireThat(typeof intent.terms === 'string' && intent.terms.trim(), '请提供部位名称。');
      const lookup = await this.backend.createLookup({ sourceId: task.id, terms: intent.terms,
        scope: intent.scope ?? '' }, createLookupVision(this.ctx));
      return this.track(lookup, roots, context);
    }
    if (intent.action === 'export') {
      requireThat(job.kind === 'equipment' && job.status === 'preview', '设备清单尚未就绪或已经导出。');
      requireThat(intent.choices.length === job.unknown.length, '请按顺序为全部待分类项选择系统。');
      const systems = Object.fromEntries(job.unknown.map((row, i) => [row.id, at(job.options, intent.choices[i])]));
      await this.backend.exportJob({ id: task.id, systems });
      task.watching = true;
      task.label = job.project + ' · 导出中';
      return this.text(context, '正在生成 XLS。');
    }
    if (intent.action === 'detail') return this.detail(task, job, context, intent.page ?? 1);
    if (intent.action === 'result') return this.deliver(task, job, context);
    return this.text(context, job.status === 'preview' ? review(task, job, intent.page) : task.label);
  }

  async detail(task, job, context, number) {
    requireThat(task.kind === 'lookup' && job.matches?.length, '没有可预览的查找结果。');
    const match = at(job.matches, number);
    const path = await this.backend.sourcePath(task.id, number - 1, 'lookup');
    const image = await withTransfer(path, undefined, this.signal, data =>
      this.preview({ page: match.page, outline: match.outline, pdf: true }, data, this.signal));
    await this.text(context, [match.term, match.location, match.title, '第 ' + match.page + ' 页', match.estimated ? '估算范围，请复核' : ''].filter(Boolean).join(' · '));
    return this.send(context, '图纸局部.png', image, true);
  }

  async deliver(task, job, context) {
    const reply = msg => this.text(context, msg);
    if (job.status === 'preview') return reply(review(task, job));
    await reply('任务 ' + task.no + ' · ' + summary(job) + (job.matches?.length ? '\n回复“局部 ' + task.no + ' 1”查看第 1 处。' : ''));
    if (!['completed', 'partial'].includes(job.status)) return;
    for (const name of job.artifacts ?? []) {
      try {
        const path = await this.backend.artifactPath(task.kind, task.id, name);
        await withTransfer(path, undefined, this.signal, data => this.send(context, basename(name), data));
      } catch (error) {
        await reply(basename(name) + ' 未发送。' + (error instanceof Notice ? error.message : '请在电脑上查看，或回复“结果 ' + task.no + '”重试。'));
      }
    }
    if (job.matches?.length) await this.detail(task, job, context, 1);
  }

  async tick() {
    for (const task of this.state.tasks.filter(t => t.watching)) {
      this.signal.throwIfAborted();
      try {
        if (!task.roots.every(id => this.root(id).send)) { task.watching = false; continue; }
        const job = await this.backend.getJob(task.kind, task.id);
        task.label = summary(job);
        if (busy.has(job.status)) {
          const stats = job.progress;
          const done = stats?.completed ?? stats?.index ?? 0;
          if (!task.halfway && stats?.total > 1 && done < stats.total && done * 2 >= stats.total) {
            task.halfway = true;
            await this.save();
            await this.text(task.context, '任务 ' + task.no + ' · ' + task.label).catch(() => {});
          }
          continue;
        }
        task.watching = false;
        task.pendingReview = job.status === 'preview';
        await this.save();
        await this.deliver(task, job, task.context);
        this.log('任务 ' + task.no + ' · ' + phases[job.status]);
      } catch {
        this.signal.throwIfAborted();
        task.watching = false;
        this.log('任务 ' + task.no + ' 通知失败，可在微信查询结果');
      }
      await this.save();
    }
  }
}
