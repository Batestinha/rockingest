import {ObjectIcon} from '@topomare/rockexplorer/ObjectIcon'
import {useEffect, useMemo, useState} from 'react'
import {AdwaitaPreferencesGroup as Group, Button} from '@topomare/ui'
import {Send} from 'lucide-react'
import type {Context} from '@rock/contract'
import type {Detail,Seal} from './contracts.js'
import {verifyPayload} from './review.js'

type Place = {id:string;name:string;parent:string|null;rev?:number;gps?:number[]}
type Row = {id:string;name:string;sector:string;rock:string|null;book:string;grade:string[];
  key:string;context:string[];printed:string;label:string;kind:string}
interface Index {contract:string;inventory:number;held:number;climbs:Row[];places:Place[]}

export function GuideIndex({ctx,item,seal,saved}:{ctx:Context;item:Detail;seal:Seal;saved:(value:Detail)=>void}){
  const {t,access,request}=ctx
  const [verified,verify]=useState(false)
  const [status,set]=useState<'ready'|'busy'|'failed'>('ready')
  const [query,filter]=useState('')
  const [page,go]=useState(0)
  useEffect(()=>{
    let current=true
    void verifyPayload(seal).then(ok=>{if(current)verify(ok)},()=>{if(current)verify(false)})
    return ()=>{current=false}
  },[seal])
  const data=useMemo(()=>{
    const batch:Index=JSON.parse(seal.payload)
    if(batch.contract!=='rocksuite.reviewed-guide-index.v1')return null
    const places=new Map(batch.places.map(place=>[place.id,place]))
    const books=new Map<string,number>()
    const rows=batch.climbs.map(c=>{
      books.set(c.book,1+(books.get(c.book)??0))
      const sector=places.get(c.sector)
      const area=sector?.parent ? places.get(sector.parent) : null
      const rock=c.rock?places.get(c.rock):null
      const path=[area?.name,sector?.name,rock?.name].filter(Boolean).join(' › ')
      return {...c,path,point:(rock??sector)?.gps?.slice().reverse().join(', ')}
    })
    return {batch,books,rows}
  },[seal.payload])
  if(!data)return null
  const {batch,rows,books}=data
  const shown=rows.filter(c=>[c.book,c.path,c.name,c.printed].join(' ').toLowerCase().includes(query.trim().toLowerCase()))
  async function submit(){
    if(seal.receipt||!seal.live||!verified || status==='busy'||seal.queued||!access.ingest?.review||!ctx.development)return
    set('busy')
    try{
      for(const op of seal.approved?['publish']:['approve','publish']){
        const next=await request<Detail>('/ingest/v1/'+op,{method:'POST',headers:{'Content-Type':'application/json'},
          body:JSON.stringify({id:item.id,revision:seal.revision,sha256:seal.sha256})})
        if(next.id!==item.id||next.seal?.sha256!==seal.sha256||!next.seal.approved)throw Error()
        if(op==='publish'){
          if(!next.seal.queued)throw Error()
          saved(next)
        }
      }
      set('ready')
    }catch{set('failed')}
  }
  return <Group title={seal.receipt?t('Published guide index','Índice de guias publicado'):t('Review the guide index','Rever o índice dos guias')}>
    <div className="rr-pad">
      <strong>{rows.length} {t('climbs from','vias de')} {books.size} {t('sources','fontes')}</strong>
      <p>{batch.held} {t('entries stay in the reader. Existing catalog records are preserved.',
        'entradas ficam no leitor. Os registos do catálogo são preservados.')}</p>
      <p>{seal.receipt?t('Names, grades and places are available in Explorer. Photos, lines, access and individual climb positions still need assessment.',
        'Nomes, graus e locais estão disponíveis no Explorer. Fotografias, traçados, acessos e posições individuais continuam por avaliar.'):t('These names, grades and places will be visible to everyone with catalog access. Photos, lines, access and individual climb positions still need assessment.',
        'Nomes, graus e locais ficarão visíveis a quem tem acesso ao catálogo. Fotografias, traçados, acessos e posições individuais continuam por avaliar.')}</p>
      <details><summary>{t('Sources and counts','Fontes e contagens')}</summary>
        {[...books].map(([book,count])=><div key={book}>{book} · {count}</div>)}</details>
      <details><summary>{t('Exact contribution manifest','Manifesto exato da contribuição')}</summary>
        <pre>{seal.sha256}</pre><pre>{seal.payload}</pre></details>
      {seal.receipt?<div role="status">
        <strong>{t('Published by Rockingest','Publicado pelo Rockingest')}</strong>
        <p>{t('Catalog receipt','Comprovativo do catálogo')} · <code>{seal.receipt}</code></p>
      </div>:seal.queued?<strong role="status">{t('Queued for Explorer. Awaiting the catalog receipt.',
          'Na fila do Explorer. A aguardar o comprovativo do catálogo.')}</strong>:
        seal.live&&access.ingest?.review&&<Button variant="primary" icon={<Send/>} busy={status==='busy'}
          disabled={!verified} onClick={()=>void submit()}>
          {t('Approve and queue all','Aprovar e enviar todas')} ({rows.length})</Button>}
      {status==='failed'&&<p role="alert">{t('Could not confirm the request. Reload to check its status.',
        'Não foi possível confirmar o pedido. Recarregue para verificar o estado.')}</p>}
    </div>
    <div className="rr-pad">
      <input type="search" aria-label={t('Filter preview','Filtrar pré-visualização')} placeholder={t('Guide, place or climb','Guia, local ou via')}
        value={query} onChange={event=>{filter(event.target.value);go(0)}}/>
      <p>{t('Preview','Pré-visualização')} · {shown.length}</p>
      <Button variant="text" disabled={!page} onClick={()=>go(page-1)}>{t('Previous','Anterior')}</Button>
      <Button variant="text" disabled={(page+1)*25>=shown.length} onClick={()=>go(page+1)}>{t('Next','Seguinte')}</Button>
    </div>
    {shown.slice(page*25,page*25+25).map(c=><div key={c.id} className="rr-pad">
      <strong><ObjectIcon kind={c.kind} context="type"/> {c.name} · {c.grade.join(' ')}</strong><div>{c.path} {c.point}</div>
      <small>{c.book} · {c.key.split('/').pop()} · {c.label} · {c.printed}</small>
    </div>)}
  </Group>
}
