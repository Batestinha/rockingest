import test from 'node:test';
import assert from 'node:assert/strict';
import {mkdtempSync,mkdirSync,writeFileSync,readFileSync,rmSync,realpathSync} from 'node:fs';
import {join} from 'node:path';
import {tmpdir} from 'node:os';
import {spawnSync} from 'node:child_process';
import {brotliCompressSync} from 'node:zlib';
import {createHash} from 'node:crypto';
import {validatePins,verifyInstalledTar,grokPortableBinary} from './install.mjs';
const manifest=JSON.parse(readFileSync(new URL('./pins.json',import.meta.url)));
test('one explicit provider release and platform pin for every carrying image',()=>{
  const m=validatePins(manifest);
  assert.equal(m.providers.length,4);
  const engine=readFileSync(new URL('../../engine/Dockerfile',import.meta.url),'utf8');
  const auto=readFileSync(new URL('../../workers/auto_patch/Dockerfile',import.meta.url),'utf8');
  for(const [role,raw] of [['engine',engine],['auto_patch',auto]]){
    assert.ok(raw.includes('COPY ops/native-clients/pins.json'));
    assert.ok(raw.includes('native-client-install.mjs '+role+' /usr/local'));
    assert.ok(raw.includes('verify '+role+' /usr/local')||raw.includes("'verify','"+role+"','/usr/local'"));
    assert.doesNotMatch(raw,/@(?:openai\/codex|anthropic-ai\/claude-code|google\/gemini-cli|xai-official\/grok)@/);
  }
  assert.ok(engine.includes('@xai-official/grok/bin/grok /usr/local/bin/grok'));
  assert.equal(m.providers.find(p=>p.provider==='xai').roles.length,1);
  for(const change of [
    d=>d.providers[0].linuxX64[0].version='0.1.0-linux-x64',
    d=>d.providers[1].roles=['engine'],
    d=>d.providers[3].tarball='https://other.invalid/grok.tgz',
    d=>d.providers[2].linuxX64.pop(),
  ]){
    const d=structuredClone(m);change(d);assert.throws(()=>validatePins(d));
  }
});
test('streaming official tar bytes must equal actual installed native bytes',async()=>{
  const root=mkdtempSync(join(tmpdir(),'native-tar-test-'));
  try{
    const packageRoot=join(root,'package');mkdirSync(join(packageRoot,'bin'),{recursive:true});
    writeFileSync(join(packageRoot,'bin','native'),'exact native bytes',{mode:0o755});
    writeFileSync(join(packageRoot,'package.json'),'{}');
    const tar=join(root,'fixture.tgz');
    const result=spawnSync('tar',['-czf',tar,'-C',root,'package']);assert.equal(result.status,0);
    const proof=await verifyInstalledTar(tar,packageRoot,null,1024);
    assert.equal(proof.files,2);assert.ok(proof.artifacts.find(a=>a.path==='bin/native').critical);
    writeFileSync(join(packageRoot,'bin','native'),'other native bytes',{mode:0o755});
    await assert.rejects(verifyInstalledTar(tar,packageRoot,null,1024),/native_installed_artifact_digest_changed/);
  }finally{rmSync(root,{recursive:true,force:true});}
});

test('direct extraction writes exact bytes and Grok portable postinstall has no duplicate HOME binary',async()=>{
 const root=mkdtempSync(join(tmpdir(),'native-direct-test-'));
 try{
  const source=join(root,'package');mkdirSync(join(source,'bin'),{recursive:true});
  const bytes=Buffer.from('checked native binary');
  writeFileSync(join(source,'bin','grok.br'),brotliCompressSync(bytes));
  writeFileSync(join(source,'package.json'),'{}');
  const tar=join(root,'fixture.tgz');assert.equal(spawnSync('tar',['-czf',tar,'-C',root,'package']).status,0);
  const installed=join(root,'native'),proof=await verifyInstalledTar(tar,installed,null,1024,{extract:true});
  assert.equal(proof.files,2);assert.ok(proof.artifacts.find(a=>a.path==='bin/grok.br').critical);
  const own=join(root,'grok');mkdirSync(join(own,'bin'),{recursive:true});writeFileSync(join(own,'bin','grok'),'original launcher');
  const result=await grokPortableBinary(own,installed,proof,async()=>{});
  assert.equal(result.sha256,createHash('sha256').update(bytes).digest('hex'));
  assert.equal(realpathSync(join(own,'bin','grok')),join(own,'bin','grok-native'));
  assert.deepEqual(readFileSync(join(own,'bin','grok-native')),bytes);
 }finally{rmSync(root,{recursive:true,force:true});}
});
