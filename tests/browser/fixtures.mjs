import { test as base, expect } from '@playwright/test';
import { spawn } from 'node:child_process';

export const test = base.extend({
  serverScript: ['tests/browser/serve.py', {option:true, scope:'worker'}],
  serverURL: [async ({serverScript}, use) => {
    const child = spawn(process.env.PMV_TEST_PYTHON || 'python3', [serverScript], {
      env: {...process.env, PYTHONPATH: 'src:.'}, stdio: ['ignore', 'pipe', 'pipe'],
    });
    let stderr = '';
    child.stderr.on('data', value => { stderr += value; });
    try {
      let startupTimer;
      const url = await new Promise((resolve, reject) => {
        startupTimer = setTimeout(() => reject(new Error('Synthetic reader startup timed out')), 10000);
        let buffer = '';
        child.once('error', reject);
        child.once('exit', () => reject(new Error(stderr || 'Synthetic reader exited')));
        child.stdout.on('data', value => {
          buffer += value;
          if (buffer.includes('\n')) resolve(JSON.parse(buffer.split('\n')[0]).url);
        });
      }).finally(() => clearTimeout(startupTimer));
      await use(url);
    } finally {
      if (child.exitCode === null && child.signalCode === null) {
        const exited = new Promise(resolve => child.once('exit', resolve));
        const timer = setTimeout(() => child.kill('SIGKILL'), 5000);
        child.kill('SIGTERM'); await exited; clearTimeout(timer);
      }
    }
  }, {scope: 'worker'}],
});

export {expect};
