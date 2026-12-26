import {ObjectIcon} from '@topomare/rockexplorer/ObjectIcon'
import {useEffect, useState} from 'react'
import {AdwaitaPreferencesGroup as Group, Button} from '@topomare/ui'
import {ChevronRight} from 'lucide-react'
import {z} from 'zod'
import type {Context} from '@rock/contract'
import type {Detail} from './contracts.js'

const record = z.object({
  id:z.string(), name:z.string().nullish(), kind:z.string(),
  path:z.array(z.object({name:z.string().nullish(),kind:z.string()})).nullish(),
  details:z.object({gradeValue:z.string().nullish(),grade:z.string().nullish(),nameKnown:z.boolean().nullish()}).nullish()
})
const page = z.object({items:z.array(record).max(100),total:z.number().int().nonnegative()})
const norm = (v:string) => v.toLowerCase().normalize('NFD').replace(/\p{M}/gu,'').replace(/[^\p{L}\p{N}]+/gu,' ').trim()
type Lookup = NonNullable<Detail['lookup']>
type Result = z.infer<typeof page>

export function Catalog({ctx,lookup}:{ctx:Context;lookup:Lookup}) {
  const {request,t,navigate} = ctx
  const name = lookup.name.trim()
  const supported = ['PROBLEM','ROUTE'].includes(lookup.kind) && name.length <= 160 &&
    /\p{L}/u.test(name) && !['project','projecto','projeto','proj','unnamed','sem nome','unknown','nn'].includes(norm(name))
  const [result,set] = useState<Result|'failed'>()
  const [attempt,retry] = useState(0)
  useEffect(()=>{
    if (!supported) return
    const controller = new AbortController()
    const {signal} = controller
    set(undefined)
    const query = new URLSearchParams({q:name,mode:'FLAT',hideEmptyBoulders:'false',limit:'100',offset:'0'})
    void request<unknown>('/v1/explorer/items?'+query,{cache:'no-store',signal})
      .then(data=>page.parse(data))
      .then(value=>{if(!signal.aborted)set(value)})
      .catch(()=>{if(!signal.aborted)set('failed')})
    return ()=>controller.abort()
  },[request,name,supported,attempt])
  const matches = result && result !== 'failed' ? result.items.filter(x=>
    x.kind===lookup.kind && x.details?.nameKnown!==false && norm(x.name??'')===norm(name)) : []
  return <Group title={t('RockExplorer catalog','Catálogo RockExplorer')}>
    <div className="rr-pad">
      {!supported ? t('A confirmed name and discipline are needed for a search.','É necessário confirmar o nome e a modalidade.') :
        !result ? t('Checking catalog…','A consultar o catálogo…') :
        result==='failed' ? <Button onClick={()=>retry(x=>x+1)}>{t('Retry catalog search','Repetir pesquisa no catálogo')}</Button> : <>
          <span>{name} · {matches.length} {t('possible matches','possíveis correspondências')}</span>
          <small>{t('Only the first visible results are compared. No records are merged.','Só comparamos os primeiros resultados visíveis. Nenhum registo é unido.')} {result.items.length} / {result.total}</small>
        </>}
    </div>
    {matches.map(x=>{
      const sector = x.path?.find(p=>p.kind==='SECTOR')?.name
      const grade = x.details?.gradeValue || x.details?.grade
      const place = !sector || !lookup.sectors.length ? t('Location open','Local por confirmar') :
        lookup.sectors.some(s=>norm(s)===norm(sector)) ? t('Same sector name','Mesmo nome de setor') : t('Check location','Verificar local')
      const diff = grade && lookup.grades.length && !lookup.grades.includes(grade)
      return <button key={x.id} className="rr-row" onClick={()=>navigate('explore',{selected:x.id,view:'list'})}>
        <span><strong><ObjectIcon kind={x.kind} context="type"/> {x.name} · {grade || '?'}</strong><small>{x.path?.map(p=>p.name).filter(Boolean).join(' › ')}</small></span>
        <small>{place}{diff ? t(' · grade differs',' · grau diferente') : ''}</small><ChevronRight size={16}/>
      </button>
    })}
  </Group>
}
