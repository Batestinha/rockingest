import {useEffect,useState} from 'react'
import {AdwaitaPreferencesGroup as Group,Button} from '@topomare/ui'
import {Pause,Play,ArrowUpRight,Download} from 'lucide-react'
import type {Context} from '@rock/contract'
import {base,post,read,upload} from './files'
import './reader.css'

const tabs=[['activity','Activity','Atividade'],['library','Library','Biblioteca'],['receipt','Publications','Publicações'],
  ['evidence','Evidence','Evidências'],['history','History','Histórico']] as const
type Status={state:string;paused:boolean;at:number;retryAt?:number}
type Document={id:string;size:number;name?:string;summary?:string;updated?:number;authorized:boolean;edition?:{title:string;file:string;number:number}}
type Row={id:number;at:number}&(
  {kind:'report'|'deployment'|'service'|'interruption';detail:string}|
  {kind:'receipt';detail:{delivery:string;records:{id:string;name?:string;revision:number}[]}}|
  {kind:'evidence';detail:{owner:string;description:string}}|
  {kind:'view';detail:{owner?:string;run:string;n:number}})
type Feed={items:Row[];before:number|null}
const bytes=(count:number)=>(count/1048576).toFixed(1)+' MB'
const date=(ctx:Context,at:number)=>new Date(at*1000).toLocaleString(ctx.lang,{dateStyle:'medium',timeStyle:'short'})

function FileLink({ctx,url,name}:{ctx:Context;url:string;name?:string}){
  const [size,progress]=useState<number>()
  const [href,set]=useState('')
  const [failed,fail]=useState(false)
  const [controller]=useState(()=>new AbortController())
  useEffect(()=>()=>{controller.abort()},[controller])
  useEffect(()=>()=>{if(href)URL.revokeObjectURL(href)},[href])
  const load=async()=>{
    fail(false)
    progress(0)
    try{
      const data=await read(ctx.request,url,progress,controller.signal)
      if(!controller.signal.aborted)set(URL.createObjectURL(data))
    }catch{fail(true);progress(undefined)}
  }
  if(href)return name?<a download={name} href={href}>{ctx.t('Save original','Guardar original')}</a>:
    <a target="_blank" rel="noopener noreferrer" href={href}><img src={href} alt={ctx.t('Explorer capture','Captura do Explorer')}/></a>
  return <Button icon={<Download/>} disabled={size!==undefined} onClick={load}>
    {failed?ctx.t('Retry','Repetir'):size===undefined?name?ctx.t('Original','Original'):ctx.t('View image','Ver imagem'):bytes(size)}
  </Button>
}

function Library({ctx,docs,reload}:{ctx:Context;docs:Document[];reload:()=>void}){
  const {t,access,request}=ctx
  const [busy,working]=useState(false)
  const [notice,notify]=useState('')
  const send=async(file:File)=>{
    working(true)
    try{
      await upload(request,file,n=>notify(bytes(n)+' / '+bytes(file.size)))
      notify(t('Original stored','Original guardado'))
      reload()
    }catch{notify(t('Upload interrupted. Select the same file to resume.','Envio interrompido. Selecione o mesmo ficheiro para continuar.'))}
    finally{working(false)}
  }
  const groups=new Map<string,Document[]>()
  for(const d of docs){
    const title=d.edition?.title??t('Other originals','Outros originais')
    groups.set(title,[...(groups.get(title)??[]),d])
  }
  return <>
    {access.ingest?.operate&&<Group title={t('Upload a source','Enviar uma fonte')}>
      <input type="file" disabled={busy} aria-label={t('Upload a source','Enviar uma fonte')} onChange={event=>{
        const file=event.target.files?.[0]
        if(file?.size)void send(file)
        event.target.value=''
      }}/>
      <span role="status">{notice}</span>
    </Group>}
    {Array.from(groups,([title,files])=><Group key={title} title={title}>
      {files.sort((a,b)=>(a.edition?.number??0)-(b.edition?.number??0)).map(doc=>{
        const name=doc.name??(doc.edition?.file??doc.id)+'.pdf'
        return <div key={doc.id} className="rock-row"><div>{name}
          <small>{bytes(doc.size)} · {doc.authorized?t('Publication authorized','Publicação autorizada'):t('Stored · No publication grant','Guardado · Sem autorização de publicação')}</small>
          {doc.summary&&<p>{doc.summary}<small>{doc.updated&&date(ctx,doc.updated)}</small></p>}</div>
          <FileLink ctx={ctx} url={'original?id='+doc.id} name={name}/></div>
      })}
    </Group>)}
  </>
}

function owner(id:string,label:string){
  return <a href={'/?view=list&selected='+encodeURIComponent(id)}>{label} <ArrowUpRight size={14}/></a>
}

