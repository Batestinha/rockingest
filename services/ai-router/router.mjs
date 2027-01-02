import { DatabaseSync } from 'node:sqlite'
import { randomUUID, randomBytes, createCipheriv, createDecipheriv, createHash } from 'node:crypto'

export const tiers = ['fast', 'balanced', 'frontier']
export const efforts = ['low', 'medium', 'high']
export const kinds = ['subscription', 'local', 'api']
export const tasks = ['resident', 'consult', 'engineer', 'inventory', 'draw', 'investigate', 'verify', 'recover']
export function endpointPin(t) {
  return createHash('sha256')
    .update(JSON.stringify([t.provider, t.kind, t.protocol, t.url ?? null]))
    .digest('hex')
}
// The leading model of each vendor's subscription. They count as equals. The rating belongs to the
// model, never to an account.
const leading = {
  'openai-login': { model: 'gpt-6.2-sol', context: 400000 },
  'anthropic-login': { model: 'claude-opus-5-6', context: 1000000 },
}
export const reference = (a) =>
  leading[a.endpoint] && {
    ...leading[a.endpoint],
    effort: 'high',
    revision: leading[a.endpoint].model,
    image: true,
    agent: true,
    input: 0,
    output: 0,
    enabled: true,
  }
// A job that runs its own session gets the sign-in as a short-lived pass. The engineering workers run
// Codex and Claude sessions, every other job only Codex. The router completes the rest itself.
export const lent = (a, task) =>
  a.endpoint === 'openai-login' || (a.endpoint === 'anthropic-login' && task === 'engineer')
