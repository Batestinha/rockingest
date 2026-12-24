import {GuideIndex} from './GuideIndex.js'
import {useEffect, useMemo, useState} from 'react'
import {AdwaitaPreferencesGroup as Group, AdwaitaBanner, AdwaitaStatusPage, Button, Input, TextArea} from '@topomare/ui'
import {ArrowLeft, BookOpen, Check, ChevronLeft, ChevronRight, CircleAlert, Files, GitCompare, History, Lock, NotebookPen, Search, Send, ShieldCheck} from 'lucide-react'
import type {Context} from '@rock/contract'
import type {Correction, Detail, Page, Save, Seal, Stage, Version} from './contracts.js'
import {decision, fields, preview, unchanged, verifyPayload} from './review.js'
import {Catalog} from './catalog.js'
import './reader.css'

function PrivateLink({href, label}:{href?:string; label:string}) {
  if (!href || !/^https:\/\/[a-z0-9.-]+\.ts\.net:9443\/(?:intake|inbox\/[a-z0-9_-]+\/[0-9]+)$/.test(href)) return null
  return <a href={href} target="_blank" rel="noopener noreferrer">{label} ↗</a>
}

const stages = [
  ['sources', 'Sources', 'Fontes', Files],
  ['reconstruction', 'Reconstruction', 'Reconstrução', BookOpen],
  ['drafts', 'Drafts', 'Rascunhos', NotebookPen],
  ['reconciliation', 'Reconciliation', 'Conciliação', GitCompare],
  ['publication', 'Publication', 'Publicação', Send],
  ['history', 'History', 'Histórico', History],
] as const
const limit = 30
const base = '/ingest/v1/'
const post = (body: Save | ReturnType<typeof decision>): RequestInit => ({
  method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)
})

function useRead<T>(ctx: Context, url: string) {
  const {request, development, access} = ctx
  const allowed = development && access.development && access.ingest?.view
  const [data, set] = useState<{value?: T; failed?: boolean}>({})
  const [attempt, retry] = useState(0)
  useEffect(() => {
    if (!allowed || data.value) return
    const controller = new AbortController()
    const {signal} = controller
    set({})
    void request<T>(base + url, {signal, cache: 'no-store'}).then(
      value => { if (!signal.aborted) set({value}) },
      () => { if (!signal.aborted) set({failed: true}) }
    )
    return () => controller.abort()
  }, [url, allowed, request, attempt, data.value])
  return {...data, retry: () => retry(n => n + 1), set}
}

function Waiting({t, failed, retry}: Pick<Context,'t'> & {failed?: boolean | undefined; retry: () => void}) {
  return failed ? <AdwaitaStatusPage icon={<CircleAlert/>}
    title={t('Private records unavailable', 'Registos privados indisponíveis')}
    action={<Button onClick={retry}>{t('Try again', 'Tentar novamente')}</Button>}/>
    : <p role="status">{t('Loading…','A carregar…')}</p>
}

