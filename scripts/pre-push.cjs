#!/usr/bin/env node
// Install a reviewed copy in the local Git hooks directory.
const { execFileSync } = require('node:child_process');
const { readFileSync } = require('node:fs');

const git = (...args) => execFileSync('git', args, {
  encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'],
}).trim();
const updates = readFileSync(0, 'utf8').trim().split(/\r?\n/).map(line => line.split(' '));
const main = updates.find(([, , ref]) => ref === 'refs/heads/main');
if (!main) process.exit(0);

function releaseVersion(commit) {
  const { version } = JSON.parse(git('show', commit + ':panel/package.json'));
  if (typeof version !== 'string' || !/^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$/.test(version)) {
    throw Error('panel/package.json 必须使用三段数字版本号。');
  }
  return version;
}

try {
  const [, next, , prior] = main;
  if (/^0+$/.test(next)) throw Error('不允许删除正式分支 main。');
  const version = releaseVersion(next);
  if (!/^0+$/.test(prior)) {
    const old = releaseVersion(prior);
    if (version.localeCompare(old, 'en', { numeric: true }) <= 0) {
      throw Error('请先升级版本号。远程为 v' + old + '，本次为 v' + version + '。');
    }
  }
  const tag = 'v' + version;
  const log = git('show', next + ':CHANGELOG.md');
  const entry = log.split(/^## /m)[1]?.trim().split(/\r?\n/);
  if (entry?.[0]?.split(/\s+/)[0] !== tag || !entry.slice(1).join('').trim()) {
    throw Error('请在 CHANGELOG.md 顶部补充 ' + tag + ' 的版本标题和更新内容。');
  }
  const update = updates.find(([, , ref]) => ref === 'refs/tags/' + tag);
  if (!update || !/^0+$/.test(update[3]) || git('cat-file', '-t', update[1]) !== 'tag'
      || git('rev-parse', update[1] + '^{commit}') !== next
      || git('cat-file', 'tag', update[1]).split('\n')[2] !== 'tag ' + tag) {
    throw Error('请为本次 main 提交创建同名附注标签，并一起推送。示例命令为 git push --atomic origin main refs/tags/' + tag);
  }
  console.error('小X 发布检查通过，main 与 ' + tag + ' 对应同一提交。');
} catch (error) {
  console.error('小X 已阻止推送 main。' + (error.cmd ? '无法读取发布对象，请先获取远程历史并核对版本文件及标签。' : error.message));
  process.exitCode = 1;
}
