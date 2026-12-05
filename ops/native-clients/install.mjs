/** Exact official native-client installation, only during authorized builds.
 * No account files or provider calls. Fresh prefix supported for a thin layer.
 */
import {createHash} from 'node:crypto';
import {createReadStream,createWriteStream, existsSync, lstatSync, mkdtempSync, mkdirSync, readFileSync, realpathSync, rmSync, writeFileSync, linkSync, symlinkSync, unlinkSync} from 'node:fs';
import {spawnSync} from 'node:child_process';
import {createGunzip,createBrotliDecompress} from 'node:zlib';
import {finished} from 'node:stream/promises';
import {once} from 'node:events';
import {setTimeout as sleep} from 'node:timers/promises';
import {basename, dirname, isAbsolute, join, relative, resolve, sep} from 'node:path';
import {tmpdir} from 'node:os';
import {pathToFileURL} from 'node:url';

const stable=/^\d+\.\d+\.\d+$/;
const hex=n=>new RegExp(`^[a-f0-9]{${n}}$`);
const safePackage=/^@[a-z0-9-]+\/[a-z0-9-]+$/;
const roleProviders={engine:['openai','anthropic','google','xai'],auto_patch:['openai','anthropic','google']};
const exactPackages={openai:['@openai/codex','codex'],anthropic:['@anthropic-ai/claude-code','claude'],
  google:['@google/gemini-cli','gemini'],xai:['@xai-official/grok','grok']};
const expectedLinuxAliases={openai:['@openai/codex-linux-x64'],anthropic:['@anthropic-ai/claude-code-linux-x64','@anthropic-ai/claude-code-linux-x64-musl'],
  google:['@lydell/node-pty-linux-x64'],xai:['@xai-official/grok-linux-x64']};
function need(ok,code){if(!ok)throw Error(code);}
const json=file=>JSON.parse(readFileSync(file,'utf8'));
const contained=(root,path)=>path===root||path.startsWith(root+sep);

function release(p,linux=false){
  const name=p.package.split('/').at(-1);
  need(safePackage.test(p.package) && (stable.test(p.version)||linux&&/^\d+\.\d+\.\d+-linux-x64$/.test(p.version)) &&
    p.tarball===`https://registry.npmjs.org/${p.package}/-/${name}-${p.version}.tgz` &&
    /^sha512-[A-Za-z0-9+/]{86}==$/.test(p.integrity)&&hex(40).test(p.shasum)&&hex(64).test(p.metadataSha256)&&
    Number.isSafeInteger(p.unpackedBytes)&&p.unpackedBytes>0&&p.unpackedBytes<=800*1024**2,'native_release_pin_invalid');
}
export function validatePins(m){
  need(m.contract==='rockingest.native-client-pins.v1'&&m.platform==='linux-x64-glibc'&&m.registry==='https://registry.npmjs.org'&&
    hex(64).test(m.officialLatestReceiptSha256)&&hex(64).test(m.officialLinuxReceiptSha256)&&Array.isArray(m.providers)&&
    new Set(m.providers.map(p=>p.provider)).size===4&&m.providers.length===4,'native_pin_manifest_invalid');
  for(const p of m.providers){
    need(exactPackages[p.provider]?.[0]===p.package&&exactPackages[p.provider]?.[1]===p.command&&
      JSON.stringify(p.roles)===JSON.stringify(p.provider==='xai'?['engine']:['engine','auto_patch'])&&
      typeof p.bin==='string'&&/^[\w./-]+$/.test(p.bin)&&!p.bin.split('/').includes('..')&&!isAbsolute(p.bin),'native_provider_pin_invalid');
    release(p);
    need(Array.isArray(p.linuxX64)&&JSON.stringify(p.linuxX64.map(x=>x.alias).sort())===JSON.stringify(expectedLinuxAliases[p.provider].slice().sort()),
      'native_platform_roster_changed');
    const deps=p.runtimeDependencies,expectedDeps=p.provider==='google'?['@lydell/node-pty']:p.provider==='xai'?['@iarna/toml']:[];
    need(hex(64).test(p.exactVersionMetadataSha256)&&Array.isArray(deps)&&JSON.stringify(deps.map(d=>d.package))===JSON.stringify(expectedDeps)&&
      p.postinstall===({anthropic:'node install.cjs',xai:'node bin/postinstall.js'}[p.provider]??null)&&
      JSON.stringify(p.omittedOptional)===JSON.stringify(p.provider==='google'?['@github/keytar','node-pty']:[]),'native_runtime_dependency_roster_changed');
    for(const d of deps){
      release(d);
      const supportedRange=d.kind==='regular'&&/^\^\d+\.\d+\.\d+$/.test(d.requested)
        &&d.version.split('.')[0]===d.requested.slice(1).split('.')[0]
        &&d.version.split('.').map(Number).reduce((n,v)=>n*1000000+v,0)>=d.requested.slice(1).split('.').map(Number).reduce((n,v)=>n*1000000+v,0);
      need(d.kind===(p.provider==='xai'?'regular':'optional_wrapper')&&
        (d.kind==='regular'?supportedRange:d.requested===d.version),'native_runtime_dependency_pin_invalid');
    }
    for(const o of p.linuxX64){
      release(o,true);
      need(o.alias!==p.package&&safePackage.test(o.alias)&&
        (o.libc===null||Array.isArray(o.libc)&&o.libc.length===1&&['glibc','musl'].includes(o.libc[0])),
        'native_platform_pin_invalid');
      if(p.provider==='openai')need(o.package===p.package&&o.version===p.version+'-linux-x64','native_codex_platform_pin_changed');
      if(['anthropic','xai'].includes(p.provider))need(o.package===o.alias&&o.version===p.version,'native_platform_version_changed');
    }
  }
  return m;
}

