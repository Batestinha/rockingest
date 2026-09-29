import assert from 'node:assert/strict';
import { test } from 'node:test';
import { CoalescedJsonReader } from './coalescedJsonReader.js';
import Fastify from 'fastify';

function gate() {
  let release!: () => void;
  const waiting = new Promise<void>(resolve => { release = resolve; });
  return { waiting, release };
}

test('simultaneous identical reads share a serialized result; later reads reload', async () => {
  const reader = new CoalescedJsonReader();
  const hold = gate();
  let loads = 0;
  const load = async () => { loads++; await hold.waiting; return {revision: loads}; };
  const first = reader.read('source-a', load);
  const second = reader.read('source-a', load);
  assert.equal(first, second);
  hold.release();
  assert.deepEqual(await Promise.all([first, second]), ['{"revision":1}', '{"revision":1}']);
  assert.equal(await reader.read('source-a', load), '{"revision":2}');
});

test('different sources wait until the prior projection has been serialized', async () => {
  const reader = new CoalescedJsonReader();
  const hold = gate();
  const order: string[] = [];
  const first = reader.read('source-a', async () => {
    order.push('load-a'); await hold.waiting;
    return {toJSON: () => { order.push('serialize-a'); return {source: 'a'}; }};
  });
  const second = reader.read('source-b', async () => { order.push('load-b'); return {source: 'b'}; });
  await Promise.resolve();
  assert.deepEqual(order, ['load-a']);
  hold.release();
  assert.deepEqual(await Promise.all([first, second]), ['{"source":"a"}', '{"source":"b"}']);
  assert.deepEqual(order, ['load-a', 'serialize-a', 'load-b']);
});

test('failed loading and serialization do not stall subsequent reads or retain a result', async () => {
  const reader = new CoalescedJsonReader();
  await assert.rejects(reader.read('source-a', async () => { throw new Error('read failed'); }), /read failed/);
  const circular: Record<string, unknown> = {}; circular.self = circular;
  await assert.rejects(reader.read('source-a', async () => circular), /circular/i);
  assert.equal(await reader.read('source-a', async () => ({revision: 'new'})), '{"revision":"new"}');
});

test('pending distinct reads are bounded and existing requests can still share', async () => {
  const reader = new CoalescedJsonReader(2);
  const hold = gate();
  const first = reader.read('a', async () => { await hold.waiting; return {source: 'a'}; });
  const second = reader.read('b', async () => ({source: 'b'}));
  await assert.rejects(reader.read('c', async () => ({})), {statusCode: 503, code: 'source_read_busy'});
  assert.equal(reader.read('a', async () => ({})), first);
  hold.release(); await Promise.all([first, second]);
  assert.equal(await reader.read('c', async () => ({source: 'c'})), '{"source":"c"}');
});

test('JSON encoding preserves dates, omitted properties and source values', async () => {
  const reader = new CoalescedJsonReader();
  const value = {date: new Date('2026-09-29T00:00:00Z'), absent: undefined,
    source: 'EXPO! · Variante 1.b', fields: [null, undefined, 0, false]};
  assert.equal(await reader.read('source', async () => value), JSON.stringify(value));
});

test('Fastify sends the shared projection as JSON without encoding it a second time', async () => {
  const reader = new CoalescedJsonReader();
  const app = Fastify();
  app.get('/projection', async (_request, reply) => {
    const body = await reader.read('source', async () => ({revision: 'current', pages: [1, 2]}));
    return reply.type('application/json; charset=utf-8').send(body);
  });
  try {
    const response = await app.inject({method: 'GET', url: '/projection'});
    assert.equal(response.statusCode, 200);
    assert.equal(response.headers['content-type'], 'application/json; charset=utf-8');
    assert.deepEqual(response.json(), {revision: 'current', pages: [1, 2]});
  } finally { await app.close(); }
});
