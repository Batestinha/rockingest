"""Bounded, no-prompt native CLI terminal observer.

This is a candidate component for the *existing* trusted isolated account
launcher. It neither provisions a profile nor opens credentials. The caller
must own the child, verified exact CLI version, root-scoped profile and normal
provider account locks. No native model dispatch authorization is produced.
"""
import codecs,errno,fcntl,os,pty,re,select,signal,struct,subprocess,time,unicodedata
from pathlib import Path
from native_quota import PROFILE,QuotaUnavailable,need,project,lines

CAP=512*1024
READY={'anthropic':'Claude Code','google':'Gemini CLI','xai':'Grok Build'}

class Screen:
    """Small bounded visible terminal buffer. Unsupported ANSI => hold.

    Unlike stripping escapes from a stream, erased/overwritten screen rows
    cannot be counted as provider quota from a previous redraw.
    """
    def __init__(self,rows=64,cols=160):
        self.rows=rows;self.cols=cols;self.clear();self.pending=''
        self.decoder=codecs.getincrementaldecoder('utf-8')('strict')
    def clear(self):
        self.cells=[[' ']*self.cols for _ in range(self.rows)];self.r=self.c=0;self.saved=(0,0)
    def text(self):return '\n'.join(''.join(row).rstrip() for row in self.cells)
    def newline(self):
        self.r+=1
        if self.r>=self.rows:self.cells.pop(0);self.cells.append([' ']*self.cols);self.r=self.rows-1
    def csi(self,params,cmd):
        if cmd in ('m','q'):return
        if cmd in ('h','l'):
            # Common render/private modes. Alternate-screen entry begins a
            # new visible screen; other listed modes do not change cell text.
            need(params in ('?25','?7','?2004','?1000','?1002','?1003','?1004','?1006','?1049','?2026','?47','?1047','4','20'),
                 'quota_terminal_mode_unsupported')
            if params in ('?47','?1047','?1049'):self.clear()
            return
        need(re.fullmatch(r'[0-9;]*',params) is not None,'quota_terminal_csi_unsupported')
        a=[int(v) if v else 0 for v in params.split(';')];n=a[0] or 1
        if cmd in ('H','f'):
            self.r=min(self.rows-1,n-1);self.c=min(self.cols-1,(a[1] if len(a)>1 and a[1] else 1)-1)
        elif cmd=='A':self.r=max(0,self.r-n)
        elif cmd=='B':self.r=min(self.rows-1,self.r+n)
        elif cmd=='C':self.c=min(self.cols-1,self.c+n)
        elif cmd=='D':self.c=max(0,self.c-n)
        elif cmd=='E':self.r=min(self.rows-1,self.r+n);self.c=0
        elif cmd=='F':self.r=max(0,self.r-n);self.c=0
        elif cmd=='G':self.c=min(self.cols-1,n-1)
        elif cmd=='d':self.r=min(self.rows-1,n-1)
        elif cmd=='s':self.saved=(self.r,self.c)
        elif cmd=='u':self.r,self.c=self.saved
        elif cmd=='J':
            if a[0] in (2,3):self.cells=[[' ']*self.cols for _ in range(self.rows)]
            elif a[0]==0:
                self.cells[self.r][self.c:]=[' ']*(self.cols-self.c)
                for r in range(self.r+1,self.rows):self.cells[r]=[' ']*self.cols
            elif a[0]==1:
                for r in range(self.r):self.cells[r]=[' ']*self.cols
                self.cells[self.r][:self.c+1]=[' ']*(self.c+1)
            else:raise QuotaUnavailable('quota_terminal_erase_unsupported')
        elif cmd=='K':
            if a[0]==0:self.cells[self.r][self.c:]=[' ']*(self.cols-self.c)
            elif a[0]==1:self.cells[self.r][:self.c+1]=[' ']*(self.c+1)
            elif a[0]==2:self.cells[self.r]=[' ']*self.cols
            else:raise QuotaUnavailable('quota_terminal_erase_unsupported')
        elif cmd=='X':
            n=min(n,self.cols-self.c);self.cells[self.r][self.c:self.c+n]=[' ']*n
        else:raise QuotaUnavailable('quota_terminal_csi_unsupported')
    def feed(self,b):
        try:s=self.pending+self.decoder.decode(b)
        except UnicodeError:raise QuotaUnavailable('quota_terminal_encoding') from None
        i=0
        while i<len(s):
            ch=s[i]
            if ch=='\x1b':
                suffix=s[i:]
                if len(suffix)==1:break
                if suffix[1]=='[':
                    m=re.match(r'\x1b\[([0-?]*[ -/]*)([@-~])',suffix)
                    if not m:
                        need(len(suffix)<128,'quota_terminal_csi_bound');break
                    self.csi(m[1],m[2]);i+=len(m[0]);continue
                if suffix[1]==']':
                    # Native titles/OSC never enter the visible text. Do
                    # not respond to clipboard or arbitrary terminal requests.
                    m=re.match(r'\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)',suffix)
                    if not m:
                        need(len(suffix)<4096,'quota_terminal_osc_bound');break
                    i+=len(m[0]);continue
                if suffix[1] in ('7','8'):
                    if suffix[1]=='7':self.saved=(self.r,self.c)
                    else:self.r,self.c=self.saved
                    i+=2;continue
                raise QuotaUnavailable('quota_terminal_escape_unsupported')
            if ch=='\r':self.c=0
            elif ch=='\n':self.newline()
            elif ch=='\b':self.c=max(0,self.c-1)
            elif ch=='\t':self.c=min(self.cols-1,(self.c//8+1)*8)
            elif ch=='\x07':pass
            elif ord(ch)<32 or ord(ch)==127:raise QuotaUnavailable('quota_terminal_control_unsupported')
            elif unicodedata.combining(ch):
                if self.c:self.cells[self.r][self.c-1]+=ch
            else:
                width=2 if unicodedata.east_asian_width(ch) in ('W','F') else 1
                if self.c+width>self.cols:self.c=0;self.newline()
                self.cells[self.r][self.c]=ch
                if width==2:self.cells[self.r][self.c+1]=' '
                self.c+=width
            i+=1
        self.pending=s[i:]
        need(len(self.pending)<=4096,'quota_terminal_pending_bound')

def menu_exact(provider,screen):
    command=PROFILE[provider]['command'];rows=lines(screen)
    # Strictly require one actual native command-menu result. Input echo
    # alone and any other command suggestion are not admission.
    matching=[r for r in rows if re.match(r'^(?:[>❯»›*]\s*)?/[A-Za-z0-9_-]+\s+\S',r)]
    chosen=[r for r in matching if re.search(PROFILE[provider]['menu'],r,re.I)]
    return len(chosen)==1 and len(matching)==1 and (provider!='xai' or 'built-in' in chosen[0].lower())

def ready(provider,screen):
    rows=lines(screen)
    return any(READY[provider] in r for r in rows) and any(re.fullmatch(r'[>❯›]\s*',r) for r in rows)

def observe_pty(provider,fd,process,*,version,deadline_seconds=45,expected_tiers=(),complete_claude=False,clock=time.monotonic,wall=time.time):
    """Only send the fixed built-in slash command, never a model prompt.

    The trusted caller must start the exact isolated, authenticated native
    child with a 64x160 PTY, TZ=UTC, no source inputs/tools/hooks and no
    password/login/upgrade dialog, and own termination/reaping. This function
    does not itself claim that native authentication or quota completeness is
    proved; returns a sanitized *observation*, not an executable permit.
    """
    need(provider in PROFILE and isinstance(version,str) and re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+',version),'quota_terminal_version_unqualified')
    need(type(deadline_seconds) is int and 1<=deadline_seconds<=90,'quota_terminal_deadline')
    screen=Screen();total=0;start=clock();stage='ready';last=clock();body=None;before_submit=None;submitted=None
    while clock()-start<deadline_seconds:
        need(process.poll() is None,'quota_terminal_child_exited')
        if select.select([fd],[],[],.1)[0]:
            try:b=os.read(fd,4096)
            except OSError as e:
                if e.errno==errno.EIO:raise QuotaUnavailable('quota_terminal_child_exited') from None
                raise
            need(bool(b),'quota_terminal_eof');total+=len(b);need(total<=CAP,'quota_terminal_output_bound')
            screen.feed(b);last=clock();continue
        # Wait for a stable redraw before considering a screen.
        if clock()-last<.35 or screen.pending:continue
        frame=screen.text()
        if stage=='ready' and ready(provider,frame):
            os.write(fd,PROFILE[provider]['command'].encode());stage='menu';last=clock()
        elif stage=='menu' and menu_exact(provider,frame):
            before_submit=frame;os.write(fd,b'\r');stage='quota';last=submitted=clock()
        elif stage=='quota' and last>submitted and frame!=before_submit:
            try:body=project(provider,frame,wall(),expected_tiers=expected_tiers)
            except QuotaUnavailable:continue
            if complete_claude and not body.get('completeVisibleUsageTab'):continue
            return {**body,'cliVersion':version,'nativeCommand':PROFILE[provider]['command'],
                    'modelPromptSubmitted':False,'rawTerminalRetained':False,'terminalBytes':total}
    raise QuotaUnavailable('quota_terminal_'+stage+'_unavailable')


def native_argv(provider,executable):
    """Exact reviewed CLI switches; no prompt, caller-supplied flags or shell."""
    exe=Path(executable)
    wanted={'anthropic':'claude','google':'gemini','xai':'grok'}
    need(provider in wanted and exe.is_absolute() and exe.name==wanted[provider],'quota_terminal_client_identity')
    options={
        # --no-session-persistence only works in print mode; the entire
        # interactive disposable home is retired instead.
        'anthropic':['--tools','','--strict-mcp-config','--mcp-config','{"mcpServers":{}}',
                     '--setting-sources','','--permission-mode','plan','--no-chrome'],
        # No prompt or model selection. Existing stock isolated Gemini
        # settings/policy are supplied by the trusted profile owner.
        'google':[],
        'xai':['--disable-web-search','--no-subagents','--no-plan','--permission-mode','dontAsk','--tools',''],
    }
    return [str(exe),*options[provider]]

def launch_in_stock_profile(provider,*,executable,version,workspace,environment,child_kwargs,
                            expected_tiers=(),deadline_seconds=45,complete_claude=False):
    """Use an *already* admitted stock isolated profile, never a login or human home.

    This callable is deliberately not a CLI accepting credential directories:
    caller must retain and check the current registry/credential-generation,
    native role receipt and stock locks, stage the proper account, and own
    source isolation and same-account refresh/teardown. This function owns
    only the exact terminal child, its PTY and sanitized observation.
    """
    need(provider in PROFILE and isinstance(version,str) and re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+',version),'quota_terminal_version_unqualified')
    need(os.geteuid()==0,'quota_terminal_stock_controller_required')
    # Stock codex_popen_kwargs supplies the exact nonroot uid/gid, empty
    # supplemental groups, and restrictive environment. Do not allow it
    # to replace the process launch policy through a dictionary of extras.
    need(set(child_kwargs)=={'env','user','group','extra_groups','umask'} and
         type(child_kwargs.get('user')) is int and child_kwargs['user']>0 and
         type(child_kwargs.get('group')) is int and child_kwargs['group']>0 and
         child_kwargs['extra_groups']==() and child_kwargs['umask']==0o077,
         'quota_terminal_stock_child_identity')
    home=Path(environment.get('HOME',''));workspace=Path(workspace)
    need(home.is_absolute() and home.resolve()==home and workspace.is_absolute() and workspace.resolve()==workspace
         and home.parent==workspace.parent and home!=workspace
         and home.stat().st_uid==child_kwargs['user'] and not home.stat().st_mode&0o077,
         'quota_terminal_disposable_profile_unproven')
    need(home.parent.stat().st_uid==0 and not home.parent.stat().st_mode&0o022 and
         workspace.is_dir() and workspace.stat().st_uid==0 and not workspace.stat().st_mode&0o022 and
         next(workspace.iterdir(),None) is None,'quota_terminal_workspace_not_empty_or_owned')
    for name in ('GROK_HOME','CLAUDE_CONFIG_DIR','GEMINI_CLI_HOME','XDG_CONFIG_HOME','XDG_CACHE_HOME',
                 'XDG_DATA_HOME','CODEX_HOME','TMPDIR','TMP','TEMP'):
        if environment.get(name):
            value=Path(environment[name])
            need(value.is_absolute() and value.resolve()==value and value.is_relative_to(home.parent),
                 'quota_terminal_profile_override_outside_disposable')
    # No API/fallback/billing environment, no provider human HOME, no settings
    # from a source checkout. Caller separately proves stock scope.
    for k in ('ANTHROPIC_API_KEY','OPENAI_API_KEY','XAI_API_KEY','GEMINI_API_KEY','GOOGLE_API_KEY',
              'GOOGLE_APPLICATION_CREDENTIALS','GOOGLE_CLOUD_PROJECT','GOOGLE_CLOUD_PROJECT_ID','ANTHROPIC_AUTH_TOKEN',
              'LD_PRELOAD','LD_LIBRARY_PATH','NODE_OPTIONS'):
        need(not environment.get(k),'quota_terminal_api_or_other_account_environment')
    argv=native_argv(provider,executable)
    env={**environment,'TERM':'xterm-256color','TZ':'UTC','LANG':'C.UTF-8','LC_ALL':'C.UTF-8'}
    kwargs={**child_kwargs,'env':env}
    child=None;master,slave=pty.openpty()
    try:
        fcntl.ioctl(slave,0x5414,struct.pack('HHHH',64,160,0,0))
        child=subprocess.Popen(argv,stdin=slave,stdout=slave,stderr=slave,cwd=workspace,
                               start_new_session=True,**kwargs)
        os.close(slave);slave=None
        return observe_pty(provider,master,child,version=version,deadline_seconds=deadline_seconds,
                           expected_tiers=expected_tiers,complete_claude=complete_claude)
    finally:
        if slave is not None:os.close(slave)
        if child is not None and child.poll() is None:
            # New, exact process group owned by this Popen; never signal a
            # name, another account, or an arbitrary existing process.
            try:os.killpg(child.pid,signal.SIGTERM)
            except ProcessLookupError:pass
            try:child.wait(timeout=3)
            except subprocess.TimeoutExpired:
                try:os.killpg(child.pid,signal.SIGKILL)
                except ProcessLookupError:pass
                child.wait(timeout=3)
        os.close(master)
