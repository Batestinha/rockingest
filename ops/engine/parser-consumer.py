#!/usr/bin/env python3
"""Independent v4c parser consumer. Host code orchestrates Git and Docker only.

Configuration is an owner-installed, root-owned 0600 JSON file. The installed
runtime adapter must provide checkpoint (pause/drain + fresh backup/restore),
stage (all workers on the immutable image while paused), and resume operations.
No provider credentials, database network or Docker socket enter verification.
The consumer neither merges main nor changes production release authority.
"""
import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import selectors
import tempfile
import time
from uuid import uuid4

PREFIX='workers/ingestion/src/climbing_ingest_worker/'
FILES=[PREFIX+'candidates.py',PREFIX+'parser_version.py']
GUARD='/usr/local/libexec/topomare-guarded-build'
# Removed containers/scratch are history. Every record is an fsynced rewrite of
# the whole ledger; 12,911 retained entries (3 MB) made that the host's hot path.
KEEP_REMOVED=200
# Leases last 1800 s. Renewing before every fixture cost one container each.
RENEW_SECONDS=300
# Controller queries run in this one resident container (see Consumer.rpc).
CONTROLLER='rockingest-parsectl'
CONTROLLER_IDLE_SECONDS=600
CONTROLLER_FAILURES=2
CONTROLLER_FALLBACK_SECONDS=3600
CONTROLLER_MARGIN=10
# One-shot containers are paced (2026-11-22 09:42: one evaluation started ~50 in 45 s, two per visual fixture; each
# teardown makes dockerd sync the whole hot filesystem, the 11-10 outage). At most ONE_SHOT_PER_MINUTE starts in any
# rolling minute of a run; none while the host is under I/O pressure; an evaluation that would need more than
# EVALUATION_START_BUDGET starts is deferred whole (deferring it midway would re-claim and start again: a livelock).
ONE_SHOT_PER_MINUTE=4
EVALUATION_START_BUDGET=60
PRESSURE_FILE='/run/topomare/pressure-state.json'
PRESSURE_POLL_SECONDS=15
PRESSURE_WAIT_SECONDS=1800
# A teardown's sync waits on the whole host's dirty pages, so the host-wide figure gates too (2026-11-22 09:47-09:50: a
# build thrashed swap at hostIoFullAvg10 36-46 while the most-stalled topomare slice read 2.58).
HOST_IO_LIMIT=10
# A 1-1.5 GiB parser container started into a swapping host makes it worse (2026-11-22 09:46: MemAvailable 4.8 -> 3 GiB).
MEMORY_FLOOR_MIB=3072
# The parser's containers run in the rockingest slice, beside the engine and its 3 GiB database: started while that slice
# sits at its memory.high they make the kernel reclaim the database's cache (2026-11-22 10:49: memory.events high +2,026
# during the 19d warm-up). A start waits until the slice has SLICE_HEADROOM_MIB below its high and its high events have not
# grown for SLICE_QUIET_SECONDS.
SLICE_DIR='/sys/fs/cgroup/topomare.slice/topomare-rockingest.slice'
SLICE_HEADROOM_MIB=512
SLICE_QUIET_SECONDS=60
# PID 1 of the resident container: sleep until no execution has touched /tmp/alive for the idle limit.
CONTROLLER_KEEPER="""import os,sys,time
limit=int(sys.argv[1]);open('/tmp/alive','w').close()
while time.time()-os.stat('/tmp/alive').st_mtime<limit:time.sleep(15)
"""
# One controller query inside the resident container, bounded there: TERM at the limit, KILL 5 s later.
CONTROLLER_RUNNER="""import os,subprocess,sys
open('/tmp/alive','w').close()
child=subprocess.Popen([sys.executable,'-m','rockingest_engine.parser_controller'])
try:sys.exit(child.wait(timeout=int(sys.argv[1])))
except subprocess.TimeoutExpired:
    child.terminate()
    try:child.wait(timeout=5)
    except subprocess.TimeoutExpired:child.kill();child.wait()
    sys.exit(124)
"""


class CommandError(RuntimeError):
    def __init__(self, code, *, exit_code=None, stderr=b''):
        super().__init__(code)
        # Keep useful failure metadata without retaining command arguments,
        # evidence, credentials, or arbitrary text printed by candidate code.
        self.diagnostics = {'exitCode': exit_code}
        kinds = re.findall(rb'^([A-Za-z][A-Za-z0-9_]{0,80}(?:Error|Exception)):', stderr, re.M)
        if kinds:
            self.diagnostics['exception'] = kinds[-1].decode('ascii')


def run(argv, *, data=None, cwd=None, timeout=180, umask=-1):
    """No shell; only bounded, non-content diagnostics survive a failure."""
    process=subprocess.Popen(argv,cwd=cwd,stdin=subprocess.PIPE if data is not None else subprocess.DEVNULL,
                             stdout=subprocess.PIPE,stderr=subprocess.PIPE,umask=umask)
    pending=memoryview(data.encode() if isinstance(data,str) else data or b'')
    output=bytearray();errors=bytearray();size=0;deadline=time.monotonic()+timeout
    try:
        with selectors.DefaultSelector() as selector:
            for stream in (process.stdout,process.stderr):
                os.set_blocking(stream.fileno(),False);selector.register(stream,selectors.EVENT_READ)
            if process.stdin:
                os.set_blocking(process.stdin.fileno(),False);selector.register(process.stdin,selectors.EVENT_WRITE)
            while selector.get_map():
                if time.monotonic()>=deadline:raise CommandError('parser_command_timeout',stderr=bytes(errors))
                for key,_ in selector.select(min(1,max(0,deadline-time.monotonic()))):
                    stream=key.fileobj
                    if stream is process.stdin:
                        if pending:
                            count=os.write(stream.fileno(),pending[:65536]);pending=pending[count:]
                        if not pending:selector.unregister(stream);stream.close()
                    else:
                        block=os.read(stream.fileno(),65536)
                        if not block:selector.unregister(stream);stream.close();continue
                        size+=len(block)
                        if size>32*1024*1024:raise RuntimeError('parser_command_output_bound')
                        if stream is process.stdout:output.extend(block)
                        else:
                            errors.extend(block)
                            if len(errors)>65536:del errors[:-65536]
        code=process.wait(timeout=max(.1,deadline-time.monotonic()))
        if code:raise CommandError('parser_admission_deferred' if code==75 else 'parser_command_failed',
                                   exit_code=code,stderr=bytes(errors))
        return bytes(output)
    finally:
        if process.poll() is None:process.kill();process.wait()
        for stream in (process.stdin,process.stdout,process.stderr):
            if stream:stream.close()


