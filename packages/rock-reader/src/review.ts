import type { Correction, Decision, Detail, Seal, Version } from './contracts.js'

export function fields({name, grade, note, state}: Version): Correction {
  return {name, grade, note, state}
}

export function unchanged(edit: Version, proposal: Correction) {
  return edit.name === proposal.name && edit.grade === proposal.grade &&
    edit.note === proposal.note && edit.state === proposal.state
}

// The digest is computed over the exact bytes supplied by the bridge. The
// preview is just a reading aid and is never the source of a decision.
export async function verifyPayload(seal: Seal) {
  const bytes = new TextEncoder().encode(seal.payload)
  const digest = new Uint8Array(await crypto.subtle.digest('SHA-256', bytes))
  return seal.payload.length > 0 &&
    Array.from(digest, n => n.toString(16).padStart(2, '0')).join('') === seal.sha256
}

export function preview(payload: string) {
  const lines: {field: string; value: string}[] = []
  function visit(value: unknown, path: string, depth: number) {
    if (depth > 20 || lines.length >= 500) return
    if (value !== null && typeof value === 'object') {
      for (const [key, child] of Object.entries(value)) {
        if (lines.length >= 500) break
        visit(child, Array.isArray(value) ? path + '[' + key + ']' : [path, key].filter(Boolean).join(' › '), depth + 1)
      }
    } else {
      lines.push({field: path, value: typeof value === 'string' ? value : String(value)})
    }
  }
  try { visit(JSON.parse(payload), '', 0) } catch { return [] }
  return lines
}

export function decision(item: Detail, review: boolean, verified: boolean, confirmed: boolean): Decision | null {
  const seal = item.seal
  if (!review || !verified || !confirmed || !seal || seal.receipt || seal.blockers.length ||
      (seal.approved && !seal.live)) return null
  return {id: item.id, revision: seal.revision, sha256: seal.sha256}
}
