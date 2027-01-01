import { readFileSync } from 'node:fs'
import { check, identifier, kinds, pick, efforts, endpointPin } from './router.mjs'
const registry = JSON.parse(
  readFileSync(new URL('../../packages/core/src/providerRegistry.json', import.meta.url)),
)
export function endpoints(extra = []) {
  const targets = new Map()
  for (const [provider, p] of Object.entries(registry.providers)) {
    if (p.endpoint) targets.set(provider, { provider, kind: 'api', url: p.endpoint, protocol: p.protocol })
  }
  targets.set('openrouter', {
    provider: 'openrouter',
    kind: 'api',
    url: 'https://openrouter.ai/api/v1',
    protocol: 'chat',
  })
  for (const provider of ['openai', 'anthropic'])
    targets.set(provider + '-login', { provider, kind: 'subscription', protocol: 'client' })
  for (const t of extra) {
    identifier(t.id)
    identifier(t.provider)
    pick(kinds, t.kind)
    check(!targets.has(t.id) && t.id !== 'native')
    const u = new URL(t.url)
    check(
      !u.password &&
        !u.username &&
        !u.hash &&
        !u.search &&
        (u.protocol === 'https:' || (u.protocol === 'http:' && t.kind === 'local')),
    )
    pick(['responses', 'anthropic', 'google', 'chat', 'cohere', 'ollama', 'bridge'], t.protocol)
    check((t.kind === 'subscription') === (t.protocol === 'bridge'))
    targets.set(t.id, t)
  }
  return targets
}
function headers(t, key) {
  const h = { 'content-type': 'application/json' }
  if (t.protocol === 'anthropic') return { ...h, 'x-api-key': key, 'anthropic-version': '2023-06-01' }
  if (t.protocol === 'google') return { ...h, 'x-goog-api-key': key }
  return key ? { ...h, Authorization: 'Bearer ' + key } : h
}
export class Failure extends Error {
  constructor(status, retry = 0) {
    super(status)
    this.status = status
    this.retry = retry
  }
}
export async function exchange(t, key, path, body, fetcher = fetch) {
  const r = await fetcher(t.url.replace(/\/$/, '') + path, {
    method: body ? 'POST' : 'GET',
    headers: headers(t, key),
    body: body && JSON.stringify(body),
    redirect: 'error',
    signal: AbortSignal.timeout(body ? 240000 : 15000),
  })
  if (!r.ok) {
    await r.body?.cancel()
    const seconds = Number(r.headers.get('retry-after'))
    throw new Failure(
      [401, 403].includes(r.status)
        ? 'auth'
        : r.status === 429
          ? 'limit'
          : r.status >= 500
            ? 'transient'
            : 'invalid',
      Number.isSafeInteger(seconds) && seconds > 0 ? Math.min(seconds, 691200) : 0,
    )
  }
  const chunks = []
  let bytes = 0
  for await (const chunk of r.body) {
    bytes += chunk.length
    if (bytes > 4 * 1024 * 1024) throw new Failure('invalid')
    chunks.push(chunk)
  }
  return JSON.parse(Buffer.concat(chunks).toString())
}
const mime = (x) => (x.startsWith('iVBOR') ? 'image/png' : x.startsWith('UklG') ? 'image/webp' : 'image/jpeg')
export function wire(t, m, { prompt, images, output }) {
  const { model, effort } = m
  const urls = images.map((x) => 'data:' + mime(x) + ';base64,' + x)
  if (t.protocol === 'responses')
    return [
      '/responses',
      {
        model,
        store: false,
        max_output_tokens: output,
        reasoning: { effort },
        input: [
          {
            role: 'user',
            content: [
              { type: 'input_text', text: prompt },
              ...urls.map((image_url) => ({ type: 'input_image', image_url })),
            ],
          },
        ],
      },
    ]
  if (t.protocol === 'anthropic')
    return [
      '/messages',
      {
        model,
        max_tokens: output,
        thinking: { type: 'adaptive' },
        output_config: { effort },
        messages: [
          {
            role: 'user',
            content: [
              { type: 'text', text: prompt },
              ...images.map((data) => ({
                type: 'image',
                source: { type: 'base64', media_type: mime(data), data },
              })),
            ],
          },
        ],
      },
    ]
  if (t.protocol === 'google')
    return [
      '/models/' + encodeURIComponent(model) + ':generateContent',
      {
        generationConfig: {
          maxOutputTokens: output,
          thinkingConfig: { thinkingLevel: effort.toUpperCase() },
          responseMimeType: 'application/json',
        },
        contents: [
          {
            role: 'user',
            parts: [
              { text: prompt },
              ...images.map((data) => ({ inlineData: { mimeType: mime(data), data } })),
            ],
          },
        ],
      },
    ]
  if (t.protocol === 'ollama')
    return [
      '/api/chat',
      {
        model,
        stream: false,
        format: 'json',
        think: effort,
        options: { num_predict: output },
        messages: [{ role: 'user', content: prompt, images }],
      },
    ]
  const messages = [
    {
      role: 'user',
      content: [
        { type: 'text', text: prompt },
        ...urls.map((url) => ({ type: 'image_url', image_url: { url } })),
      ],
    },
  ]
  return [
    t.protocol === 'cohere' ? '/v2/chat' : '/chat/completions',
    {
      model,
      messages,
      max_tokens: output,
      ...(t.provider === 'openrouter'
        ? { reasoning: { effort } }
        : t.protocol === 'cohere'
          ? {}
          : { reasoning_effort: effort }),
    },
  ]
}
export function normalize(data) {
  const u = data.usage?.tokens ?? data.usage ?? data.usageMetadata ?? {}
  const input = u.input_tokens ?? u.prompt_tokens ?? u.promptTokenCount ?? data.prompt_eval_count
  const output =
    u.output_tokens ??
    u.completion_tokens ??
    (u.totalTokenCount != null ? u.totalTokenCount - input : data.eval_count)
  const text =
    data.output_text ??
    data.output?.find((x) => x.type === 'message')?.content?.find((c) => c.type === 'output_text')?.text ??
    data.choices?.[0]?.message?.content ??
    data.content?.find((x) => x.type === 'text')?.text ??
    data.candidates?.[0]?.content?.parts?.find((x) => x.text && !x.thought)?.text ??
    data.message?.content?.[0]?.text ??
    data.message?.content
  if (typeof text !== 'string' || !text.trim()) throw new Failure('invalid')
  return { text, usage: { input, output } }
}
export function catalog(provider, data) {
  const rows = data.data ?? data.models ?? []
  const models = []
  for (const x of rows.slice(0, 512)) {
    const model = (x.id ?? x.name ?? '').replace(/^models\//, '')
    try {
      identifier(model)
    } catch {
      continue
    }
    const profile = registry.profiles.find(
      (p) => p.provider === provider && new RegExp(p.pattern).test(model),
    )
    const options = profile?.controls?.api?.find((c) => /effort/.test(c.key))?.options
    const levels = options ? efforts.filter((e) => options.includes(e)) : efforts
    const image = x.architecture?.input_modalities?.includes('image') ?? profile?.vision ?? true
    const price = (n) => (Number.isFinite(Number(n)) ? Math.ceil(Number(n) * 1e9) : 0)
    models.push({
      model,
      revision: String(x.digest ?? x.version ?? x.created ?? x.revision ?? model),
      image,
      agent: image,
      context: x.context_length ?? x.inputTokenLimit ?? 128000,
      input: price(x.pricing?.prompt),
      output: price(x.pricing?.completion),
      levels,
    })
  }
  return models
}
export function providers(router, targets, clients, fetcher = fetch) {
  async function run(a, op, body = {}) {
    const t = targets.get(a.endpoint)
    check(t && t.provider === a.provider && t.kind === a.kind && endpointPin(t) === a.pin)
    const key = router.secret(a.id)
    if (t.protocol === 'client') return clients(a, op, body)
    if (t.protocol === 'bridge')
      return exchange(
        t,
        readFileSync(t.tokenFile, 'utf8').trim(),
        '/v1/' + op,
        { account: a.id, ...body },
        fetcher,
      )
    if (op === 'models')
      return {
        models: catalog(
          a.provider,
          await exchange(
            t,
            key,
            t.protocol === 'ollama' ? '/api/tags' : t.protocol === 'cohere' ? '/v1/models' : '/models',
            null,
            fetcher,
          ),
        ),
      }
    check(op === 'complete')
    const [path, payload] = wire(t, body.model, body)
    return normalize(await exchange(t, key, path, payload, fetcher))
  }
  return run
}
