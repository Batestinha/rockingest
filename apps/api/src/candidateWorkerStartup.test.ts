import assert from 'node:assert/strict';
import {spawnSync} from 'node:child_process';
import test from 'node:test';

test('candidate feedback processing starts without API transport or mutation credentials', () => {
  const feedback = new URL('./factFeedbackRepair.ts', import.meta.url).href;
  const database = new URL('./db.ts', import.meta.url).href;
  const result = spawnSync(process.execPath, ['--import', 'tsx', '--input-type=module', '-e', `
    const {repairFactFeedback} = await import(${JSON.stringify(feedback)});
    if (typeof repairFactFeedback !== 'function') throw new Error('Feedback worker is unavailable');
    const {closeDb} = await import(${JSON.stringify(database)});
    await closeDb();
  `], {
    env: {
      PATH: process.env.PATH,
      NODE_ENV: 'production',
      DATABASE_URL: 'postgresql://worker@127.0.0.1/unused_startup_test',
      STORAGE_DIR: '/tmp/candidate-worker-evidence'
    },
    encoding: 'utf8', timeout: 30_000
  });
  assert.equal(result.status, 0, result.stderr || String(result.error));
});
