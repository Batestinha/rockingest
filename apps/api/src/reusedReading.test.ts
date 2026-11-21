import assert from 'node:assert/strict';
import { test } from 'node:test';
import { ReusedReading } from './reusedReading.js';

function gate() {
  let release!: () => void;
  const waiting = new Promise<void>(resolve => { release = resolve; });
  return { waiting, release };
}

test('concurrent callers share one read', async () => {
  const reading = new ReusedReading<number>(10_000);
  const hold = gate();
  let loads = 0;
  const load = async () => { loads++; await hold.waiting; return loads; };
  const first = reading.read(load);
  const second = reading.read(load);
  hold.release();
  assert.deepEqual(await Promise.all([first, second]), [1, 1]);
  assert.equal(loads, 1);
});

test('a rejection is not kept: the next caller reads again', async () => {
  const reading = new ReusedReading<string>(10_000);
  let loads = 0;
  await assert.rejects(reading.read(async () => { loads++; throw new Error('statement timeout'); }));
  assert.equal(await reading.read(async () => { loads++; return 'fresh'; }), 'fresh');
  assert.equal(loads, 2);
});

test('a fulfilled reading is reused for its window, then read afresh', async () => {
  let clock = 1_000;
  const reading = new ReusedReading<number>(10_000, () => clock);
  let loads = 0;
  const load = async () => ++loads;
  assert.equal(await reading.read(load), 1);
  clock += 9_999;
  assert.equal(await reading.read(load), 1, 'within the window');
  clock += 1;
  assert.equal(await reading.read(load), 2, 'after the window');
});

test('a rejection kept for failureMs answers every caller in that time; then the next caller reads again', async () => {
  let clock = 1_000;
  const reading = new ReusedReading<string>(10_000, () => clock, 5_000);
  let loads = 0;
  const timeOut = async () => { loads++; throw new Error('statement timeout'); };
  await assert.rejects(reading.read(timeOut), /statement timeout/);
  clock += 4_999;
  await assert.rejects(reading.read(timeOut), /statement timeout/, 'within the hold');
  assert.equal(loads, 1);
  clock += 1;
  assert.equal(await reading.read(async () => { loads++; return 'fresh'; }), 'fresh', 'after the hold');
  assert.equal(loads, 2);
  clock += 10_000;
  await assert.rejects(reading.read(timeOut));
  assert.equal(await reading.read(async () => 'unused').catch(() => 'held'), 'held', 'a newer failure is held again');
});
