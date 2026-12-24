export type Stage = 'sources' | 'reconstruction' | 'drafts' | 'reconciliation' | 'publication' | 'history'

// GET /ingest/v1/items?stage=...&q=...&offset=0&limit=30
export interface Item {
  id: string
  title: string
  subtitle: string
  status: string
}
export interface Page { items: Item[]; total: number; intakeUrl?: string }

export interface Correction {
  name: string
  grade: string
  note: string
  state: 'open' | 'aside' | 'checked'
}
export interface Version extends Correction { revision: number; at: string; actor: string }
export interface Seal {
  payload: string // exact UTF-8 string to review, never reserialized
  sha256: string
  revision: number
  queued?: boolean
  approved: boolean
  live: boolean
  blockers: string[]
  receipt?: string
}

// GET /ingest/v1/item?stage=...&id=...
export interface Detail extends Item {
  lookup?: {name:string; kind:string; sectors:string[]; grades:string[]}
  sourceImage?: string
  facts: {label: string; value: string}[]
  citations: {source: string; location: string; text: string}[]
  links: {stage: Stage; id: string; title: string}[]
  edit?: Version
  history?: Version[]
  seal?: Seal
}
// POST /ingest/v1/correct returns Detail
export interface Save extends Correction {id: string; revision: number}
// POST /ingest/v1/approve and /ingest/v1/publish return Detail
export interface Decision {id: string; revision: number; sha256: string}
