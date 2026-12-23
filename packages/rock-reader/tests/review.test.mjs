import test from 'node:test'
import assert from 'node:assert/strict'
import {createHash} from 'node:crypto'
import {decision, fields, preview, unchanged, verifyPayload} from '../src/review.ts'

const payload = '{"climbs":[{"name":"Fenda","grade":"6a?"}], "note":"revisão"}\n'
const sha256 = createHash('sha256').update(payload).digest('hex')
const seal = {payload, sha256, revision:4, approved:false, live:false, blockers:[]}

test('seal binds the exact UTF-8 bytes including trailing whitespace', async () => {
  assert.equal(await verifyPayload(seal),true)
  assert.equal(await verifyPayload({...seal,payload:payload.trim()}),false)
  assert.deepEqual(preview(payload).at(1),{field:'climbs[0] › grade',value:'6a?'})
  assert.equal(preview(JSON.stringify(Array(1000).fill(1))).length,500)
})

test('decisions bind ID, revision and hash, with no mutable payload', () => {
  const subject = {id:'15/1',seal}
  const action = {id:subject.id,revision:seal.revision,sha256}
  assert.deepEqual(decision(subject,true,true,true),action)
  for (const checks of [[false,true,true],[true,false,true],[true,true,false]]) {
    assert.equal(decision(subject,...checks),null)
  }
  const check = changes => decision({...subject,seal:{...seal,...changes}},true,true,true)
  assert.equal(check({approved:true}),null)
  assert.equal(check({blockers:['missing citation']}),null)
  assert.deepEqual(check({approved:true,live:true}),action)
  assert.equal(check({approved:true,live:true,receipt:'accepted'}),null)
})

test('restoring prior fields cannot reset the current revision or actor', () => {
  const prior = {name:'',grade:'6a?',note:'',state:'aside',actor:'a',revision:1}
  const current = {...prior,grade:'6a',actor:'b',revision:2}
  const restored = fields(prior)
  assert.equal(unchanged(current,restored),false)
  assert.equal(unchanged(prior,restored),true)
  assert.equal('revision' in restored,false)
  assert.equal('actor' in restored,false)
})
