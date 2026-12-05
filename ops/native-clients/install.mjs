/** Exact official native-client installation, only during authorized builds.
 * No account files or provider calls. Fresh prefix supported for a thin layer.
 */
import {createHash} from 'node:crypto';
import {createReadStream, existsSync, lstatSync, mkdtempSync, mkdirSync, readFileSync, realpathSync, rmSync, writeFileSync} from 'node:fs';
import {spawnSync} from 'node:child_process';
import {createGunzip} from 'node:zlib';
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
async function pack(pin,stage,env){
  const output=run('npm',['pack','--json','--ignore-scripts','--pack-destination',stage,pin.tarball],env,300000);
  const docs=JSON.parse(output);need(Array.isArray(docs)&&docs.length===1,'native_npm_pack_invalid');
  const p=docs[0],name=p.filename;need(typeof name==='string'&&basename(name)===name&&/^[a-zA-Z0-9._-]+\.tgz$/.test(name)&&
    p.integrity===pin.integrity&&p.shasum===pin.shasum,'native_npm_pack_identity_changed');
  const file=join(stage,name),st=lstatSync(file);need(st.isFile()&&st.size>0&&st.size<=pin.unpackedBytes+8*1024**2,'native_tarball_size_changed');
  need('sha512-'+await digestFile(file,'sha512')===pin.integrity&&await digestFile(file,'sha1')===pin.shasum,'native_tarball_integrity_changed');
  return file;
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
export async function verifyInstalledTar(tar,root,selected=null,maxBytes=800*1024**2){
  root=realpathSync(root);
  const stream=createReadStream(tar).pipe(createGunzip());
  const it=stream[Symbol.asyncIterator]();let chunk=Buffer.alloc(0),at=0,count=0,total=0,extended=null,ended=false;
  async function take(n,hash=null,collect=false){
    const pieces=[];while(n){if(at===chunk.length){const value=await it.next();need(!value.done,'native_tar_truncated');chunk=value.value;at=0;}
      const size=Math.min(n,chunk.length-at),part=chunk.subarray(at,at+size);if(hash)hash.update(part);if(collect)pieces.push(part);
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
      if(type==='5'){await take(size+pad);continue;}
      need(type==='0'||type==='7','native_tar_special_entry_refused');
      need(rel.length>0&&!seen.has(rel),'native_tar_duplicate_entry');seen.add(rel);
      if(selected!==null&&!selected.has(rel)){await take(size+pad);continue;}
      const target=join(root,rel),real=realpathSync(target),st=lstatSync(target);
      need(real===target&&contained(root,real)&&st.isFile()&&st.size===size,'native_installed_artifact_changed:'+rel);
      const h=createHash('sha256');await take(size,h);await take(pad);const sha256=h.digest('hex');
      need(await digestFile(target)===sha256,'native_installed_artifact_digest_changed:'+rel);
      files.push({path:rel,bytes:size,sha256,critical:Boolean(number(header,100,108)&0o111)||/\.(node|so|wasm)$/.test(rel)});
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
export async function install({role,prefix,pins}){
  need(Object.hasOwn(roleProviders,role)&&isAbsolute(prefix)&&process.platform==='linux'&&process.arch==='x64'&&
       process.report.getReport().header.glibcVersionRuntime,'native_install_platform_or_role_refused');
  const raw=readFileSync(pins),manifest=validatePins(JSON.parse(raw)),pinSha256=createHash('sha256').update(raw).digest('hex');
  mkdirSync(prefix,{recursive:true});prefix=realpathSync(prefix);
  const stage=mkdtempSync(join(tmpdir(),'rockingest-native-client-')),home=join(stage,'home'),cache=join(stage,'cache'),env=cleanEnv(process.env,home,prefix,cache);
  mkdirSync(home,{mode:0o700});mkdirSync(cache,{mode:0o700});
  try{
    const packages=manifest.providers.filter(p=>p.roles.includes(role));
    need(JSON.stringify(packages.map(p=>p.provider))===JSON.stringify(roleProviders[role]),'native_role_pin_roster_changed');
    const root=resolve(run('npm',['root','--global','--prefix',prefix],env,30000).trim());
    need(contained(prefix,root),'native_global_root_outside_prefix');
    for(const p of packages)need(!existsSync(join(root,p.package)),'native_install_prefix_already_contains_client');
    const downloads=new Map();
    for(const p of packages){
      downloads.set(p.package,await pack(p,stage,env));
      for(const o of p.linuxX64)if(o.libc===null||o.libc.includes('glibc'))downloads.set(o.alias,await pack(o,stage,env));
    }
    const args=['install','--global','--prefix',prefix,'--no-audit','--no-fund','--prefer-offline'];
    if(role==='auto_patch')args.push('--allow-scripts=@anthropic-ai/claude-code');
    run('npm',[...args,...packages.map(p=>downloads.get(p.package))],env,900000);
    const globalRoot=realpathSync(root),results=[];
    for(const p of packages){
      const own=realpathSync(join(globalRoot,p.package)),meta=json(join(own,'package.json'));
      need(contained(globalRoot,own)&&meta.name===p.package&&meta.version===p.version&&meta.bin?.[p.command]===p.bin,'native_installed_package_changed:'+p.command);
      const native=[];let artifactShas=new Set();
      for(const o of p.linuxX64){
        if(o.libc!==null&&!o.libc.includes('glibc')){
          need(!existsSync(join(own,'node_modules',o.alias,'package.json'))&&!existsSync(join(globalRoot,o.alias,'package.json')),'native_unexpected_musl_artifact');continue;
        }
        const r=packageRoot(globalRoot,own,o.alias),m=json(join(r,'package.json'));
        need(m.name===o.package&&m.version===o.version,'native_optional_package_version_changed:'+o.alias);
        const proof=await verifyInstalledTar(downloads.get(o.alias),r,null,o.unpackedBytes);
        for(const x of proof.artifacts)artifactShas.add(x.sha256);
        const {artifacts,...summary}=proof;native.push({alias:o.alias,package:o.package,version:o.version,...summary,criticalArtifacts:artifacts.filter(x=>x.critical).map(({path,bytes,sha256})=>({path,bytes,sha256}))});
      }
      const declared=join(own,p.bin),bin=join(prefix,'bin',p.command),real=realpathSync(bin);
      need(real===realpathSync(declared)&&contained(globalRoot,real),'native_declared_bin_changed:'+p.command);
      const executableSha256=await digestFile(real);
      if(p.provider==='anthropic'){
        need(artifactShas.has(executableSha256),'native_claude_launcher_not_verified_platform_artifact');
      }else{
        const proof=await verifyInstalledTar(downloads.get(p.package),own,new Set([p.bin]),p.unpackedBytes);
        need(proof.artifacts[0].sha256===executableSha256,'native_declared_bin_digest_changed');
      }
      const version=binVersion(p,run(bin,['--version'],env,30000));
      results.push({provider:p.provider,package:p.package,version,command:p.command,declaredBin:p.bin,
                    actualBin:relative(prefix,real),executableSha256,platformPackages:native});
    }
    const receipt={contract:'rockingest.native-client-build.v1',role,platform:manifest.platform,pinSha256,providers:results};
    const dest=join(prefix,'share','rockingest','native-client-build.json');mkdirSync(dirname(dest),{recursive:true});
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
    const env=cleanEnv(process.env,stage,prefix,join(stage,'cache')),globalRoot=realpathSync(join(prefix,'lib/node_modules'));
    const providers=[];
    for(const p of expected){
      const r=receipt.providers.find(x=>x.provider===p.provider),own=realpathSync(join(globalRoot,p.package)),meta=json(join(own,'package.json'));
      need(r.package===p.package&&r.version===p.version&&r.command===p.command&&r.declaredBin===p.bin&&
         meta.name===p.package&&meta.version===p.version&&meta.bin?.[p.command]===p.bin,'native_runtime_package_changed');
      const bin=join(prefix,'bin',p.command),real=realpathSync(bin);
      need(real===realpathSync(join(own,p.bin))&&contained(globalRoot,real)&&relative(prefix,real)===r.actualBin&&
        await digestFile(real)===r.executableSha256,'native_runtime_executable_changed:'+p.command);
      const required=p.linuxX64.filter(x=>x.libc===null||x.libc.includes('glibc'));
      need(Array.isArray(r.platformPackages)&&r.platformPackages.length===required.length,'native_runtime_platform_roster_changed');
      for(const o of required){
        const stored=r.platformPackages.find(x=>x.alias===o.alias);
        need(stored&&stored.package===o.package&&stored.version===o.version&&Array.isArray(stored.criticalArtifacts)&&stored.criticalArtifacts.length>0,
          'native_runtime_platform_receipt_changed');
        const installed=packageRoot(globalRoot,own,o.alias),m=json(join(installed,'package.json'));
        need(m.name===o.package&&m.version===o.version,'native_runtime_platform_version_changed');
        for(const f of stored.criticalArtifacts){
          const path=join(installed,f.path);need(realpathSync(path)===path&&contained(installed,path)&&lstatSync(path).isFile()&&
            lstatSync(path).size===f.bytes&&await digestFile(path)===f.sha256,'native_runtime_platform_artifact_changed');
        }
      }
      providers.push({provider:p.provider,version:binVersion(p,run(bin,['--version'],env,30000)),executableSha256:r.executableSha256});
    }
    return {contract:'rockingest.native-client-runtime.v1',role,pinSha256,buildReceiptSha256:await digestFile(receiptFile),providers};
  }finally{rmSync(stage,{recursive:true,force:true});}
}
if(process.argv[1]&&import.meta.url===pathToFileURL(resolve(process.argv[1])).href){
  const args=process.argv.slice(2),verify=args[0]==='verify';if(verify)args.shift();
  const [role,prefix,pins]=args;
  try{need(args.length===3,'native_install_cli_invalid');console.log(JSON.stringify(await (verify?verifyRuntime:install)({role,prefix,pins}))); }
  catch(error){console.error(String(error.message??'native_install_refused').slice(0,240));process.exitCode=1;}
}
