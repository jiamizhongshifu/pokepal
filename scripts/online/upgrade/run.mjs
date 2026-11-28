// Use the release machine's project environment when present, including for standalone rechecks.
import {execFileSync} from 'node:child_process';
import {existsSync} from 'node:fs';
import {resolve} from 'node:path';
import {pathToFileURL} from 'node:url';

export function runUpgrade(...args) {
  const local = resolve(process.platform === 'win32' ? '.venv/Scripts/python.exe' : '.venv/bin/python3');
  execFileSync(existsSync(local) ? local : 'python3', ['scripts/online/upgrade/check.py', ...args], {stdio: 'inherit'});
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  runUpgrade(...process.argv.slice(2));
}