async function digestFile(file,alg='sha256'){
  const h=createHash(alg);for await(const b of createReadStream(file))h.update(b);return h.digest(alg==='sha512'?'base64':'hex');
}
function run(program,args,env,timeout){
  const result=spawnSync(program,args,{env,encoding:'utf8',timeout,maxBuffer:2*1024**2});
  need(result.status===0&&!result.error,'native_client_command_failed:'+basename(program));
  return result.stdout;
}
function cleanEnv(base,home,prefix,cache){
  return {PATH:prefix+'/bin:'+base.PATH,HOME:home,LANG:'C.UTF-8',LC_ALL:'C.UTF-8',TERM:'dumb',
    npm_config_cache:cache,npm_config_registry:'https://registry.npmjs.org',npm_config_audit:'false',npm_config_fund:'false',
    CODEX_HOME:join(home,'codex'),CLAUDE_CONFIG_DIR:join(home,'claude'),GROK_HOME:join(home,'grok')};
}
function ioPacer(){
  const rate=Number(process.env.ROCKINGEST_NATIVE_IO_MIB_PER_SECOND??4);
  need(Number.isFinite(rate)&&rate>=1&&rate<=16,'native_io_rate_invalid');
  let bytes=0,next=performance.now();
  return async n=>{
    bytes+=n;
    if(bytes<1024**2)return;
    const now=performance.now();next=Math.max(now,next)+bytes/(rate*1024**2)*1000;bytes=0;
    if(next>now)await sleep(Math.ceil(next-now));
  };
}
async function hashPaced(file,pace,algorithms=['sha256']){
  const hashes=algorithms.map(v=>createHash(v));let bytes=0;
  for await(const b of createReadStream(file,{highWaterMark:1024**2})){
    bytes+=b.length;for(const h of hashes)h.update(b);await pace(b.length);
  }
  return {bytes,hashes:hashes.map((h,i)=>h.digest(algorithms[i]==='sha512'?'base64':'hex'))};
}
export async function fetchTar(pin,stage,pace){
  const max=pin.unpackedBytes+8*1024**2,cache=process.env.ROCKINGEST_NATIVE_TARBALL_DIR;
  if(cache){
    const root=realpathSync(cache),file=join(root,pin.shasum+'.tgz');
    if(existsSync(file)){
      const st=lstatSync(file);need(st.isFile()&&st.size>0&&st.size<=max&&realpathSync(file)===file,'native_cached_tarball_invalid');
      const checked=await hashPaced(file,pace,['sha512','sha1']);
      need('sha512-'+checked.hashes[0]===pin.integrity&&checked.hashes[1]===pin.shasum,'native_cached_tarball_integrity_changed');
      return {file,temporary:false};
    }
  }
  const file=join(stage,pin.shasum+'.tgz'),h512=createHash('sha512'),h1=createHash('sha1');
  const response=await fetch(pin.tarball,{redirect:'error',signal:AbortSignal.timeout(25*60*1000),headers:{'accept':'application/octet-stream'}});
  need(response.status===200&&response.body,'native_official_tarball_unavailable');
  const length=response.headers.get('content-length');
  if(length!==null)need(/^\d+$/.test(length)&&Number(length)>0&&Number(length)<=max,'native_official_tarball_size_refused');
  const output=createWriteStream(file,{flags:'wx',mode:0o600,highWaterMark:1024**2});let written=0;
  // Write each verified-source stream once. No npm pack/cache/repacking and
  // no per-file fsync; the guarded Docker layer is the durability boundary.
  try{
    for await(const value of response.body){
      const chunk=Buffer.from(value);written+=chunk.length;need(written<=max,'native_official_tarball_size_refused');
      h512.update(chunk);h1.update(chunk);
      if(!output.write(chunk))await once(output,'drain');
      await pace(chunk.length);
    }
    output.end();await finished(output);
  }catch(error){output.destroy();throw error;}
  need(written>0&&(length===null||written===Number(length))&&'sha512-'+h512.digest('base64')===pin.integrity&&h1.digest('hex')===pin.shasum,
    'native_official_tarball_integrity_changed');
  return {file,temporary:true};
}

