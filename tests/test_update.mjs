import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { existsSync } from 'node:fs';
import { mkdir, mkdtemp, readFile, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';
import { setTimeout } from 'node:timers/promises';
import { pathToFileURL } from 'node:url';
import { createUpdater } from '../panel/update.js';

const windows = process.platform === 'win32';
const installer = windows ? 'install-windows.ps1' : 'install-macos.sh';
const marker = '.xiaox-install-pending';
const { version } = JSON.parse(await readFile(new URL('../panel/package.json', import.meta.url), 'utf8'));

function git(cwd, ...args) {
  return execFileSync('git', args, { cwd, encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'] }).trim();
}

async function fixture(t) {
  const root = await mkdtemp(join(tmpdir(), 'xiaox-updater-'));
  t.after(() => rm(root, { recursive: true, force: true, maxRetries: 3 }));
  const origin = join(root, 'GitHub source');
  const checkout = join(root, '测试 工作区');
  const source = pathToFileURL(origin).href;
  const commit = message => {
    git(origin, 'add', '--all');
    git(origin, '-c', 'user.name=Xiaox test', '-c', 'user.email=test@example.invalid',
      '-c', 'commit.gpgsign=false', 'commit', '-qm', message);
    return git(origin, 'rev-parse', 'HEAD');
  };
  await mkdir(join(origin, 'scripts'), { recursive: true });
  await writeFile(join(origin, '.gitignore'), `batches/\n${marker}\n`);
  await writeFile(join(origin, 'requirements.txt'), 'v1');
  await writeFile(join(origin, 'client.js'), 'original');
  await writeFile(join(origin, 'local-rule.md'), 'original');
  await writeFile(join(origin, 'scripts', installer), windows
    ? 'if (!(Test-Path allow-install)) { exit 42 }\nSet-Content installed.txt ready\n'
    : 'test -f allow-install || exit 42\nprintf ready > installed.txt\n');
  git(origin, 'init', '-b', 'main');
  const initial = commit('initial');
  git(root, 'clone', '--branch', 'main', source, checkout);
  await mkdir(join(checkout, 'batches'));
  await writeFile(join(checkout, 'batches', '历史文件.txt'), 'history');
  return { origin, checkout, source, initial, commit };
}

async function finish(updater) {
  const deadline = Date.now() + 25_000;
  while (Date.now() < deadline) {
    const status = updater.status();
    if (!['checking', 'installing'].includes(status.phase)) return status;
    await setTimeout(50);
  }
  assert.fail('Update did not finish');
}

test('updater checks and fast-forwards, preserving unrelated local changes and history', async t => {
  const { origin, checkout, source, commit } = await fixture(t);
  let busy = true;
  const updater = createUpdater(checkout, { source, isBusy: () => busy });
  assert.equal(updater.status().version, version);
  assert.throws(() => updater.start(), /当前批次/u);
  busy = false;
  assert.equal(updater.start().phase, 'checking');
  assert.equal((await finish(updater)).phase, 'latest');
  await writeFile(join(checkout, 'local-rule.md'), 'local edit');
  await writeFile(join(origin, 'client.js'), 'second version');
  const revision = commit('frontend update');
  assert.equal(updater.start().phase, 'checking');
  assert.equal(updater.start().phase, 'checking');
  assert.throws(() => updater.assertReady(), /正在更新/u);

  const status = await finish(updater);
  assert.equal(status.phase, 'restart', status.message);
  assert.equal(status.version, version);
  assert.equal(git(checkout, 'rev-parse', 'HEAD'), revision);
  assert.equal(await readFile(join(checkout, 'client.js'), 'utf8'), 'second version');
  assert.equal(await readFile(join(checkout, 'local-rule.md'), 'utf8'), 'local edit');
  assert.equal(await readFile(join(checkout, 'batches', '历史文件.txt'), 'utf8'), 'history');
  assert.equal(existsSync(join(checkout, 'installed.txt')), false);
  assert.throws(() => updater.assertReady(), /完全退出 DSH/u);
});

test('updater runs the installer on a platform requirements change alone', async t => {
  const { origin, checkout, source, commit } = await fixture(t);
  await writeFile(join(checkout, 'allow-install'), '');
  await writeFile(join(origin, windows ? 'requirements-windows.txt' : 'requirements-macos.txt'), 'pypdf==6.21.4');
  commit('drawing lookup dependencies');
  const updater = createUpdater(checkout, { source });
  updater.start();
  const status = await finish(updater);
  assert.equal(status.phase, 'restart', status.message);
  assert.equal((await readFile(join(checkout, 'installed.txt'), 'utf8')).trim(), 'ready');
});

test('updater leaves conflicting files in place and retries a failed installer after reload', async t => {
  const { origin, checkout, source, initial, commit } = await fixture(t);
  const updater = createUpdater(checkout, { source });
  await writeFile(join(checkout, 'requirements.txt'), 'local version');
  await writeFile(join(origin, 'requirements.txt'), 'v2');
  const revision = commit('dependency update');
  updater.start();
  assert.equal((await finish(updater)).phase, 'error');
  assert.equal(git(checkout, 'rev-parse', 'HEAD'), initial);
  assert.equal(await readFile(join(checkout, 'requirements.txt'), 'utf8'), 'local version');
  assert.equal(existsSync(join(checkout, marker)), false);
  updater.assertReady();
  git(checkout, 'restore', 'requirements.txt');

  updater.start();
  const failed = await finish(updater);
  assert.equal(failed.phase, 'error');
  assert.equal(failed.version, version);
  assert.match(failed.message, /依赖安装失败/u);
  assert.equal(git(checkout, 'rev-parse', 'HEAD'), revision);
  const reopened = createUpdater(checkout, { source });
  assert.throws(() => reopened.assertReady(), /依赖还未安装完成/u);
  await writeFile(join(checkout, 'allow-install'), '');
  reopened.start();
  const installed = await finish(reopened);
  assert.equal(installed.phase, 'restart', installed.message);
  assert.equal((await readFile(join(checkout, 'installed.txt'), 'utf8')).trim(), 'ready');
  assert.equal(existsSync(join(checkout, marker)), false);
});

test('Mac merges independent edits in one source file without touching local history', { skip: process.platform !== 'darwin' }, async t => {
  const { origin, checkout, source, commit } = await fixture(t);
  const original = ['one', 'two', 'three', 'four', 'five', 'six', 'seven', 'eight', 'nine'].join('\n') + '\n';
  await writeFile(join(origin, 'client.js'), original);
  commit('base lines');
  git(checkout, 'pull', '--ff-only');
  const update = original.replace('one', 'github');
  await writeFile(join(origin, 'client.js'), update);
  const revision = commit('remote feature');
  await writeFile(join(checkout, 'local-rule.md'), 'saved work');
  git(checkout, 'stash', 'push', '-m', 'previous stash');
  const saved = git(checkout, 'stash', 'list');
  await writeFile(join(checkout, 'client.js'), original.replace('nine', 'local fast mode'));
  await writeFile(join(checkout, 'custom.py'), 'untracked');
  await writeFile(join(checkout, 'local-rule.md'), 'other change');
  const updater = createUpdater(checkout, { source });
  updater.start();
  const status = await finish(updater);
  assert.equal(status.phase, 'restart', status.message);
  assert.equal(git(checkout, 'rev-parse', 'HEAD'), revision);
  assert.equal(await readFile(join(checkout, 'client.js'), 'utf8'), update.replace('nine', 'local fast mode'));
  assert.equal(await readFile(join(checkout, 'custom.py'), 'utf8'), 'untracked');
  assert.equal(await readFile(join(checkout, 'local-rule.md'), 'utf8'), 'other change');
  assert.equal(await readFile(join(checkout, 'batches', '历史文件.txt'), 'utf8'), 'history');
  assert.equal(git(checkout, 'stash', 'list'), saved);
});

test('Mac keeps conflicting changes, staged work and untracked collisions intact', { skip: process.platform !== 'darwin' }, async t => {
  const { origin, checkout, source, initial, commit } = await fixture(t);
  await writeFile(join(checkout, 'client.js'), 'local edit');
  await writeFile(join(origin, 'client.js'), 'remote edit');
  commit('same line');
  const updater = createUpdater(checkout, { source });
  for (const stage of ['conflict', 'staged', 'untracked']) {
    if (stage === 'staged') git(checkout, 'add', 'client.js');
    if (stage === 'untracked') {
      git(checkout, 'restore', '--staged', 'client.js');
      await writeFile(join(checkout, 'new.py'), 'my file');
      await writeFile(join(origin, 'new.py'), 'remote file');
      commit('untracked collision');
    }
    const before = git(checkout, 'status', '--porcelain');
    updater.start();
    const state = await finish(updater);
    assert.equal(state.phase, 'error');
    assert.match(state.message, /client\.js/u);
    assert.equal(git(checkout, 'rev-parse', 'HEAD'), initial);
    assert.equal(git(checkout, 'status', '--porcelain'), before);
    assert.equal(git(checkout, 'stash', 'list'), '');
    assert.equal(await readFile(join(checkout, 'client.js'), 'utf8'), 'local edit');
    if (stage === 'untracked') assert.equal(await readFile(join(checkout, 'new.py'), 'utf8'), 'my file');
  }
});
