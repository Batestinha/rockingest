import {test} from 'node:test'
import assert from 'node:assert/strict'
import {randomBytes} from 'node:crypto'
import {Router,baseline,keyFor,tasks} from './router.mjs'
import {endpoints,Failure,wire,normalize,providers} from './providers.mjs'
import {service} from './service.mjs'
import {admitted,assess,grade} from './benchmarks.mjs'
const targets=endpoints([{id:'private',protocol:'ollama',provider:'ollama',kind:'local',url:'http://ollama:11434'}])
const req={task:'draw',prompt:'sample',images:[],output:500}
function setup(){
  let now=Date.now()
  const db=new Router(':memory:',randomBytes(32),()=>now)
  const change=(action,params)=>db.change('user',{rev:db.current().rev,action,...params},targets)
  const settings={mode:'live',limit:500000,benchLimit:500000,benchCalls:10}
  change('settings',settings)
  function add(endpoint='private',tier='frontier'){
    change('connect',{label:'Unit test',endpoint,secret:endpoint==='openai'?'fixture-only-key':undefined})
    const a=db.current().config.accounts.at(-1),account=a.id
    const model={model:'test',revision:'v1',context:90000,input:110,output:550,effort:'high',agent:true,image:true,enabled:true}
    change('models',{account,models:[model]})
    change('account',{account,order:1,limit:500000,slots:2,enabled:true})
    if(tier)for(const task of tasks)db.run('INSERT INTO grades VALUES(?,?,?,?)',keyFor(a,model,task),now,tier,'{"complete":true}')
    return account
  }
  return {db,change,settings,add,advance:n=>now+=n}
}
test('preview never spends, reports the baseline, and ranks by access then tier',()=>{
  const {db,add}=setup();const api=add('openai'),local=add()
  assert.deepEqual(db.plan(req).candidates.map(x=>x.account),[baseline,local,api])
  assert.equal(db.totals().length,0)
  assert.equal(db.secret(api),'fixture-only-key')
  assert.ok(!JSON.stringify(db.state()).includes('fixture-only-key'))
  assert.notEqual(Buffer.from(db.get('select secret from vault').secret).toString(),'fixture-only-key')
})
test('budget reservation excludes competitors and counts attempts exactly once',()=>{
  const {db,add,change}=setup();const api=add('openai')
  const call={...req,input:1000,exclude:[baseline]}
  assert.equal(db.plan(call).candidates.find(x=>x.account===api).reason,'budget')
  const policy={...db.current().config.policies.draw,limit:400}
  change('policy',{task:'draw',policy})
  const first=db.reserve(call)
  assert.equal(first.cost,385)
  assert.ok(db.reserve(call).wait)
  db.finish(first.lease,'ok',{input:70,output:10})
  assert.throws(()=>db.finish(first.lease,'ok'))
  assert.equal(db.reserve(call).account,api)
})
test('scope, context and quality exclusions never reduce the minimum',()=>{
  const {db,add}=setup();add('private','balanced')
  assert.equal(db.plan({...req,exclude:[baseline]}).candidates.find(x=>x.kind==='local').reason,'tier')
  assert.ok(db.reserve({...req,input:140000}).wait)
})
test('shadow and vision staging preserve native resident work, CAS and rollback',()=>{
  const {db,change,settings}=setup()
  for(const mode of ['shadow','vision']){
    change('settings',{...settings,mode})
    assert.ok(db.reserve({task:'resident'}).shadow)
  }
  assert.equal(db.totals().length,0)
  assert.throws(()=>change('rollback',{rev:1,to:2}),/conflict/)
  change('rollback',{to:1})
  assert.equal(db.current().config.mode,'shadow')
})
test('two transient failures or one quota refusal triggers a bounded switch',()=>{
  const {db,advance,add}=setup();const local=add()
  assert.equal(db.finish(db.reserve(req).lease,'transient').handoff,false)
  assert.equal(db.finish(db.reserve(req).lease,'transient').handoff,true)
  assert.equal(db.reserve(req).account,local)
  advance(301000)
  assert.equal(db.finish(db.reserve(req).lease,'limit',{},15).handoff,true)
  assert.equal(db.reserve(req).account,local)
  advance(16000)
  assert.equal(db.reserve(req).account,baseline)
})
test('model qualification uses held answers and fails closed on critical mistakes',async()=>{
  const {db,add}=setup();const id=add('private',null)
  assert.equal(db.plan(req).candidates.at(-1).reason,'unqualified')
  const pack=Object.fromEntries(tasks.map(task=>[task,['fast','balanced','frontier'].map(tier=>({
    id:tier,critical:true,tier,answer:{hold:true},prompt:'make a decision',images:[]}))]))
  const api=service(db,targets,async(a,op,body)=>{
    assert.equal(a.id,id);assert.ok(!body.prompt.includes('hold'));return {text:'{"hold":true}'}
  },pack)
  for(let i=0;i<3;i++)await api.tick()
  assert.equal(db.plan({task:'resident'}).candidates.at(-1).tier,'frontier')
  assert.equal(grade([{tier:'fast',pass:false,critical:true}]),null)
  assert.equal(assess({answer:{points:[[2,1]]},tolerance:1},{points:[[3,1]]}),true)
  assert.equal(admitted({},{}),false)
})
test('worker paths do not grant admin access, and malformed responses cannot succeed',async()=>{
  const {db,add}=setup();add()
  const api=service(db,targets,async()=>({text:'bad'}))
  await assert.rejects(api.worker('connect',{}))
  assert.equal((await api.worker('attempt',{...req,exclude:[baseline]})).error,'invalid')
  assert.equal(db.totals()[0].failures,1)
})
test('adapters use only approved endpoints and preserve native wire controls',async()=>{
  const m={model:'test',effort:'high'}
  assert.equal(wire(targets.get('openai'),m,req)[1].reasoning.effort,'high')
  assert.equal(wire(targets.get('anthropic'),m,req)[1].output_config.effort,'high')
  assert.equal(wire(targets.get('google'),m,req)[1].generationConfig.thinkingConfig.thinkingLevel,'HIGH')
  assert.equal(normalize({choices:[{message:{content:'ok'}}]}).text,'ok')
  assert.throws(()=>endpoints([{id:'x',kind:'api',url:'http://localhost',provider:'x'}]))
  const {db,add}=setup();add('openai')
  const client=providers(db,targets,null,async(url,init)=>{
    assert.equal(url,'https://api.openai.com/v1/responses');assert.equal(init.redirect,'error')
    return new Response(null,{status:429,headers:{'retry-after':'90'}})
  })
  await assert.rejects(client(db.current().config.accounts[1],'complete',{...req,model:m}),e=>e instanceof Failure&&e.retry===90)
})
test('resident choice is pinned to one reservation and records verified handoffs',async()=>{
  const {db,add}=setup();const other=add()
  const api=service(db,targets,async()=>({text:'{"answer":"done"}'}))
  const request={...req,task:'resident'}
  const route=await api.worker('choose',request)
  assert.ok(route.native)
  const native=await api.worker('attempt',{...request,only:route.id})
  assert.equal((await api.worker('finish',{lease:native.lease,status:'auth'})).handoff,true)
  const next=await api.worker('choose',request)
  assert.equal(next.account,other)
  assert.ok((await api.worker('attempt',{...request,only:route.id})).wait)
  await api.worker('handoff',{account:other})
  assert.equal((await api.worker('attempt',{...request,only:next.id})).answer.answer,'done')
  assert.equal(db.state().audit[0].action,'handoff')
})