function packageRoot(globalRoot,owner,alias){
  const roots=[join(owner,'node_modules',alias),join(globalRoot,alias)].filter(p=>existsSync(join(p,'package.json')));
  need(roots.length===1,'native_platform_install_missing_or_ambiguous');
  const root=realpathSync(roots[0]);need(contained(globalRoot,root),'native_platform_install_outside_prefix');return root;
}
function tarString(buf,start,end){return buf.subarray(start,end).toString('utf8').replace(/\0.*$/s,'');}
function number(buf,start,end){const s=tarString(buf,start,end).trim();need(/^[0-7]+$/.test(s),'native_tar_header_invalid');return parseInt(s,8);}
function paxPath(raw){
  let i=0,path;
  while(i<raw.length){
    const j=raw.indexOf(32,i);need(j>i,'native_tar_pax_invalid');const n=Number(raw.subarray(i,j).toString());
    need(Number.isSafeInteger(n)&&n>j-i&&i+n<=raw.length,'native_tar_pax_invalid');
    const item=raw.subarray(j+1,i+n-1).toString('utf8');if(item.startsWith('path='))path=item.slice(5);i+=n;
  }
  return path;
}
/** Hash archive and installed regular bytes in a single decompression pass.
 * Native platform packages are verified in full (no extraction/copies).
 */
