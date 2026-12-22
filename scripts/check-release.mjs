// Run before tagging and again with --tagged before pushing.
import { execFileSync } from 'node:child_process';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

const cwd = fileURLToPath(new URL('../', import.meta.url));
const git = (...args) => execFileSync('git', args, { cwd, encoding: 'utf8' }).trim();
const read = name => readFileSync(new URL('../' + name, import.meta.url), 'utf8');
const { version } = JSON.parse(read('panel/package.json'));
const tag = 'v' + version;
const latest = read('CHANGELOG.md').match(/^## (v\S+) /m)?.[1];
const tagged = process.argv.includes('--tagged');

if (!/^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$/.test(version) || latest !== tag) {
  throw Error('请核对 panel/package.json 的三段版本号和 CHANGELOG.md 顶部的版本。');
}
if (git('status', '--porcelain')) throw Error('工作区还有改动，请先核对并提交要发布的文件。');
if (tagged) {
  if (git('cat-file', '-t', 'refs/tags/' + tag) !== 'tag'
      || git('rev-parse', 'refs/tags/' + tag + '^{commit}') !== git('rev-parse', 'HEAD')) {
    throw Error(tag + ' 必须是指向当前提交的附注标签。');
  }
} else {
  const tags = git('tag', '--list', 'v*', '--sort=-version:refname').split('\n');
  const last = tags.find(name => /^v\d+\.\d+\.\d+$/.test(name));
  if (last && last.localeCompare(tag, 'en', { numeric: true }) >= 0) {
    throw Error('新版本 ' + tag + ' 必须高于已有版本 ' + last + '。');
  }
}
console.log('小X ' + tag + ' · ' + git('rev-parse', '--short', 'HEAD') +
  (tagged ? ' · 已核对版本、工作区和标签' : ' · 已核对版本和工作区，尚未打标签'));