function Index({ctx, stage}: {ctx: Context; stage: Stage}) {
  const {t, params, navigate, lang} = ctx
  const filter = params.get('filter') ?? ''
  const [q, setQ] = useState(filter)
  const offset = Math.max(0, Number.parseInt(params.get('offset') ?? '', 10) || 0)
  const {value, failed, retry} = useRead<Page>(ctx, 'items?' + new URLSearchParams({
    stage, q: filter, offset: String(offset), limit: String(limit)
  }))
  const change = (start: number, text = filter) => navigate('ingest', {stage, item:null, offset:String(start), filter:text || null})
  const search = t('Search', 'Pesquisar')
  return <>
    <div className="rr-actions">
      <Button variant={filter === '@attention' ? 'tonal':'text'} onClick={()=>change(0,'@attention')}>
        {t('Needs review','A rever')}</Button>
      <Button variant={filter === 'Whole guide' ? 'tonal':'text'} onClick={()=>change(0,'Whole guide')}>
        {t('Whole guides','Guias completos')}</Button>
      <Button variant="text" onClick={()=>change(0,'')}>{t('All entries','Todos os registos')}</Button>
      <PrivateLink href={value?.intakeUrl} label={t('Add guide on tailnet','Adicionar guia na rede privada')}/>
    </div>
    <form className="rr-bar" role="search" onSubmit={e => {e.preventDefault(); change(0, q.trim())}}>
      <Input type="search" aria-label={search} placeholder={search} value={q} maxLength={240}
        onChange={e => setQ(e.target.value)}/>
      <Button type="submit" icon={<Search/>} aria-label={search}/>
    </form>
    {!value ? <Waiting t={t} failed={failed} retry={retry}/> : <>
      {!value.items.length ?
        <AdwaitaStatusPage title={filter ? t('No results','Sem resultados') : t('No entries','Sem registos')}
          action={(filter || offset > 0) && <Button onClick={() => change(0, '')}>{t('Show all','Mostrar tudo')}</Button>}/>
        : <Group title={value.total.toLocaleString(lang) + t(' entries',' registos')}>
          {value.items.map(item => <button key={item.id} className="rr-row" onClick={() => navigate('ingest',
            {stage, item:item.id, filter:filter || null, offset:String(offset)})}>
            <span><strong>{item.title}</strong><small>{item.subtitle}</small></span>
            <small>{item.status}</small><ChevronRight size={16}/>
          </button>)}
        </Group>}
      {value.total > limit && <nav className="rr-pager" aria-label={t('Pages','Páginas')}>
        <Button icon={<ChevronLeft/>} aria-label={t('Previous','Anterior')} disabled={!offset}
          onClick={() => change(Math.max(0, offset - limit))}/>
        {offset + 1}–{offset + value.items.length} / {value.total}
        <Button icon={<ChevronRight/>} aria-label={t('Next','Seguinte')} disabled={offset + value.items.length >= value.total}
          onClick={() => change(offset + limit)}/>
      </nav>}
    </>}
  </>
}

interface EditorProps {
  ctx: Context
  data: Detail
  saved: (next: Detail) => void
}