export async function verifyInstalledTar(tar,root,selected=null,maxBytes=800*1024**2,{extract=false,pace=async()=>{}}={}){
  if(extract)mkdirSync(root,{recursive:false,mode:0o755});
  root=realpathSync(root);
  const stream=createReadStream(tar).pipe(createGunzip());
  const it=stream[Symbol.asyncIterator]();let chunk=Buffer.alloc(0),at=0,count=0,total=0,extended=null,ended=false;
  async function take(n,hash=null,collect=false,output=null){
    const pieces=[];while(n){if(at===chunk.length){const value=await it.next();need(!value.done,'native_tar_truncated');chunk=value.value;at=0;}
      const size=Math.min(n,chunk.length-at),part=chunk.subarray(at,at+size);if(hash)hash.update(part);if(collect)pieces.push(part);
      if(output){if(!output.write(part))await once(output,'drain');await pace(part.length);}
      at+=size;n-=size;
    }return collect?Buffer.concat(pieces):null;
  }
  const files=[];const seen=new Set();
  try{
    while(true){
      const header=await take(512,null,true);
      if(header.every(x=>x===0)){ended=true;break;}
      need(++count<=30000,'native_tar_entry_bound');
      const size=number(header,124,136),type=String.fromCharCode(header[156]||48),pad=(512-size%512)%512;
      total+=size;need(total<=maxBytes+8*1024**2,'native_tar_unpack_bound');
      if(type==='x'||type==='L'){
        need(size<=65536,'native_tar_metadata_bound');const raw=await take(size,null,true);await take(pad);
        extended=type==='x'?paxPath(raw):raw.toString('utf8').replace(/\0.*$/s,'');continue;
      }
      const pre=tarString(header,345,500),name=extended??(pre?pre+'/':'')+tarString(header,0,100);
      extended=null;
      need(name.startsWith('package/')&&!name.includes('\\')&&!name.split('/').some(x=>x==='..'||x==='.'),'native_tar_path_invalid');
      const rel=name.slice(8);
      if(type==='5'){if(extract&&rel)mkdirSync(join(root,rel),{recursive:true,mode:0o755});await take(size+pad);continue;}
      need(type==='0'||type==='7','native_tar_special_entry_refused');
      need(rel.length>0&&!seen.has(rel),'native_tar_duplicate_entry');seen.add(rel);
      if(selected!==null&&!selected.has(rel)){await take(size+pad);continue;}
      const target=join(root,rel),mode=number(header,100,108),critical=Boolean(mode&0o111)||/\.(node|so|wasm|br)$/.test(rel);
      need(contained(root,target)&&!(mode&0o7000),'native_tar_file_mode_refused');
      const h=createHash('sha256');
      if(extract){
        mkdirSync(dirname(target),{recursive:true,mode:0o755});
        const out=createWriteStream(target,{flags:'wx',mode:(mode&0o755)|0o644,highWaterMark:1024**2});
        try{await take(size,h,false,out);out.end();await finished(out);}catch(error){out.destroy();throw error;}
      }else await take(size,h);
      await take(pad);const sha256=h.digest('hex'),real=realpathSync(target),st=lstatSync(target);
      need(real===target&&contained(root,real)&&st.isFile()&&st.size===size,'native_installed_artifact_changed:'+rel);
      if(!extract)need(await digestFile(target)===sha256,'native_installed_artifact_digest_changed:'+rel);
      files.push({path:rel,bytes:size,sha256,critical});
    }
    need(ended&&files.length>0&&(selected===null||files.length===selected.size),'native_tar_expected_files_missing');
    files.sort((a,b)=>a.path.localeCompare(b.path));
    return {files:files.length,bytes:files.reduce((n,x)=>n+x.bytes,0),treeSha256:createHash('sha256').update(JSON.stringify(files)).digest('hex'),
      // Native executable sha can be checked against this exact tar roster.
      artifacts:files};
  }finally{stream.destroy();}
}
function binVersion(p,stdout){
  const text=stdout.trim();const versions=text.match(/\b\d+\.\d+\.\d+\b/g)??[];
  need(text.length<=256&&versions.length===1&&versions[0]===p.version,'native_cli_version_mismatch:'+p.command);
  return versions[0];
}
async function extractPinned(pin,destination,stage,pace){
  mkdirSync(dirname(destination),{recursive:true,mode:0o755});
  need(!existsSync(destination),'native_package_destination_present');
  const {file,temporary}=await fetchTar(pin,stage,pace);
  try{
    const proof=await verifyInstalledTar(file,destination,null,pin.unpackedBytes,{extract:true,pace});
    const meta=json(join(destination,'package.json'));
    need(meta.name===pin.package&&meta.version===pin.version,'native_extracted_package_identity_changed');
    return proof;
  }finally{if(temporary)unlinkSync(file);}
}
function artifact(proof,path){const f=proof.artifacts.find(x=>x.path===path);need(f,'native_declared_binary_missing:'+path);return f;}
function summary(proof,base){
  const {artifacts,...rest}=proof;
  return {...base,...rest,criticalArtifacts:artifacts.filter(x=>base.kind!=='platform'||x.critical).map(({path,bytes,sha256})=>({path,bytes,sha256}))};
}
export async function grokPortableBinary(own,platform,proof,pace){
  // Official postinstall 1.0.104's portable npm link, without writing a
  // second native executable or user config into a separate HOME.
  const compressed='bin/grok.br',src=join(platform,compressed),f=artifact(proof,compressed);
  const checked=await hashPaced(src,pace);need(checked.bytes===f.bytes&&checked.hashes[0]===f.sha256,'native_grok_brotli_changed');
  const native=join(own,'bin','grok-native'),out=createWriteStream(native,{flags:'wx',mode:0o755,highWaterMark:1024**2});
  const h=createHash('sha256');let bytes=0;
  try{
    for await(const chunk of createReadStream(src).pipe(createBrotliDecompress())){
      bytes+=chunk.length;need(bytes<=512*1024**2,'native_grok_expansion_bound');h.update(chunk);
      if(!out.write(chunk))await once(out,'drain');await pace(chunk.length);
    }
    out.end();await finished(out);
  }catch(error){out.destroy();throw error;}
  need(bytes>0,'native_grok_expansion_empty');
  const sha=h.digest('hex');
  unlinkSync(join(own,'bin','grok'));symlinkSync('./grok-native',join(own,'bin','grok'));
  return {bytes,sha256:sha};
}
export async function install({role,prefix,pins,unitProvider=null}){
  need(Object.hasOwn(roleProviders,role)&&isAbsolute(prefix)&&process.platform==='linux'&&process.arch==='x64'&&
       process.report.getReport().header.glibcVersionRuntime,'native_install_platform_or_role_refused');
  const raw=readFileSync(pins),manifest=validatePins(JSON.parse(raw)),pinSha256=createHash('sha256').update(raw).digest('hex');
  mkdirSync(prefix,{recursive:true,mode:0o755});prefix=realpathSync(prefix);
  const stage=mkdtempSync(join(tmpdir(),'rockingest-native-client-')),home=join(stage,'home'),env=cleanEnv(process.env,home,prefix,join(stage,'unused-cache')),pace=ioPacer();
  mkdirSync(home,{mode:0o700});
  try{
    const roster=manifest.providers.filter(p=>p.roles.includes(role));
    need(JSON.stringify(roster.map(p=>p.provider))===JSON.stringify(roleProviders[role]),'native_role_pin_roster_changed');
    need(unitProvider===null||roleProviders[role].includes(unitProvider),'native_install_unit_provider_invalid');
    const packages=unitProvider===null?roster:roster.filter(p=>p.provider===unitProvider);
    const globalRoot=join(prefix,'lib/node_modules');mkdirSync(globalRoot,{recursive:true,mode:0o755});mkdirSync(join(prefix,'bin'),{recursive:true,mode:0o755});
    const results=[];
    for(const p of packages){
      const own=join(globalRoot,p.package);
      const primary=await extractPinned(p,own,stage,pace),meta=json(join(own,'package.json'));
      need(meta.bin?.[p.command]===p.bin&&(meta.scripts?.postinstall??null)===p.postinstall,'native_official_package_entry_changed');
      const regular=Object.fromEntries(p.runtimeDependencies.filter(x=>x.kind==='regular').map(x=>[x.package,x.requested]));
      need(JSON.stringify(meta.dependencies??{})===JSON.stringify(regular),'native_regular_dependency_roster_changed');
      const installed=[],nativeProof=[];
      for(const d of p.runtimeDependencies){
        if(d.kind==='optional_wrapper')need(meta.optionalDependencies?.[d.package]===d.requested,'native_optional_wrapper_changed');
        const dst=join(own,'node_modules',d.package),proof=await extractPinned(d,dst,stage,pace),md=json(join(dst,'package.json'));
        need(Object.keys(md.dependencies??{}).length===0,'native_unpinned_transitive_dependency');
        installed.push(summary(proof,{alias:d.package,package:d.package,version:d.version,kind:d.kind}));
      }
      for(const o of p.linuxX64){
        if(o.libc!==null&&!o.libc.includes('glibc'))continue;
        const wanted=meta.optionalDependencies?.[o.alias];
        need(wanted===o.version||wanted==='npm:'+o.package+'@'+o.version,'native_official_platform_dependency_changed');
        const dst=join(own,'node_modules',o.alias),proof=await extractPinned(o,dst,stage,pace);
        need(Object.keys(json(join(dst,'package.json')).dependencies??{}).length===0,'native_unpinned_platform_dependency');
        nativeProof.push({root:dst,proof,alias:o.alias});installed.push(summary(proof,{alias:o.alias,package:o.package,version:o.version,kind:'platform'}));
      }
      const declared=join(own,p.bin);let executable;
      if(p.provider==='anthropic'){
        const n=nativeProof.find(x=>x.alias==='@anthropic-ai/claude-code-linux-x64'),f=artifact(n.proof,'claude');
        unlinkSync(declared);linkSync(join(n.root,'claude'),declared);executable=f;
      }else if(p.provider==='xai'){
        const n=nativeProof.find(x=>x.alias==='@xai-official/grok-linux-x64');
        executable=await grokPortableBinary(own,n.root,n.proof,pace);
      }else executable=artifact(primary,p.bin);
      const bin=join(prefix,'bin',p.command);need(!existsSync(bin),'native_global_bin_present');
      symlinkSync(relative(dirname(bin),declared),bin);
      const real=realpathSync(bin);need(contained(globalRoot,real),'native_global_bin_outside_prefix');
      const observed=await hashPaced(real,pace);
      need(observed.bytes===executable.bytes&&observed.hashes[0]===executable.sha256,'native_installed_executable_digest_changed');
      const version=binVersion(p,run(bin,['--version'],env,30000));
      results.push({provider:p.provider,package:p.package,version,command:p.command,declaredBin:p.bin,
        actualBin:relative(prefix,real),executableSha256:executable.sha256,platformPackages:installed});
    }
    if(unitProvider!==null){
      need(results.length===1&&results[0].provider===unitProvider,'native_install_unit_identity');
      return {contract:'rockingest.native-client-build-unit.v1',role,platform:manifest.platform,pinSha256,provider:results[0]};
    }
    const receipt={contract:'rockingest.native-client-build.v1',role,platform:manifest.platform,pinSha256,providers:results};
    const dest=join(prefix,'share','rockingest','native-client-build.json');mkdirSync(dirname(dest),{recursive:true,mode:0o755});
    writeFileSync(dest,JSON.stringify(receipt,null,2)+'\n',{flag:'wx',mode:0o644});
    return receipt;
  }finally{rmSync(stage,{recursive:true,force:true});}
}

