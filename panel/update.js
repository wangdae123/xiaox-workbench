import { execFile } from 'node:child_process';
import { existsSync } from 'node:fs';
import { realpath, unlink, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import { promisify } from 'node:util';

const exec = promisify(execFile);
const upstream = 'https://github.com/wangdae123/xiaox-workbench.git';
const windows = process.platform === 'win32';
const installerName = windows ? 'install-windows.ps1' : 'install-macos.sh';
const statusText = {
  checking: '正在检查 GitHub 更新…',
  installing: '正在安装更新…',
  latest: '已是最新版。',
  restart: '更新已安装。请完全退出 DSH 后重开。',
};

function gitProgram() {
  if (!windows) return 'git';
  const locations = [
    process.env.ProgramFiles && join(process.env.ProgramFiles, 'Git', 'cmd', 'git.exe'),
    process.env.LOCALAPPDATA && join(process.env.LOCALAPPDATA, 'Programs', 'Git', 'cmd', 'git.exe'),
  ];
  return locations.find(path => path && existsSync(path)) || 'git.exe';
}

function needsInstaller(paths) {
  return paths.some(path =>
    path === 'requirements.txt' || path === `scripts/${installerName}`
    || path.startsWith('processors/poi/')
    || path === (windows ? 'requirements-windows.txt' : 'requirements-macos.txt')
    || (!windows && path === 'processors/titleblock_reader.swift'));
}

function report(error, message) {
  const detail = error.stderr?.trim() || error.stdout?.trim();
  return Error(detail ? `${message} ${detail.split(/\r?\n/u).at(-1).slice(0, 240)}` : message);
}

export function createUpdater(workspace, { source = upstream, isBusy = () => false } = {}) {
  const marker = join(workspace, '.xiaox-install-pending');
  const git = async (...args) => {
    const options = ['-c', 'credential.helper=', '-c', `core.hooksPath=${windows ? 'NUL' : '/dev/null'}`];
    const { stdout } = await exec(gitProgram(), [...options, ...args], {
      cwd: workspace, windowsHide: true, timeout: 120_000, maxBuffer: 2 * 1024 * 1024,
      env: { ...process.env, GIT_TERMINAL_PROMPT: '0', GCM_INTERACTIVE: 'Never' },
    });
    return stdout.trim();
  };

  let status = existsSync(marker)
    ? { phase: 'error', message: '上次更新的依赖还未安装完成，请重试。' }
    : { phase: 'idle', message: '' };
  const setStatus = phase => { status = { phase, message: statusText[phase] }; };
  const updating = () => ['checking', 'installing'].includes(status.phase);

  async function install() {
    const script = join(workspace, 'scripts', installerName);
    const program = windows ? 'powershell.exe' : '/bin/bash';
    const args = windows ? ['-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', script] : [script];
    await exec(program, args, {
      cwd: workspace, windowsHide: true, timeout: 600_000, maxBuffer: 4 * 1024 * 1024,
    }).catch(error => { throw report(error, '依赖安装失败，请点「更新」重试。'); });
  }

  async function update() {
    const top = await git('rev-parse', '--show-toplevel').catch(error => {
      if (error.code === 'ENOENT') throw Error('找不到 Git，请安装 Git 后重试。');
      throw Error('找不到小X的 Git 工作区。请通过 DSH 从 GitHub 安装小X后再试。');
    });
    if (await realpath(top) !== await realpath(workspace)) throw Error('请从小X本身的 Git 工作区更新。');
    const origin = await git('remote', 'get-url', 'origin').catch(() => '');
    const normalize = url => url.replace(/\/$/u, '').replace(/\.git$/iu, '');
    if (normalize(origin) !== normalize(source)) throw Error('更新来源与小X的 GitHub 仓库不一致。');
    if (await git('branch', '--show-current') !== 'main') throw Error('请在小X的 main 分支更新。');

    const previous = await git('rev-parse', 'HEAD');
    await git('fetch', '--no-tags', '--no-recurse-submodules', 'origin', 'refs/heads/main')
      .catch(error => { throw report(error, '无法从 GitHub 拉取更新。'); });
    const latest = await git('rev-parse', 'FETCH_HEAD');
    const pending = existsSync(marker);
    if (previous === latest && !pending) {
      setStatus('latest');
      return;
    }
    await git('merge-base', '--is-ancestor', previous, latest)
      .catch(() => { throw Error('本机和 GitHub 的提交已分叉，无法自动更新。'); });
    const paths = await git('diff', '--name-only', '-z', previous, latest);
    const prepare = pending || needsInstaller(paths.split('\0'));
    setStatus('installing');
    if (prepare && !pending) await writeFile(marker, latest, { flag: 'wx', mode: 0o600 });
    try {
      if (previous !== latest) {
        await git('merge', '--ff-only', '--no-autostash', '--no-overwrite-ignore', latest).catch(error => {
          throw report(error, '无法合入更新。若本机有同名文件改动，请先保留好这些改动。');
        });
      }
    } catch (error) {
      if (prepare && !pending && await git('rev-parse', 'HEAD') === previous) await unlink(marker);
      throw error;
    }
    if (prepare) {
      await install();
      await unlink(marker);
    }
    setStatus('restart');
  }

  return {
    status: () => status,
    assertReady() {
      if (updating()) throw Error('小X正在更新，请稍后再操作。');
      if (status.phase === 'restart') throw Error(status.message);
      if (existsSync(marker)) throw Error('小X的依赖还未安装完成，请在首页重试更新。');
    },
    start() {
      if (updating() || status.phase === 'restart') return status;
      if (isBusy()) throw Error('请等当前批次或文件操作结束后再更新。');
      setStatus('checking');
      update().catch(error => { status = { phase: 'error', message: error.message }; });
      return status;
    },
  };
}
