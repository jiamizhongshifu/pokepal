// Explicit publishing entrypoint. Never called by build or release:prepare.
import {execFileSync} from 'node:child_process';
import {cpSync, mkdirSync, mkdtempSync, readFileSync, rmSync} from 'node:fs';
import {join} from 'node:path';
import {prepareRelease} from './release-prepare.mjs';

const git = args => execFileSync('git', args, {encoding: 'utf8'}).trim();
const run = (command, args) => execFileSync(command, args, {stdio: 'inherit'});
if (git(['status', '--porcelain'])) throw new Error('Commit reviewed source and docs before publishing.');
if (git(['branch', '--show-current']) !== 'main') throw new Error('Production release requires main.');
const commit = git(['rev-parse', 'HEAD']);
const receipt = prepareRelease();
const runs = '.build/release-upgrades';
mkdirSync(runs, {recursive: true});
const evidence = mkdtempSync(join(runs, 'run-'));
console.log('升级验收目录', evidence);
run('python3', ['scripts/online/upgrade/check.py', 'prepare', evidence, receipt]);

if (git(['status', '--porcelain']) || git(['rev-parse', 'HEAD']) !== commit) throw new Error('Source changed during preparation.');
const planned = JSON.parse(readFileSync(receipt, 'utf8')).candidate;
const artifact = JSON.parse(readFileSync('dist-online/release.json', 'utf8'));
if (planned.id !== artifact.id || planned.sourceHash !== artifact.sourceHash) {
  throw new Error('建立升级基线期间网页构建产物已改变，请重新准备发布。');
}
run('wrangler', ['d1', 'migrations', 'apply', 'TRAFFIC_DB', '--remote']);
run('wrangler', ['pages', 'deploy', 'dist-online', '--project-name', 'pokepal-online', '--branch', 'main', '--commit-hash', commit]);

// Preserve the deployed artifact even if the subsequent browser acceptance fails.
console.log('网页已上传。仅重跑线上升级验收可执行 npm run release:verify-upgrade --', evidence);
const kept = '.build/online-previous-production-current';
rmSync(kept, {recursive: true, force: true});
cpSync('dist-online', kept, {recursive: true});
run('python3', ['scripts/online/upgrade/check.py', 'verify', evidence]);
console.log('线上验收通过：旧存档可升级，小游戏配音完整，回到学习路线换版后保留本局进度和复习星星。');
