import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { cp, mkdir, mkdtemp, readFile, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';
import vm from 'node:vm';
import { createDrawingVision, createLookupVision } from '../panel/drawing-vision.js';
import { createJob, createLookup, isEmptyBatch, jobSources, workbenchOverview } from '../panel/jobs.js';

const png = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAAEElEQVR4nGP4z8BQDwAEgAF/QualzQAAAABJRU5ErkJggg==';

test('drawing lookup requires targets and a managed source batch rather than arbitrary paths', async () => {
  const sourceId = '00000000-0000-0000-0000-000000000000';
  await assert.rejects(createJob({ kind: 'lookup', project: '测试', files: ['example.pdf'] }), /业务类型/);
  const overview = await workbenchOverview();
  assert.ok(Object.hasOwn(overview.current, 'lookup'));
  assert.ok(Array.isArray(overview.drawingBatches));
  await assert.rejects(createLookup({ sourceId: '../other', terms: '防火窗' }), /找不到/);
  await assert.rejects(createLookup({ sourceId, terms: ' ，、' }), /请填写/);
  await assert.rejects(jobSources('lookup', sourceId), /图纸整理批次/);
});

function mockCtx(tokenFn) {
  return {
    get(name) {
      if (name === 'deepseekAccount') return { resolveToken: tokenFn };
      return null;
    },
  };
}

function okResponse(jsonObj) {
  return {
    ok: true,
    status: 200,
    async json() {
      return { content: [{ type: 'text', text: JSON.stringify(jsonObj) }] };
    },
  };
}

function statusResponse(status) {
  return {
    ok: false,
    status,
    body: { async cancel() {} },
  };
}

test('lookup sends the relevant targets and window IDs to Flash and returns located labels', async () => {
  const labels = [{ text: '柴油发电机房', box: [200, 400, 325, 445] }];
  const calls = [];
  const vision = createLookupVision(mockCtx(async () => 'lookup-token'), async (url, options) => {
    assert.equal(url, 'https://api.deepseek.com/anthropic/v1/messages');
    const { model, messages } = JSON.parse(options.body);
    assert.equal(model, 'deepseek-flash');
    const [prompt, image] = messages[0].content;
    assert.equal(image.source.data, png);
    calls.push(prompt.text);
    return okResponse({ lines: labels, complete: true });
  });
  const answer = await vision({ images: [png], targets: ['发电机房', '防火窗'], codes: ['C1318'] });
  assert.deepEqual(answer.lines, labels);
  assert.equal(answer.complete, true);
  assert.match(calls[0], /柴油发电机房/);
  assert.match(calls[0], /C1318/);
  assert.doesNotMatch(calls[0], /气体灭火/);
  await vision({ images: [png], targets: ['防火窗'], codes: [], schedule: true });
  assert.match(calls[1], /门窗表/);
});

test('lookup cannot mistake invalid model data or missing login for no matches', async () => {
  const request = { images: [png], targets: ['发电机房'], codes: [] };
  const invalid = createLookupVision(mockCtx(async () => 'token'), async () => okResponse({ lines: [] }));
  assert.equal((await invalid(request)).failed, true);
  const missing = createLookupVision({ get: name => name === 'credentials' ? { resolve: async () => null } : null },
    async () => assert.fail('no network request without login'));
  assert.equal((await missing(request)).unavailable, true);
});

test('drawing-vision retries transient failure without tripping breaker on single outage', async () => {
  let calls = 0;
  const vision = createDrawingVision(
    mockCtx(async () => 'tok-1'),
    async () => {
      calls += 1;
      if (calls <= 2) return statusResponse(503); // first request fails initial + 1 retry
      return okResponse({ title: { value: '首层平面图', evidence: '首层平面图' } });
    },
    { retryDelayMs: 1, maxConsecutiveFailures: 3 },
  );

  const first = await vision({ fields: ['title'], images: [png] });
  assert.deepEqual(first, { fields: {}, failed: true, reason: 'HTTP 503' });
  assert.equal(first.unavailable, undefined);

  const second = await vision({ fields: ['title'], images: [png] });
  assert.equal(second.fields.title.value, '首层平面图');
});

test('drawing-vision trips breaker after maxConsecutiveFailures with reason', async () => {
  const vision = createDrawingVision(
    mockCtx(async () => 'tok-1'),
    async () => statusResponse(429),
    { retryDelayMs: 1, maxConsecutiveFailures: 2 },
  );

  const r1 = await vision({ fields: ['title'], images: [png] });
  assert.deepEqual(r1, { fields: {}, failed: true, reason: 'HTTP 429' });

  const r2 = await vision({ fields: ['title'], images: [png] });
  assert.equal(r2.unavailable, true);
  assert.match(r2.reason, /429/);

  const r3 = await vision({ fields: ['title'], images: [png] });
  assert.equal(r3.unavailable, true);
});

test('drawing-vision refreshes auth token on 401 before failing', async () => {
  let tokenCount = 0;
  const vision = createDrawingVision(
    mockCtx(async () => {
      tokenCount += 1;
      return `tok-${tokenCount}`;
    }),
    async (_url, init) => {
      if (init.headers['x-dsh-auth-token'] === 'tok-1') return statusResponse(401);
      return okResponse({ code: { value: 'JS-01', evidence: 'JS-01' } });
    },
    { retryDelayMs: 1 },
  );

  const res = await vision({ fields: ['code'], images: [png] });
  assert.equal(tokenCount, 2);
  assert.equal(res.fields.code.value, 'JS-01');
});

test('drawing-vision retries and reports failure when response body times out after 200 OK', async () => {
  let calls = 0;
  const vision = createDrawingVision(
    mockCtx(async () => 'tok-1'),
    async () => {
      calls += 1;
      return {
        ok: true,
        status: 200,
        async json() {
          const err = Error('The operation timed out');
          err.name = 'TimeoutError';
          throw err;
        },
      };
    },
    { retryDelayMs: 1, maxConsecutiveFailures: 2 },
  );

  const first = await vision({ fields: ['title'], images: [png] });
  assert.equal(calls, 2); // initial + 1 retry
  assert.deepEqual(first, { fields: {}, failed: true, reason: '响应读取超时' });

  const second = await vision({ fields: ['title'], images: [png] });
  assert.equal(calls, 4);
  assert.equal(second.unavailable, true);
  assert.match(second.reason, /响应读取超时/);
});

test('drawing-vision treats HTTP 200 with malformed non-array content as single failure without throwing', async () => {
  let calls = 0;
  const vision = createDrawingVision(
    mockCtx(async () => 'tok-1'),
    async () => {
      calls += 1;
      if (calls === 1) {
        return { ok: true, status: 200, async json() { return { content: { unexpected: true } }; } };
      }
      return okResponse({ title: { value: '首层平面图', evidence: '首层平面图' } });
    },
    { retryDelayMs: 1, maxConsecutiveFailures: 3 },
  );

  const first = await vision({ fields: ['title'], images: [png] });
  assert.deepEqual(first, { fields: {}, failed: true, reason: '响应结构异常' });
  assert.equal(first.unavailable, undefined);

  const second = await vision({ fields: ['title'], images: [png] });
  assert.equal(second.fields.title.value, '首层平面图');
});

test('drawing-vision falls back to API key instead of resending same stale DSH token', async () => {
  const sentHeaders = [];
  const ctx = {
    get(name) {
      if (name === 'deepseekAccount') return { resolveToken: async () => 'stale-token' };
      if (name === 'credentials') return { resolve: async () => ({ value: 'sk-valid-key' }) };
      return null;
    },
  };
  const vision = createDrawingVision(
    ctx,
    async (_url, init) => {
      sentHeaders.push({
        dsh: init.headers['x-dsh-auth-token'] ?? null,
        key: init.headers['x-api-key'] ?? null,
      });
      if (init.headers['x-dsh-auth-token']) return statusResponse(401);
      return okResponse({ title: { value: '一层平面图', evidence: '一层平面图' } });
    },
    { retryDelayMs: 1 },
  );

  const res = await vision({ fields: ['title'], images: [png] });
  assert.equal(res.fields.title.value, '一层平面图');
  assert.deepEqual(sentHeaders, [
    { dsh: 'stale-token', key: null },
    { dsh: null, key: 'sk-valid-key' },
  ]);
});

async function loadClientAndInvoke({ scriptUrl, hasCurrentScript = true, fetchImpl, remote, pathFor }) {
  const source = await readFile(new URL('../panel/client.js', import.meta.url), 'utf8');
  let moduleDef;
  const store = new Map();
  let capturedInvoke;
  let workbench;
  let hookValues;
  let hookIndex;
  const sandbox = {
    URL,
    Promise,
    Set,
    Map,
    Error,
    JSON,
    Intl,
    Date,
    Object,
    Array,
    Math,
    AbortController,
    AbortSignal,
    setTimeout,
    clearTimeout,
    setInterval,
    clearInterval,
    fetch: fetchImpl,
    document: { currentScript: hasCurrentScript ? { src: scriptUrl } : null, scripts: [{ src: scriptUrl }] },
    localStorage: {
      getItem: key => store.get(key) ?? null,
      setItem: (key, val) => store.set(key, String(val)),
    },
    window: {
      __DSH_HOST_PATHS__: pathFor ? { pathFor } : undefined,
      __ModuleLoader__: {
        load(def) { moduleDef = def; },
      },
    },
  };
  vm.runInNewContext(source, sandbox);
  const plugin = moduleDef.factory(() => ({
    Fragment: Symbol('Fragment'),
    createElement: (type, props, ...children) => ({ type, props, children }),
    useEffect() {},
    useLayoutEffect() {},
    useRef: () => ({ current: null }),
    useState(init) {
      const initial = () => typeof init === 'function' ? init() : init;
      if (!hookValues) return [initial(), () => {}];
      const index = hookIndex++;
      if (!(index in hookValues)) hookValues[index] = initial();
      return [hookValues[index], next => {
        hookValues[index] = typeof next === 'function' ? next(hookValues[index]) : next;
      }];
    },
    useSyncExternalStore: () => true,
  }));
  const ctx = {
    layout: {
      panelInfo: {
        getSnapshot: () => ({ activePanelId: null }),
        subscribe: () => () => {},
      },
      selectPanel() {},
    },
    effect() {},
    locale: { register() {}, bind: () => k => k },
    slots: {
      inject(_name, fn) { fn(); },
      register(meta, render) {
        if (meta.name === 'shell.overlay') {
          const el = render();
          const overlay = el.type(el.props);
          workbench = overlay.children.find(child => child?.type?.name === 'Workbench');
          capturedInvoke = el.props.invoke;
        }
      },
    },
    remote,
  };
  plugin.apply(ctx);
  return { invoke: capturedInvoke, store, renderWorkbench(invoke) {
    hookValues ??= [];
    hookIndex = 0;
    return workbench.type({ ...workbench.props, invoke });
  } };
}

test('a compatible overview enables lookup and preselects the fire elevator room', async () => {
  const { renderWorkbench } = await loadClientAndInvoke({ scriptUrl: 'file:///tmp/work/panel/client.js', remote: {} });
  function find(node, pred) {
    if (node && pred(node)) return node;
    for (const child of (Array.isArray(node) ? node : node?.children ?? [])) {
      const match = find(child, pred);
      if (match) return match;
    }
  }
  const overview = { history: [], current: {}, running: false };
  const render = () => renderWorkbench(async () => overview);
  const button = text => find(render(), node => node.type === 'button' && node.children.includes(text));
  const refresh = async () => {
    button('批次记录').props.onClick();
    await button('刷新').props.onClick();
    button('首页').props.onClick();
  };
  const homeLookup = () => {
    const home = find(render(), node => node.type?.name === 'Home');
    return find(home.type(home.props), node => node.props?.['data-kind'] === 'lookup');
  };
  await refresh();
  assert.equal(button('图纸查找'), undefined);
  assert.equal(homeLookup(), undefined);
  overview.drawingBatches = (await workbenchOverview()).drawingBatches;
  await refresh();
  assert.ok(find(homeLookup(), node => node.type === 'p' && node.children.some(text => text.includes('在平面图上框出') && text.includes('打包下载 PDF 副本'))));
  button('图纸查找').props.onClick();
  for (const room of ['消防电梯机房', '报警阀间', '发电机房']) {
    const option = find(render(), node => node.type === 'label' && node.children.includes(room));
    assert.equal(option.children[0].props.checked, true);
  }
});

test('the next drawing batch uses its own project instead of the submitted draft name', async () => {
  const { renderWorkbench } = await loadClientAndInvoke({
    scriptUrl: 'file:///tmp/xiaox-workbench/panel/client.js',
    remote: {}, pathFor: file => `/tmp/${file.name}`,
  });
  const submissions = [];
  const invoke = async params => {
    if (params.action === 'overview') return { history: [], current: {}, running: false };
    submissions.push(params.project);
    return { id: 'test', kind: 'drawings', status: 'completed', project: params.project };
  };
  function find(node, pred) {
    if (node && pred(node)) return node;
    for (const child of (Array.isArray(node) ? node : node?.children ?? [])) {
      const match = find(child, pred);
      if (match) return match;
    }
  }
  const render = () => renderWorkbench(invoke);
  const project = () => find(render(), node => node.props?.placeholder === '输入项目名称').props;
  const importFiles = (...names) => find(render(), node => node.props?.multiple).props.onChange({
    target: { files: names.map(name => ({ name, size: 42 })) },
  });

  find(render(), node => node.type === 'button' && node.children.includes('图纸整理')).props.onClick();
  importFiles('教师公寓-3_电气_教师公寓-2、教师公寓-3.zip', '教师公寓-3_建筑_教师公寓-2、教师公寓-3.zip');
  assert.equal(project().value, '教师公寓-3');
  project().onChange({ target: { value: '教师公寓自定义项目' } });
  find(render(), node => node.type === 'form').props.onSubmit({ preventDefault() {} });
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(submissions, ['教师公寓自定义项目']);
  assert.equal(project().value, '');
  importFiles('学生宿舍B5_电气_学生宿舍B5.zip', '学生宿舍B5_建筑_学生宿舍B5.zip');
  assert.equal(project().value, '学生宿舍B5');
});

test('client opens with empty preferences from the new install directory', async () => {
  const path = '/Users/test/Documents/deepseek-harness/xiaox-workbench';
  const { invoke } = await loadClientAndInvoke({
    scriptUrl: `file://${path}/panel/client.js`,
    hasCurrentScript: false,
    remote: {},
  });

  assert.equal(invoke.getWorkspace(), path);
});

test('client resolves a Windows drive and decoded directory name from the script URL', async () => {
  const { invoke } = await loadClientAndInvoke({
    scriptUrl: 'file:///D:/My%20Docs/xiaox-workbench/panel/client.js',
    remote: {},
  });
  assert.equal(invoke.getWorkspace(), 'D:/My Docs/xiaox-workbench');
});

test('updater uses its own command and handles earlier DSH backends', async () => {
  const actions = ['update-status', 'update'];
  for (const version of ['current', 'previous', 'old']) {
    const commands = [];
    const status = { phase: 'checking', message: '正在检查 GitHub 更新…' };
    const { invoke } = await loadClientAndInvoke({
      scriptUrl: 'file:///D:/xiaox-workbench/panel/client.js',
      remote: {
        workspace: { async create() { return { ok: true, value: { workspace: { workspaceId: 'ws', sessionIds: [] } } }; } },
        session: { async create() { return { ok: true, value: { sessionId: 's' } }; } },
        commands: {
          async execute(_id, line) {
            const name = line.split(' ', 1)[0];
            commands.push(name);
            if (name === '/firecheck-update' && version !== 'current') return { ok: true };
            const result = version === 'old' ? { kind: 'error', text: '未知的小X操作。' }
              : { kind: 'success', text: JSON.stringify(status) };
            return { ok: true, value: { result } };
          },
        },
      },
    });
    for (const action of actions) {
      const result = await invoke({ action });
      assert.equal(result.phase, version === 'old' ? 'restart' : 'checking');
      if (version === 'old') assert.match(result.message, /完全退出 DSH/u);
    }
    const expected = version === 'current' ? ['/firecheck-update'] : ['/firecheck-update', '/firecheck'];
    assert.deepEqual(commands, [...expected, ...expected]);
  }
});

test('backend names 小X in the workspace mismatch error', async t => {
  // apply() writes runtime.json and initializes diagnostics and WeChat.
  const root = await mkdtemp(join(tmpdir(), 'xiaox-workspace-'));
  t.after(() => rm(root, { recursive: true, force: true, maxRetries: 3 }));
  await cp(new URL('../panel/', import.meta.url), join(root, 'panel'), {
    recursive: true, filter: path => !path.endsWith('runtime.json'),
  });
  const script = `
    import { apply } from './panel/index.js';
    const commands = new Map();
    let close;
    apply({
      effect(fn) { close = fn(); },
      commands: { register({ name, handler }) { commands.set(name, handler); return () => commands.delete(name); } },
    });
    const response = await commands.get('firecheck')({
      agent: { session: { header: { cwd: './panel' } } }, rawInput: '{"action":"list"}',
    });
    close();
    console.log(JSON.stringify(response));
  `;
  const result = execFileSync(process.execPath, ['--input-type=module', '-e', script], {
    cwd: root, env: { ...process.env, HOME: root, USERPROFILE: root }, encoding: 'utf8',
  });
  assert.deepEqual(JSON.parse(result), { kind: 'error', text: '小X 操作需要从当前小X 工作区发起。' });
});

test('client probes and retries the moved workspace on both old and new backend messages', async () => {
  for (const [message, initial, moved] of [
    ['小X 操作需要从 firecheck 工作区发起。', 'xiaox-workbench', 'firecheck'],
    ['小X 操作需要从当前小X 工作区发起。', 'firecheck', 'xiaox-workbench'],
  ]) {
    const calls = [];
    const target = 'D:/项目/' + moved;
    const { invoke, store } = await loadClientAndInvoke({
      scriptUrl: `file:///D:/项目/${initial}/panel/client.js`,
      remote: {
        workspace: { async create({ path }) {
          return { ok: true, value: { workspace: { workspaceId: path, sessionIds: [] } } };
        } },
        session: { async create({ workspaceId }) {
          return { ok: true, value: { sessionId: workspaceId === target ? 'new' : 'old' } };
        } },
        commands: { async execute(id, cmd) {
          calls.push([id, cmd]);
          const result = id === 'new' ? { kind: 'success', text: '[]' }
            : cmd.includes('"action":"workspace"') ? { kind: 'success', text: JSON.stringify({ workspace: target }) }
            : { kind: 'error', text: message };
          return { ok: true, value: { result } };
        } },
      },
    });
    assert.deepEqual(await invoke({ action: 'list' }), []);
    assert.deepEqual(calls, [
      ['old', '/firecheck {"action":"list"}'],
      ['old', '/firecheck {"action":"workspace"}'],
      ['new', '/firecheck {"action":"list"}'],
    ]);
    assert.equal(store.get('firecheck-workspace-path'), target);
  }
});

test('client discovers moved workspace via HTTP runtime.json with zero sessions', async () => {
  const movedPath = '/Users/moved/work/firecheck';
  const { invoke, store } = await loadClientAndInvoke({
    scriptUrl: 'http://127.0.0.1:4321/plugins/firecheck/client.js',
    fetchImpl: async url => {
      assert.equal(url, 'http://127.0.0.1:4321/plugins/firecheck/runtime.json');
      return { ok: true, async json() { return { workspace: movedPath }; } };
    },
    remote: {
      workspace: {
        async create({ path }) {
          if (path !== movedPath) return { ok: false, error: { message: 'ENOENT' } };
          return { ok: true, value: { workspace: { workspaceId: 'ws-new', sessionIds: ['s-new'] } } };
        },
        follow(signal) {
          AbortSignal.any([signal]);
          return (async function* () {
            yield { type: 'baseline', value: { items: [] } };
          })();
        },
      },
      session: {
        async create() { return { ok: true, value: { sessionId: 's-new' } }; },
      },
      commands: {
        async execute(sessionId, cmd) {
          assert.equal(sessionId, 's-new');
          assert.match(cmd, /"action":"list"/);
          return { ok: true, value: { result: { kind: 'success', text: '[]' } } };
        },
      },
    },
  });

  const list = await invoke({ action: 'list' });
  assert.deepEqual(list, []);
  assert.equal(store.get('firecheck-workspace-path'), movedPath);
});

test('client discovers moved workspace via DSH combo URL and AbortSignal workspace.follow (Promise<AsyncIterable>)', async () => {
  const movedPath = '/Users/moved/other/firecheck';
  const fetchedUrls = [];
  let capturedSignal;
  const { invoke, store } = await loadClientAndInvoke({
    scriptUrl: 'http://127.0.0.1:4321/plugins/??@local/firecheck-workbench/client.js,@deepseek-ai/other/client.js',
    fetchImpl: async url => {
      fetchedUrls.push(url);
      return { ok: false, status: 404 };
    },
    remote: {
      workspace: {
        async create({ path }) {
          if (path !== movedPath) return { ok: false, error: { message: 'ENOENT' } };
          return { ok: true, value: { workspace: { workspaceId: 'ws-moved', sessionIds: ['s-moved'] } } };
        },
        async follow(signal) {
          // Real DSH gateway passes first argument into AbortSignal.any(...)
          AbortSignal.any([signal]);
          capturedSignal = signal;
          return (async function* () {
            yield {
              type: 'baseline',
              value: { items: [{ workspaceId: 'ws-default', path: '/Users/moved/default', sessionIds: ['s-default'] }] },
            };
          })();
        },
      },
      session: {
        async create() { return { ok: true, value: { sessionId: 's-moved' } }; },
      },
      commands: {
        async execute(sessionId, cmd) {
          if (cmd.includes('"action":"workspace"')) {
            assert.equal(sessionId, 's-default');
            return { ok: true, value: { result: { kind: 'success', text: JSON.stringify({ workspace: movedPath }) } } };
          }
          assert.equal(sessionId, 's-moved');
          return { ok: true, value: { result: { kind: 'success', text: '[]' } } };
        },
      },
    },
  });

  const list = await invoke({ action: 'list' });
  assert.deepEqual(list, []);
  assert.deepEqual(fetchedUrls, ['http://127.0.0.1:4321/plugins/@local/firecheck-workbench/runtime.json']);
  assert.equal(capturedSignal.aborted, true);
  assert.equal(store.get('firecheck-workspace-path'), movedPath);
});

test('client discovers moved workspace via combo-URL plugin-scoped runtime.json when baseline is empty', async () => {
  const movedPath = '/Users/moved/fresh/firecheck';
  const { invoke, store } = await loadClientAndInvoke({
    scriptUrl: 'http://127.0.0.1:4321/plugins/??@local/firecheck-workbench/client.js,@deepseek-ai/other/client.js',
    fetchImpl: async url => {
      assert.equal(url, 'http://127.0.0.1:4321/plugins/@local/firecheck-workbench/runtime.json');
      return { ok: true, async json() { return { workspace: movedPath }; } };
    },
    remote: {
      workspace: {
        async create({ path }) {
          if (path !== movedPath) return { ok: false, error: { message: 'ENOENT' } };
          return { ok: true, value: { workspace: { workspaceId: 'ws-fresh', sessionIds: ['s-fresh'] } } };
        },
        async *follow(signal) {
          AbortSignal.any([signal]);
          yield { type: 'baseline', value: { items: [] } };
        },
      },
      session: {
        async create() { return { ok: true, value: { sessionId: 's-fresh' } }; },
      },
      commands: {
        async execute(sessionId, cmd) {
          assert.equal(sessionId, 's-fresh');
          assert.match(cmd, /"action":"list"/);
          return { ok: true, value: { result: { kind: 'success', text: '[]' } } };
        },
      },
    },
  });

  const list = await invoke({ action: 'list' });
  assert.deepEqual(list, []);
  assert.equal(store.get('firecheck-workspace-path'), movedPath);
});

test('client flags workspaceMissing and recovers via setWorkspace on completely empty DSH profile', async () => {
  const movedPath = '/Users/moved/manual/firecheck';
  const { invoke, store } = await loadClientAndInvoke({
    scriptUrl: 'http://127.0.0.1:4321/plugins/??@local/firecheck-workbench/client.js',
    fetchImpl: async () => ({ ok: false, status: 404 }),
    remote: {
      workspace: {
        async create({ path }) {
          if (path !== movedPath) return { ok: false, error: { message: 'ENOENT' } };
          return { ok: true, value: { workspace: { workspaceId: 'ws-manual', sessionIds: ['s-manual'] } } };
        },
        async *follow(signal) {
          AbortSignal.any([signal]);
          yield { type: 'baseline', value: { items: [] } };
        },
      },
      session: {
        async create() { return { ok: true, value: { sessionId: 's-manual' } }; },
      },
      commands: {
        async execute(sessionId) {
          assert.equal(sessionId, 's-manual');
          return { ok: true, value: { result: { kind: 'success', text: '[]' } } };
        },
      },
    },
  });

  await assert.rejects(
    () => invoke({ action: 'list' }),
    error => error.workspaceMissing === true,
  );
  invoke.setWorkspace(movedPath);
  const list = await invoke({ action: 'list' });
  assert.deepEqual(list, []);
  assert.equal(store.get('firecheck-workspace-path'), movedPath);
});

test('client discovers moved workspace via AbortSignal workspace.follow AsyncGenerator baseline items', async () => {
  const movedPath = '/Users/moved/async/firecheck';
  let capturedSignal;
  const { invoke, store } = await loadClientAndInvoke({
    scriptUrl: 'http://127.0.0.1:4321/plugins/??@local/firecheck-workbench/client.js',
    fetchImpl: async () => ({ ok: false, status: 404 }),
    remote: {
      workspace: {
        async create({ path }) {
          if (path !== movedPath) return { ok: false, error: { message: 'ENOENT' } };
          return { ok: true, value: { workspace: { workspaceId: 'ws-moved', sessionIds: ['s-moved'] } } };
        },
        async *follow(signal) {
          AbortSignal.any([signal]);
          capturedSignal = signal;
          yield { type: 'ready' };
          yield { type: 'baseline', value: { items: [{ workspaceId: 'ws-default', sessionIds: [] }] } };
        },
      },
      session: {
        async create({ workspaceId }) {
          return { ok: true, value: { sessionId: workspaceId === 'ws-default' ? 's-probe' : 's-moved' } };
        },
      },
      commands: {
        async execute(sessionId, cmd) {
          if (cmd.includes('"action":"workspace"')) {
            assert.equal(sessionId, 's-probe');
            return { ok: true, value: { result: { kind: 'success', text: JSON.stringify({ workspace: movedPath }) } } };
          }
          assert.equal(sessionId, 's-moved');
          return { ok: true, value: { result: { kind: 'success', text: '[]' } } };
        },
      },
    },
  });

  const list = await invoke({ action: 'list' });
  assert.deepEqual(list, []);
  assert.equal(capturedSignal.aborted, true);
  assert.equal(store.get('firecheck-workspace-path'), movedPath);
});

test('isEmptyBatch ignores leftover processing temps and job.writing but keeps real files', async () => {
  const dir = await mkdtemp(join(tmpdir(), 'xiaox-batch-'));
  try {
    await mkdir(join(dir, '03_drawings/processing/b1/extracted'), { recursive: true });
    await mkdir(join(dir, '03_drawings/state'), { recursive: true });
    await writeFile(join(dir, 'job.json'), '{}');
    await writeFile(join(dir, 'job.writing'), '{}');
    await writeFile(join(dir, '03_drawings/processing/b1/extracted/stale.pdf'), 'tmp');
    await writeFile(join(dir, '03_drawings/state/retained_drawings.json'), '{}');
    assert.equal(await isEmptyBatch(dir, 'drawings'), true);

    await mkdir(join(dir, '03_drawings/output'), { recursive: true });
    await writeFile(join(dir, '03_drawings/output/result.zip'), 'zip');
    assert.equal(await isEmptyBatch(dir, 'drawings'), false);
  } finally {
    await rm(dir, { recursive: true, force: true });
  }
});

test('drawing mode defaults to standard, survives navigation and only accompanies drawing submissions', async () => {
  const { renderWorkbench, store } = await loadClientAndInvoke({
    scriptUrl: 'file:///tmp/xiaox-workbench/panel/client.js',
    remote: {}, pathFor: file => '/tmp/' + file.name,
  });
  const submitted = [];
  const render = () => renderWorkbench(async params => {
    if (params.action === 'overview') return { history: [], current: {}, running: false };
    submitted.push(params);
    return { id: 'job', kind: params.kind, status: 'completed', project: params.project };
  });
  function find(node, predicate) {
    if (node && predicate(node)) return node;
    for (const child of Array.isArray(node) ? node : node?.children ?? []) {
      const match = find(child, predicate);
      if (match) return match;
    }
  }
  const go = text => find(render(), n => n.type === 'button' && n.children.includes(text)).props.onClick();
  const option = value => find(render(), n => n.props?.name === 'drawingMode' && n.props.value === value);
  const submit = async name => {
    find(render(), n => n.props?.multiple).props.onChange({ target: { files: [{ name, size: 20 }] } });
    find(render(), n => n.props?.placeholder === '输入项目名称').props.onChange({ target: { value: '验收' } });
    find(render(), n => n.type === 'form').props.onSubmit({ preventDefault() {} });
    await new Promise(resolve => setImmediate(resolve));
  };
  go('图纸整理');
  assert.equal(option('standard').props.checked, true);
  option('fast').props.onChange();
  assert.equal(store.get('firecheck-drawing-mode'), 'fast');
  go('设备清单');
  assert.equal(option('fast'), undefined);
  await submit('设备.csv');
  assert.equal('drawingMode' in submitted[0], false);
  go('图纸整理');
  assert.equal(option('fast').props.checked, true);
  await submit('原图.pdf');
  assert.equal(submitted[1].drawingMode, 'fast');
  await assert.rejects(createJob({ kind: 'drawings', drawingMode: 'bad' }), /处理模式/);
});

test('parallel page requests share authorization and report transient throttling', async () => {
  let resolutions = 0, attempts = 0;
  const vision = createDrawingVision(mockCtx(async () => {
    resolutions++;
    return 'local-test';
  }), async () => ++attempts === 1 ? statusResponse(429) : okResponse({}), { retryDelayMs: 0 });
  const replies = await Promise.all([1, 2, 3, 4].map(requestId =>
    vision({ fields: ['title'], images: [png], requestId })));
  assert.equal(resolutions, 1);
  assert.equal(attempts, 5);
  assert.equal(replies.filter(reply => reply.throttled).length, 1);
});

test('微信助手 is reachable before the first overview', async () => {
  const { renderWorkbench } = await loadClientAndInvoke({ scriptUrl: 'file:///tmp/work/panel/client.js', remote: {} });
  function *walk(node) {
    if (!node || typeof node !== 'object') return;
    yield node;
    for (const child of Array.isArray(node) ? node : node.children ?? []) yield* walk(child);
  }
  const invoke = async () => ({ status: 'offline' });
  const render = () => [...walk(renderWorkbench(invoke))];
  render().find(n => n.type === 'button' && n.children.includes('微信助手')).props.onClick();
  const page = render().find(n => n.type?.name === 'Wechat');
  assert.equal(page.props.invoke, invoke);
  assert.ok(render().some(n => n.type === 'h1' && n.children.includes('微信助手')));
});

test('导出日志和更新只在首页显示，任务运行时仍可一键导出', async () => {
  const { renderWorkbench } = await loadClientAndInvoke({ scriptUrl: 'file:///tmp/work/panel/client.js', remote: {} });
  function find(node, match) {
    if (node && match(node)) return node;
    for (const child of Array.isArray(node) ? node : node?.children ?? []) {
      const found = find(child, match);
      if (found) return found;
    }
  }
  const calls = [];
  const invoke = async params => {
    if (params.action === 'overview') return { history: [], current: {}, drawingBatches: [], running: true };
    calls.push(params.action);
    return { folder: '桌面', shown: true };
  };
  const navigate = label => find(renderWorkbench(invoke), n => n.type === 'button' && n.children.includes(label)).props.onClick();
  const controls = () => find(renderWorkbench(invoke), n => n.type?.name === 'WorkbenchUpdate');
  const render = () => {
    const area = controls();
    return area.type(area.props);
  };
  navigate('批次记录');
  await navigate('刷新');
  navigate('首页');
  const button = find(render(), n => n.type === 'button' && n.children[0]?.children?.includes('导出日志'));
  const update = find(render(), n => n.type === 'button' && n.children[0]?.children?.includes('更新'));
  assert.equal(update.props.disabled, true);
  assert.equal(button.props.disabled, false);
  await button.props.onClick();
  assert.deepEqual(calls, ['export-logs']);
  assert.ok(find(render(), n => n.props?.role === 'status' && n.children[0] === '已导出到桌面，请将选中的文件发给开发者。'));
  for (const label of ['图纸整理', '设备清单', '图纸查找', '批次记录', '文件管理', '微信助手']) {
    navigate(label);
    assert.equal(controls(), undefined, label);
  }
  navigate('首页');
  assert.ok(controls());
});