function Proposal({ctx, data, saved, edit, url}: EditorProps & {edit: Version; url: string}) {
  const {t, request, access, lang} = ctx
  const [draft, setDraft] = useState(fields(edit))
  const [status, setStatus] = useState<'idle'|'busy'|'failed'|'stale'|'saved'>('idle')
  const [latest, setLatest] = useState<Detail>()
  const canEdit = access.ingest?.review === true
  const dirty = !unchanged(edit, draft)
  function change(patch: Partial<Correction>) {
    setDraft(old => ({...old, ...patch}))
    if (status !== 'stale') setStatus('idle')
  }
  async function save() {
    if (!canEdit || !dirty || status === 'busy' || status === 'stale' || !ctx.development) return
    setStatus('busy')
    try {
      const result = await request<Detail>(base + 'correct', post({id:data.id, revision:edit.revision, ...draft}))
      if (!result.edit || result.id !== data.id) throw new Error()
      setDraft(fields(result.edit))
      saved(result)
      setStatus('saved')
    } catch (e) {
      if (e && typeof e === 'object' && 'status' in e && e.status === 409) {
        setStatus('stale')
        try { setLatest(await request<Detail>(base + url, {cache:'no-store'})) } catch { setLatest(undefined) }
      } else setStatus('failed')
    }
  }
  const names = {open:t('Open','Em aberto'), aside:t('Set aside','Adiado'), checked:t('Checked','Verificado')}
  const describe = (v: Version) => <div>
    <strong>{names[v.state]} · {t('Revision','Revisão')} {v.revision}</strong>
    <small>{v.actor} {v.at && new Date(v.at).toLocaleString(lang)}</small>
    <p>{[v.name, v.grade].filter(Boolean).join(' · ')}</p>
    <p className="rr-text">{v.note}</p>
  </div>
  return <>
    <Group title={t('Private correction','Correção privada')}
      description={t('Leave fields blank to keep the original reading. Checking a draft keeps it private.',
        'Deixe os campos em branco para manter a leitura original. O rascunho verificado continua privado.')}>
      <form className="rr-pad" data-unsaved={dirty} onSubmit={e => {e.preventDefault(); void save()}}>
        <fieldset disabled={!canEdit || status === 'busy'}>
          <label>{t('Proposed name','Nome proposto')}<Input value={draft.name} onChange={e => change({name:e.target.value})}/></label>
          <label>{t('Proposed grade','Grau proposto')}<Input value={draft.grade} onChange={e => change({grade:e.target.value})}/></label>
          <label>{t('Reviewer note','Nota de revisão')}<TextArea rows={3} value={draft.note} onChange={e => change({note:e.target.value})}/></label>
          <div className="rr-actions" role="group" aria-label={t('Review status','Estado da revisão')}>
            {(['open','aside','checked'] as const).map(state => <Button key={state} variant={draft.state === state ? 'tonal' : 'text'}
              aria-pressed={draft.state === state} onClick={() => change({state})}>{names[state]}</Button>)}
          </div>
        </fieldset>
        {status === 'failed' && <p role="alert">{t('Could not save. Your changes are still here.', 'Não foi possível guardar. As suas alterações continuam aqui.')}</p>}
        {status === 'stale' && <div role="alert">
          <p>{t('A newer revision exists. Compare your changes with the saved version.', 'Existe uma revisão mais recente. Compare as alterações com a versão guardada.')}</p>
          {latest?.edit && describe(latest.edit)}
          {latest?.edit ? <div className="rr-actions">
            <Button onClick={() => {saved(latest); setStatus('idle')}}>{t('Keep my changes for review','Manter as minhas alterações para revisão')}</Button>
            <Button onClick={() => {saved(latest); setDraft(fields(latest.edit!)); setStatus('idle')}}>{t('Use saved version','Usar versão guardada')}</Button>
          </div> : <Button onClick={() => void request<Detail>(base + url, {cache:'no-store'}).then(setLatest, () => setLatest(undefined))}>{t('Load revision','Carregar revisão')}</Button>}
        </div>}
        <div className="rr-actions">
          <small role="status">{status === 'saved' ? t('Saved · ','Guardado · ') : ''}{t('Revision','Revisão')} {edit.revision}</small>
          {canEdit && <Button type="submit" busy={status === 'busy'} disabled={!dirty || status === 'stale'} variant="primary">{t('Save correction','Guardar correção')}</Button>}
        </div>
      </form>
    </Group>
    {!!data.history?.length && <Group title={t('Previous edits','Alterações anteriores')}>
      {data.history.map(version => <details className="rr-pad" key={version.revision}>
        <summary>{t('Revision','Revisão')} {version.revision} · {version.actor}</summary>
        {describe(version)}
        {canEdit && <Button disabled={status === 'busy'} onClick={() => change(fields(version))}>{t('Restore fields','Restaurar campos')}</Button>}
      </details>)}
    </Group>}
  </>
}

