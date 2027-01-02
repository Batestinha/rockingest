import { readFileSync } from 'node:fs'
import { createHash } from 'node:crypto'
import { isDeepStrictEqual } from 'node:util'
import { tiers, tasks, keyFor, version, check } from './router.mjs'

// A reviewed pack is data. Its answers and tolerances never enter the prompt.
export function readPack(file, expected) {
  if (!file) return null
  const raw = readFileSync(file)
  check(raw.length < 32000000 && createHash('sha256').update(raw).digest('hex') === expected)
  const pack = JSON.parse(raw)
  check(pack.version === version)
  for (const task of tasks) {
    const cases = pack[task]
    check(
      Array.isArray(cases) && cases.length <= 120 && new Set(cases.map((c) => c.id)).size === cases.length,
    )
    for (const tier of tiers) check(cases.some((c) => c.tier === tier && c.critical))
    for (const c of cases)
      check(
        typeof c.prompt === 'string' &&
          Array.isArray(c.images) &&
          c.images.length > 0 &&
          !!c.answer &&
          typeof c.id === 'string' &&
          tiers.includes(c.tier),
      )
  }
  return pack
}
export function assess(c, answer) {
  if (!answer || typeof answer !== 'object') return false
  if (!c.tolerance) return isDeepStrictEqual(c.answer, answer)
  const { points, ...rest } = answer,
    { points: expected, ...other } = c.answer
  return (
    isDeepStrictEqual(rest, other) &&
    Array.isArray(points) &&
    points.length === expected.length &&
    points.every(
      (pair, i) =>
        Array.isArray(pair) &&
        pair.length === 2 &&
        pair.every(Number.isFinite) &&
        Math.hypot(pair[0] - expected[i][0], pair[1] - expected[i][1]) <= c.tolerance,
    )
  )
}
export function grade(results) {
  let earned = null
  for (const level of tiers) {
    const rows = results.filter((r) => r.tier === level)
    if (
      !rows.length ||
      rows.some((r) => r.critical && !r.pass) ||
      rows.filter((r) => r.pass).length / rows.length < 0.9
    )
      break
    earned = level
  }
  return earned
}
export function admitted(pressure, throttle, now = Date.now(), ioByService = {}) {
  const fresh = (r) => now - Date.parse(r.observedAt) >= 0 && now - Date.parse(r.observedAt) < 90000
  return (
    fresh(pressure) &&
    fresh(throttle) &&
    pressure.ioFullAvg10 < 5 &&
    pressure.consecutiveIoSamples === 0 &&
    pressure.emergencyMode === false &&
    pressure.availableMiB > 2700 &&
    pressure.containerEngine?.stalled === false &&
    !pressure.stoppedLightWork &&
    throttle.starving === false &&
    throttle.throttled === false &&
    ['rockingest', 'rockdb', 'rockexplorer', 'platform', 'rockdev'].every((name) => {
      const io = ioByService[name]
      return Number.isFinite(io) && io < 5
    })
  )
}
export async function benchmark(router, pack, execute) {
  if (
    !pack ||
    !router.current().config.benchCalls ||
    router.get("SELECT 1 FROM attempts WHERE status='running' AND bench=1 LIMIT 1")
  )
    return
  const { config, rev: revision } = router.current()
  for (const a of config.accounts) {
    if (!a.enabled) continue
    const active = router.get("SELECT count(*) n FROM attempts WHERE account=? AND status='running'", a.id).n
    if (active) continue
    for (const m of a.models)
      for (const task of tasks) {
        const id = keyFor(a, m, task)
        const current = router.grade(a, m, task)
        if (current?.source === 'baseline' || current?.evidence?.complete) continue
        const results = current?.evidence?.results ?? []
        const c = pack[task][results.length]
        if (!c) continue
        const request = { task, only: id, bench: true, prompt: c.prompt, images: c.images, output: 2048 }
        const result = await execute(request)
        if (result.wait) continue
        if (result.error && result.error !== 'invalid') return
        if (router.current().rev !== revision) return
        results.push({ id: c.id, tier: c.tier, critical: c.critical, pass: assess(c, result.answer) })
        const complete = results.length === pack[task].length
        router.run(
          'INSERT OR REPLACE INTO grades VALUES(?,?,?,?)',
          id,
          router.now(),
          complete ? grade(results) : null,
          JSON.stringify({ results, complete }),
        )
        return
      }
  }
}
