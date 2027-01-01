import {createServer} from 'node:http'
import {chmodSync,readFileSync,rmSync} from 'node:fs'
import {pathToFileURL} from 'node:url'
import {timingSafeEqual} from 'node:crypto'
import {Router,baseline,check,identifier,number,pick,tasks,keyFor} from './router.mjs'
import {Failure,endpoints,providers} from './providers.mjs'
import {clients} from './clients.mjs'
import {benchmark,admitted,readPack} from './benchmarks.mjs'

export function service(db,targets,call,pack){
  async function execute(req){
    const {prompt,images,output}=req
    check(typeof prompt==='string'&&prompt.length>0&&Array.isArray(images)&&images.length<=32&&
      images.every(x=>typeof x==='string'&&x.length<=18000000&&/^[a-zA-Z0-9+/=]+$/.test(x)))
    check(number(output,32768)>0)
    // Upper-bound text bytes, framing and the adapter's visual token allowance.
    const input=Buffer.byteLength(prompt)+1024+images.length*8192
    const route=db.reserve({...req,input})
    if(route.wait||route.shadow||route.native)return route
    const {a,m}=db.lookup(route.lease)
    let usage
    try{
      const data=await call(a,'complete',{model:m,prompt,images,output})
      const text=data.text.trim().replace(/^```(?:json)?\s*/i,'').replace(/\s*```$/,'')
      const answer=JSON.parse(text)
      if(!answer||typeof answer!=='object'||Array.isArray(answer))throw new Failure('invalid')
      usage=data.usage
      db.finish(route.lease,'ok',usage)
      return {account:a.id,answer,model:m.model,effort:m.effort}
    }catch(err){
      const error=err instanceof Failure?err.status:err instanceof SyntaxError?'invalid':'transient'
      return {account:a.id,error,...db.finish(route.lease,error,{},err.retry)}
    }
  }
  async function worker(op,p){
    if(op==='choose'){
      const task=pick(['resident','consult'],p.task)
      const plan=db.plan({task,input:p.input,output:p.output})
      const route=plan.candidates.find(x=>!x.reason)
      if(plan.mode!=='live'){
        db.run('INSERT INTO audit VALUES(?,?,?,?)',db.now(),'resident','shadow',route?.id??'blocked')
        return {shadow:true}
      }
      return route?{id:route.id,account:route.account,native:route.account===baseline}:{wait:true}
    }
    if(op==='attempt'){
      const {task,prompt,images,output,exclude,only}=p
      return execute({task,prompt,images,output,exclude,only})
    }
    if(op==='finish'){
      const {row}=db.lookup(p.lease)
      check(row.account===baseline)
      return db.finish(p.lease,p.status,p.usage,p.retry)
    }
    if(op==='handoff'){
      const account=identifier(p.account)
      db.run('INSERT INTO audit VALUES(?,?,?,?)',db.now(),'resident','handoff',account)
      return {ok:true}
    }
    throw Error('invalid operation')
  }
  async function admin(actor,p){
    check(typeof actor==='string'&&actor.length>0&&actor.length<=256)
    if(p.action==='state')return {...db.state(),benchReady:!!pack,
      targets:[...targets].map(([id,t])=>({id,provider:t.provider,kind:t.kind}))}
    if(p.action==='preview')return db.plan({task:p.task,input:p.input,output:p.output,deadline:p.deadline})
    if(['discover','login','status','code','retest','release'].includes(p.action)){
      const {config,rev}=db.current()
      if(rev!==p.rev)throw Error('conflict')
      const a=config.accounts.find(a=>a.id===p.account)
      check(a)
      if(p.action!=='status')db.run('INSERT INTO audit VALUES(?,?,?,?)',db.now(),actor,p.action,a.id)
      if(p.action==='release'){
        const {row}=db.lookup(p.lease)
        check(row.account===a.id&&row.at<db.now()-3600000&&p.reconciled===true)
        return db.finish(p.lease,'interrupted')
      }
      check(a.id!==baseline)
      if(p.action==='retest'){
        const m=a.models.find(x=>x.model===p.model&&x.effort===p.effort)
        check(m)
        const task=pick(tasks,p.task)
        db.run('DELETE FROM grades WHERE id=?',keyFor(a,m,task))
        return {ok:true}
      }
      if(p.action==='discover'){
        const data=await call(a,'models')
        check(Array.isArray(data.models))
        db.run("DELETE FROM pauses WHERE id=? AND reason='auth'",a.id)
        return {models:data.models.slice(0,512)}
      }
      check(a.kind==='subscription')
      return call(a,p.action,{code:p.code})
    }
    return db.change(actor,p,targets)
  }
  return {worker,admin,tick:()=>benchmark(db,pack,execute)}
}
export function handler(token,dispatch,admin){
  const wanted=Buffer.from('Bearer '+token)
  check(token.length>=32)
  return async(req,res)=>{
    const send=(code,data)=>{
      const body=JSON.stringify(data)
      res.writeHead(code,{'content-type':'application/json','content-length':Buffer.byteLength(body),'cache-control':'no-store'})
      res.end(body)
    }
    const auth=Buffer.from(req.headers.authorization??'')
    if(req.method!=='POST'||req.url!=='/v1'||auth.length!==wanted.length||!timingSafeEqual(auth,wanted))return send(403,{error:'denied'})
    try{
      const size=Number(req.headers['content-length'])
      check(number(size,admin?65536:48000000)>0)
      const chunks=[]
      for await(const part of req)chunks.push(part)
      const {actor,op,params}=JSON.parse(Buffer.concat(chunks).toString())
      send(200,await dispatch(admin?actor:op,params))
    }catch(e){
      if(e.message==='conflict')return send(409,{error:'conflict'})
      if(e instanceof Failure)return send(422,{error:e.status})
      send(400,{error:'invalid or unavailable'})
    }
  }
}
if(process.argv[1]&&pathToFileURL(process.argv[1]).href===import.meta.url){
  process.umask(0o077)
  const read=p=>readFileSync(p,'utf8').trim()
  const json=p=>JSON.parse(read(p))
  const db=new Router('/data/ai.sqlite',Buffer.from(read('/run/secrets/master'),'hex'))
  const targets=endpoints(json('/config/targets.json'))
  const pack=readPack(process.env.PACK,process.env.PACK_SHA256)
  const api=service(db,targets,providers(db,targets,clients(db)),pack)
  for(const role of ['admin','worker']){
    const sock='/channel/'+role+'.sock'
    rmSync(sock,{force:true})
    createServer(handler(read('/run/secrets/'+role),api[role],role==='admin')).listen(sock,()=>chmodSync(sock,0o660))
  }
  let running=false
  setInterval(async()=>{
    if(running||!pack)return
    running=true
    try{
      if(admitted(json('/health/pressure-state.json'),json('/health/workload-summary/background-throttle.json')))await api.tick()
    }catch{console.warn('AI qualification deferred')}
    finally{running=false}
  },120000)
}