function Publication({ctx, data, seal, saved}: EditorProps & {seal: Seal}) {
  const {t, access, request} = ctx
  const [verified, setVerified] = useState<boolean>()
  const [confirmed, setConfirmed] = useState(false)
  const [status, setStatus] = useState<'idle'|'busy'|'failed'>('idle')
  const lines = useMemo(() => preview(seal.payload), [seal.payload])
  useEffect(() => {
    if (!seal.payload) return
    let current = true
    void verifyPayload(seal).then(valid => {if (current) setVerified(valid)}, () => {if (current) setVerified(false)})
    return () => {current = false}
  }, [seal])
  const action = decision(data, access.ingest?.review === true, verified === true, confirmed)
  async function submit() {
    if (!action || status !== 'idle' || !ctx.development) return
    setStatus('busy')
    try {
      const result = await request<Detail>(base + (seal.approved ? 'publish' : 'approve'), post(action))
      if (result.id !== data.id || result.seal?.sha256 !== action.sha256 ||
          !(seal.approved ? result.seal.receipt : result.seal.approved)) throw new Error()
      saved(result)
      setConfirmed(false)
      setStatus('idle')
    } catch { setStatus('failed') }
  }
  if (!seal.payload) return <Group title={t('Publication blocked','Publicação bloqueada')}>
    <div className="rr-pad">
      {seal.blockers.length ? seal.blockers.map((reason,i)=><p key={i}>{reason}</p>) :
        <p>{t('No sealed contribution is available.', 'Não há uma contribuição selada disponível.')}</p>}
      {!seal.live && <small>{t('Live publication is disabled.', 'A publicação está desativada.')}</small>}
      {seal.receipt && <pre>{seal.receipt}</pre>}
    </div>
  </Group>
  return <Group title={t('Sealed contribution','Contribuição selada')}>
    <div className="rr-pad">
      <strong>{t('Revision','Revisão')} {seal.revision} · {seal.approved ? t('Approved','Aprovada') : t('Awaiting review','Em revisão')}</strong>
      <small>SHA-256</small><code>{seal.sha256}</code>
      {verified === false && <p role="alert">{t('Cannot verify this payload.', 'Não foi possível verificar o conteúdo.')}</p>}
    </div>
    {lines.map(({field,value}, i) => <div className="rr-pad" key={i}><small>{field}</small><span className="rr-text">{value}</span></div>)}
    <details className="rr-pad">
      <summary>{t('Exact sealed payload','Conteúdo exato selado')}</summary>
      <pre dir="ltr">{seal.payload}</pre>
    </details>
    {seal.receipt ? <div className="rr-pad"><strong>{t('Publication receipt','Comprovativo de publicação')}</strong><pre>{seal.receipt}</pre></div> :
    <div className="rr-pad">
      {!seal.live && <p>{t('Live publication is disabled.', 'A publicação está desativada.')}</p>}
      {seal.blockers.map((reason,i) => <p key={i}>{reason}</p>)}
      {status === 'failed' ? <AdwaitaBanner>{t('Reopen this contribution to verify the latest decision and receipt.', 'Reabra a contribuição para verificar a decisão e o comprovativo mais recentes.')}</AdwaitaBanner> :
        access.ingest?.review && !seal.blockers.length && (!seal.approved || seal.live) && verified && <>
          <label className="rr-check"><input className="adw-check" type="checkbox" checked={confirmed} disabled={status === 'busy'} onChange={e => setConfirmed(e.target.checked)}/>
            {seal.approved ? t('I understand these records will be public.', 'Compreendo que estes registos ficarão públicos.') :
              t('I reviewed the exact contribution and its evidence.', 'Revi a contribuição exata e as provas.')}</label>
          <Button variant="primary" icon={seal.approved ? <Send/> : <ShieldCheck/>} disabled={!action} busy={status === 'busy'} onClick={() => void submit()}>
            {seal.approved ? t('Publish publicly','Publicar para todos') : t('Approve revision','Aprovar revisão')}
          </Button>
        </>}
    </div>}
  </Group>
}

