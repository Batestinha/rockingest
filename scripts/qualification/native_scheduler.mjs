#!/usr/bin/env node
// Host orchestration only: native Platform scheduling/execution, isolated names
// and paths. No Rockingest application code executes outside its containers.
import assert from 'node:assert/strict';
import {spawnSync} from 'node:child_process';
import {createHash} from 'node:crypto';
import {appendFileSync, existsSync, readFileSync, realpathSync, writeFileSync} from 'node:fs';
import {mkdir} from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import {fileURLToPath, pathToFileURL} from 'node:url';

const configFile = path.resolve(process.argv[2]);
const mode = process.argv[3];
const cfg = JSON.parse(readFileSync(configFile));
assert.equal(process.getuid(), 0, 'the native host executor requires root');
assert.match(cfg.name, /^rockingest-e2e-[a-f0-9]{12}$/);
assert.equal(realpathSync(cfg.root), cfg.root);
assert.ok(configFile.startsWith(cfg.root + '/'));
const hostModule = name => import(pathToFileURL(path.join(cfg.platform, 'ops/host-portability', name)));
const {schedule, observeWorkload} = await hostModule('work-scheduler.mjs');
const {executeRequest} = await hostModule('work-executor.mjs');
const {dispatchAutomaticWork, validatePendingWork} = await hostModule('heavy-work-dispatch.mjs');
const profile = JSON.parse(readFileSync(cfg.profile));
const releaseSet = {services: ['rockingest', 'rockdev'].map(name => ({name, enabled: true}))};
const releaseSha256 = createHash('sha256').update(JSON.stringify(releaseSet)).digest('hex');
const stateFile = path.join(cfg.root, 'faults.json');
const state = () => existsSync(stateFile) ? JSON.parse(readFileSync(stateFile)) : {};
const record = value => appendFileSync(path.join(cfg.root, 'scheduler.jsonl'), JSON.stringify({at:new Date().toISOString(), ...value})+'\n');
const unit = lane => `${cfg.name}-${lane}-executor`;
const slice = lane => {
  const name=cfg.slices?.[lane];
  assert.equal(name,cfg.name.replaceAll('-','')+'-'+lane+'.slice','unbound lane slice');
  return name;
};
const container = lane => `${cfg.name}-${lane}-job`;
const checked = (binary,args,options={}) => {
  const result=spawnSync(binary,args,{encoding:'utf8',timeout:30000,...options});
  if(result.error || result.status!==0)throw new Error(`${binary} failed: ${result.stderr || result.error?.message}`);
  return result.stdout;
};

// The adapter changes only deployment locations/resource identities. The native
// scheduler still discovers, ranks, admits, claims and launches every job; the
// native executor performs image preflight, locking and durable result handling.
function execute(binary, original, options={}) {
  let args=[...original];
  const commandOptions={...options};
  if(commandOptions.cwd)commandOptions.cwd=cfg.root;
  if(binary==='/usr/bin/systemd-run'){
    const lane=args.find(arg=>arg.startsWith('--unit='))?.match(/work-(heavy|light)-job$/)?.[1];
    assert.ok(lane,'unexpected systemd unit');
    const boundary=args.indexOf('/usr/local/libexec/topomare-work-executor');
    assert.ok(boundary>0);
    assert.deepEqual(args.filter(arg=>/^--property=(?:On(?:Success|Failure)|ExecStopPost)=/.test(arg)),
      ['--property=ExecStopPost=-/usr/bin/systemctl --no-block start topomare-heavy-work.service'], 'unbound completion notification');
    args=[...args.slice(0,boundary).map(arg=>
      arg.startsWith('--unit=')?`--unit=${unit(lane)}`:
      arg==='--property=ExecStopPost=-/usr/bin/systemctl --no-block start topomare-heavy-work.service'?
        `--property=ExecStopPost=-/usr/bin/systemctl --no-block start ${cfg.name}-scheduler.service`:
      arg==='--property=PrivateTmp=yes'?'--property=PrivateTmp=no':
      arg.startsWith('--property=ReadWritePaths=')?`--property=ReadWritePaths=${cfg.root}`:arg),
      `--slice=${slice(lane)}`,
      process.execPath,fileURLToPath(import.meta.url),configFile,'execute',...args.slice(boundary+1)];
    record({event:'launch',lane,requestId:args[args.indexOf('--request-id')+1]});
  }else if(binary==='/usr/bin/systemctl'){
    args=args.map(arg=>arg.replace(/^topomare-work-(heavy|light)-job\.service$/,(_,lane)=>unit(lane)+'.service')
      .replace(/^topomare-work-(heavy|light)\.slice$/,(_,lane)=>slice(lane)));
  }else if(binary==='/usr/bin/flock'){
    assert.equal(args[0],'--shared');
    assert.equal(args[1],'/run/lock/rockingest-direct-release.lock');
    assert.equal(args[2],'/usr/bin/docker');
    const mapped=dockerArguments(args.slice(3));
    args=['--shared',path.join(cfg.root,'release.lock'),'/usr/bin/docker',...mapped];
  }else if(binary==='/usr/bin/docker'){
    args=dockerArguments(args);
  }else throw new Error(`Unexpected native host command: ${binary}`);
  return spawnSync(binary,args,commandOptions);
}