def save(path,value):
    path.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    temporary=path.with_name('.'+path.name+'.'+uuid4().hex)
    try:
        with temporary.open('xb') as stream:
            os.fchmod(stream.fileno(),0o600);stream.write(json.dumps(value,sort_keys=True).encode())
            stream.flush();os.fsync(stream.fileno())
        os.replace(temporary,path)
        fd=os.open(path.parent,os.O_DIRECTORY)
        try:os.fsync(fd)
        finally:os.close(fd)
    finally:temporary.unlink(missing_ok=True)


class Consumer:
    def __init__(self,config):
        self.config=config
        self.root=Path(config['stateDir']).resolve()
        self.root.mkdir(parents=True,exist_ok=True,mode=0o700)
        self.repo=Path(config['repository']).resolve()
        self.image=config['controllerImage']
        self.owner='engine-parser-consumer:'+uuid4().hex
        self.ledger=self.root/'resources.json'
        self.resources=json.loads(self.ledger.read_text()) if self.ledger.exists() else {
            'owner':'engine-parser-consumer','containers':[],'builders':[],'scratch':[],'images':[],
            'retention':'Promotions and receipts remain until the release owner accepts successor qualification.'}
        self.image=self.resources.get('controllerImage',self.image)

    def record(self,kind,value):
        items=self.resources[kind]
        removed=[i for i,item in enumerate(items) if item.get('removed')]
        if len(removed)>KEEP_REMOVED:
            drop=set(removed[:-KEEP_REMOVED])
            items[:]=[item for i,item in enumerate(items) if i not in drop]
        items.append(value);save(self.ledger,self.resources)

    def git(self,*args,cwd=None,umask=-1):
        return run(['git','-c','core.hooksPath=/dev/null','-C',str(cwd or self.repo),*args],umask=umask).decode().strip()

    @staticmethod
    def confinement(*, network='none', mounts=(), environment=(), trusted=False, visual=False):
        # Self-check containers are background work inside the ingestion slice. They run at a
        # low CPU weight (up to one core) rather than a quarter-core cap, so they use idle time
        # and still give way to people using the apps (user rule 2026-11-09).
        args=['--label','owner=engine-parser-consumer','--network',network,
              '--read-only','--init','--user','0:62005' if trusted else '62005:62005','--cap-drop','ALL','--security-opt','no-new-privileges:true',
              '--memory','1536m' if visual else '1g','--cpus','1','--cpu-shares','128','--cgroup-parent','topomare-rockingest.slice','--pids-limit','128','--ulimit','fsize=33554432:33554432',
              '--tmpfs','/tmp:rw,noexec,nosuid,nodev,size='+('512m' if visual else '128m')+',mode=1777','-e','PYTHONDONTWRITEBYTECODE=1']
        if visual:args+=['-e','XDG_CACHE_HOME=/tmp/visual/cache','-e','HF_HOME=/tmp/visual/hf',
                         '-e','MPLCONFIGDIR=/tmp/visual/mpl','-e','OMP_NUM_THREADS=1','-e','OPENBLAS_NUM_THREADS=1',
                         '-e','MKL_NUM_THREADS=1','-e','NUMEXPR_NUM_THREADS=1','-e','HF_HUB_OFFLINE=1','-e','TRANSFORMERS_OFFLINE=1']
        if trusted:args+=['--cap-add','DAC_OVERRIDE']
        for source,target,mode in mounts:args+=['-v',str(source)+':'+target+':'+mode]
        for value in environment:args+=['-e',value]
        return args

    def quiet_host(self):
        """Whether the host-wide pressure state allows a container start (an unreadable state counts as quiet)."""
        try:state=json.loads(Path(PRESSURE_FILE).read_text())
        except (OSError,ValueError):return True
        return not (state.get('emergencyMode') or (state.get('consecutiveIoSamples') or 0)>0
                    or (state.get('ioFullAvg10') or 0)>=5 or (state.get('hostIoFullAvg10') or 0)>=HOST_IO_LIMIT
                    or ('availableMiB' in state and (state.get('availableMiB') or 0)<MEMORY_FLOOR_MIB))

    def quiet_slice(self):
        """Whether the rockingest slice has room below its memory.high and has not hit it in the last SLICE_QUIET_SECONDS.
        An unreadable cgroup is NOT quiet: a protection gate that failed open would hide its own breakage (sidecar-e7). One
        line when the gate goes blind and one when it sees again."""
        root=Path(getattr(self,'slice_dir',SLICE_DIR))
        try:
            current=int((root/'memory.current').read_text().strip())
            high_text=(root/'memory.high').read_text().strip()
            events={k:int(v) for k,v in (line.split() for line in (root/'memory.events').read_text().splitlines() if line.strip())}
            if high_text!='max':int(high_text)
        except (OSError,ValueError) as error:
            if not getattr(self,'sliceBlind',False):
                print('parser slice gate blind: %s (%s); one-shot starts wait'%(root,type(error).__name__),flush=True)
                self.sliceBlind=True
            return False
        if getattr(self,'sliceBlind',False):
            print('parser slice gate sees %s again'%root,flush=True);self.sliceBlind=False
        now=time.monotonic();seen=self.__dict__.setdefault('sliceHigh',{})
        count=events.get('high',0)
        if seen.get('count')!=count:seen.update(count=count,changed=now if 'count' in seen else now-SLICE_QUIET_SECONDS)
        if now-seen['changed']<SLICE_QUIET_SECONDS:return False
        if high_text!='max' and current>int(high_text)-SLICE_HEADROOM_MIB*2**20:return False
        return True

    def keep_lease(self):
        """Renew the running job's lease while a start waits (never from inside a renewal)."""
        lease=getattr(self,'lease',None)
        if not lease or lease.get('renewing') or time.monotonic()-lease['renewed']<RENEW_SECONDS:return
        lease['renewing']=True
        try:self.rpc('renew',**lease['binding']);lease['renewed']=time.monotonic()
        except Exception as error:
            # A lost lease ends the evaluation at its next own renewal; the paced start itself goes on.
            print('parser lease renewal while paced failed: %s'%str(error)[:200],flush=True);self.lease=None
        finally:lease['renewing']=False

    def pace(self):
        """Wait until a one-shot container may start: the rolling-minute limit, then a quiet host."""
        starts=self.__dict__.setdefault('starts',[])
        warned=self.__dict__.setdefault('paceWarned',set())
        sleep=getattr(self,'sleep',time.sleep)
        while True:
            now=time.monotonic();starts[:]=[t for t in starts if now-t<60]
            if len(starts)<ONE_SHOT_PER_MINUTE:break
            if 'rate' not in warned:
                print('parser one-shot containers paced: %d a minute'%ONE_SHOT_PER_MINUTE,flush=True);warned.add('rate')
            self.keep_lease();sleep(max(1.0,60-(now-starts[0])))
        waited=0
        while not (self.quiet_host() and self.quiet_slice()):
            if 'pressure' not in warned:
                print('parser one-shot containers wait for host I/O pressure to clear',flush=True);warned.add('pressure')
            if waited>=PRESSURE_WAIT_SECONDS:raise RuntimeError('parser_host_pressure')
            self.keep_lease();sleep(PRESSURE_POLL_SECONDS);waited+=PRESSURE_POLL_SECONDS
        starts.append(time.monotonic())

    def container(self,image,command, *, data=None, mounts=(), network='none', environment=(), timeout=180, trusted=False, visual=False):
        self.pace()
        name='rockingest-parser-'+uuid4().hex
        self.record('containers',{'name':name,'id':None,'removed':False})
        entry=self.resources['containers'][-1]
        args=['docker','create','-i','--name',name,*self.confinement(network=network,mounts=mounts,environment=environment,trusted=trusted,visual=visual)]
        try:
            entry['id']=run([*args,'--entrypoint','python',image,*command]).decode().strip()
            save(self.ledger,self.resources)
            output=run(['docker','start','-a','-i',entry['id']],data=json.dumps(data) if data is not None else None,timeout=timeout)
            if run(['docker','inspect','--format','{{.State.ExitCode}}',entry['id']]).strip()!=b'0':
                raise RuntimeError('parser_container_failed')
            return output
        finally:
            if entry['id']:
                state=json.loads(run(['docker','inspect','--format','{{json .State}}',entry['id']]))
                if isinstance(state,dict):entry['exit']={k:state.get(k) for k in ('ExitCode','OOMKilled','Error')}
                run(['docker','rm','-f',entry['id']]);entry['removed']=True;save(self.ledger,self.resources)

    def rpc(self,operation, *, exec_image=None, **args):
        access=self.database_access()
        confinement=dict(network=self.config['databaseNetwork'],
            mounts=[(self.config['evidenceDir'],'/evidence','rw'),*access['mounts']],
            environment=[*access['environment'],'ENGINE_EVIDENCE_DIR=/evidence'],trusted=True)
        data={'operation':operation,**args}
        image=exec_image or self.image
        # Each one-shot container's teardown unmounts its overlay, and Docker syncs the whole hot
        # filesystem for it (up to ~5 s with throttled writers). An idle tick made four of them
        # (2026-11-10: ~240 an hour), so controller queries run in one resident container instead.
        if image==self.image and self.controller_exec_enabled():
            return json.loads(self.controller_exec(image,data,confinement))
        return json.loads(self.container(image,['-m','rockingest_engine.parser_controller'],data=data,**confinement))

    def controller_exec_enabled(self):
        state=self.resources.get('controllerExec') or {}
        if state.get('failures',0)<CONTROLLER_FAILURES:return True
        # Two failures in a row: back to one-shot containers for a while, then try again.
        if time.time()<state.get('retryAt',0):return False
        self.resources['controllerExec']={'failures':0};save(self.ledger,self.resources)
        return True

    def controller(self,image,confinement):
        """The resident controller container: fixed name, created on demand, recreated when its
        configuration changes. It only sleeps between executions, holds no database connection,
        and exits by itself once no rpc has touched it for CONTROLLER_IDLE_SECONDS, so nothing
        stays behind when the timer stops."""
        args=self.confinement(**confinement)
        fingerprint=hashlib.sha256(json.dumps([image,args,CONTROLLER_IDLE_SECONDS,CONTROLLER_KEEPER]).encode()).hexdigest()
        state=self.inspect_controller()
        if state and state['fingerprint']==fingerprint and state['running']:return state['id']
        if state:self.remove_controller()
        create=['docker','create','--name',CONTROLLER,'--restart','no',*args,
                '--label','rockingest.parser-controller='+image,'--label','rockingest.parser-controller.fingerprint='+fingerprint,
                '--entrypoint','python',image,'-c',CONTROLLER_KEEPER,str(CONTROLLER_IDLE_SECONDS)]
        try:
            identifier=run(create).decode().strip()
        except CommandError:
            # Another run created it first (fixed name): use that one if it is the same.
            state=self.inspect_controller()
            if not state or state['fingerprint']!=fingerprint:raise
            identifier=state['id']
        self.resources['controller']={'name':CONTROLLER,'id':identifier,'fingerprint':fingerprint}
        save(self.ledger,self.resources)
        if not (self.inspect_controller() or {}).get('running'):run(['docker','start',identifier])
        return identifier

    def inspect_controller(self):
        try:
            value=json.loads(run(['docker','inspect','--format','{{json .}}',CONTROLLER],timeout=30))
        except CommandError:return None
        labels=(value.get('Config') or {}).get('Labels') or {}
        return {'id':value.get('Id'),'running':(value.get('State') or {}).get('Running') is True,
                'fingerprint':labels.get('rockingest.parser-controller.fingerprint')}

    def remove_controller(self):
        try:run(['docker','rm','-f',CONTROLLER],timeout=60)
        except CommandError:pass
        self.resources.pop('controller',None);save(self.ledger,self.resources)

    def controller_exec(self,image,data,confinement,timeout=180):
        try:
            identifier=self.controller(image,confinement)
            # The bound is enforced inside the container too: stopping the docker exec client does
            # not stop the process it started.
            output=run(['docker','exec','-i',identifier,'python','-c',CONTROLLER_RUNNER,str(timeout-CONTROLLER_MARGIN)],
                       data=json.dumps(data),timeout=timeout)
        except Exception:
            # A hung or failed execution may still be running inside: remove the container with it.
            self.remove_controller()
            state=self.resources.setdefault('controllerExec',{'failures':0})
            state['failures']=state.get('failures',0)+1
            if state['failures']>=CONTROLLER_FAILURES:state['retryAt']=time.time()+CONTROLLER_FALLBACK_SECONDS
            save(self.ledger,self.resources)
            raise
        if (self.resources.get('controllerExec') or {}).get('failures'):
            self.resources['controllerExec']={'failures':0};save(self.ledger,self.resources)
        return output

    def database_access(self):
        # Production credentials stay in their existing file, never Docker argv.
        if self.config.get('databaseUrlFile'):
            return {'mounts':[(self.config['databaseUrlFile'],'/run/secrets/engine-database-url','ro')],
                    'environment':['ENGINE_DATABASE_URL_FILE=/run/secrets/engine-database-url']}
        return {'mounts':[],'environment':['ENGINE_DATABASE_URL='+self.config['databaseUrl']]}

    def sources(self,commit,paths=None):
        return {path:run(['git','-C',str(self.repo),'show',commit+':'+path]).decode() for path in paths or FILES}

    @contextmanager
    def evidence(self,value):
        path=Path(tempfile.mkdtemp(prefix='pixels-',dir=self.root));os.chmod(path,0o755)
        entry={'path':str(path),'removed':False};self.record('scratch',entry)
        try:
            self.container(self.image,['-m','rockingest_engine.parser_evidence_stage'],data=value,
                mounts=[(self.config['evidenceDir'],'/evidence','ro'),(path,'/staged','rw')],
                environment=['ENGINE_EVIDENCE_DIR=/evidence'],trusted=True)
            yield path
        finally:
            shutil.rmtree(path);entry['removed']=True;save(self.ledger,self.resources)

    def visual(self,job):
        try:
            with self.evidence(job['input']['evidence']) as pixels:
                output=json.loads(self.container(job['image'],['-m','climbing_ingest_worker.component_pipeline'],
                    data=job['input'],mounts=[(pixels,'/source-evidence','ro')],visual=True,timeout=660))
        except Exception as error:
            code=str(error) if re.fullmatch(r'parser_[a-z_]+',str(error)) else 'parser_visual_execution_failed'
            output={'schemaVersion':'parser-visual-pipeline.v1','snapshots':[],'skipped':{},'error':code}
        return self.rpc('visual_complete',runId=job['runId'],owner=job['owner'],output=output)

    def evaluate(self,fixtures, *, source=None, image=None, binding=None):
        # The untrusted extractor receives input evidence only. Assertions and
        # the trusted oracle run in a separate installed-image container.
        mounts=[(source/'workers/ingestion/src/climbing_ingest_worker','/app/adapters/climbing_ingest_worker','ro')] if source else []
        output=[];text=[];renewed=None
        # Two one-shot containers per visual fixture (staging, execution) and one per run of text fixtures.
        needed=2*sum(1 for f in fixtures if f.get('schemaVersion')=='extraction-component-fixture.v2')+(
            1 if any(f.get('schemaVersion')!='extraction-component-fixture.v2' for f in fixtures) else 0)
        if needed>EVALUATION_START_BUDGET:
            print('parser evaluation deferred: %d one-shot containers needed, budget %d'%(needed,EVALUATION_START_BUDGET),flush=True)
            raise RuntimeError('parser_evaluation_over_budget')
        self.lease={'binding':binding,'renewed':time.monotonic()} if binding else None
        def sandbox():
            # One unprivileged container per run of text fixtures, in order; the
            # sandbox already isolates each fixture's exceptions.
            if text:
                result=json.loads(self.container(image or self.image,['-m','rockingest_engine.parser_sandbox'],
                    data=text,mounts=mounts,timeout=180+5*len(text)))
                if len(result)!=len(text):raise RuntimeError('parser_sandbox_output_invalid')
                output.extend(result);text.clear()
        for fixture in fixtures:
            if binding and (renewed is None or time.monotonic()-renewed>=RENEW_SECONDS):
                self.rpc('renew',**binding);renewed=time.monotonic()
                if getattr(self,'lease',None):self.lease['renewed']=renewed
            if fixture.get('schemaVersion')=='extraction-component-fixture.v2':
                sandbox()
                request=fixture['request']
                with self.evidence(request['evidence']) as pixels:
                    output.append(json.loads(self.container(image or self.image,
                        ['-m','climbing_ingest_worker.component_execution'],data=request,
                        mounts=[*mounts,(pixels,'/source-evidence','ro')],visual=True,timeout=660)))
            else:
                text.append({k:v for k,v in fixture.items() if k in ('sourceDocumentId','ingestionRunId','mediaType','sourceSha256','page')})
        sandbox()
        self.lease=None
        return self.rpc('judge',fixtures=fixtures,outputs=output)

    def tests(self,source,job=None):
        try:
            self.container(self.image,['-m','unittest','discover','-s','/protected-tests','-p','test_candidates.py'],
                mounts=[(source/'workers/ingestion/src/climbing_ingest_worker','/app/adapters/climbing_ingest_worker','ro'),
                        ],timeout=900)
            for pattern in (job or {}).get('tests',[]):
                if not re.fullmatch(r'test_[a-z_]+\.py',pattern):raise RuntimeError('parser_test_path_invalid')
                self.container(self.image,['-m','unittest','discover','-s','/protected-tests','-p',pattern],
                    mounts=[(source/'workers/ingestion/src/climbing_ingest_worker','/app/adapters/climbing_ingest_worker','ro')],
                    visual=True,timeout=900)
            return True
        except RuntimeError:
            return False

    def worktree(self,job):
        # Independent disposable repository: no shared refs/hooks/credentials.
        path=Path(tempfile.mkdtemp(prefix='verify-',dir=self.root));os.chmod(path,0o755)
        entry={'path':str(path),'removed':False};self.record('scratch',entry)
        try:
            # The service uses 0077 for credentials/receipts. Only this isolated
            # source checkout must be readable by the unprivileged evaluator.
            # Change the Git children's umask, never the controller's umask.
            run(['git','clone','--no-hardlinks','--no-checkout','--quiet',str(self.repo),str(path)],umask=0o022)
            self.git('checkout','--detach',job['baseCommit'],cwd=path,umask=0o022)
            return path
        except Exception:
            shutil.rmtree(path);entry['removed']=True;save(self.ledger,self.resources)
            raise

    def apply(self,job,source):
        # Applying and validating code is trusted application work, so it also
        # runs in a container. The candidate is never executed in this step.
        code=('import json,sys; from climbing_ingest_worker.parser_patch_contract import apply; '
              'v=json.load(sys.stdin); apply(v["patch"],v["request"],"/candidate")')
        os.chmod(source,0o777)
        paths=[f['path'] for f in job['patch']['files']]
        for name in paths:os.chmod(source/name,0o666)
        try:self.container(self.image,['-c',code],data=job,mounts=[(source,'/candidate','rw')])
        finally:
            os.chmod(source,0o755)
            for name in paths:os.chmod(source/name,0o644)
        if set(self.git('diff','--name-only',cwd=source).splitlines())!=set(paths):
            raise RuntimeError('parser_patch_paths_invalid')

    def export(self,job,source,destination):
        fixtures=destination/'fixtures';fixtures.mkdir(parents=True,exist_ok=True)
        for index,fixture in enumerate(job['fixtures']):
            data=json.dumps(fixture,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()
            path=fixtures/('fixture-'+str(index).zfill(6)+'.json')
            if path.exists() and path.read_bytes()!=data:raise RuntimeError('parser_fixture_changed')
            if not path.exists():path.write_bytes(data);os.chmod(path,0o400)
        # Deterministic commit timestamps make restart export idempotent.
        timestamp=self.git('show','-s','--format=%cI',job['baseCommit'])
        environment=['env','GIT_AUTHOR_DATE='+timestamp,'GIT_COMMITTER_DATE='+timestamp]
        paths=[f['path'] for f in job['patch']['files']] if job.get('patch') else FILES
        self.git('add','--',*paths,cwd=source)
        run([*environment,'git','-c','core.hooksPath=/dev/null','-c','user.name=Rockingest parser controller',
             '-c','user.email=parser-controller@localhost','-C',str(source),'commit','-q','-m',
             'Improve deterministic parser '+job['jobId']])
        commit=self.git('rev-parse','HEAD',cwd=source)
        ref='refs/heads/local-promotion/'+job['jobId']
        self.git('update-ref',ref,commit,cwd=source)
        bundle=destination/'candidate.bundle'
        pending=destination/('.candidate-'+uuid4().hex+'.bundle')
        try:
            self.git('bundle','create',str(pending),ref,'^'+job['baseCommit'],cwd=source)
            if pending.stat().st_size>32*1024*1024:raise RuntimeError('parser_bundle_size_limit')
            if bundle.exists():
                if bundle.read_bytes()!=pending.read_bytes():raise RuntimeError('parser_bundle_changed')
            else:
                os.chmod(pending,0o400);os.link(pending,bundle)
        finally:pending.unlink(missing_ok=True)
        receipt={'schemaVersion':'rockingest.parser-promotion.v1','runId':job['jobId'],
                 'baseCommit':job['baseCommit'],'candidateCommit':commit,
                 'candidateTree':self.git('rev-parse','HEAD^{tree}',cwd=source),
                 'bundleSha256':hashlib.sha256(bundle.read_bytes()).hexdigest(),'bundleBytes':bundle.stat().st_size,
                 'fixtures':[{'name':p.name,'sha256':hashlib.sha256(p.read_bytes()).hexdigest(),
                              'bytes':p.stat().st_size} for p in sorted(fixtures.iterdir())]}
        manifest=destination/'request.json'
        if manifest.exists() and json.loads(manifest.read_text())!=receipt:raise RuntimeError('parser_manifest_changed')
        if not manifest.exists():save(manifest,receipt)
        return receipt

    def build(self,job,source,destination):
        commit=job['promotion']['candidateCommit']
        saved=destination/'image.json'
        if saved.exists():
            image=json.loads(saved.read_text())['image']
            if run(['docker','image','inspect','--format','{{.Id}}',image]).decode().strip()!=image:
                raise RuntimeError('parser_image_changed')
            return image
        builder='rockingest-parser-'+uuid4().hex
        self.record('builders',{'name':builder,'removed':False});entry=self.resources['builders'][-1]
        tag='rockingest-parser/engine:'+commit
        context=Path(tempfile.mkdtemp(prefix='runtime-',dir=self.root))
        self.record('scratch',{'path':str(context),'removed':False})
        self.record('images',{'id':None,'tag':tag,'retain':'verified parser release/rollback'})
        image_entry=self.resources['images'][-1]
        created=False
        try:
            run(['docker','buildx','create','--name',builder,'--driver','docker-container'])
            created=True
            # Export a daemon-local qualified runtime for the task's isolated
            # builder. Both copying and building participate in host admission.
            # Build on the dependency runtime, never on the previous release:
            # each release added four code layers until Docker's layer limit
            # failed every promotion ("max depth exceeded", 2026-10-24).
            runtime=self.config.get('runtimeImage') or job['baseImage']
            if not re.fullmatch(r'sha256:[a-f0-9]{64}',runtime):raise RuntimeError('parser_runtime_image_invalid')
            copy=['skopeo','--tmpdir',str(context),'copy','docker-daemon:'+runtime,'oci:'+str(context)+':runtime']
            if Path(GUARD).exists():
                copy=[GUARD,'run','--profile','/etc/topomare/host-profile.json','--expected-growth-gib',
                      str(self.config.get('expectedGrowthGiB',8)),'--label','rockingest-parser-base-'+job['jobId'],'--',*copy]
            run(copy,timeout=600)
            command=['docker','buildx','build','--builder',builder,'--load','--network=none',
                     '-f',str(source/'ops/engine/Dockerfile.code'),'--build-arg','QUALIFIED_ENGINE=parser-runtime',
                     '--build-context','parser-runtime=oci-layout://'+str(context)+':runtime',
                     '--build-arg','RELEASE_COMMIT='+commit,'-t',tag,str(source)]
            if Path(GUARD).exists():
                command=[GUARD,'run','--profile','/etc/topomare/host-profile.json','--expected-growth-gib',
                         str(self.config.get('expectedGrowthGiB',8)),'--label','rockingest-parser-'+job['jobId'],'--',*command]
            run(command,timeout=1500)
            image=run(['docker','image','inspect','--format','{{.Id}}',tag]).decode().strip()
            save(saved,{'image':image,'commit':commit,'tag':tag})
            image_entry['id']=image;save(self.ledger,self.resources)
            return image
        finally:
            try:
                if created:run(['docker','buildx','rm',builder])
                entry['removed']=True
            finally:
                shutil.rmtree(context)
                for item in self.resources['scratch']:
                    if item['path']==str(context):item['removed']=True
                save(self.ledger,self.resources)

    def runtime(self,action,job,image,destination):
        command=self.config['runtimeCommand']
        result=json.loads(run(command,data=json.dumps({'action':action,'jobId':job['jobId'],'image':image,
            'baseImage':job['baseImage'],'baseCommit':job['baseCommit'],'commit':job['promotion']['candidateCommit'],
            'stateDir':str(destination)}),timeout=1500))
        if result.get('action')!=action or result.get('ok') is not True:
            raise RuntimeError('parser_runtime_receipt_invalid')
        if action=='checkpoint' and (not result.get('backupVerified') or not result.get('restoreVerified')):
            raise RuntimeError('parser_recovery_receipts_required')
        return result

    def retain_commit(self,job,destination):
        commit=job['promotion']['candidateCommit']
        reference='refs/heads/parser-releases/'+commit
        self.git('fetch',str(destination/'candidate.bundle'),
                 'refs/heads/local-promotion/'+job['jobId']+':'+reference)
        if self.git('rev-parse',reference)!=commit:
            raise RuntimeError('parser_release_commit_changed')

    def visual_upgrade(self,image,commit=None):
        """One-time qualified baseline upgrade, with durable restart receipts."""
        if not re.fullmatch(r'sha256:[a-f0-9]{64}',image):raise RuntimeError('parser_image_invalid')
        commit=commit or self.git('rev-parse','HEAD')
        if not re.fullmatch(r'[a-f0-9]{40}',commit):raise RuntimeError('parser_commit_invalid')
        if self.git('status','--porcelain'):raise RuntimeError('parser_repository_dirty')
        meta=json.loads(run(['docker','image','inspect',image]))[0]
        if 'ROCKINGEST_ENGINE_REVISION='+commit not in meta['Config']['Env']:
            raise RuntimeError('parser_image_commit_mismatch')
        identity=json.loads(self.container(image,['-c',
            'import json; from rockingest_engine.parser_candidates import parser_identity; print(json.dumps(parser_identity()))']))
        if not identity['visualAvailable']:raise RuntimeError('parser_visual_runtime_missing')
        for path,sha in identity['files'].items():
            if path=='visualRuntime':continue
            source=('engine/rockingest_engine/'+path[7:]) if path.startswith('engine/') else PREFIX+path
            if hashlib.sha256(run(['git','show',commit+':'+source],cwd=self.repo)).hexdigest()!=sha:
                raise RuntimeError('parser_image_source_mismatch')
        destination=self.root/'visual-upgrades'/commit;destination.mkdir(parents=True,exist_ok=True)
        path=destination/'activation.json'
        if path.exists():saved=json.loads(path.read_text())
        else:
            release=self.rpc('status')['release']
            saved={'kind':'visual_upgrade','image':image,'job':{'jobId':'visual-'+commit,'baseImage':release['image_id'],
                'baseCommit':release['commit_sha'],'promotion':{'candidateCommit':commit}}}
            save(path,saved)
        if saved['image']!=image:raise RuntimeError('parser_upgrade_image_changed')
        if not any(a['path']==str(path) for a in self.resources.get('activations',[])):
            self.resources.setdefault('activations',[]).append({'path':str(path),'finished':False});save(self.ledger,self.resources)
        job=saved['job']
        checkpoint=self.runtime('checkpoint',job,image,destination)
        save(destination/'checkpoint.json',checkpoint)
        # Migration runs from installed trusted code, with no provider access.
        self.container(image,['-c','from rockingest_engine.db import migrate; migrate()'],
            network=self.config['databaseNetwork'],**self.database_access(),trusted=True)
        save(destination/'staged.json',self.runtime('stage',job,image,destination))
        result=self.rpc('visual_upgrade',exec_image=image,image=image,commit=commit,checkpoint=checkpoint)
        self.runtime('resume',job,image,destination)
        self.image=image;self.resources['controllerImage']=image
        for activation in self.resources['activations']:
            if activation['path']==str(path):activation['finished']=True
        save(self.ledger,self.resources);save(destination/'activated.json',result)
        return result

    def tick(self):
        # A crash after the database commit but before restarting/resuming the
        # runtime must not strand a successfully adopted release.
        for activation in self.resources.get('activations',[]):
            if activation.get('finished'):continue
            path=Path(activation['path']);saved=json.loads(path.read_text())
            if saved.get('kind')=='visual_upgrade':
                return self.visual_upgrade(saved['image'],saved['job']['promotion']['candidateCommit'])
            release=self.rpc('status')['release']
            if release and (release['commit_sha'],release['image_id'])==(saved['job']['promotion']['candidateCommit'],saved['image']):
                job=saved['job'];destination=path.parent
                self.retain_commit(job,destination)
                self.runtime('resume',job,saved['image'],destination)
                activation['finished']=True;save(self.ledger,self.resources)
                return {'recoveredActivation':True,'commit':release['commit_sha']}
        recovering=any(not a.get('finished') for a in self.resources.get('activations',[]))
        # A pause the runtime still owns (after a crash) must not block the
        # job that will release it: claim while paused until it resumes.
        recovering=recovering or (self.root/'runtime-pause.json').exists()
        # A forward visual run takes seconds and holds a root's interpretation;
        # 2026-10-25 alternating with 9-minute repair jobs left roots waiting
        # up to 19 minutes. Retrospective runs keep alternating with repair.
        if not recovering:
            visual=self.rpc('visual_claim',owner=self.owner,whilePaused=self.config.get('whilePaused',False),forwardOnly=True)
            if visual:
                self.resources['lastLane']='visual';save(self.ledger,self.resources)
                return self.visual(visual)
        asked=False
        if not recovering and self.resources.get('lastLane')!='visual':
            asked=True
            visual=self.rpc('visual_claim',owner=self.owner,whilePaused=self.config.get('whilePaused',False))
            if visual:
                self.resources['lastLane']='visual';save(self.ledger,self.resources)
                return self.visual(visual)
        job=self.rpc('claim',owner=self.owner,whilePaused=self.config.get('whilePaused',False) or recovering)
        self.resources['lastLane']='repair';save(self.ledger,self.resources)
        if not job:
            # This tick already asked the same visual question just before the repair claim.
            if not recovering and not asked:
                visual=self.rpc('visual_claim',owner=self.owner,whilePaused=self.config.get('whilePaused',False))
                if visual:
                    self.resources['lastLane']='visual';save(self.ledger,self.resources)
                    return self.visual(visual)
            return {'idle':True}
        destination=self.root/'promotions'/job['jobId']/str(job['attempts']);destination.mkdir(parents=True,exist_ok=True)
        source=None;phase='checkout'
        binding={key:job[key] for key in ('owner','jobId','baseCommit')}
        try:
            if job['stage']=='promotion_queued':
                # Hours of verification and a build are wasted on a promotion
                # that the live release can no longer accept.
                phase='preflight'
                self.runtime('preflight',job,job['baseImage'],destination)
            phase='checkout'
            source=self.worktree(job)
            if job['stage']=='preparing':
                phase='baseline'
                report=self.evaluate(job['fixtures'],source=source,binding=binding)
                save(destination/'baseline.json',report)
                phase='prepare'
                return self.rpc('prepare',exec_image=job['baseImage'],**binding,evaluation=report,
                    sourceFiles=self.sources(job['baseCommit'],job.get('allowedPaths')))
            phase='patch'
            self.apply(job,source)
            phase='verification'
            report=self.evaluate(job['fixtures'],source=source,binding=binding)
            accepted=self.rpc('verified',exec_image=job['baseImage'],**binding,evaluation=report,testsPassed=self.tests(source,job),patchBlob=job['patchBlob'])
            if not accepted.get('verified'):return accepted
            if job['stage']=='verifying':
                phase='export'
                manifest=self.export(job,source,destination)
                return self.rpc('exported',**binding,promotion=manifest)
            phase='bundle'
            manifest=json.loads((destination/'request.json').read_text())
            bundle=destination/'candidate.bundle'
            if manifest!=job['promotion'] or hashlib.sha256(bundle.read_bytes()).hexdigest()!=manifest['bundleSha256']:
                raise RuntimeError('parser_bundle_changed')
            # Import only the exact exported commit and independently compare
            # its tree with the just-reverified patch. No merge or main change.
            self.git('add','--',*[f['path'] for f in job['patch']['files']],cwd=source)
            expected_tree=self.git('write-tree',cwd=source)
            self.git('fetch',str(bundle),'refs/heads/local-promotion/'+job['jobId'],cwd=source)
            if self.git('rev-parse','FETCH_HEAD^{tree}',cwd=source)!=expected_tree:
                raise RuntimeError('parser_bundle_tree_changed')
            self.git('reset','--hard',manifest['candidateCommit'],cwd=source)
            phase='build'
            image=self.build(job,source,destination)
            phase='image_verification'
            image_report=self.evaluate(job['fixtures'],image=image,binding=binding)
            if image_report['cases']!=report['cases']:raise RuntimeError('parser_built_image_changed')
            activation_path=destination/'activation.json'
            save(activation_path,{'image':image,'job':{k:job[k] for k in ('jobId','baseImage','baseCommit','promotion')}})
            if not any(a['path']==str(activation_path) for a in self.resources.get('activations',[])):
                self.resources.setdefault('activations',[]).append({'path':str(activation_path),'finished':False})
                save(self.ledger,self.resources)
            phase='checkpoint'
            save(destination/'checkpoint.json',self.runtime('checkpoint',job,image,destination))
            phase='stage'
            save(destination/'staged.json',self.runtime('stage',job,image,destination))
            phase='activate'
            result=self.rpc('activate',exec_image=image,**binding,commit=manifest['candidateCommit'],image=image)
            # Make the new exact base available for subsequent patch jobs.
            self.retain_commit(job,destination)
            phase='resume'
            self.runtime('resume',job,image,destination)
            save(destination/'activated.json',result)
            for activation in self.resources['activations']:
                if activation['path']==str(activation_path):activation['finished']=True
            save(self.ledger,self.resources)
            return result
        except Exception as error:
            code=str(error) if re.fullmatch(r'parser_[a-z_]+',str(error)) else 'parser_controller_failed'
            if phase=='checkpoint' or (phase=='stage' and not (destination/'runtime-activation-barrier.json').exists()):
                # Nothing was staged. A retained entry would never finish (tick
                # only recovers an active release) and would disable the visual
                # lane; a retry of this job records it again.
                self.resources['activations']=[a for a in self.resources.get('activations',[])
                                               if a['path']!=str(destination/'activation.json')]
                save(self.ledger,self.resources)
            save(destination/'last-error.json',{'errorCode':code,'phase':phase,
                **({'diagnostics':error.diagnostics} if isinstance(error,CommandError) else {})})
            try:self.rpc('defer',**binding,errorCode=code)
            except Exception:pass  # Expired lease is safely reclaimed on restart.
            return {'errorCode':code}
        finally:
            if source:
                shutil.rmtree(source)
                for item in self.resources['scratch']:
                    if item['path']==str(source):item['removed']=True
                save(self.ledger,self.resources)


def validate_scope(config):
    if config.get('mode')=='qualification':return
    if config.get('mode')!='production-qualification':raise ValueError('parser_activation_scope_not_authorized')
    path=Path(config['authorizationFile'])
    if path.is_symlink() or path.stat().st_uid!=0 or stat.S_IMODE(path.stat().st_mode)!=0o600:
        raise ValueError('parser_authorization_permissions')
    authorization=json.loads(path.read_text())
    if authorization.get('scope')!='rockingest.production-qualification.v1' or authorization.get('enabled') is not True:
        raise ValueError('parser_activation_scope_not_authorized')
    if authorization.get('stateDir')!=config['stateDir'] or authorization.get('repository')!=config['repository']:
        raise ValueError('parser_authorization_binding')
    if authorization.get('runtimeCommand')!=config.get('runtimeCommand') or not config.get('runtimeCommand'):
        raise ValueError('parser_authorization_runtime_binding')
    if not config.get('databaseUrlFile') or config.get('databaseUrl'):
        raise ValueError('parser_production_database_file_required')


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--config',type=Path,required=True)
    parser.add_argument('--visual-upgrade',help='Exact qualified visual image ID; remains limited to qualification mode')
    args=parser.parse_args()
    if args.config.is_symlink():raise SystemExit('parser_configuration_permissions')
    path=args.config.resolve(strict=True);info=path.stat()
    if info.st_uid!=0 or stat.S_IMODE(info.st_mode)!=0o600:
        raise SystemExit('parser_configuration_permissions')
    config=json.loads(path.read_text())
    # Production qualification requires an explicit owner-installed receipt and
    # the production runtime adapter; ordinary qualification remains isolated.
    validate_scope(config)
    consumer=Consumer(config)
    with (consumer.root/'controller.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        print(json.dumps(consumer.visual_upgrade(args.visual_upgrade) if args.visual_upgrade else consumer.tick()))


if __name__=='__main__':main()
