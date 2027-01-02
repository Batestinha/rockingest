// CLI homes and raw output exist only on the private tmpfs. Never run model tools here.
import { spawn } from 'node:child_process'
import { mkdtempSync, mkdirSync, readFileSync, writeFileSync, rmSync, existsSync } from 'node:fs'
import { check, efforts, number, reference } from './router.mjs'
import { Failure } from './providers.mjs'
const claudeHosts = ['claude.com', 'claude.ai', 'console.anthropic.com', 'platform.claude.com']

export function loginPrompt(output, codex) {
  // OSC 8 prints the target, a BEL or ST terminator, then the visible label.
  // Never join the target to the label or include terminal escapes in a URL.
  const text = output.replace(/\x1b\[[0-?]*[ -/]*[@-~]/g, '')
  const code = codex ? text.match(/\b[A-Z0-9]{4}-[A-Z0-9]{4,6}\b/)?.[0] : undefined
  for (const match of text.matchAll(/https:\/\/[^\s<>"\x00-\x1f\x7f]+(?=[\s<>"\x00-\x1f\x7f])/g)) {
    try {
      const url = new URL(match[0])
      const allowed = codex ? url.hostname === 'auth.openai.com' : claudeHosts.includes(url.hostname)
      if (allowed && !url.username && !url.password && !url.port)
        return { url: url.href, code, needsCode: !codex }
    } catch {}
  }
}
// Image input needs stream-json, and the CLI accepts stream-json input only together with
// stream-json output, which print mode allows only with --verbose.
export function claudeArguments(model, effort, input = 'stream-json') {
  return [
    'claude',
    '-p',
    '--tools',
    '',
    '--strict-mcp-config',
    '--no-session-persistence',
    '--model',
    model,
    '--effort',
    effort,
    '--input-format',
    input,
    '--output-format',
    'stream-json',
    '--verbose',
  ]
}
// One JSON event per line. The last result event carries the answer or the refusal.
// Other events list commands and tools by name, so they never decide the failure kind.
export function claudeReply(code, stdout, stderr) {
  let result,
    reset = 0
  for (const line of stdout.split('\n')) {
    if (!line.startsWith('{')) continue
    try {
      const event = JSON.parse(line)
      if (event?.type === 'result') result = event
      const limit = event?.type === 'rate_limit_event' && event.rate_limit_info
      if (limit?.status === 'rejected' && Number.isSafeInteger(limit.resetsAt)) reset = limit.resetsAt
    } catch {}
  }
  if (!result) throw failure(stderr)
  if (result.is_error || code !== 0 || typeof result.result !== 'string')
    throw failure(String(result.result) + ' ' + (result.api_error_status ?? ''), reset)
  const u = result.usage ?? {}
  const input = [u.input_tokens, u.cache_read_input_tokens, u.cache_creation_input_tokens]
  return {
    text: result.result,
    usage: {
      input: Number.isSafeInteger(u.input_tokens)
        ? input.reduce((sum, n) => sum + (Number.isSafeInteger(n) ? n : 0), 0)
        : undefined,
      output: u.output_tokens,
    },
  }
}
function prepare(provider) {
  const home = mkdtempSync('/tmp/rs-')
  const codex = provider === 'openai'
  const dir = home + (codex ? '/.codex' : '/.claude')
  mkdirSync(dir, { mode: 0o700 })
  const file = dir + (codex ? '/auth.json' : '/.credentials.json')
  const env = {
    PATH: process.env.PATH,
    HOME: home,
    TMPDIR: home,
    TERM: 'xterm',
    DISABLE_AUTOUPDATER: '1',
    CODEX_HOME: home + '/.codex',
  }
  return { home, codex, file, env, clean: () => rmSync(home, { force: true, recursive: true }) }
}
function valid(s) {
  try {
    const value = JSON.parse(readFileSync(s.file))
    if (
      s.codex
        ? value.auth_mode === 'chatgpt' && value.tokens?.refresh_token
        : value.claudeAiOauth?.refreshToken
    )
      return JSON.stringify(value)
  } catch {}
}
function failure(message, reset = 0) {
  const status = /rate.?limit|usage.?limit|quota|429|(hit|reached) your/i.test(message)
    ? 'limit'
    : /sign in|login|401|403/i.test(message)
      ? 'auth'
      : 'transient'
  const seconds = Math.ceil(reset - Date.now() / 1000)
  return new Failure(status, status === 'limit' && seconds > 0 ? Math.min(seconds, 691200) : 0)
}
// The part of a sign-in a job may hold: it works until it expires and cannot renew itself.
export function passFor(secret, now) {
  const value = JSON.parse(secret)
  if (value.claudeAiOauth) {
    const { accessToken, expiresAt, scopes, subscriptionType, rateLimitTier } = value.claudeAiOauth
    return { claudeAiOauth: { accessToken, expiresAt, scopes, subscriptionType, rateLimitTier } }
  }
  return {
    auth_mode: 'chatgpt',
    OPENAI_API_KEY: null,
    tokens: { ...value.tokens, refresh_token: '' },
    last_refresh: new Date(now).toISOString(),
  }
}
const token = (secret) => {
  const value = JSON.parse(secret)
  return value.claudeAiOauth?.accessToken ?? value.tokens.access_token
}
export function expiry(secret) {
  try {
    const value = JSON.parse(secret)
    if (value.claudeAiOauth) return number(value.claudeAiOauth.expiresAt, Number.MAX_SAFE_INTEGER)
    const token = value.tokens.access_token
    return JSON.parse(Buffer.from(token.split('.')[1], 'base64url')).exp * 1000
  } catch {
    return 0
  }
}
// Codex passes last days, Claude passes about eight hours. Renew before a long turn would outlast one.
const margin = { openai: 86400000, anthropic: 3 * 3600000 }
export function clients(router, run = spawn) {
  const logins = new Map(),
    renewals = new Map(),
    renewed = new Map()
  // Only this process renews a sign-in. The vendor's own client does it when the login looks old.
  function renew(a) {
    if (renewals.has(a.id)) return renewals.get(a.id)
    const work = (async () => {
      const s = prepare(a.provider)
      const before = router.secret(a.id)
      try {
        const old = JSON.parse(before)
        if (s.codex) old.last_refresh = '2020-01-01T00:00:00Z'
        else old.claudeAiOauth.expiresAt = 1
        writeFileSync(s.file, JSON.stringify(old), { mode: 0o600 })
        const args = s.codex
          ? ['codex', 'exec', '--ephemeral', '--ignore-user-config', '--skip-git-repo-check', '-s', 'read-only', '-']
          : claudeArguments('claude-haiku-5-5', 'low', 'text')
        const text = await new Promise((resolve) => {
          const child = run(args[0], args.slice(1), { env: s.env, cwd: s.home, timeout: 120000 })
          let out = ''
          const add = (x) => (out = (out + x).slice(-4096))
          child.stdout.on('data', add)
          child.stderr.on('data', add)
          child.stdin.on('error', () => {})
          child.once('error', () => resolve(''))
          child.once('close', () => resolve(out))
          child.stdin.end('Reply with OK.')
        })
        // A job limit does not matter here. Only a new token proves the renewal.
        const changed = valid(s)
        if (!changed || token(changed) === token(before))
          throw /sign in|log in|login|401|403|refresh token/i.test(text) ? new Failure('auth') : new Failure('transient')
        // A sign-in completed meanwhile is newer than this renewal.
        if (router.secret(a.id) === before) router.seal(a.id, changed)
        renewed.set(a.id, router.now())
      } finally {
        s.clean()
      }
    })().finally(() => renewals.delete(a.id))
    renewals.set(a.id, work)
    return work
  }
  async function pass(a) {
    if (expiry(router.secret(a.id)) < router.now() + margin[a.provider]) await renew(a)
    return passFor(router.secret(a.id), router.now())
  }
  function start(a) {
    const previous = logins.get(a.id)
    if (previous?.status.state === 'pending') return previous.status
    const s = prepare(a.provider)
    const child = spawn(
      'script',
      ['-qfec', s.codex ? 'codex login --device-auth' : 'claude auth login', '/dev/null'],
      { env: s.env, cwd: s.home },
    )
    const login = { child, status: { state: 'pending' } }
    logins.set(a.id, login)
    let buffer = '',
      ended = false
    const read = (data) => {
      if (ended) return
      buffer = (buffer + data).slice(-16384)
      const prompt = loginPrompt(buffer, s.codex)
      if (prompt && (!s.codex || prompt.code)) Object.assign(login.status, prompt)
    }
    const finish = () => {
      if (ended) return
      ended = true
      clearInterval(poll)
      clearTimeout(timeout)
      const content = valid(s)
      if (content) {
        router.atomic(() => {
          router.seal(a.id, content)
          router.run("DELETE FROM pauses WHERE id=? AND reason='auth'", a.id)
          router.run("DELETE FROM grades WHERE json_extract(id,'$[1]')=?", a.id)
        })
      }
      login.status = { state: content ? 'connected' : 'failed' }
      child.kill()
      s.clean()
    }
    const poll = setInterval(() => {
      if (valid(s)) finish()
    }, 750)
    const timeout = setTimeout(finish, 300000)
    child.stdout.on('data', read)
    child.stderr.on('data', read)
    child.stdin.on('error', () => {})
    child.on('error', finish)
    child.on('close', finish)
    return login.status
  }
  return async (a, op, body) => {
    if (op === 'login') return start(a)
    if (op === 'code' || op === 'status') {
      const login = logins.get(a.id)
      if (op === 'code') {
        check(login?.status.needsCode && typeof body.code === 'string' && /^[!-~]{1,2048}$/.test(body.code))
        login.child.stdin.write(body.code + '\n')
      }
      return login?.status ?? { state: router.secret(a.id) ? 'connected' : 'disconnected' }
    }
    if (!router.secret(a.id)) throw new Failure('auth')
    if (op === 'models') {
      const models =
        a.provider === 'openai'
          ? ['gpt-6.2-sol', 'gpt-6.2-astra', 'gpt-6-luna']
          : ['claude-opus-5-6', 'claude-fable-5-2', 'claude-sonnet-5-6', 'claude-haiku-5-5']
      return {
        models: models.map((model) => ({
          model,
          revision: model,
          levels: efforts,
          image: true,
          agent: true,
          context: model === reference(a).model ? reference(a).context : a.provider === 'openai' ? 400000 : 200000,
          input: 0,
          output: 0,
        })),
      }
    }
    if (op === 'pass') {
      return pass(a)
    }
    if (op === 'renew') {
      if ((renewed.get(a.id) ?? 0) < body.since) await renew(a)
      return { ok: true }
    }
    check(op === 'complete')
    const login = await pass(a)
    const s = prepare(a.provider)
    try {
      writeFileSync(s.file, JSON.stringify(login), { mode: 0o600 })
      const { model, effort } = body.model
      const args = s.codex
        ? [
            'codex',
            ...['shell_tool', 'plugins', 'computer_use', 'multi_agent', 'image_generation'].flatMap((x) => [
              '--disable',
              x,
            ]),
            'exec',
            '--ephemeral',
            '--ignore-user-config',
            '--skip-git-repo-check',
            '-c',
            'web_search="disabled"',
            '-m',
            model,
            '-c',
            'model_reasoning_effort="' + effort + '"',
            '--output-last-message',
            s.home + '/reply',
          ]
        : claudeArguments(model, effort)
      if (s.codex)
        body.images.forEach((image, i) => {
          const file = s.home + '/image-' + i + (image.startsWith('iVBOR') ? '.png' : '.jpg')
          writeFileSync(file, Buffer.from(image, 'base64'))
          args.push('-i', file)
        })
      const input = s.codex
        ? body.prompt
        : JSON.stringify({
            type: 'user',
            message: {
              role: 'user',
              content: [
                { type: 'text', text: body.prompt },
                ...body.images.map((data) => ({
                  type: 'image',
                  source: {
                    type: 'base64',
                    media_type: data.startsWith('iVBOR')
                      ? 'image/png'
                      : data.startsWith('UklG')
                        ? 'image/webp'
                        : 'image/jpeg',
                    data,
                  },
                })),
              ],
            },
          }) + '\n'
      const done = await new Promise((resolve, reject) => {
        const child = run(args[0], args.slice(1), { env: s.env, cwd: s.home, timeout: 240000 })
        let stdout = '',
          err = ''
        child.stdout.on('data', (x) => {
          stdout += x
          if (stdout.length > 4000000) child.kill()
        })
        child.stderr.on('data', (x) => {
          err = (err + x).slice(-4096)
        })
        child.once('error', () => reject(new Failure('transient')))
        child.stdin.on('error', () => {})
        child.stdin.end(input)
        child.once('close', (code) =>
          code === 0 || !s.codex ? resolve({ code, stdout, err }) : reject(failure(err + stdout)),
        )
      })
      if (!s.codex) return claudeReply(done.code, done.stdout, done.err)
      if (existsSync(s.home + '/reply')) return { text: readFileSync(s.home + '/reply', 'utf8') }
      throw new Failure('invalid')
    } finally {
      s.clean()
    }
  }
}
