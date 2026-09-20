import test from "node:test";
import assert from "node:assert/strict";
import { waitForAdmission } from "../../ops/local-release/admission-wait.mjs";

const deferred = (message = "host resource limit") => Object.assign(new Error(message), { exitCode: 75 });

function clock(options = {}) {
  let elapsed = 0;
  const sleeps = [], messages = [];
  return {
    sleeps, messages,
    options: {
      now: () => elapsed,
      sleep: async milliseconds => { sleeps.push(milliseconds); elapsed += milliseconds; },
      report: message => messages.push(message),
      timeoutMs: 35,
      pollMs: 15,
      ...options,
    },
  };
}

test("available capacity admits immediately without waiting", async () => {
  const fake = clock();
  let checks = 0;
  await waitForAdmission(() => { checks += 1; }, fake.options);
  assert.equal(checks, 1);
  assert.deepEqual(fake.sleeps, []);
  assert.deepEqual(fake.messages, []);
});

test("transient pressure must clear on a fresh check before work continues", async () => {
  const fake = clock({ timeoutMs: 60 });
  let checks = 0, executions = 0;
  await waitForAdmission(() => {
    checks += 1;
    assert.equal(executions, 0);
    if (checks <= 2) throw deferred();
  }, fake.options);
  executions += 1;
  assert.equal(checks, 3);
  assert.equal(executions, 1);
  assert.deepEqual(fake.sleeps, [15, 15]);
  assert.equal(fake.messages.length, 2);
  assert.match(fake.messages[0], /waiting/u);
  assert.match(fake.messages[1], /available/u);
});

test("persistent pressure preserves temporary failure and stops at the deadline", async () => {
  const fake = clock();
  const pressure = deferred();
  let checks = 0;
  await assert.rejects(waitForAdmission(() => { checks += 1; throw pressure; }, fake.options), error => error === pressure);
  assert.equal(checks, 3);
  assert.deepEqual(fake.sleeps, [15, 15, 5]);
  assert.equal(fake.messages.length, 1);
});

test("non-capacity errors are never retried", async () => {
  const fake = clock();
  const failure = new Error("invalid configuration");
  await assert.rejects(waitForAdmission(() => { throw failure; }, fake.options), error => error === failure);
  assert.deepEqual(fake.sleeps, []);
  assert.deepEqual(fake.messages, []);
});

test("a new non-capacity error during waiting fails immediately", async () => {
  const fake = clock();
  const failure = new Error("host observation failed");
  let checks = 0;
  await assert.rejects(waitForAdmission(() => {
    if (++checks === 1) throw deferred();
    throw failure;
  }, fake.options), error => error === failure);
  assert.equal(checks, 2);
  assert.deepEqual(fake.sleeps, [15]);
});

test("an interrupted wait cannot admit or repeat work", async () => {
  const interrupted = new Error("interrupted");
  const fake = clock({ sleep: async () => { throw interrupted; } });
  let checks = 0;
  await assert.rejects(waitForAdmission(() => { checks += 1; throw deferred(); }, fake.options), error => error === interrupted);
  assert.equal(checks, 1);
});

test("wait options cannot create an unbounded wait or busy loop", async () => {
  for (const options of [{ timeoutMs: -1 }, { timeoutMs: Infinity }, { timeoutMs: 600001 },
    { pollMs: 0 }, { pollMs: -1 }, { pollMs: Infinity }, { pollMs: 30001 }]) {
    let checks = 0;
    await assert.rejects(waitForAdmission(() => { checks += 1; }, clock(options).options), /invalid admission wait/u);
    assert.equal(checks, 0);
  }
});