function Entry({ctx,row}:{ctx:Context;row:Row}){
  const {t}=ctx
  let body
  switch(row.kind){
    case 'receipt':body=<><strong>{t('Published in Explorer','Publicado no Explorer')}</strong>
      {row.detail.records.map(r=><div key={r.id}>{owner(r.id,r.name||r.id)} · {t('Revision','Revisão')} {r.revision}</div>)}
      <details><summary>{t('Receipt','Recibo')}</summary><code>{row.detail.delivery}</code></details></>;break
    case 'view':body=<>{row.detail.owner&&owner(row.detail.owner,t('Open in Explorer','Abrir no Explorer'))}
      <FileLink ctx={ctx} url={'image?id='+row.detail.run+'&index='+row.detail.n}/></>;break
    case 'evidence':body=<>{owner(row.detail.owner,t('Open in Explorer','Abrir no Explorer'))}<p>{row.detail.description}</p></>;break
    case 'deployment':body=<>{t('Engineer deployed commit','O agente instalou a versão')} <code>{row.detail}</code></>;break
    case 'interruption':body=t('Session interrupted. Automatic recovery requested.','Sessão interrompida. Recuperação automática solicitada.');break
    default:body=<><strong>{row.kind==='report'?t('Engineer report','Relatório do agente'):t('Service','Serviço')}</strong><p>{row.detail}</p></>
  }
  return <article><small>{date(ctx,row.at)}</small>{body}</article>
}

function Monitor({ctx}:{ctx:Context}){
  const {params,navigate,request,access,t}=ctx
  const tab=tabs.find(([id])=>id===params.get('stage'))??tabs[0]
  const [status,setStatus]=useState<Status>()
  const [feed,setFeed]=useState<Feed>()
  const [docs,setDocs]=useState<Document[]>([])
  const [failed,fail]=useState(false)
  const [busy,setBusy]=useState(false)
  const [version,refresh]=useState(0)
  const reload=()=>refresh(n=>n+1)
  const cursor=params.get('offset')
  const url=base+'events?kind='+tab[0]+(cursor?'&before='+encodeURIComponent(cursor):'')
  useEffect(()=>{
    const controller=new AbortController()
    const {signal}=controller
    let timer:number
    async function update(){
      try{
        const now=await request<Status>(base+'status',{signal})
        if(signal.aborted)return
        setStatus(now)
        if(tab[0]==='library'){
          const data=await request<Document[]>(base+'library',{signal})
          if(!signal.aborted)setDocs(data)
        }else{
          const data=await request<Feed>(url,{signal})
          if(!signal.aborted)setFeed(data)
        }
        fail(false)
      }catch{if(!signal.aborted)fail(true)}
      finally{if(!signal.aborted)timer=window.setTimeout(update,20000)}
    }
    void update()
    return ()=>{controller.abort();clearTimeout(timer)}
  },[request,url,version,tab])
  async function control(){
    setBusy(true)
    try{await request(base+'control',post({action:status?.paused?'resume':'pause'}));reload()}
    catch{fail(true)}
    finally{setBusy(false)}
  }
  const states:Record<string,string>={working:t('Working','Em curso'),paused:t('Paused','Em pausa'),resting:t('Waiting for work','À espera de trabalho'),
    consulting:t('Seeking a second opinion','A pedir uma segunda opinião'),maintenance:t('Maintenance','Manutenção'),
    'waiting for capacity':t('Waiting for capacity','À espera de recursos'),'retrying session':t('Recovering session','A recuperar a sessão')}
  return <section className="ri-monitor rock-page" aria-label="Rockingest">
    <header className="rock-row"><div><strong>Rockingest</strong>
      {status&&<small>{status.paused?states.paused:states[status.state]??status.state} · {date(ctx,status.at)}</small>}</div>
      {access.ingest?.configure&&status&&<Button disabled={busy} icon={status.paused?<Play/>:<Pause/>} onClick={control}>
        {status.paused?t('Resume','Retomar'):t('Pause','Pausar')}</Button>}</header>
    <nav aria-label={t('Ingest views','Vistas de ingestão')}>{tabs.map(([id,en,pt])=>
      <button type="button" aria-current={id===tab[0]?'page':undefined} key={id}
        onClick={()=>navigate('ingest',{stage:id,item:null,offset:null})}>{t(en,pt)}</button>)}</nav>
    {failed&&<div role="alert">{t('Could not refresh Ingest.','Não foi possível atualizar a ingestão.')} <Button onClick={reload}>{t('Retry','Repetir')}</Button></div>}
    {tab[0]==='library'?<Library ctx={ctx} docs={docs} reload={reload}/>:<>
      {cursor&&<Button onClick={()=>navigate('ingest',{offset:null})}>{t('Latest','Mais recentes')}</Button>}
      <Group title={tab[0]==='activity'?t('Work in progress','Trabalho em curso'):t(tab[1],tab[2])}>
        {feed?.items.map(row=><Entry key={row.id} ctx={ctx} row={row}/>)}
        {feed?.items.length===0&&<p>{t('No entries yet','Ainda sem registos')}</p>}
        {!feed&&!failed&&<p role="status">{t('Loading…','A carregar…')}</p>}
      </Group>
      {feed?.before&&<Button onClick={()=>navigate('ingest',{offset:String(feed.before)})}>{t('Earlier','Anteriores')}</Button>}
    </>}
  </section>
}

export default function Reader(ctx:Context){
  if(!ctx.development||!ctx.access.development||!ctx.access.ingest?.view)return null
  return <Monitor key={JSON.stringify([ctx.params.get('stage'),ctx.params.get('offset')])} ctx={ctx}/>
}
