import { test } from 'node:test'
import { loginPrompt, claudeArguments, claudeReply } from './clients.mjs'
import assert from 'node:assert/strict'
import { randomBytes } from 'node:crypto'
import { Router, baseline, keyFor, tasks } from './router.mjs'
import { endpoints, Failure, wire, normalize, providers } from './providers.mjs'
import { service } from './service.mjs'
import { admitted, assess, grade } from './benchmarks.mjs'
const targets = endpoints([
  { id: 'private', protocol: 'ollama', provider: 'ollama', kind: 'local', url: 'http://ollama:11434' },
])
const req = { task: 'draw', prompt: 'sample', images: [], output: 500 }
function setup() {
  let now = Date.now()
  const db = new Router(':memory:', randomBytes(32), () => now)
  const change = (action, params) => db.change('user', { rev: db.current().rev, action, ...params }, targets)
  const settings = { mode: 'live', limit: 500000, benchLimit: 500000, benchCalls: 10 }
  change('settings', settings)
  function add(endpoint = 'private', tier = 'frontier') {
    change('connect', {
      label: 'Unit test',
      endpoint,
      secret: endpoint === 'openai' ? 'fixture-only-key' : undefined,
    })
    const a = db.current().config.accounts.at(-1),
      account = a.id
    const model = {
      model: 'test',
      revision: 'v1',
      context: 90000,
      input: 110,
      output: 550,
      effort: 'high',
      agent: true,
      image: true,
      enabled: true,
    }
    change('models', { account, models: [model] })
    change('account', { account, order: 1, limit: 500000, slots: 2, enabled: true })
    if (tier)
      for (const task of tasks)
        db.run('INSERT INTO grades VALUES(?,?,?,?)', keyFor(a, model, task), now, tier, '{"complete":true}')
    return account
  }
  return { db, change, settings, add, advance: (n) => (now += n) }
}
test('preview never spends, reports the baseline, and ranks by access then tier', () => {
  const { db, add } = setup()
  const api = add('openai'),
    local = add()
  assert.deepEqual(
    db.plan(req).candidates.map((x) => x.account),
    [baseline, local, api],
  )
  assert.equal(db.totals().length, 0)
  assert.equal(db.secret(api), 'fixture-only-key')
  assert.ok(!JSON.stringify(db.state()).includes('fixture-only-key'))
  assert.notEqual(Buffer.from(db.get('select secret from vault').secret).toString(), 'fixture-only-key')
})
test('budget reservation excludes competitors and counts attempts exactly once', () => {
  const { db, add, change } = setup()
  const api = add('openai')
  const call = { ...req, input: 1000, exclude: [baseline] }
  assert.equal(db.plan(call).candidates.find((x) => x.account === api).reason, 'budget')
  const policy = { ...db.current().config.policies.draw, limit: 400 }
  change('policy', { task: 'draw', policy })
  const first = db.reserve(call)
  assert.equal(first.cost, 385)
  assert.ok(db.reserve(call).wait)
  db.finish(first.lease, 'ok', { input: 70, output: 10 })
  assert.throws(() => db.finish(first.lease, 'ok'))
  assert.equal(db.reserve(call).account, api)
})
test('scope, context and quality exclusions never reduce the minimum', () => {
  const { db, add } = setup()
  add('private', 'balanced')
  assert.equal(
    db.plan({ ...req, exclude: [baseline] }).candidates.find((x) => x.kind === 'local').reason,
    'tier',
  )
  assert.ok(db.reserve({ ...req, input: 140000 }).wait)
})
test('shadow and vision staging preserve native resident work, CAS and rollback', () => {
  const { db, change, settings } = setup()
  for (const mode of ['shadow', 'vision']) {
    change('settings', { ...settings, mode })
    assert.ok(db.reserve({ task: 'resident' }).shadow)
  }
  assert.equal(db.totals().length, 0)
  assert.throws(() => change('rollback', { rev: 1, to: 2 }), /conflict/)
  change('rollback', { to: 1 })
  assert.equal(db.current().config.mode, 'shadow')
})
test('two transient failures or one quota refusal triggers a bounded switch', () => {
  const { db, advance, add } = setup()
  const local = add()
  assert.equal(db.finish(db.reserve(req).lease, 'transient').handoff, false)
  assert.equal(db.finish(db.reserve(req).lease, 'transient').handoff, true)
  assert.equal(db.reserve(req).account, local)
  advance(301000)
  assert.equal(db.finish(db.reserve(req).lease, 'limit', {}, 15).handoff, true)
  assert.equal(db.reserve(req).account, local)
  advance(16000)
  assert.equal(db.reserve(req).account, baseline)
})
test('model qualification uses held answers and fails closed on critical mistakes', async () => {
  const { db, add } = setup()
  const id = add('private', null)
  assert.equal(db.plan(req).candidates.at(-1).reason, 'unqualified')
  const pack = Object.fromEntries(
    tasks.map((task) => [
      task,
      ['fast', 'balanced', 'frontier'].map((tier) => ({
        id: tier,
        critical: true,
        tier,
        answer: { hold: true },
        prompt: 'make a decision',
        images: [],
      })),
    ]),
  )
  const api = service(
    db,
    targets,
    async (a, op, body) => {
      assert.equal(a.id, id)
      assert.ok(!body.prompt.includes('hold'))
      return { text: '{"hold":true}' }
    },
    pack,
  )
  for (let i = 0; i < 3; i++) await api.tick()
  assert.equal(db.plan({ task: 'resident' }).candidates.at(-1).tier, 'frontier')
  assert.equal(grade([{ tier: 'fast', pass: false, critical: true }]), null)
  assert.equal(assess({ answer: { points: [[2, 1]] }, tolerance: 1 }, { points: [[3, 1]] }), true)
  assert.equal(admitted({}, {}), false)
})
test('worker paths do not grant admin access, and malformed responses cannot succeed', async () => {
  const { db, add } = setup()
  add()
  const api = service(db, targets, async () => ({ text: 'bad' }))
  await assert.rejects(api.worker('connect', {}))
  assert.equal((await api.worker('attempt', { ...req, exclude: [baseline] })).error, 'invalid')
  assert.equal(db.totals()[0].failures, 1)
})
test('adapters use only approved endpoints and preserve native wire controls', async () => {
  const m = { model: 'test', effort: 'high' }
  assert.equal(wire(targets.get('openai'), m, req)[1].reasoning.effort, 'high')
  assert.equal(wire(targets.get('anthropic'), m, req)[1].output_config.effort, 'high')
  assert.equal(wire(targets.get('google'), m, req)[1].generationConfig.thinkingConfig.thinkingLevel, 'HIGH')
  assert.equal(normalize({ choices: [{ message: { content: 'ok' } }] }).text, 'ok')
  assert.throws(() => endpoints([{ id: 'x', kind: 'api', url: 'http://localhost', provider: 'x' }]))
  const { db, add } = setup()
  add('openai')
  const client = providers(db, targets, null, async (url, init) => {
    assert.equal(url, 'https://api.openai.com/v1/responses')
    assert.equal(init.redirect, 'error')
    return new Response(null, { status: 429, headers: { 'retry-after': '90' } })
  })
  await assert.rejects(
    client(db.current().config.accounts[1], 'complete', { ...req, model: m }),
    (e) => e instanceof Failure && e.retry === 90,
  )
})
test('resident choice is pinned to one reservation and records verified handoffs', async () => {
  const { db, add } = setup()
  const other = add()
  const api = service(db, targets, async () => ({ text: '{"answer":"done"}' }))
  const request = { ...req, task: 'resident' }
  const route = await api.worker('choose', request)
  assert.ok(route.native)
  const native = await api.worker('attempt', { ...request, only: route.id })
  assert.equal((await api.worker('finish', { lease: native.lease, status: 'auth' })).handoff, true)
  const next = await api.worker('choose', request)
  assert.equal(next.account, other)
  assert.ok((await api.worker('attempt', { ...request, only: route.id })).wait)
  await api.worker('handoff', { account: other })
  assert.equal((await api.worker('attempt', { ...request, only: next.id })).answer.answer, 'done')
  assert.equal(db.state().audit[0].action, 'handoff')
})
test('a change of suite resets previous qualification and requires fresh, per-service admission', () => {
  const { db, add } = setup()
  add()
  db.pinPack('next')
  assert.equal(db.plan(req).candidates.at(-1).reason, 'unqualified')
  const now = Date.now(),
    observedAt = new Date(now).toISOString()
  const p = {
    observedAt,
    ioFullAvg10: 0,
    consecutiveIoSamples: 0,
    emergencyMode: false,
    availableMiB: 4000,
    containerEngine: { stalled: false },
  }
  const t = { observedAt, starving: false, throttled: false }
  const io = { rockdb: 0, rockingest: 0, rockdev: 0, rockexplorer: 0, platform: 0 }
  assert.ok(admitted(p, t, now, io))
  assert.ok(!admitted(p, t, now + 91000, io))
  assert.ok(!admitted(p, t, now, { ...io, rockdb: 6 }))
})
test('the public fixture pack covers seven tasks and rejects malformed digest pins', async () => {
  const { execFileSync } = await import('node:child_process')
  const { mkdtempSync, writeFileSync, rmSync } = await import('node:fs')
  const { tmpdir } = await import('node:os')
  const { createHash } = await import('node:crypto')
  const { readPack } = await import('./benchmarks.mjs')
  const dir = mkdtempSync(tmpdir() + '/rock-fixtures-')
  try {
    const pack = execFileSync('python3', ['-B', 'fixture_pack.py'], { cwd: new URL('.', import.meta.url) })
    writeFileSync(dir + '/pack', pack)
    assert.throws(() => readPack(dir + '/pack', 'invalid'))
    const suite = readPack(dir + '/pack', createHash('sha256').update(pack).digest('hex'))
    for (const task of tasks)
      for (const c of suite[task]) {
        assert.ok(assess(c, c.answer))
        assert.ok(!assess(c, {}))
      }
  } finally {
    rmSync(dir, { recursive: true })
  }
})
test('private token separation, encrypted persistence and restart-safe leases', async () => {
  const { createServer, request } = await import('node:http')
  const { handler } = await import('./service.mjs')
  const { mkdtempSync, rmSync } = await import('node:fs')
  const { tmpdir } = await import('node:os')
  const dir = mkdtempSync(tmpdir() + '/rock-router-')
  const file = dir + '/state.db',
    key = randomBytes(32)
  let db = new Router(file, key)
  const api = service(db, targets, async () => assert.fail('provider invoked'))
  const server = createServer(handler('a'.repeat(32), api.admin, true))
  const sock = dir + '/admin.sock'
  try {
    await new Promise((resolve) => server.listen(sock, resolve))
    const send = (token, params) =>
      new Promise((resolve, reject) => {
        const req = request(
          { method: 'POST', socketPath: sock, path: '/v1', headers: { Authorization: 'Bearer ' + token } },
          (res) => {
            let data = ''
            res.on('data', (x) => (data += x))
            res.on('end', () => resolve({ status: res.statusCode, data: JSON.parse(data) }))
          },
        )
        req.on('error', reject)
        req.end(JSON.stringify({ actor: 'fixture', params }))
      })
    assert.equal((await send('w'.repeat(32), { action: 'state' })).status, 403)
    const admin = 'a'.repeat(32)
    assert.equal(
      (
        await send(admin, {
          action: 'connect',
          rev: 1,
          endpoint: 'openai',
          label: 'Office',
          secret: 'fixture-only-key',
        })
      ).status,
      200,
    )
    const view = await send(admin, { action: 'state' })
    assert.ok(!JSON.stringify(view).includes('fixture-only-key'))
    assert.equal((await send(admin, { action: 'rollback', rev: 1, to: 1 })).status, 409)
    const account = view.data.config.accounts.at(-1).id
    db.change(
      'test',
      { action: 'settings', rev: 2, mode: 'live', limit: 0, benchCalls: 0, benchLimit: 0 },
      targets,
    )
    const lease = db.reserve({ task: 'resident' }).lease
    db.db.close()
    db = new Router(file, key)
    assert.equal(db.secret(account), 'fixture-only-key')
    assert.equal(db.lookup(lease).row.status, 'running')
    assert.equal(db.finish(lease, 'ok').handoff, false)
  } finally {
    server.close()
    db.db.close()
    rmSync(dir, { recursive: true })
  }
})
test('endpoint changes fence credentials and key rotation invalidates qualifications', async () => {
  const { db, add, change } = setup()
  const id = add('openai')
  const altered = new Map(targets)
  altered.set('openai', { ...targets.get('openai'), url: 'https://replacement.invalid' })
  service(db, altered, async () => assert.fail('wrong endpoint'))
  assert.equal(db.plan(req).candidates.at(-1).reason, 'endpoint')
  change('rotate', { account: id, secret: 'rotated-key' })
  assert.equal(db.get('select count(*) n from grades').n, 0)
})
test('budget and qualification checks apply to benchmark calls before dispatch', async () => {
  const { db, add, change, settings } = setup()
  add('openai', null)
  change('settings', { ...settings, benchCalls: 0 })
  const api = service(db, targets, async () => assert.fail('budget bypass'), {})
  await api.tick()
  assert.equal(db.totals().length, 0)
})
test('a late limit does not reset a revoked account', () => {
  const { db, advance } = setup()
  const a = db.reserve(req),
    b = db.reserve(req)
  db.finish(a.lease, 'auth')
  db.finish(b.lease, 'limit', {}, 15)
  advance(16000)
  assert.equal(db.plan(req).candidates[0].reason, 'auth')
})
test('a provider revision at the same model name must requalify before selection', async () => {
  const { db, add } = setup()
  add()
  const api = service(db, targets, async () => ({
    models: [{ model: 'test', revision: 'v2', agent: true, image: true, context: 64000, levels: ['high'] }],
  }))
  assert.equal(await api.refresh(), true)
  assert.equal(await api.refresh(), false)
  assert.equal(db.plan(req).candidates.at(-1).reason, 'unqualified')
  assert.equal(db.current().config.accounts[1].models[0].context, 64000)
})
test('a price increase stops automatic routing even with an unchanged model version', async () => {
  const { db, add } = setup()
  add('openai')
  const api = service(db, targets, async () => ({
    models: [
      {
        model: 'test',
        revision: 'v1',
        agent: true,
        image: true,
        context: 90000,
        levels: ['high'],
        input: 111,
      },
    ],
  }))
  await api.refresh()
  assert.equal(db.plan(req).candidates.at(-1).reason, 'disabled')
})
test('restoring the native login requires confirmation and only clears an authentication hold', async () => {
  const { db } = setup(),
    api = service(db, targets)
  const p = { action: 'resumeNative', rev: db.current().rev, account: baseline }
  db.finish(db.reserve(req).lease, 'auth')
  await assert.rejects(api.admin('operator', p))
  await api.admin('operator', { ...p, confirmed: true })
  const next = db.reserve(req)
  assert.ok(next.native)
  db.finish(next.lease, 'limit')
  await assert.rejects(api.admin('operator', { ...p, confirmed: true }))
  assert.equal(db.plan(req).candidates[0].reason, 'limit')
})
test('a stalled lease remains visible and reconcilable after rolling back the account', async () => {
  const { db, change, add, advance } = setup(),
    api = service(db, targets)
  const to = db.current().rev,
    account = add()
  const { lease } = db.reserve({ ...req, exclude: [baseline] })
  change('rollback', { to })
  const p = { action: 'release', rev: db.current().rev, account, lease, reconciled: true }
  await assert.rejects(api.admin('operator', p))
  for (let i = 0; i < 82; i++) db.finish(db.reserve(req).lease, 'ok')
  advance(3600001)
  assert.ok(db.state().attempts.some((x) => x.id === lease))
  await api.admin('operator', p)
  assert.throws(() => db.lookup(lease))
})
test('static subscription suggestions cannot release an authentication hold or return credentials', async () => {
  const { db, change } = setup()
  change('connect', { endpoint: 'openai-login', label: 'test' })
  const account = db.current().config.accounts.at(-1).id
  db.run('insert into pauses values(?,?,?)', account, Number.MAX_SAFE_INTEGER, 'auth')
  const api = service(db, targets, async () => ({
    models: [{ model: 'test', secret: 'private' }],
    state: 'pending',
    secret: 'private',
  }))
  for (const action of ['status', 'discover']) {
    const result = await api.admin('operator', { action, rev: db.current().rev, account })
    assert.ok(!JSON.stringify(result).includes('private'))
  }
  assert.equal(db.state().pauses[0].reason, 'auth')
})
test('audit and configuration history are append-only even during rollback', () => {
  const { db, change } = setup()
  db.pinPack('suite-test')
  assert.throws(() => db.run('DELETE FROM audit'), /append-only/)
  assert.throws(() => db.run('UPDATE revisions SET actor=?', 'other'), /append-only/)
  const before = db.current().rev
  change('rollback', { to: 1 })
  assert.equal(db.current().rev, before + 1)
  assert.equal(db.current(before).config.mode, 'live')
})

