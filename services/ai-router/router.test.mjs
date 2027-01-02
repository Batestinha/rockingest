import { test } from 'node:test'
import { clients, expiry, loginPrompt, claudeArguments, claudeReply } from './clients.mjs'
import assert from 'node:assert/strict'
import { randomBytes } from 'node:crypto'
import { Router, keyFor, tasks } from './router.mjs'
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
  db.pinPack('suite')
  const change = (action, params) => db.change('user', { rev: db.current().rev, action, ...params }, targets)
  const settings = { mode: 'live', limit: 500000, benchLimit: 500000, benchCalls: 10 }
  change('settings', settings)
  change('connect', { label: 'First sign-in', endpoint: 'openai-login' })
  const baseline = db.current().config.accounts[0].id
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
  return { db, baseline, change, settings, add, advance: (n) => (now += n) }
}
test('preview never spends, reports the baseline, and ranks by access then tier', () => {
  const { db, baseline, add } = setup()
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
  const { db, baseline, add, change } = setup()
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
  const { db, baseline, add } = setup()
  add('private', 'balanced')
  assert.equal(
    db.plan({ ...req, exclude: [baseline] }).candidates.find((x) => x.kind === 'local').reason,
    'tier',
  )
  assert.ok(db.reserve({ ...req, input: 450000 }).wait)
})
test('every task routes live, with CAS and rollback', () => {
  const { db, baseline, change, settings } = setup()
  for (const mode of ['shadow', 'vision'])
    assert.throws(() => change('settings', { ...settings, mode }), /invalid option/)
  for (const task of tasks) {
    const { account, lease } = db.reserve({ task })
    assert.equal(account, baseline)
    db.finish(lease, 'ok')
  }
  assert.throws(() => change('rollback', { rev: 1, to: 2 }), /conflict/)
  change('rollback', { to: 1 })
  assert.equal(db.current().config.mode, 'live')
})
test('two transient failures or one quota refusal triggers a bounded switch', () => {
  const { db, baseline, advance, add } = setup()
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
  const { db, baseline, add } = setup()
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
  const api = service(db, targets, async (a, op) => {
    if (op === 'renew') throw new Failure('auth')
    return op === 'pass' ? { pass: a.id } : { text: '{"answer":"done"}' }
  })
  const request = { ...req, task: 'resident' }
  const route = await api.worker('choose', request)
  assert.ok(route.native)
  const native = await api.worker('attempt', { ...request, only: route.id })
  assert.deepEqual(native.login, { pass: route.account })
  assert.equal((await api.worker('finish', { lease: native.lease, status: 'auth' })).handoff, true)
  const next = await api.worker('choose', request)
  assert.equal(next.account, other)
  assert.ok((await api.worker('attempt', { ...request, only: route.id })).wait)
  await api.worker('handoff', { account: other })
  assert.equal((await api.worker('attempt', { ...request, only: next.id })).answer.answer, 'done')
  assert.equal(db.state().audit[0].action, 'handoff')
})
test('without a commissioned pack the owner decides, and the leading models count as equals', async () => {
  const { db, baseline, add, change } = setup()
  db.pinPack('1:uncommissioned')
  change('connect', { label: 'Second sign-in', endpoint: 'anthropic-login' })
  const claude = db.current().config.accounts.at(-1)
  assert.deepEqual([claude.slots, claude.models[0].model], [5, 'claude-opus-5-6'])
  const other = add('private', null)
  const paid = add('openai', null)
  const plan = (task) => Object.fromEntries(db.plan({ task }).candidates.map((x) => [x.account, x]))
  for (const task of tasks) {
    const row = plan(task)
    assert.equal(row[claude.id].reason, '')
    assert.equal(row[claude.id].tier, row[baseline].tier)
    assert.equal(row[claude.id].lent, task === 'engineer')
    assert.equal(row[baseline].lent, true)
    // Only a job that runs its own session can do engineering.
    assert.equal(row[other].reason, task === 'engineer' ? 'capability' : '')
  }
  // Money still needs an allowance, and a failed test still excludes a model.
  change('settings', { mode: 'live', limit: 0, benchLimit: 0, benchCalls: 0 })
  assert.equal(plan('draw')[paid].reason, 'budget')
  db.pinPack('reviewed')
  assert.equal(plan('draw')[other].reason, 'unqualified')
  assert.equal(plan('draw')[claude.id].reason, '')
})
test('a Claude sign-in serves several jobs at once, and only the router renews it', async () => {
  const { EventEmitter } = await import('node:events')
  const { readFileSync, writeFileSync } = await import('node:fs')
  const { db, baseline, change, advance } = setup()
  change('connect', { label: 'Claude', endpoint: 'anthropic-login' })
  const { id } = db.current().config.accounts.at(-1)
  db.finish(db.reserve({ task: 'draw' }).lease, 'auth')
  assert.equal(db.state().pauses[0].id, baseline)
  const hour = 3600000
  const signIn = (name, at) =>
    JSON.stringify({
      claudeAiOauth: { accessToken: 'pass-' + name, refreshToken: 'private-' + name, expiresAt: at, scopes: ['x'] },
    })
  const seen = []
  const run = (cmd, args, { env }) => {
    const child = Object.assign(new EventEmitter(), {
      stdout: new EventEmitter(),
      stderr: new EventEmitter(),
      stdin: Object.assign(new EventEmitter(), { end() {} }),
    })
    const file = env.HOME + '/.claude/.credentials.json'
    const held = JSON.parse(readFileSync(file)).claudeAiOauth
    seen.push([cmd, held.expiresAt, held.refreshToken])
    setImmediate(() => {
      if (held.refreshToken) writeFileSync(file, signIn('two', db.now() + 8 * hour))
      else
        child.stdout.emit('data', JSON.stringify({ type: 'result', is_error: false, result: '{"n":1}' }) + '\n')
      child.emit('close', 0)
    })
    return child
  }
  db.seal(id, signIn('one', db.now() + 8 * hour))
  const api = service(db, targets, clients(db, run))
  const draw = { task: 'draw', prompt: 'look', images: [], output: 100 }
  const turn = await api.worker('attempt', { ...draw, task: 'engineer', holder: 'engineer-1' })
  assert.deepEqual([turn.provider, turn.model, turn.effort], ['anthropic', 'claude-opus-5-6', 'high'])
  assert.equal(turn.login.claudeAiOauth.accessToken, 'pass-one')
  assert.ok(!JSON.stringify(turn).includes('private-'))
  const answers = await Promise.all([api.worker('attempt', draw), api.worker('attempt', draw)])
  assert.deepEqual(
    answers.map((x) => x.answer),
    [{ n: 1 }, { n: 1 }],
  )
  assert.ok(seen.every(([cmd, , refresh]) => cmd === 'claude' && refresh === undefined))
  // Too little time left for a long turn: one renewal serves every waiting job.
  seen.length = 0
  advance(6 * hour)
  await Promise.all([api.worker('attempt', draw), api.worker('attempt', draw)])
  assert.deepEqual(
    seen.filter((x) => x[2]),
    [['claude', 1, 'private-one']],
  )
  assert.ok(db.secret(id).includes('private-two'))
  assert.equal((await api.worker('finish', { lease: turn.lease, status: 'limit', retry: 60 })).handoff, true)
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
    db.change('test', { action: 'connect', rev: 3, endpoint: 'openai-login', label: 'Sign-in' }, targets)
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
  // One account per tick: the sign-in first, then the added account.
  assert.equal(await api.refresh(), true)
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
  await api.refresh()
  assert.equal(db.plan(req).candidates.at(-1).reason, 'disabled')
})
test('the former host login becomes an ordinary account without losing its place', () => {
  const { db } = setup()
  const { config } = db.current()
  Object.assign(config.accounts[0], { id: 'resident-codex', endpoint: 'native', slots: 5 })
  delete config.accounts[0].pin
  delete config.policies.engineer
  config.policies.draw.allow = ['resident-codex']
  config.policies.resident.prefer = 'resident-codex'
  config.accounts.push({ ...config.accounts[0], id: 'second', endpoint: 'openai-login', models: [], slots: 1 })
  config.mode = 'shadow'
  db.save(config, 'test', 'before')
  db.adopt(targets)
  const { config: c, rev } = db.current()
  const [first, second] = c.accounts
  assert.notEqual(first.id, 'resident-codex')
  assert.equal(first.endpoint, 'openai-login')
  assert.deepEqual(c.policies.draw.allow, [first.id])
  assert.equal(c.policies.resident.prefer, first.id)
  assert.equal(second.models[0].model, first.models[0].model)
  assert.equal(c.mode, 'live')
  for (const task of tasks.slice(0, 5)) assert.ok(db.reserve({ task }).native)
  db.adopt(targets)
  assert.equal(db.current().rev, rev)
  assert.throws(() => db.change('t', { action: 'rollback', rev, to: rev - 1 }, targets), /invalid input/)
})
test('a holder that starts again gives its abandoned lease back', () => {
  const { db } = setup()
  const first = db.reserve({ task: 'engineer', holder: 'engineer-1' })
  const other = db.reserve({ task: 'engineer', holder: 'engineer-2' })
  const again = db.reserve({ task: 'engineer', holder: 'engineer-1' })
  assert.throws(() => db.lookup(first.lease))
  assert.ok(db.lookup(other.lease) && db.lookup(again.lease))
})
test('a job gets a pass that cannot renew itself, and only the router renews the sign-in', async () => {
  const { EventEmitter } = await import('node:events')
  const { readFileSync, writeFileSync } = await import('node:fs')
  const { db, baseline, advance } = setup()
  const day = 86400000
  const signIn = (name, at) =>
    JSON.stringify({
      auth_mode: 'chatgpt',
      tokens: {
        access_token: 'h.' + Buffer.from(JSON.stringify({ exp: at / 1000, name })).toString('base64url') + '.s',
        refresh_token: 'private-' + name,
        account_id: 'acc',
      },
    })
  let runs = 0,
    answer
  const run = (cmd, args, { env }) => {
    runs++
    const child = Object.assign(new EventEmitter(), {
      stdout: new EventEmitter(),
      stderr: new EventEmitter(),
      stdin: Object.assign(new EventEmitter(), { end() {} }),
    })
    setImmediate(() => {
      const file = env.CODEX_HOME + '/auth.json'
      assert.match(JSON.parse(readFileSync(file)).last_refresh, /^2020/)
      if (answer) writeFileSync(file, answer)
      else child.stderr.emit('data', 'Please log in again')
      child.emit('close', 0)
    })
    return child
  }
  db.seal(baseline, signIn('one', db.now() + 9 * day))
  const call = clients(db, run)
  const api = service(db, targets, call)
  const job = { task: 'engineer', prompt: 'turn', images: [], output: 100 }
  const first = await api.worker('attempt', job)
  assert.ok(!JSON.stringify(first).includes('private-'))
  assert.equal(first.login.tokens.refresh_token, '')
  assert.equal(runs, 0)
  advance(8.5 * day)
  answer = signIn('two', db.now() + 9 * day)
  const both = await Promise.all([api.worker('attempt', job), api.worker('attempt', job)])
  assert.equal(runs, 1)
  assert.equal(expiry(JSON.stringify(both[0].login)), expiry(answer))
  assert.ok(db.secret(baseline).includes('private-two'))
  // A refused pass renews once. Later reports about the older pass do not.
  for (const { lease } of both) await api.worker('finish', { lease, status: 'ok' })
  advance(1000)
  const refused = [await api.worker('attempt', job), await api.worker('attempt', job)]
  answer = signIn('three', db.now() + 10 * day)
  advance(1000)
  assert.equal((await api.worker('finish', { lease: refused[0].lease, status: 'auth' })).handoff, false)
  await api.worker('finish', { lease: refused[1].lease, status: 'auth' })
  assert.equal(runs, 2)
  advance(301000)
  answer = undefined
  const last = await api.worker('attempt', job)
  assert.equal((await api.worker('finish', { lease: last.lease, status: 'auth' })).handoff, true)
  assert.equal(db.state().pauses.find((x) => x.id === baseline).reason, 'auth')
  assert.ok(db.secret(baseline).includes('private-three'))
})
test('a stalled lease remains visible and reconcilable after rolling back the account', async () => {
  const { db, baseline, change, add, advance } = setup(),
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
  assert.equal(status(1, refused("You've hit your limit")), 'limit')
  const reset = Math.floor(Date.now() / 1000) + 3600
  const event = line({ type: 'rate_limit_event', rate_limit_info: { status: 'rejected', resetsAt: reset } })
  assert.throws(
    () => claudeReply(1, event + refused("You've hit your limit"), ''),
    (error) => error.status === 'limit' && error.retry > 3590 && error.retry <= 3600,
  )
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