export const version = 'suite-1'
export const pick = (array, value) => {
  if (!array.includes(value)) throw new Error('invalid option')
  return value
}
export function check(value) {
  if (!value) throw new Error('invalid input')
}
export function number(value, max = 1000000000) {
  check(Number.isSafeInteger(value) && value >= 0 && value <= max)
  return value
}
export function identifier(value) {
  check(
    typeof value === 'string' && /^[a-zA-Z0-9][a-zA-Z0-9_./:-]{0,149}$/.test(value) && !value.includes('..'),
  )
  return value
}
const seed = () => ({
  mode: 'live',
  limit: 0,
  benchLimit: 0,
  benchCalls: 0,
  accounts: [],
  policies: Object.fromEntries(
    tasks.map((task) => {
      const standard = ['inventory', 'investigate'].includes(task)
      return [
        task,
        {
          tier: standard ? 'balanced' : 'frontier',
          effort: task === 'inventory' ? 'medium' : 'high',
          minimum: standard ? 'medium' : 'high',
          limit: 0,
          allow: [],
          prefer: '',
        },
      ]
    }),
  ),
})
export function keyFor(a, m, task) {
  return JSON.stringify([version, a.id, a.provider, a.endpoint, a.kind, m.model, m.revision, m.effort, task])
}
export function required(task) {
  return ['resident', 'consult', 'engineer'].includes(task) ? 'agent' : 'image'
}
export function rank(items, policy) {
  return items.sort(
    (x, y) =>
      Number(!!x.reason) - Number(!!y.reason) ||
      kinds.indexOf(x.kind) - kinds.indexOf(y.kind) ||
      tiers.indexOf(x.tier) - tiers.indexOf(y.tier) ||
      Math.abs(efforts.indexOf(x.effort) - efforts.indexOf(policy.effort)) -
        Math.abs(efforts.indexOf(y.effort) - efforts.indexOf(policy.effort)) ||
      Number(y.account === policy.prefer) - Number(x.account === policy.prefer) ||
      x.cost - y.cost ||
      (x.ms ?? Infinity) - (y.ms ?? Infinity) ||
      x.order - y.order,
  )
}
export class Router {
  constructor(file, key, now = Date.now) {
    check(key.length === 32)
    this.key = key
    this.now = now
    this.db = new DatabaseSync(file)
    this.db.exec(`PRAGMA journal_mode=WAL; PRAGMA busy_timeout=3000;
      CREATE TABLE IF NOT EXISTS revisions(id INTEGER PRIMARY KEY, at INTEGER, actor TEXT, action TEXT, config TEXT);
      CREATE TABLE IF NOT EXISTS vault(id TEXT PRIMARY KEY, secret BLOB);
      CREATE TABLE IF NOT EXISTS grades(id TEXT PRIMARY KEY, at INTEGER, tier TEXT, evidence TEXT);
      CREATE TABLE IF NOT EXISTS attempts(id TEXT PRIMARY KEY, at INTEGER, rev INTEGER, task TEXT, account TEXT,
        model TEXT, effort TEXT, bench INTEGER, cost INTEGER, tokens INTEGER, status TEXT, ms INTEGER, detail TEXT);
      CREATE INDEX IF NOT EXISTS recent ON attempts(at);
      CREATE INDEX IF NOT EXISTS model ON attempts(account,model,at);
      CREATE TABLE IF NOT EXISTS pauses(id TEXT PRIMARY KEY, until INTEGER, reason TEXT);
      CREATE TABLE IF NOT EXISTS inventory(id TEXT PRIMARY KEY, at INTEGER);
      CREATE TABLE IF NOT EXISTS availability(task TEXT PRIMARY KEY, state TEXT, at INTEGER);
      CREATE TABLE IF NOT EXISTS holders(id TEXT PRIMARY KEY, lease TEXT);
      CREATE TABLE IF NOT EXISTS pack(id INTEGER PRIMARY KEY, digest TEXT);
      CREATE TABLE IF NOT EXISTS audit(at INTEGER, actor TEXT, action TEXT, ref TEXT);`)
    for (const table of ['audit', 'revisions']) {
      for (const action of ['UPDATE', 'DELETE']) {
        this.db.exec(`CREATE TRIGGER IF NOT EXISTS preserve_${table}_${action}
          BEFORE ${action} ON ${table} BEGIN SELECT RAISE(ABORT,'append-only history'); END;`)
      }
    }
    if (!this.current()) this.save(seed(), 'system', 'initial')
  }
  get(sql, ...args) {
    return this.db.prepare(sql).get(...args)
  }
  rows(sql, ...args) {
    return this.db.prepare(sql).all(...args)
  }
  run(sql, ...args) {
    return this.db.prepare(sql).run(...args)
  }
  atomic(fn) {
    this.db.exec('BEGIN IMMEDIATE')
    try {
      const result = fn()
      this.db.exec('COMMIT')
      return result
    } catch (e) {
      this.db.exec('ROLLBACK')
      throw e
    }
  }
  // The former host login becomes an ordinary account, and every task routes live.
  adopt(targets) {
    return this.atomic(() => {
      const { config: c } = this.current()
      const before = JSON.stringify(c)
      for (const a of c.accounts) {
        if (a.endpoint === 'native') {
          const id = randomUUID()
          for (const p of Object.values(c.policies)) {
            p.allow = p.allow.map((x) => (x === a.id ? id : x))
            if (p.prefer === a.id) p.prefer = id
          }
          Object.assign(a, { id, endpoint: 'openai-login', pin: endpointPin(targets.get('openai-login')) })
        }
        if (reference(a) && !a.models.length) Object.assign(a, { models: [reference(a)], slots: 5 })
      }
      c.policies.engineer ??= { tier: 'frontier', effort: 'high', minimum: 'high', limit: 0, allow: [], prefer: '' }
      c.mode = 'live'
      if (JSON.stringify(c) !== before) this.save(c, 'system', 'one sign-in')
    })
  }
  pinPack(digest) {
    this.atomic(() => {
      if (this.get('SELECT digest FROM pack WHERE id=1')?.digest === digest) return
      this.run('DELETE FROM grades')
      this.run('INSERT OR REPLACE INTO pack VALUES(1,?)', digest)
      this.run('INSERT INTO audit VALUES(?,?,?,?)', this.now(), 'system', 'qualification pack', digest)
    })
  }
  current(id) {
    const row =
      id === undefined
        ? this.get('SELECT * FROM revisions ORDER BY id DESC LIMIT 1')
        : this.get('SELECT * FROM revisions WHERE id=?', number(id))
    if (row) return { rev: row.id, config: JSON.parse(row.config) }
  }
  save(config, actor, action) {
    return this.run(
      'INSERT INTO revisions(at,actor,action,config) VALUES(?,?,?,?)',
      this.now(),
      actor,
      action,
      JSON.stringify(config),
    ).lastInsertRowid
  }
  seal(id, secret) {
    const iv = randomBytes(12),
      cipher = createCipheriv('aes-256-gcm', this.key, iv)
    cipher.setAAD(Buffer.from(id))
    const data = Buffer.concat([iv, cipher.update(secret, 'utf8'), cipher.final(), cipher.getAuthTag()])
    this.run('INSERT OR REPLACE INTO vault VALUES(?,?)', id, data)
  }
  secret(id) {
    const row = this.get('SELECT secret FROM vault WHERE id=?', id)
    if (!row) return ''
    const data = Buffer.from(row.secret),
      cipher = createDecipheriv('aes-256-gcm', this.key, data.subarray(0, 12))
    cipher.setAAD(Buffer.from(id))
    cipher.setAuthTag(data.subarray(-16))
    return Buffer.concat([cipher.update(data.subarray(12, -16)), cipher.final()]).toString()
  }
  change(actor, cmd, targets) {
    return this.atomic(() => {
      let { config: c, rev } = this.current()
      if (cmd.rev !== rev) throw Error('conflict')
      const a = c.accounts.find((x) => x.id === cmd.account)
      switch (cmd.action) {
        case 'rollback':
          c = this.current(cmd.to).config
          // Revisions from before the single sign-in name a login that no longer exists.
          check(c.policies.engineer && !c.accounts.some((x) => x.endpoint === 'native'))
          break
        case 'settings':
          c.mode = pick(['live'], cmd.mode)
          for (const k of ['limit', 'benchLimit', 'benchCalls']) c[k] = number(cmd[k])
          break
        case 'connect': {
          const t = targets.get(cmd.endpoint)
          check(
            t &&
              typeof cmd.label === 'string' &&
              cmd.label.trim() &&
              cmd.label.length <= 70 &&
              c.accounts.length < 64,
          )
          check(t.kind !== 'local' || !c.accounts.some((x) => x.endpoint === cmd.endpoint))
          const id = randomUUID()
          if (t.kind === 'api' || cmd.secret) {
            check(typeof cmd.secret === 'string' && /^[!-~]{4,4096}$/.test(cmd.secret))
            this.seal(id, cmd.secret)
          }
          c.accounts.push({
            id,
            label: cmd.label.trim(),
            provider: t.provider,
            endpoint: cmd.endpoint,
            kind: t.kind,
            pin: endpointPin(t),
            limit: 0,
            enabled: true,
            slots: reference(cmd) ? 5 : 1,
            models: reference(cmd) ? [reference(cmd)] : [],
          })
          break
        }
        case 'account':
          check(a?.kind !== 'subscription' || !!reference(a) || cmd.slots === 1)
          check(a && typeof cmd.enabled === 'boolean' && cmd.slots > 0)
          Object.assign(a, { limit: number(cmd.limit), enabled: cmd.enabled, slots: number(cmd.slots, 16) })
          c.accounts.splice(c.accounts.indexOf(a), 1)
          c.accounts.splice(number(cmd.order, c.accounts.length), 0, a)
          break
        case 'rotate':
          check(a?.kind === 'api' && typeof cmd.secret === 'string' && /^[!-~]{4,4096}$/.test(cmd.secret))
          check(!this.get("SELECT 1 FROM attempts WHERE account=? AND status='running'", a.id))
          this.seal(a.id, cmd.secret)
          this.run('DELETE FROM pauses WHERE id=?', a.id)
          this.run("DELETE FROM grades WHERE json_extract(id,'$[1]')=?", a.id)
          break
        case 'models':
          check(a && Array.isArray(cmd.models) && cmd.models.length <= 128)
          a.models = cmd.models.map((m) => {
            check(
              typeof m.image === 'boolean' &&
                typeof m.agent === 'boolean' &&
                typeof m.enabled === 'boolean' &&
                m.context > 0,
            )
            return {
              model: identifier(m.model),
              revision: identifier(m.revision),
              effort: pick(efforts, m.effort),
              image: m.image,
              agent: m.agent,
              enabled: m.enabled,
              context: number(m.context, 10000000),
              input: number(m.input),
              output: number(m.output),
            }
          })
          check(new Set(a.models.map((m) => m.model + ' ' + m.effort)).size === a.models.length)
          break
        case 'policy': {
          const p = cmd.policy,
            ids = c.accounts.map((a) => a.id)
          check(Array.isArray(p.allow) && p.allow.length <= ids.length)
          c.policies[pick(tasks, cmd.task)] = {
            tier: pick(tiers, p.tier),
            effort: pick(efforts, p.effort),
            minimum: pick(efforts, p.minimum),
            limit: number(p.limit),
            prefer: pick(['', ...ids], p.prefer),
            allow: p.allow.map((id) => pick(ids, id)),
          }
          check(efforts.indexOf(p.minimum) <= efforts.indexOf(p.effort))
          break
        }
        default:
          throw Error('invalid action')
      }
      return { rev: this.save(c, actor, cmd.action) }
    })
  }
  month() {
    const d = new Date(this.now())
    return Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), 1)
  }
  totals() {
    return this.rows(
      `SELECT account,task,bench,sum(cost) cost,count(*) calls,sum(tokens) tokens,
      sum(status!='ok' AND status!='running') failures,avg(ms) ms,sum(status='running') active
      FROM attempts WHERE at>=? OR status='running' GROUP BY account,task,bench`,
      this.month(),
    )
  }
  grade(a, m, task) {
    const known = reference(a)
    if (m.model === known?.model && m.effort === known.effort)
      return { tier: 'frontier', source: 'baseline' }
    const row = this.get('SELECT * FROM grades WHERE id=?', keyFor(a, m, task))
    return row ? { tier: row.tier, at: row.at, evidence: JSON.parse(row.evidence) } : null
  }
  // Without a commissioned pack no model can earn a grade, so the owner's choice of models decides.
  tested() {
    const digest = this.get('SELECT digest FROM pack WHERE id=1')?.digest
    return !!digest && !digest.endsWith(':uncommissioned')
  }
  plan({ task, input = 4096, output = 4096, bench = false, exclude = [], only, deadline = 0 }) {
    pick(tasks, task)
    number(input)
    number(output)
    number(deadline)
    check(Array.isArray(exclude) && exclude.length <= 64)
    const { config: c, rev } = this.current(),
      p = c.policies[task],
      usage = this.totals(),
      tested = this.tested()
    const costFor = (filter) => usage.filter(filter).reduce((sum, r) => sum + r.cost, 0)
    const result = []
    c.accounts.forEach((a, order) => {
      const active = usage.filter((r) => r.account === a.id).reduce((s, r) => s + r.active, 0)
      for (const m of a.models) {
        const id = keyFor(a, m, task)
        if (only && only !== id) continue
        const tier = this.grade(a, m, task)?.tier ?? (tested ? undefined : p.tier)
        const pause = this.get(
          'SELECT reason,until FROM pauses WHERE id IN (?,?) AND until>? ORDER BY until DESC LIMIT 1',
          a.id,
          a.id + '/' + m.model,
          this.now(),
        )
        const ms = this.get(
          "SELECT round(avg(ms)) ms FROM (SELECT ms FROM attempts WHERE account=? AND model=? AND status='ok' ORDER BY at DESC LIMIT 20)",
          a.id,
          m.model,
        ).ms
        // Rates are micro-USD per thousand tokens. Round reservations up.
        const cost = a.kind === 'api' ? Math.ceil((input * m.input + output * m.output) / 1000) : 0
        let reason = ''
        if (!a.enabled || !m.enabled) reason = 'disabled'
        else if (
          this.targets &&
          (!this.targets.has(a.endpoint) || endpointPin(this.targets.get(a.endpoint)) !== a.pin)
        )
          reason = 'endpoint'
        else if (p.allow.length && !p.allow.includes(a.id)) reason = 'restricted'
        else if (!m.image || !m[required(task)] || (task === 'engineer' && !lent(a, task)))
          reason = 'capability'
        else if (input + output > m.context) reason = 'context'
        else if (pause) reason = pause.reason
        else if (exclude.includes(a.id)) reason = 'previous failure'
        else if (active >= a.slots) reason = 'busy'
        else if (!bench && !tier) reason = 'unqualified'
        else if (!bench && tiers.indexOf(tier) < tiers.indexOf(p.tier)) reason = 'tier'
        else if (efforts.indexOf(m.effort) < efforts.indexOf(p.minimum)) reason = 'effort'
        else if (deadline && ms > deadline) reason = 'deadline'
        else if (bench && usage.filter((r) => r.bench).reduce((s, r) => s + r.calls, 0) >= c.benchCalls)
          reason = 'benchmark allowance'
        else if (a.kind === 'api' && (!m.input || !m.output)) reason = 'unpriced'
        else if (
          a.kind === 'api' &&
          (cost + costFor(() => true) > c.limit ||
            cost + costFor((r) => r.account === a.id) > a.limit ||
            cost + costFor((r) => r.task === task) > p.limit ||
            (bench && cost + costFor((r) => r.bench) > c.benchLimit))
        )
          reason = 'budget'
        result.push({
          account: a.id,
          lent: !bench && lent(a, task),
          label: a.label,
          kind: a.kind,
          provider: a.provider,
          model: m.model,
          effort: m.effort,
          tier,
          order,
          cost,
          ms,
          reason,
          until: pause?.until,
          id,
        })
      }
    })
    return { rev, mode: c.mode, candidates: rank(result, p) }
  }
  reserve(req) {
    return this.atomic(() => {
      const plan = this.plan(req)
      const route = plan.candidates.find((r) => !r.reason)
      if (!req.bench)
        this.run(
          'INSERT OR REPLACE INTO availability VALUES(?,?,?)',
          req.task,
          route ? 'ready' : 'waiting',
          this.now(),
        )
      if (!route) return { wait: true, reasons: [...new Set(plan.candidates.map((c) => c.reason))] }
      const id = randomUUID()
      if (req.holder) {
        // One job per holder. A lease its holder never returned ends here.
        const holder = identifier(req.holder)
        this.run(
          "UPDATE attempts SET status='interrupted',ms=?-at WHERE status='running' AND id=(SELECT lease FROM holders WHERE id=?)",
          this.now(),
          holder,
        )
        this.run('INSERT OR REPLACE INTO holders VALUES(?,?)', holder, id)
      }
      this.run(
        'INSERT INTO attempts VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',
        id,
        this.now(),
        plan.rev,
        req.task,
        route.account,
        route.model,
        route.effort,
        Number(!!req.bench),
        route.cost,
        null,
        'running',
        null,
        route.id,
      )
      return { ...route, lease: id, native: route.lent }
    })
  }
  lookup(lease) {
    const row = this.get('SELECT * FROM attempts WHERE id=? AND status=?', identifier(lease), 'running')
    check(row)
    const a = this.current(row.rev).config.accounts.find((x) => x.id === row.account)
    const m = a.models.find((x) => x.model === row.model && x.effort === row.effort)
    return { row, a, m }
  }
  finish(lease, status, usage = {}, retry = 0) {
    return this.atomic(() => {
      pick(['ok', 'limit', 'auth', 'transient', 'invalid', 'interrupted'], status)
      const { row, a, m } = this.lookup(lease)
      const measured = Number.isSafeInteger(usage.input) && Number.isSafeInteger(usage.output)
      const tokens = measured ? number(usage.input) + number(usage.output) : null
      const cost =
        measured && a.kind === 'api'
          ? Math.ceil((usage.input * m.input + usage.output * m.output) / 1000)
          : row.cost
      this.run(
        'UPDATE attempts SET status=?,ms=?,tokens=?,cost=? WHERE id=?',
        status,
        this.now() - row.at,
        tokens,
        cost,
        lease,
      )
      const prior = this.get(
        "SELECT status FROM attempts WHERE account=? AND model=? AND id!=? AND task=? AND bench=? AND status!='running' ORDER BY rowid DESC LIMIT 1",
        a.id,
        m.model,
        lease,
        row.task,
        row.bench,
      )
      const twice = status === 'transient' && prior?.status === 'transient'
      if (status === 'auth' || status === 'limit' || twice || status === 'invalid') {
        const delay =
          status === 'auth'
            ? Number.MAX_SAFE_INTEGER
            : this.now() + (status === 'limit' ? number(retry, 691200) || 900 : 300) * 1000
        this.run(
          'INSERT INTO pauses VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET until=excluded.until,reason=excluded.reason WHERE excluded.until>pauses.until',
          status === 'auth' || status === 'limit' ? a.id : a.id + '/' + m.model,
          delay,
          status,
        )
      }
      return { handoff: ['limit', 'auth'].includes(status) || twice }
    })
  }
  state() {
    const state = this.current()
    const audit = this.rows('SELECT * FROM audit ORDER BY rowid DESC LIMIT 40').map((row) => {
      if (row.action !== 'shadow' || row.ref === 'blocked') return row
      const [, id, , , , model, , effort, task] = JSON.parse(row.ref)
      return {
        ...row,
        ref: [task, state.config.accounts.find((a) => a.id === id)?.label ?? id, model, effort].join(' · '),
      }
    })
    return {
      ...state,
      tasks,
      savedLogins: state.config.accounts
        .filter(
          (a) =>
            a.kind === 'subscription' &&
            this.get('SELECT 1 FROM vault WHERE id=?', a.id) &&
            !this.get("SELECT 1 FROM pauses WHERE id=? AND reason='auth'", a.id),
        )
        .map((a) => a.id),
      usage: this.totals(),
      now: this.now(),
      availability: this.rows('SELECT * FROM availability'),
      grades: state.config.accounts.flatMap((a) =>
        a.models.flatMap((m) =>
          tasks.map((task) => ({
            account: a.id,
            model: m.model,
            effort: m.effort,
            task,
            ...this.grade(a, m, task),
          })),
        ),
      ),
      history: this.rows('SELECT id,at,actor,action FROM revisions ORDER BY id DESC LIMIT 40'),
      pauses: this.rows('SELECT * FROM pauses WHERE until>?', this.now()),
      audit,
      attempts: this.rows(
        "SELECT id,at,task,account,model,effort,bench,cost,tokens,status,ms FROM attempts WHERE status='running' OR rowid IN (SELECT rowid FROM attempts ORDER BY rowid DESC LIMIT 80) ORDER BY rowid DESC",
      ),
    }
  }
}