function RecordView({ctx, stage, id}: {ctx: Context; stage: Stage; id: string}) {
  const {navigate, t, params} = ctx
  const url = 'item?' + new URLSearchParams({stage,id})
  const {value:data, failed, retry, set} = useRead<Detail>(ctx, url)
  const saved = (value: Detail) => set({value})
  return <>
    <div><Button variant="text" icon={<ArrowLeft/>} onClick={() => navigate('ingest', {
      stage,item:null, filter:params.get('filter'), offset:params.get('offset')
    })}>{t('Back to list','Voltar à lista')}</Button></div>
    {!data ? <Waiting t={t} failed={failed} retry={retry}/> : <>
      <header><h2>{data.title}</h2><small>{[data.subtitle, data.status].filter(Boolean).join(' · ')}</small></header>
      <PrivateLink href={data.sourceImage} label={t('View original page on tailnet','Ver página original na rede privada')}/>
      {stage === 'reconciliation' && data.lookup && <Catalog ctx={ctx} lookup={data.lookup}/>}
      {!!data.facts.length && <Group>{data.facts.map(({label,value}, i) =>
        <div className="rr-pad" key={i}><small>{label}</small><span className="rr-text">{value}</span></div>)}</Group>}
      {!!data.citations.length && <Group title={t('Source evidence','Provas da fonte')}>
        {data.citations.map(({source,location,text}, i) => <figure key={i} className="rr-pad">
          <figcaption>{source} · {location}</figcaption>
          <blockquote className="rr-text">{text}</blockquote>
        </figure>)}
      </Group>}
      {stage === 'history' && !!data.history?.length && <Group title={t('Revision history','Histórico de revisões')}>
        {data.history.map(version=><div className="rr-pad" key={version.revision}>
          <strong>{t('Revision','Revisão')} {version.revision} · {version.actor}</strong>
          <small>{[version.at && new Date(version.at).toLocaleString(ctx.lang),{
            open:t('Open','Em aberto'), aside:t('Set aside','Adiado'), checked:t('Checked','Verificado')
          }[version.state]].filter(Boolean).join(' · ')}</small>
          {(version.name || version.grade) && <p>{[version.name,version.grade].filter(Boolean).join(' · ')}</p>}
          {version.note && <p className="rr-text">{version.note}</p>}
        </div>)}
      </Group>}
      {stage === 'history' && data.seal?.receipt && <Group title={t('Publication receipt','Comprovativo de publicação')}>
        <div className="rr-pad"><code>{data.seal.sha256}</code><pre>{data.seal.receipt}</pre></div>
      </Group>}
      {stage === 'drafts' && data.edit && <Proposal {...{ctx, data, saved, url}} edit={data.edit}/>}
      {stage === 'publication' && data.seal && (id==='native-guide-index' ?
        <GuideIndex ctx={ctx} item={data} saved={saved} seal={data.seal} key={data.seal.sha256}/> : <Publication {...{ctx,data,saved}} seal={data.seal}
        key={[data.seal.sha256, data.seal.revision, data.seal.approved, data.seal.receipt].join('/')}/>)}
      {!!data.links.length && <Group title={t('Related entries','Registos relacionados')}>
        {data.links.map((link, i) => <button key={i} className="rr-row" onClick={() => navigate('ingest',
          {stage:link.stage,item:link.id, filter:null,offset:null})}>
          <span>{link.title}</span><ChevronRight size={16}/>
        </button>)}
      </Group>}
    </>}
  </>
}

export default function Reader(ctx: Context) {
  const {t, access, params, navigate} = ctx
  const stage = stages.find(([key]) => key === params.get('stage'))?.[0] ?? 'sources'
  const item = params.get('item')
  if (!access.development || !access.ingest?.view) return <AdwaitaStatusPage icon={<Lock/>} title={t('Private reader','Leitor privado')}/>
  return <div className="rr">
    <nav aria-label={t('Reader','Leitor')}>
      {stages.map(([id,en,pt,Icon]) => <Button key={id} variant={stage === id ? 'tonal' : 'text'}
        aria-current={stage === id ? 'page' : undefined} icon={<Icon/>}
        onClick={() => navigate('ingest', {stage:id,item:null, filter:null,offset:null})}>{t(en,pt)}</Button>)}
    </nav>
    <section className="rr-body">
      <small className="rr-actions"><Lock size={15}/>{t('Private workspace','Área privada')}
        {access.ingest.review && <><Check size={15}/>{t('Reviewer','Revisor')}</>}</small>
      {stage==='publication' && !item && <Button variant="tonal" icon={<BookOpen/>}
        onClick={()=>ctx.navigate('ingest',{stage,item:'native-guide-index'})}>
        {t('Review Explorer import','Rever importação para o Explorer')}</Button>}
      {item ? <RecordView key={JSON.stringify([stage,item])} {...{ctx,stage,id:item}}/> :
        <Index key={JSON.stringify([stage,params.get('filter'),params.get('offset')])} {...{ctx,stage}}/>}
    </section>
  </div>
}