test('Claude login extracts one target from OSC 8 and ignores the display label', () => {
  const url =
    'https://claude.com/cai/oauth/authorize?client_id=fixture&state=state&redirect_uri=https%3A%2F%2Fclaude.ai'
  for (const end of ['\x07', '\x1b\\']) {
    const raw = '\x1b]8;;' + url + end + url + '\x1b]8;;' + end
    assert.deepEqual(loginPrompt(raw, false), { url, code: undefined, needsCode: true })
  }
  assert.equal(loginPrompt(url.slice(0, -6), false), undefined)
  assert.equal(loginPrompt('https://claude.com.invalid/\nhttps://user@claude.com/path\n', false), undefined)
  assert.equal(loginPrompt(url + '\n', true), undefined)
})
test('Claude completions pair stream input with stream output and read the result event', () => {
  const args = claudeArguments('claude-opus-5-5', 'high')
  const value = (flag) => args[args.indexOf(flag) + 1]
  // CLI 2.1.286: "--input-format=stream-json requires output-format=stream-json", and print mode
  // refuses stream-json output without --verbose.
  assert.equal(value('--input-format'), 'stream-json')
  assert.equal(value('--output-format'), 'stream-json')
  assert.ok(args.includes('--verbose'))
  assert.deepEqual([value('--tools'), value('--model'), value('--effort')], ['', 'claude-opus-5-5', 'high'])
  const line = (event) => JSON.stringify(event) + '\n'
  // The init event names the login command and a 429 tool. Neither is a failure.
  const init = line({
    type: 'system',
    subtype: 'init',
    slash_commands: ['login', 'usage-limit'],
    tools: ['429'],
  })
  const usage = {
    input_tokens: 2,
    cache_read_input_tokens: 649,
    cache_creation_input_tokens: 4291,
    output_tokens: 11,
  }
  const ok = line({ type: 'result', subtype: 'success', is_error: false, result: '{"colour":"red"}', usage })
  assert.deepEqual(claudeReply(0, init + line({ type: 'assistant' }) + ok, ''), {
    text: '{"colour":"red"}',
    usage: { input: 4942, output: 11 },
  })
  assert.deepEqual(claudeReply(0, line({ type: 'result', is_error: false, result: '{}' }), '').usage, {
    input: undefined,
    output: undefined,
  })
  const status = (code, stdout, stderr = '') => {
    try {
      claudeReply(code, stdout, stderr)
    } catch (e) {
      assert.ok(e instanceof Failure)
      return e.status
    }
  }
  const refused = (result, api_error_status = null) =>
    init + line({ type: 'result', subtype: 'success', is_error: true, result, api_error_status })
  assert.equal(status(1, refused('Not logged in \u00b7 Please run /login')), 'auth')
  assert.equal(status(1, refused('API Error', 401)), 'auth')
  assert.equal(status(1, refused('Claude usage limit reached. Your limit will reset at 3am.')), 'limit')
  assert.equal(status(1, refused('API Error: Overloaded', 529)), 'transient')
  assert.equal(status(1, init), 'transient')
  assert.equal(
    status(1, init, 'Error: --input-format=stream-json requires output-format=stream-json.'),
    'transient',
  )
  assert.equal(status(0, 'not json\n'), 'transient')
  assert.equal(status(1, line({ type: 'result', is_error: false, result: '{}' })), 'transient')
  assert.equal(status(0, line({ type: 'result', is_error: false })), 'transient')
})
test('Codex device sign in recognizes ANSI output and a separate device code', () => {
  const url = 'https://auth.openai.com/codex/device'
  assert.deepEqual(loginPrompt('\x1b[34m' + url + '\x1b[0m\r\n\x1b[1mABCD-12345\x1b[0m', true), {
    url,
    code: 'ABCD-12345',
    needsCode: false,
  })
})

test('account summary exposes saved subscription IDs only and respects authentication holds', () => {
  const { db, change } = setup()
  change('connect', { endpoint: 'openai-login', label: 'Login test' })
  const id = db.current().config.accounts.at(-1).id
  assert.deepEqual(db.state().savedLogins, [])
  db.seal(id, 'fixture-token')
  assert.deepEqual(db.state().savedLogins, [id])
  assert.ok(!JSON.stringify(db.state()).includes('fixture-token'))
  db.run("INSERT INTO pauses VALUES(?,?,'auth')", id, Number.MAX_SAFE_INTEGER)
  assert.deepEqual(db.state().savedLogins, [])
})