export async function verifyRuntime({role,prefix,pins}){
  need(Object.hasOwn(roleProviders,role)&&isAbsolute(prefix),'native_runtime_role_refused');
  prefix=realpathSync(prefix);
  const raw=readFileSync(pins),manifest=validatePins(JSON.parse(raw)),pinSha256=createHash('sha256').update(raw).digest('hex');
  const receiptFile=join(prefix,'share','rockingest','native-client-build.json'),receipt=json(receiptFile);
  const expected=manifest.providers.filter(p=>p.roles.includes(role));
  need(receipt.contract==='rockingest.native-client-build.v1'&&receipt.role===role&&receipt.platform===manifest.platform&&receipt.pinSha256===pinSha256&&
    JSON.stringify(receipt.providers.map(p=>p.provider))===JSON.stringify(roleProviders[role]),'native_runtime_build_receipt_changed');
  const stage=mkdtempSync(join(tmpdir(),'rockingest-native-probe-'));
  try{
    const env=cleanEnv(process.env,stage,prefix,join(stage,'cache')),globalRoot=realpathSync(join(prefix,'lib/node_modules')),pace=ioPacer();
    const providers=[],seenHashes=new Map();
    async function runtimeHash(path){
      const st=lstatSync(path,{bigint:true}),key=[st.dev,st.ino,st.size,st.mtimeNs].join(':');
      if(!seenHashes.has(key))seenHashes.set(key,(await hashPaced(path,pace)).hashes[0]);
      return seenHashes.get(key);
    }
    for(const p of expected){
      const r=receipt.providers.find(x=>x.provider===p.provider),own=realpathSync(join(globalRoot,p.package)),meta=json(join(own,'package.json'));
      need(r.package===p.package&&r.version===p.version&&r.command===p.command&&r.declaredBin===p.bin&&
         meta.name===p.package&&meta.version===p.version&&meta.bin?.[p.command]===p.bin,'native_runtime_package_changed');
      const bin=join(prefix,'bin',p.command),real=realpathSync(bin);
      need(real===realpathSync(join(own,p.bin))&&contained(globalRoot,real)&&relative(prefix,real)===r.actualBin&&
        await runtimeHash(real)===r.executableSha256,'native_runtime_executable_changed:'+p.command);
      const required=[...p.runtimeDependencies.map(x=>({...x,alias:x.package})),...p.linuxX64.filter(x=>x.libc===null||x.libc.includes('glibc'))];
      need(Array.isArray(r.platformPackages)&&r.platformPackages.length===required.length,'native_runtime_platform_roster_changed');
      for(const o of required){
        const stored=r.platformPackages.find(x=>x.alias===o.alias);
        need(stored&&stored.package===o.package&&stored.version===o.version&&Array.isArray(stored.criticalArtifacts)&&(stored.criticalArtifacts.length>0||o.kind==='regular'||o.kind==='optional_wrapper'),
          'native_runtime_platform_receipt_changed');
        const installed=packageRoot(globalRoot,own,o.alias),m=json(join(installed,'package.json'));
        need(m.name===o.package&&m.version===o.version,'native_runtime_platform_version_changed');
        for(const f of stored.criticalArtifacts){
          const path=join(installed,f.path);need(realpathSync(path)===path&&contained(installed,path)&&lstatSync(path).isFile()&&
            lstatSync(path).size===f.bytes&&await runtimeHash(path)===f.sha256,'native_runtime_platform_artifact_changed');
        }
      }
      providers.push({provider:p.provider,version:binVersion(p,run(bin,['--version'],env,30000)),executableSha256:r.executableSha256});
    }
    return {contract:'rockingest.native-client-runtime.v1',role,pinSha256,buildReceiptSha256:await digestFile(receiptFile),providers};
  }finally{rmSync(stage,{recursive:true,force:true});}
}
if(process.argv[1]&&import.meta.url===pathToFileURL(resolve(process.argv[1])).href){
  const args=process.argv.slice(2),verify=args[0]==='verify',unit=args[0]==='unit';if(verify||unit)args.shift();
  const [role,prefix,pins,provider]=args;
  try{need(args.length===(unit?4:3),'native_install_cli_invalid');console.log(JSON.stringify(await (verify?verifyRuntime:install)({role,prefix,pins,unitProvider:unit?provider:null}))); }
  catch(error){console.error(String(error.message??'native_install_refused').slice(0,240));process.exitCode=1;}
}