function dockerArguments(args){
  args=args.map(arg=>arg.replace(/^topomare-(heavy|light)-job$/,(_,lane)=>container(lane))
    .replace(/^name=\^\/topomare-(heavy|light)-job\$$/,(_,lane)=>`name=^/${container(lane)}$`));
  if(args[0]==='compose'){
    args=args.map((arg,i)=>{
      if(args[i-1]==='--env-file')return cfg.environment;
      if(args[i-1]==='--file'){
        if(arg==='ops/production/compose.heavy.yaml')return cfg.heavyCompose;
        if(arg===cfg.compose)return arg;
        if(arg.startsWith('/etc/topomare/')||arg==='ops/production/compose.agent-sandbox.yaml')return cfg.emptyCompose;
        throw new Error('Unmapped Compose source: '+arg);
      }
      return arg;
    });
    if(args.includes('run')){
      const index=args.indexOf('run');
      args.splice(index+1,0,'--label',`rockingest.qualification=${cfg.name}`);
    }
  }else if(args[0]==='rm'){
    for(const id of args.slice(1).filter(arg=>!arg.startsWith('-'))){
      const owner=checked('/usr/bin/docker',['inspect','--format','{{index .Config.Labels "rockingest.qualification"}}',id]).trim();
      assert.equal(owner,cfg.name,'never remove a container owned by another task');
    }
  }
  return args;
}

function readPending({app}){
  if(app==='rockingest'){
    const raw=checked('/usr/bin/docker',['exec','--user','62005:62005','--env','NODE_ENV=production','--workdir','/app',cfg.api,
      'node','--max-old-space-size=96','/app/ops/production/pending-heavy-work.mjs'],{maxBuffer:32768});
    const jobs=validatePendingWork(app,raw);
    const suppress=state().negativeControl==='suppress-web-discovery';
    if(suppress){
      for(const cls of ['foreground','background'])jobs['rockingest-web-extraction'][cls].queued=0;
    }
    if(state().withholdProviderWork){
      for(const name of ['rockingest-runtime-review','rockingest-topo-records','rockingest-candidate-review']){
        for(const cls of ['foreground','background'])jobs[name][cls].queued=0;
      }
    }
    return jobs;
  }
  assert.equal(app,'rockdev');
  if(state().providerDiscoveryFailure==='rockdev')throw new Error('Injected RockDev pending-work probe failure');
  const jobs=Object.fromEntries(['acquisition','source-refresh','detector','export','map-pack'].map(name=>[
    'rockdev-'+name,{foreground:{queued:0,active:0,oldestQueuedAt:null},
      background:{queued:name==='detector'&&state().competingWork?1:0,active:0,oldestQueuedAt:null},lastCompletedAt:null}]));
  return validatePendingWork(app,JSON.stringify({schemaVersion:'topomare.pending-work.v2',app,jobs}));
}

const options={profile,releaseSet,releaseSha256,profileFile:cfg.profile,releaseFile:configFile,execute,
  fairnessFile:path.join(cfg.root,'fairness.json'),
  dispatchWork:args=>dispatchAutomaticWork({...args,readPending}),
  // Fault injection can withhold capacity, never relax the real host gates.
  readMeminfo:()=>{
    const real=Number(readFileSync('/proc/meminfo','utf8').match(/^MemAvailable:\s+(\d+)/m)[1]);
    return `MemAvailable: ${Math.min(real,state().memoryAvailableKiB??real)} kB\n`;
  },
  readIoPressure:()=>{
    const real=Number(readFileSync('/proc/pressure/io','utf8').match(/^full avg10=([\d.]+)/m)[1]);
    return `full avg10=${Math.max(real,state().ioPressure??0)} avg60=0 avg300=0 total=0\n`;
  },
  loadavg:()=>[Math.max(os.loadavg()[0],state().load1??0),0,0],
};

if(mode==='execute'){
  const value=name=>process.argv[process.argv.indexOf(name)+1];
  const receipt=await executeRequest({...options,requestId:value('--request-id'),lane:value('--lane')});
  record({event:'result',receipt});
  if(receipt.status!=='succeeded')process.exitCode=1;
}else if(mode==='tick'){
  const result=await(state().admissionPaused?observeWorkload(options):schedule(options));
  record({event:'tick',launched:result.launched??[],summary:result.summary});
}else if(mode==='poll'){
  await mkdir(path.join(cfg.root,'logs'),{recursive:true});
  const result=spawnSync('/usr/bin/flock',['--nonblock','--conflict-exit-code','75',path.join(cfg.root,'scheduler.lock'),
    process.execPath,fileURLToPath(import.meta.url),configFile,'tick'],{encoding:'utf8',timeout:90000});
  if(result.error||![0,75].includes(result.status)){
    writeFileSync(path.join(cfg.root,'scheduler-failed.json'),JSON.stringify({status:result.status,stderr:result.stderr,error:result.error?.message}));
    throw new Error('Native scheduler tick failed: '+result.stderr);
  }
}else throw new Error('Unknown native scheduler mode');
