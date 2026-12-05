#!/usr/bin/env python3
"""Compare independently retained reader runs. Launch from a trusted checkout."""
import argparse
import ast
from collections import Counter,OrderedDict
from datetime import datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import selectors
import stat
import subprocess
import sys
import time


CONTRACT='rockingest.reader-engineering-gate.v1'
MAX_FILE=32*1024**2
MAX_INPUT=128*1024**2
MAX_SCOPES=64
MAX_SCOPES_PER_EDITION=32
MAX_ROWS=2000
MAX_VIEWS=8000
MAX_GIT=512*1024
MAX_CHANGES=12
GIT='/usr/bin/git'
READERS={
    'numbered_pdf':frozenset(('numbered_boulder_pdf','numbered_guide_map','numbered_photo_lines','lettered_boulder_pdf')),
    'website':frozenset(('numbered_web_photo','website_composite_strokes','website_cross_view_wall',
                        'website_embedded_legend','website_printed_grades','website_repeated_boulders',
                        'website_station_spans')),
}
# Checker-owned explicit production paths. No path patterns that accidentally
# include a verifier, schema, gate or another authority. Mixed modules are
# editable only in named production functions; all other bytes are frozen.
EXTENDED_PROFILE='reader-source-mapping-v1'
FULL_REPLAY='ordinary-three-source-replay-v1'
FULL_ORIGINALS=frozenset((
    'e9d63ad3d4a69c7093a9d8768f4318c3627e9b556ac7e2fb7efaccb84e42dd6c',
    '9806b607ad8cdbed0b3dd92d3e47611dc828b70be01b0c1f01e908bec1a7852b',
    '8a5c6413f746854923b38e0b9b876032680c7711c1fda2729f2a692a3abc81ca',
))
EXTENDED_PY={
    'scripts/qualification/website_authored_cliff.py': None,
    'scripts/qualification/website_legend_association.py': None,
    'scripts/qualification/website_effective_grades.py': None,
    'scripts/qualification/website_unlocated.py': frozenset(('named_like','location_evidence','matches_photo_identity')),
    'scripts/qualification/website_photo_sources.py': frozenset(('reliable_marks','swatch_photo_membership','matched_views','composite_fields','visual_fields','gallery_photo_unit')),
    'scripts/qualification/website_composite_panels.py': None,
    'scripts/qualification/website_entry_inventory.py': frozenset(('inventory_rows','inventory_uncaptioned_panoramas',
        'inventory_cross_view_walls','composite_key_scope','hold_composite_key_rows','composite_key_identity',
        'inventory_composite_panels','inventory_overlaid_keys','inventory_swatch_numerals','inventory_side_legends')),
    'scripts/qualification/foreground_website_rows.py': frozenset(('printed_grade_fields','stage_printed_table_grade','stage_printed_caption_grade',
        'corrected_grade_finding','row_parent','row_facts','gallery_subject','prepare_pending_gallery_frames','delivery_photos')),
    'engine/rockingest_engine/climb_approach_routing.py': frozenset(('pin_physical_revisions','prepare_traces','route_connectors','prepare')),
    'engine/rockingest_engine/reader_delivery.py': frozenset(('source_number_evidence','missing_line','gallery_projection','blocked_appearances','marked_cliff')),
    'engine/rockingest_engine/climb_assets.py': frozenset(('associated_photo','source_photo_jpeg','render_photo_asset')),
    'engine/rockingest_engine/website_catalog_frames.py': frozenset(('projection_key',)),
    'engine/rockingest_engine/guide_legend_cliff.py': frozenset(('bound_proof',)),
    'engine/rockingest_engine/climb_assembly.py': frozenset(('owner_holds','record_revision','retained_path_revision','payload_basis')),
}

# Two pure source mapping modules, and bounded assembler production body.
EXTENDED_TS={
    'packages/climb-assembly/src/source-record.ts': None,
    'packages/climb-assembly/src/source-information.ts': None,
    'packages/climb-assembly/src/source-access.ts': None,
    'packages/climb-assembly/src/assemble.ts': ('export function assemble(raw:', '/** A caller supplies only this climb'),
    'packages/climb-assembly/src/approach-routing.ts': ("return {outcome:'OUTSIDE_COVERAGE' as const,proofSha256:proof.proofSha256};",
        '/** Metres of the routed walk'),
}
def new_reader_path(path):
    # Generic namespace, deliberately no future benchmark implementation names.
    return isinstance(path,str) and re.fullmatch(r'(?:scripts/qualification|engine/rockingest_engine)/reader_extension_[a-z][a-z0-9_]{0,60}\.py',path) is not None

SHA=re.compile(r'[a-f0-9]{64}\Z')
OID=re.compile(r'(?:[a-f0-9]{40}|[a-f0-9]{64})\Z')
STATIC_ID=re.compile(r'(?i)\b(?:[a-f0-9]{64}|[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12})\b')
PROTECTED_TEXT=re.compile(r'(?i)(?:\bgold[/\\]|\b(?:expected|reference|golden)[_-](?:answers|results|fixture)\b)')
MACHINE_CODE=re.compile(r'[a-zA-Z0-9_][a-zA-Z0-9_.:>\-]{0,299}\Z')
ASPECTS=frozenset(('fields','context','photos','lines'))


class GateError(Exception):
    def __init__(self,code,*,decision='rejected',**where):
        super().__init__(code)
        self.decision=decision
        self.issue={'code':code,**where}


def canonical(value):
    return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode()


def digest(value):
    return sha256(canonical(value)).hexdigest()


def unique_pairs(items):
    value=dict(items)
    if len(value)!=len(items):
        raise ValueError('duplicate key')
    return value


def json_bytes(raw):
    return json.loads(raw,object_pairs_hook=unique_pairs,parse_constant=reject_constant)


def reject_constant(_):
    raise ValueError('nonfinite JSON value')


def file_bytes(path,limit):
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,'rb') as stream:
        info=os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size>limit:
            raise GateError('artifact_size_or_type_invalid')
        data=stream.read(limit+1)
    if len(data)>limit:
        raise GateError('artifact_size_or_type_invalid')
    return data


class Artifacts:
    """Checker-owned paths and hashes. The request cannot name these files."""
    def __init__(self,root):
        self.root=root
        self.left=MAX_INPUT
        self.seen={}
        self.cache=OrderedDict()
        self.cache_bytes=0

    def read(self,spec,*,decode=True):
        if not isinstance(spec,dict) or set(spec)!={'path','sha256'} or not valid_sha(spec['sha256']):
            raise GateError('artifact_descriptor_invalid')
        path=self.root/spec['path']
        if Path(spec['path']).is_absolute() or path!=path.resolve() or not path.is_relative_to(self.root):
            raise GateError('artifact_path_not_trusted')
        identity=(path,spec['sha256'])
        try:
            info=path.lstat()
            stamp=(info.st_dev,info.st_ino,info.st_size,info.st_mtime_ns,info.st_ctime_ns)
        except FileNotFoundError:
            raise GateError('artifact_missing') from None
        if identity in self.seen and self.seen[identity]!=stamp:
            raise GateError('artifact_digest_mismatch')
        if identity in self.cache:
            raw,value=self.cache[identity]
            self.cache.move_to_end(identity)
            if decode and value is None:
                value=json_bytes(raw);self.cache[identity]=(raw,value)
            return value if decode else None
        try:
            raw=file_bytes(path,MAX_FILE if identity in self.seen else min(MAX_FILE,self.left))
        except FileNotFoundError:
            raise GateError('artifact_missing') from None
        if sha256(raw).hexdigest()!=spec['sha256']:
            raise GateError('artifact_digest_mismatch')
        if identity not in self.seen:
            self.left-=len(raw);self.seen[identity]=stamp
        value=json_bytes(raw) if decode else None
        # One source-wide ledger/owner/receipts bundle is shared by all its
        # sectors. Count each immutable input once and avoid reopening it 21x.
        while self.cache and self.cache_bytes+len(raw)>MAX_FILE:
            _,(old,_)=self.cache.popitem(last=False);self.cache_bytes-=len(old)
        if len(raw)<=MAX_FILE:
            self.cache[identity]=(raw,value);self.cache_bytes+=len(raw)
        return value if decode else None


def valid_sha(value):
    return isinstance(value,str) and SHA.fullmatch(value) is not None


def valid_oid(value):
    return isinstance(value,str) and OID.fullmatch(value) is not None


def token(value):
    return isinstance(value,str) and 0<len(value)<=240 and all(ch.isprintable() for ch in value)


def git(repo,*args):
    # No repository execution, environment overrides, network lazy fetch, hooks,
    # working-tree filters, shell, replace refs, ext diff, or external textconv.
    env={'PATH':'/usr/bin:/bin','LANG':'C','GIT_CONFIG_NOSYSTEM':'1','GIT_CONFIG_GLOBAL':'/dev/null',
         'GIT_TERMINAL_PROMPT':'0','GIT_NO_LAZY_FETCH':'1','GIT_OPTIONAL_LOCKS':'0'}
    command=[GIT,'--no-replace-objects','--git-dir',str(repo),*args]
    with subprocess.Popen(command,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                          env=env,cwd='/') as process,selectors.DefaultSelector() as waiting:
        end=time.monotonic()+15
        data=bytearray()
        waiting.register(process.stdout,selectors.EVENT_READ)
        try:
            while True:
                timeout=end-time.monotonic()
                if timeout<=0 or not waiting.select(timeout):
                    raise GateError('git_read_deadline')
                chunk=os.read(process.stdout.fileno(),min(65536,MAX_GIT+1-len(data)))
                if not chunk:
                    break
                data.extend(chunk)
                if len(data)>MAX_GIT:
                    raise GateError('git_output_limit')
            if process.wait(timeout=max(0.01,end-time.monotonic())):
                raise GateError('git_object_unavailable')
        finally:
            if process.poll() is None:
                process.kill()
    return bytes(data)


def git_commit(repo,commit):
    if not valid_oid(commit):
        raise GateError('commit_identity_invalid')
    if git(repo,'cat-file','-t',commit).strip()!=b'commit':
        raise GateError('git_object_is_not_commit')
    tree=git(repo,'rev-parse','--verify',commit+'^{tree}').decode().strip()
    if not valid_oid(tree):
        raise GateError('git_tree_identity_invalid')
    return tree


def numeric_grid(node):
    if not isinstance(node,(ast.List,ast.Tuple)) or len(node.elts)<5:
        return False
    return all(isinstance(point,(ast.List,ast.Tuple)) and 2<=len(point.elts)<=4 and all(
        isinstance(value,ast.Constant) and type(value.value) in (float,int) for value in point.elts)
        for point in node.elts)


def regex_pattern_constructors(tree):
    """Only unambiguous module-level standard re pattern construction.

    Never evaluate the pattern. The exemption is not based on the attribute
    spelling alone, and other literal/dynamic-payload checks still apply.
    Unknown binding or use keeps the original conservative refusal.
    """
    parents={child:node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    direct=[node for node in tree.body if isinstance(node,ast.Import) and
            any(a.name=='re' and a.asname is None for a in node.names)]
    if len(direct)!=1:return set()
    imported=direct[0]
    methods={'compile','match','fullmatch','search','findall','finditer','split','sub','subn','escape'}
    flags={'A','ASCII','I','IGNORECASE','L','LOCALE','M','MULTILINE','S','DOTALL','U','UNICODE','X','VERBOSE','NOFLAG'}
    for node in ast.walk(tree):
        if isinstance(node,(ast.Import,ast.ImportFrom)):
            if isinstance(node,ast.ImportFrom) and (node.module in ('re','sys','importlib','builtins') or any(a.name in ('*','re') for a in node.names)):
                return set()
            for a in node.names:
                bound=a.asname or a.name.split('.')[0]
                if node is imported and a.name=='re' and a.asname is None:continue
                if bound=='re' or isinstance(node,ast.Import) and a.name.split('.')[0] in ('re','sys','importlib','builtins'):return set()
        if (isinstance(node,ast.arg) and node.arg=='re' or
            isinstance(node,(ast.FunctionDef,ast.AsyncFunctionDef,ast.ClassDef,ast.ExceptHandler,ast.MatchAs,ast.MatchStar)) and node.name=='re' or
            isinstance(node,ast.MatchMapping) and node.rest=='re' or
            isinstance(node,(ast.Global,ast.Nonlocal)) and 're' in node.names):return set()
        if isinstance(node,ast.Name) and node.id=='re':
            parent=parents.get(node)
            if not (isinstance(node.ctx,ast.Load) and isinstance(parent,ast.Attribute) and parent.value is node and isinstance(parent.ctx,ast.Load)):
                return set()
            caller=parents.get(parent)
            if parent.attr not in flags and not (parent.attr in methods and isinstance(caller,ast.Call) and caller.func is parent):
                return set()
        # No direct access to a module registry, dynamic importer or namespace
        # reflection in a module relying on this narrowly proved identity.
        if isinstance(node,ast.Attribute) and node.attr in ('modules','__dict__','__globals__','__builtins__'):
            return set()
        if isinstance(node,ast.Call) and isinstance(node.func,ast.Name) and node.func.id in ('globals','locals','vars','__import__','exec','eval','setattr','delattr'):
            return set()

    # Establish strings only by single unconditional earlier assignments;
    # interpolation can refer to these known strings, not arbitrary code.
    bindings={};all_stores=Counter()
    for n in ast.walk(tree):
        if isinstance(n,ast.Name) and isinstance(n.ctx,(ast.Store,ast.Del)):all_stores[n.id]+=1
        elif isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef,ast.ClassDef,ast.ExceptHandler,ast.MatchAs,ast.MatchStar)) and n.name:all_stores[n.name]+=1
        elif isinstance(n,ast.MatchMapping) and n.rest:all_stores[n.rest]+=1
        elif isinstance(n,ast.arg):all_stores[n.arg]+=1
        elif isinstance(n,(ast.Import,ast.ImportFrom)):
            for alias in n.names:all_stores[alias.asname or alias.name.split('.')[0]]+=1
        elif isinstance(n,(ast.Global,ast.Nonlocal)):
            all_stores.update(n.names)
    def pattern(node):
        if isinstance(node,ast.Constant):return isinstance(node.value,(str,bytes))
        if isinstance(node,ast.Name):return node.id in bindings
        if isinstance(node,ast.JoinedStr):return all(
            isinstance(v,ast.Constant) and isinstance(v.value,str) or
            isinstance(v,ast.FormattedValue) and v.conversion==-1 and v.format_spec is None and
                isinstance(v.value,ast.Name) and v.value.id in bindings for v in node.values)
        return False
    accepted=set();ready=False
    for statement in tree.body:
        if statement is imported:ready=True
        if isinstance(statement,ast.Assign) and len(statement.targets)==1 and isinstance(statement.targets[0],ast.Name):
            target=statement.targets[0];value=statement.value
            if all_stores[target.id]==1 and pattern(value):bindings[target.id]=value
            if (ready and isinstance(value,ast.Call) and isinstance(value.func,ast.Attribute) and
                isinstance(value.func.value,ast.Name) and value.func.value.id=='re' and value.func.attr=='compile' and
                len(value.args)==1 and not value.keywords and pattern(value.args[0])):
                accepted.add(value)
    return accepted


def risky_literals(raw,blocked):
    found=Counter()
    tree=ast.parse(raw)
    patterns=regex_pattern_constructors(tree)
    for node in ast.walk(tree):
        if isinstance(node,ast.Constant) and isinstance(node.value,(str,bytes)):
            text=node.value.decode('utf-8','ignore') if isinstance(node.value,bytes) else node.value
            if (len(text)>1500 or PROTECTED_TEXT.search(text) or STATIC_ID.search(text) or
                    re.fullmatch(r'[A-Za-z0-9+/=_-]{120,}',text) or digest(text) in blocked):
                found[('protected_reference_or_embedded_literal',digest(text))]+=1
        elif numeric_grid(node):
            found[('embedded_coordinate_grid',ast.dump(node,include_attributes=False))]+=1
        elif blocked and isinstance(node,(ast.List,ast.Tuple,ast.Dict)):
            try:
                fingerprint=digest(ast.literal_eval(node))
            except (TypeError,ValueError,RecursionError):
                continue
            if fingerprint in blocked:
                found[('protected_reference_or_embedded_literal',fingerprint)]+=1
        elif isinstance(node,ast.Call):
            target=node.func
            name=target.id if isinstance(target,ast.Name) else target.attr if isinstance(target,ast.Attribute) else None
            if name in ('eval','exec','compile','__import__','b64decode','exec_module','import_module','loads') and node not in patterns:
                # JSON decoding published source metadata is common. A literal
                # encoded program or fixture is never a new source dependency.
                if name!='loads' or any(isinstance(arg,ast.Constant) for arg in node.args):
                    found[('dynamic_reader_or_embedded_payload',ast.dump(node,include_attributes=False))]+=1
    return found


def benchmark_answer_path(path):
    """Mask frozen benchmark inputs/answers, not ordinary checker algorithms."""
    if not isinstance(path,str):return True
    parts=path.lower().split('/')
    groups=[i for i,part in enumerate(parts) if re.search(r'(?:^|[_-])benchmarks?(?:[0-9]+)?(?:$|[_-])',part)]
    protected={'check','checks','reference','references','case','cases','answer','answers','expected','expectation','expectations','gold','golden','threshold','thresholds',
               'rubric','rubrics','oracle','oracles','measurement','measurements','fixture','fixtures','evidence','score','scores','results','verdicts'}
    for index in groups:
        inside=parts[index+1:]
        for part in inside[:-1]:
            if set(re.split(r'[_-]',part))&protected:return True
        if inside:
            name=Path(inside[-1]).stem
            tokens=set(re.split(r'[_-]',name))
            if tokens&{'answer','answers','expected','expectation','expectations','gold','golden','threshold','thresholds','rubric','rubrics','oracle','oracles','measurement','measurements'}:
                return True
            if Path(inside[-1]).suffix in ('.json','.yaml','.yml','.toml','.ini','.conf') and tokens&{'check','checks','reference','references','case','cases','score','scores','result','results','verdict','verdicts'}:
                return True
    return False


def legacy_code_path(path):
    if benchmark_answer_path(path):return False
    if not isinstance(path,str) or not re.fullmatch(r'[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+',path):
        return False
    parts=path.split('/')
    if any(p in ('.','..','gold','baselines','fixtures','references','evidence','secrets','node_modules','dist') or p.startswith('.') for p in parts):
        return False
    # Independent answer-bearing checker fixtures remain separate from the
    # historical production implementation and ordinary tests.
    if path.startswith('workers/guide_observer/tests/') or parts[-1].startswith(('score_','compare_')):return False
    return parts[0] in ('engine','workers','packages','scripts','services','web') and Path(path).suffix in ('.py','.ts','.tsx','.js','.mjs','.sql','.css','.html','.sh')


# Read-only historical production/ordinary test code. Configuration source and
# migrations are code; live configuration, reference measurements and provider
# account values are not. Never use this policy as an edit allowlist.
CODE_ROOTS=frozenset(('engine','workers','packages','scripts','apps','db','ops','tests','services','web','.github'))
CODE_SUFFIXES=frozenset(('.py','.ts','.tsx','.js','.mjs','.cjs','.sql','.css','.html','.sh','.awk','.toml','.yaml','.yml','.json','.conf','.ini'))
ROOT_CODE=frozenset(('package.json','package-lock.json','tsconfig.base.json','compose.development.yaml','.env.example','.dockerignore','.gitignore','.gitattributes'))


def code_path(path):
    if benchmark_answer_path(path):return False
    if not isinstance(path,str) or not re.fullmatch(r'[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*',path):
        return False
    parts=path.split('/');name=parts[-1];lower=name.lower()
    if any(p in ('.','..','gold','baselines','fixtures','references','evidence','secrets','node_modules','dist',
                  'benchmark','benchmarks','holdout','heldout','private','credentials','accounts','vendor','storage','data') or
           (p.startswith('.') and p not in ('.github','.env.example','.dockerignore','.gitignore','.gitattributes')) for p in parts):
        return False
    # These paths contain checker-only expected answers, or are answer
    # materializers. Keep their algorithms inaccessible only if answer-bearing.
    if path.startswith('workers/guide_observer/tests/') or lower.startswith(('score_','compare_','build_topo_gold_fixture')):
        return False
    if lower.endswith(('.pem','.key','.p12','.sqlite','.db')) or lower.startswith(('.env','credentials','secrets','provider-accounts')):
        return path=='.env.example'
    if len(parts)==1:
        return path in ROOT_CODE or (Path(name).suffix in CODE_SUFFIXES and not any(token in lower for token in
            ('reference','gold','answer','secret','credential','account','benchmark','receipt','evidence')))
    if parts[0] not in CODE_ROOTS:return False
    # Real checked-in runtime config templates remain readable; recorded
    # private/live/account/commissioning/answer artifacts do not.
    if Path(name).suffix in ('.json','.yaml','.yml','.toml','.ini','.conf') and (
            any(token in lower for token in ('reference','gold','answer','secret','credential','account','benchmark','receipt','evidence')) and
            not lower.endswith(('.schema.json','.example.json','.example.yaml','.example.yml'))):
        return False
    return (Path(name).suffix in CODE_SUFFIXES or name.startswith(('Dockerfile','Caddyfile','Makefile')))


def extended_paths(format_name):
    if format_name not in READERS:
        raise GateError('reader_format_outside_gate')
    shared_py={'engine/rockingest_engine/climb_approach_routing.py','engine/rockingest_engine/climb_assembly.py','engine/rockingest_engine/climb_assets.py'}
    shared=set(EXTENDED_TS) | shared_py
    website=set(EXTENDED_PY)-shared_py
    return shared | (website if format_name=='website' else set())


def python_protected(raw,allowed,new_helpers=()):
    # Preserve the exact complete text outside existing authorized top-level
    # functions, including imports, signatures, decorators and all verifier/
    # dispatch dependencies. No addition or duplicate function can hide them.
    tree=ast.parse(raw)
    lines=raw.splitlines(keepends=True)
    selected={}
    for node in tree.body:
        if isinstance(node,(ast.FunctionDef,ast.AsyncFunctionDef)) and node.name in set(allowed)|set(new_helpers):
            if node.name in selected or not node.body:
                raise GateError('ambiguous_engineering_function_scope')
            first=node.body[0].lineno-1
            if first<=node.lineno-1:
                raise GateError('engineering_function_scope_requires_body_lines')
            selected[node.name]=(first,node.end_lineno)
            if node.name in new_helpers:
                # The whole explicitly named new helper is additive; no
                # existing function signature or verifier can be modified.
                if node.decorator_list or any(isinstance(n,ast.Call) for n in ast.walk(node.args)):
                    raise GateError('new_engineering_helper_decorator_or_default_forbidden')
                selected[node.name]=(node.lineno-1,node.end_lineno)
    # A missing function in an old pre-fix baseline isn't implicitly writable.
    result=[]
    cursor=0
    for name,(start,end) in sorted(selected.items(),key=lambda kv:kv[1]):
        result.extend(lines[cursor:start])
        if name not in new_helpers:
            result.append(('<editable-body:'+name+'>\n').encode());cursor=end
        else:
            # The new helper has no baseline extent. Strip at most one
            # separating empty line introduced with the definition.
            cursor=end+1 if end<len(lines) and not lines[end].strip() else end
    result.extend(lines[cursor:])
    return b''.join(result)


def ts_protected(raw,markers):
    if markers is None:
        return b''.join(line for line in raw.splitlines(keepends=True) if line.lstrip().startswith(b'import '))
    start,end=(v.encode() for v in markers)
    if raw.count(end)!=1:
        raise GateError('engineering_typescript_scope_ambiguous')
    b=raw.index(end)
    if raw[:b].count(start)!=1:raise GateError('engineering_typescript_scope_ambiguous')
    a=raw.index(start)
    if a>=b or b'\n' not in raw[a:b]:
        raise GateError('engineering_typescript_scope_ambiguous')
    # Keep the entire export signature and suffix containing the independent
    # validator, including validateGraph, receipt and withdrawal checks.
    line_end=raw.index(b'\n',a)
    return raw[:line_end+1]+raw[b:]


def extended_python_risks(raw):
    tree=ast.parse(raw)
    found=Counter()
    regex_calls=regex_pattern_constructors(tree)
    forbidden={'os','sys','subprocess','socket','httpx','requests','urllib','ctypes','importlib','pickle','marshal',
               'builtins','psycopg','sqlite3','pathlib','shutil','tempfile','threading','multiprocessing','fcntl'}
    unsafe_calls={'open','eval','exec','compile','__import__','system','popen','fork','spawn','run','call',
                  'execute','executemany','cursor','connect','commit','rollback','environ','getenv','putenv',
                  'unlink','remove','rename','write_text','write_bytes','write','read_bytes','read_text',
                  'send','post','get_url','urlopen','setattr','delattr','globals','locals','vars','getattr'}
    for node in ast.walk(tree):
        if isinstance(node,(ast.Import,ast.ImportFrom)):
            names=[x.name.split('.')[0] for x in node.names] if isinstance(node,ast.Import) else [(node.module or '').split('.')[0]]
            if (any(name in forbidden for name in names) or any(x.name=='*' for x in node.names) or any(any(part in ('db','delivery','review','verification','approval','source_imports','climb_assets') for part in alias.name.split('.')) for alias in node.names) or
                isinstance(node,ast.ImportFrom) and any(piece in ('db','delivery','review','verification','approval','source_imports','climb_assets') for piece in [*(node.module or '').split('.'),*(alias.name for alias in node.names)])):
                found[('expanded_reader_authority_import',ast.dump(node,include_attributes=False))]+=1
        elif isinstance(node,ast.Call):
            name=node.func.id if isinstance(node.func,ast.Name) else node.func.attr if isinstance(node.func,ast.Attribute) else ''
            if name in unsafe_calls and node not in regex_calls:
                found[('expanded_reader_authority_call',ast.dump(node,include_attributes=False))]+=1
        elif isinstance(node,ast.Attribute) and (node.attr.startswith('__') or node.attr in ('environ','modules')):
            found[('expanded_reader_dynamic_attribute',ast.dump(node,include_attributes=False))]+=1
    return found


def extended_ts_risks(raw,blocked):
    # TS source mapping is replayed by the separately pinned compiler, never
    # executed by the checker static pass. Keep new authority/code/ref
    # constructs forbidden; this is a deliberately conservative lexical gate.
    text=raw.decode('utf-8')
    found=Counter()
    for line in text.splitlines():
        if (PROTECTED_TEXT.search(line) or STATIC_ID.search(line) or
            re.search(r'\b(?:eval|Function|require|process|globalThis|fetch|WebSocket|XMLHttpRequest|child_process|fs|net|http|https|Buffer)\b',line) or
            re.search(r'\bimport\s*\(',line) or '__proto__' in line or digest(line.strip()) in blocked):
            found[('expanded_typescript_authority_or_reference',digest(line.strip()))]+=1
    return found


def git_changes(repo,baseline,candidate,formats,blocked=()):
    base_tree=git_commit(repo,baseline)
    candidate_tree=git_commit(repo,candidate)
    raw=git(repo,'diff-tree','--no-commit-id','--raw','-r','-z','--no-abbrev','--no-renames',
            '--no-ext-diff','--no-textconv',base_tree,candidate_tree)
    parts=raw.split(b'\0')
    if not parts or parts[-1] or len(parts)%2!=1:
        raise GateError('git_diff_unreadable')
    if len(parts)//2>MAX_CHANGES:
        raise GateError('reader_change_limit')
    allowed={f'scripts/qualification/{reader}.py' for format_name in formats for reader in READERS[format_name]}
    extended=set().union(*(extended_paths(format_name) for format_name in formats))
    changes=[]
    broadened=False
    for metadata,rawpath in zip(parts[:-1:2],parts[1:-1:2],strict=True):
        before_mode,after_mode,before,after,change=metadata.decode('ascii').removeprefix(':').split()
        path=rawpath.decode('utf-8')
        generic_reader=new_reader_path(path)
        if path not in allowed and path not in extended and not generic_reader:
            raise GateError('path_outside_reader_allowlist',path=path)
        added=change=='A' and generic_reader and before_mode=='000000' and after_mode=='100644'
        if not added and (change!='M' or before_mode!=after_mode or before_mode not in ('100644','100755')):
            raise GateError('reader_file_add_remove_rename_or_mode_change',path=path)
        previous=b'' if added else git(repo,'cat-file','blob',before)
        current=git(repo,'cat-file','blob',after)
        try:
            if path.endswith('.py'):
                introduced=risky_literals(current,blocked)-risky_literals(previous,blocked)
                # Broader reader code must not acquire new execution, network
                # or DB authority, even where previous reviewed helpers have it.
                introduced+=extended_python_risks(current)-extended_python_risks(previous)
                if generic_reader:
                    for node in ast.parse(current).body:
                        if isinstance(node,(ast.FunctionDef,ast.AsyncFunctionDef)) and not node.decorator_list and not any(isinstance(n,ast.Call) for n in ast.walk(node.args)):
                            continue
                        if isinstance(node,(ast.Import,ast.ImportFrom)) or isinstance(node,ast.Expr) and isinstance(node.value,ast.Constant) and isinstance(node.value.value,str):continue
                        if isinstance(node,(ast.Assign,ast.AnnAssign)) and isinstance(node.value,(ast.Constant,ast.Tuple,ast.List,ast.Dict)):
                            try:ast.literal_eval(node.value);continue
                            except (ValueError,TypeError):pass
                        raise GateError('new_reader_module_not_declarative',path=path)
                if path in extended:
                    allowed_functions=EXTENDED_PY.get(path)
                    if allowed_functions:
                        old_tree,new_tree=ast.parse(previous),ast.parse(current)
                        old_names={node.name for node in old_tree.body if isinstance(node,(ast.FunctionDef,ast.AsyncFunctionDef))}
                        new_names={node.name for node in new_tree.body if isinstance(node,(ast.FunctionDef,ast.AsyncFunctionDef))}
                        additions=new_names-old_names
                        # No new helper may shadow any baseline namespace, including
                        # imported verification modules, constants or existing names.
                        occupied={node.id for node in ast.walk(old_tree) if isinstance(node,ast.Name)}
                        occupied.update(alias.asname or alias.name.split('.')[0] for node in ast.walk(old_tree)
                            if isinstance(node,(ast.Import,ast.ImportFrom)) for alias in node.names)
                        if (additions&occupied or any(not re.fullmatch(r'_?[a-z][a-z0-9_]{0,80}',name) for name in additions) or
                                python_protected(previous,allowed_functions)!=python_protected(current,allowed_functions,additions)):
                            raise GateError('protected_engineering_function_or_dependency_changed',path=path)
            else:
                introduced=extended_ts_risks(current,blocked)-extended_ts_risks(previous,blocked)
                if ts_protected(previous,EXTENDED_TS[path])!=ts_protected(current,EXTENDED_TS[path]):
                    raise GateError('protected_engineering_function_or_dependency_changed',path=path)
        except (SyntaxError,ValueError,RecursionError):
            raise GateError('reader_ast_invalid',path=path) from None
        if introduced:
            raise GateError(next(iter(sorted(introduced)))[0],path=path)
        item={'path':path,'beforeBlob':before,'afterBlob':after}
        if added:item['added']=True
        changes.append(item)
        broadened|=path in extended or generic_reader or added
    result={'baselineTree':base_tree,'candidateTree':candidate_tree,'files':changes}
    if broadened or len(changes)>1:
        result['qualification']=FULL_REPLAY
    return result


def unique(rows,key,code,limit):
    if not isinstance(rows,list) or len(rows)>limit:
        raise GateError(code)
    result={}
    for row in rows:
        identity=key(row)
        if identity in result:
            raise GateError(code)
        result[identity]=row
    return result


def row_key(value):
    if (not isinstance(value,(list,tuple)) or len(value)!=3 or not all(token(item) for item in value[:2])
            or value[2] is not None and not token(value[2])):
        raise GateError('climb_selector_invalid')
    return tuple(value)


def ledger_row(value):
    return row_key((value['place'],value['number'],value['name'] if value.get('namedVariant') else None))


def view_key(value):
    if (not isinstance(value,(list,tuple)) or len(value)!=3 or all(v is None for v in value[:2])
            or any(v is not None and (type(v) is not int or v<1 or v>10000) for v in value[:2])
            or value[2] is not None and not token(value[2])):
        raise GateError('view_selector_invalid')
    return tuple(value)


def ledger_view(value):
    panel=value.get('panel')
    if isinstance(panel,dict):
        panel=panel.get('panelId') or digest(panel)
    return view_key((value.get('slot'),value.get('page'),value.get('panelId') or panel))


def target_key(value):
    row=row_key(value['row']) if value.get('row') is not None else None
    view=view_key(value['view']) if value.get('view') is not None else None
    code=value['code']
    if (not isinstance(code,str) or not MACHINE_CODE.fullmatch(code) or view is not None and row is None):
        raise GateError('target_hold_selector_invalid')
    return row,view,code


def hold_identity(value):
    if isinstance(value,str):
        return value,''
    if not isinstance(value,dict) or not isinstance(value.get('code'),str):
        raise GateError('hold_observation_invalid')
    # Exact anchors distinguish issues that share a generic reason on one page.
    anchor={k:value[k] for k in ('page','pageId','slot','panel','panelId','number','label','place','row',
                                'column','element','engineeringItemId','source','citation','legendBox',
                                'printedLegendRow','printedKeyRow') if k in value}
    return value['code'],digest(anchor) if anchor else ''


def retain_holds(counter,row,view,values):
    for value in values:
        code,anchor=hold_identity(value)
        counter[row,view,code,anchor]+=1


def child_holds(entry,absent):
    issues=list(entry.get('assemblyErrors',[]))
    for field in ('sourceHolds','reviewHolds','appearanceHolds','linkedPitchHolds'):
        issues.extend(entry.get(field,[]))
    for missing in entry.get('pendingWork',[]):
        key='pending_work:'+missing['element']
        if key not in issues:
            issues.append(key)
    missing=entry.get('missing',[])
    if not isinstance(missing,list) or any(not isinstance(e,str) or not MACHINE_CODE.fullmatch(e) for e in missing):
        raise GateError('missing_element_inventory_invalid')
    existing={hold_identity(issue)[0] for issue in issues}
    for element in sorted(set(missing)-absent):
        key='pending_work:'+element
        if key not in existing:
            issues.append(key)
    for photo in entry.get('documentaryPhotos',[]):
        if photo.get('status') in ('held','pending') and photo.get('statusReason'):
            issues.append({**photo,'code':photo['statusReason']})
    return issues


def checked_omissions(files,scope,report,where,row,key,record,accepted,aspects,proofs):
    """Only independent, current owner-bound absence settles a missing requirement."""
    at={**where,'row':key}
    owner=unique((record.get('climb') or {}).get('omissions',[]),lambda o:o['element'],
                 'ambiguous_owner_source_omissions',MAX_ROWS)
    declared=unique(row.get('sourceOmissions',[]),lambda o:o['element'],
                    'ambiguous_ledger_source_omissions',MAX_ROWS)
    if line:=row.get('verifiedLineOmission'):
        if 'line' in declared and declared['line']!=line:
            raise GateError('conflicting_ledger_source_omissions',**at)
        declared['line']=line
    needed=declared.keys() | proofs.keys()
    needed|={element for mode,element in (('photos','photograph'),('lines','line'))
             if aspects.get(mode)=='verified_absence'}
    pending={issue['element'] for issue in row.get('pendingWork',[])}
    positive={element for element in ('photograph','line') if any(
        view.get('visibility')!='absent' or view.get('trace')=='verified' for view in row['appearances'])}
    if row.get('documentaryPhotos'):
        positive.add('photograph')
    if record.get('name'):
        positive.add('name')
    verified=set()
    for element in sorted(needed):
        proof=proofs.get(element,{})
        claim=owner.get(element)
        subject=row.get('subjectId')
        location={**at,'element':element}
        if (not accepted or not token(subject) or not claim or
                claim.get('sourceDocumentId')!=scope['editionId'] or claim.get('sourceSha256')!=scope['originalSha256'] or
                not token(claim.get('assessmentId')) or not valid_sha(claim.get('evidenceSha256')) or
                (element in declared and declared[element]!=claim) or proof.get('subjectId')!=subject or
                proof.get('ownerOmissionSha256')!=digest(claim) or
                proof.get('receiptPayloadSha256')!=accepted['receipt']['payloadSha256']):
            report.need('independent_source_omission_missing_or_unbound',**location)
        elif element in pending|positive:
            report.fail('source_omission_conflicts_with_current_evidence',**location)
        elif proof.get('status')=='fail':
            report.fail('independent_source_omission_failed',**location)
        elif proof.get('status')!='pass' or not retained(files,proof.get('evidence')):
            report.need('independent_source_omission_evidence_missing',**location)
        else:
            verified.add(element)
    current={element:digest(claim) for element,claim in owner.items() if accepted and
             claim.get('sourceDocumentId')==scope['editionId'] and claim.get('sourceSha256')==scope['originalSha256']}
    return verified,needed<=verified,current


def revision(value):
    if type(value) is int and value>0:
        return value
    if isinstance(value,str) and re.fullmatch(r'[1-9][0-9]{0,18}',value):
        return int(value)
    raise GateError('receipt_revision_invalid')


def owner_projection(row,heads,records,receipts,scope):
    receipt=row.get('ownerReceipt')
    climb=row.get('climbId')
    if not receipt:
        return None
    number=revision(receipt['revision'])
    key=(climb,number,receipt['payloadSha256'])
    owner=records.get(climb)
    official=receipts.get(key)
    head=heads.get(climb)
    if not (owner and official and head):
        return None
    inner=official['receipt']
    if (inner.get('operation')!='UPSERT' or
            [inner.get(k) for k in ('climbId','payloadSha256','idempotencyKey','revisionId')]!=
            [climb,receipt['payloadSha256'],official['idempotencyKey'],head['revision_id']] or
            revision(inner['revision'])!=number or revision(head['revision'])!=number or head['operation']!='UPSERT' or
            not token(inner.get('id')) or not valid_sha(receipt['payloadSha256'])):
        raise GateError('owner_receipt_binding_differs',scope=scope)
    context=sorted(set(head['context_ids']))
    if len(context)!=len(head['context_ids']):
        raise GateError('owner_context_ambiguous',scope=scope)
    if any(key not in records for key in context):
        return None
    content={k:v for k,v in owner.items() if k!='revision'}
    surrounding={key:{k:v for k,v in records[key].items() if k!='revision'} for key in context}
    return {'receipt':{'id':inner['id'],'key':inner['idempotencyKey'],'revisionId':inner['revisionId'],
                       'revision':number,'payloadSha256':inner['payloadSha256']},
            'recordSha256':digest(content),'contextSha256':digest(surrounding),
            'fieldSha256':{k:digest(v) for k,v in content.items()}}


def view_projection(view,proof):
    original=view.get('originalSha256')
    trace=view.get('trace')
    visibility=view.get('visibility')
    absent=view.get('visibilityEvidence')
    result={'originalSha256':original,'trace':trace,'visibility':visibility,
            'absenceSha256':digest(absent) if absent else None,'absenceChecked':view.get('absenceChecked') is True,
            'geometrySha256':None,'publicationCheck':view.get('publicationCheck'),
            'cleanPhoto':view.get('cleanPhoto'),'sourceSha256':digest(view.get('source')),
            'rawViewSha256':digest(view),'rawFieldSha256':{k:digest(value) for k,value in view.items()}}
    if not proof:
        return result,False
    if (proof.get('traceRequirementId')!=view.get('traceRequirementId') or proof.get('originalSha256')!=original or
            proof.get('trace')!=trace or proof.get('visibility')!=visibility or
            proof.get('absenceSha256')!=result['absenceSha256']):
        raise GateError('independent_view_binding_differs')
    geometry=proof.get('geometrySha256')
    if geometry is not None and not valid_sha(geometry):
        raise GateError('view_geometry_digest_invalid')
    if proof.get('points') is not None and geometry!=digest(proof['points']):
        raise GateError('view_geometry_bytes_differ')
    result['geometrySha256']=geometry
    return result,valid_sha(original) and (trace!='verified' or valid_sha(geometry))


def row_projection(row,owner):
    fields=('name','place','number','subjectId','climbId','rock','sourceOmissions','sourceNameOmission',
            'verifiedLineOmission','documentaryPhotos','missing')
    content={key:row[key] for key in fields if key in row}
    return {'contentSha256':digest(content),'fieldSha256':{k:digest(v) for k,v in content.items()},'owner':owner}


def source_accounting(ledger,scope,trust,review,where):
    """The ordinary edition ledger counts unresolved readings across all sections."""
    def summary_key(value):
        if not isinstance(value,dict) or not token(value.get('section')):
            raise GateError('ledger_section_identity_invalid',**where)
        return value['section']

    sections=unique(ledger['sections'],summary_key,'ambiguous_source_sections',MAX_SCOPES_PER_EDITION)
    expected={s['section'] for s in trust.get('sectors',[scope])
              if (s['sourceId'],s['editionId'])==(scope['sourceId'],scope['editionId'])}
    unknown=set(sections)-expected
    missing=expected-sections.keys()
    if missing or unknown:
        review.need('edition_section_census_unbound',missing=sorted(missing),unregistered=sorted(unknown),**where)
    counts=Counter(row['section'] for row in ledger['entries'])
    if counts.keys()-sections.keys():
        review.need('ledger_entry_section_summary_missing',sections=sorted(counts.keys()-sections.keys()),**where)
    summaries=[]
    for name,value in sorted(sections.items()):
        summary={'section':name,'entries':counts[name]}
        for field in ('unresolved','documentaryMediaHolds'):
            items=value.get(field,[] if field=='documentaryMediaHolds' else None)
            if not isinstance(items,list) or len(items)>MAX_VIEWS:
                review.need('edition_section_hold_inventory_unavailable',section=name,field=field,**where)
                summary[field]=None
            else:
                summary[field]=sorted([*hold_identity(item),digest(item)] for item in items)
        summaries.append(summary)
    total=sum(len(s['unresolved'] or ()) for s in summaries)
    declared=ledger.get('unresolvedSourceReadings')
    if 'unresolvedSourceReadings' in ledger and (type(declared) is not int or declared!=total or
            any(s['unresolved'] is None for s in summaries)):
        review.need('edition_unresolved_readings_count_unbound',declared=declared,enumerated=total,**where)
    projection={'declaredUnresolvedSourceReadings':declared,'enumeratedUnresolvedSourceReadings':total,
                'overviewPlacements':ledger.get('overviewPlacements'),'sections':summaries}
    identity=(scope['sourceId'],scope['editionId'],where['side'])
    observed=review.source_runs.setdefault(identity,{})
    observed[scope['id']]=projection
    return sections,projection


def check_binding(check,expected):
    if check.get('bind')!=expected:
        raise GateError('independent_runner_binding_differs')


class Comparison:
    def __init__(self):
        self.failures=[]
        self.missing=[]
        self.diff=[]
        self.targets=[]
        self.full_runs={}
        self.admission_checkpoints={}
        self.forks={}
        self.source_runs={}

    def fail(self,code,**where):
        self.failures.append({'code':code,**where})

    def need(self,code,**where):
        self.missing.append({'code':code,**where})


def full_replay_roster(trust,scopes):
    # These immutable publisher byte identities are independent of local
    # source UUIDs. Every independently registered scope in each complete
    # source must be represented; caller-declared target scope is irrelevant.
    if trust.get('qualificationProfile')!=FULL_REPLAY:
        raise GateError('three_source_replay_profile_required',decision='inconclusive')
    if set(s['originalSha256'] for s in scopes.values())!=FULL_ORIGINALS:
        raise GateError('three_source_replay_original_roster_missing',decision='inconclusive')
    expected={}
    for key,scope in scopes.items():
        identity=(scope['sourceId'],scope['editionId'],scope['format'])
        prior=expected.setdefault(scope['originalSha256'],{'identity':identity,'scopes':set()})
        if prior['identity']!=identity:
            raise GateError('three_source_replay_original_has_multiple_editions')
        prior['scopes'].add(key)
        if len(prior['scopes'])>MAX_SCOPES_PER_EDITION:
            raise GateError('three_source_replay_edition_section_limit')
    for original,entry in expected.items():
        wanted='numbered_pdf' if original=='e9d63ad3d4a69c7093a9d8768f4318c3627e9b556ac7e2fb7efaccb84e42dd6c' else 'website'
        if entry['identity'][2]!=wanted:
            raise GateError('three_source_replay_format_differs')
    registered=trust.get('fullSourceRoster')
    if not isinstance(registered,list) or len(registered)!=3:
        raise GateError('three_source_replay_independent_roster_missing',decision='inconclusive')
    actual={}
    for item in registered:
        if not isinstance(item,dict) or set(item)!={'originalSha256','sourceId','editionId','format','scopes'}:
            raise GateError('three_source_replay_independent_roster_invalid')
        original=item['originalSha256']; ids=item['scopes']
        if original in actual or not isinstance(ids,list) or len(ids)!=len(set(ids)):
            raise GateError('three_source_replay_independent_roster_invalid')
        actual[original]={'identity':(item['sourceId'],item['editionId'],item['format']),'scopes':set(ids)}
    if actual!=expected:
        raise GateError('three_source_replay_independent_roster_differs')
    return expected


def full_replay_binding(files,data,scope,git_side,trust,side,ledger,receipts,review):
    where={'scope':scope['id'],'side':side}
    spec=data.get('replay')
    if spec is None:
        review.need('ordinary_replay_execution_receipt_missing',**where);return None
    try:
        witness=files.read(spec)
    except GateError as issue:
        if issue.issue['code']!='artifact_missing':raise
        review.need('ordinary_replay_execution_receipt_missing',**where);return None
    scopes=sorted(s['id'] for s in trust['sectors'] if s['originalSha256']==scope['originalSha256'])
    expected={'contract':'rockingest.independent-ordinary-source-replay.v1','profile':FULL_REPLAY,
        'sourceId':scope['sourceId'],'editionId':scope['editionId'],'originalSha256':scope['originalSha256'],
        'checkerId':trust['checkerId'],'runnerId':trust['runnerId'],'referenceSha256':trust['reference']['sha256'],
        'scopes':scopes,**git_side,'ledgerSha256':data['ledger']['sha256'],'ownerSha256':data['owner']['sha256'],
        'receiptsSha256':data['receipts']['sha256'],'entryCount':len(ledger['entries']),'receiptCount':len(receipts)}
    if (not isinstance(witness,dict) or set(witness)!=set(expected)|{'intake','readback','runId','startedAt','finishedAt','admissionCheckpoint','fork'} or
            any(witness[k]!=v for k,v in expected.items()) or not token(witness['runId']) or
            not token(witness['startedAt']) or not token(witness['finishedAt'])):
        raise GateError('ordinary_replay_execution_binding_differs',**where)
    try:
        started=datetime.fromisoformat(witness['startedAt']);finished=datetime.fromisoformat(witness['finishedAt'])
        if started.tzinfo is None or finished.tzinfo is None or started>=finished:raise ValueError
    except (ValueError,TypeError):
        raise GateError('ordinary_replay_execution_time_invalid',**where) from None
    intake=witness['intake'];readback=witness['readback']
    if (not isinstance(intake,dict) or set(intake)!={'method','receipt','sourceSha256'} or
            intake['method'] not in ('ordinary_upload','ordinary_url') or
            intake['sourceSha256']!=scope['originalSha256'] or not isinstance(readback,dict) or
            set(readback)!={'method','receipt','settled'} or readback['method']!='ordinary_authenticated_owner' or
            readback['settled'] is not True):
        raise GateError('ordinary_replay_execution_not_full_intake_and_readback',**where)
    try:
        admission=files.read(intake['receipt']); receiver=files.read(readback['receipt'])
    except GateError as issue:
        if issue.issue['code']!='artifact_missing':raise
        review.need('ordinary_replay_http_witness_missing',**where);return None
    bind={'runId':witness['runId'],'sourceId':scope['sourceId'],'editionId':scope['editionId'],
          'originalSha256':scope['originalSha256'],**git_side}
    if (not isinstance(admission,dict) or admission.get('bind')!=bind or
            admission.get('contract')!='rockingest.independent-intake-http.v1' or admission.get('method')!=intake['method'] or
            type(admission.get('status')) is not int or not 200<=admission['status']<300 or
            not valid_sha(admission.get('bodySha256')) or not isinstance(receiver,dict) or receiver.get('bind')!=bind or
            receiver.get('contract')!='rockingest.independent-owner-readback-http.v1' or
            receiver.get('ledgerSha256')!=expected['ledgerSha256'] or receiver.get('ownerSha256')!=expected['ownerSha256'] or
            receiver.get('receiptsSha256')!=expected['receiptsSha256'] or receiver.get('status')!=200 or
            receiver.get('receiptCount')!=expected['receiptCount'] or receiver.get('entryCount')!=expected['entryCount']):
        raise GateError('ordinary_replay_http_witness_binding_differs',**where)
    # Both runs start independently from exactly the same captured admission
    # before any source-reader facts, inventory or outgoing/owner receipts.
    # This is a replay pair, not credit for two fresh independent uploads.
    try:
        checkpoint=files.read(witness['admissionCheckpoint']);fork=files.read(witness['fork'])
    except GateError as issue:
        if issue.issue['code']!='artifact_missing':raise
        review.need('ordinary_replay_pre_reader_checkpoint_missing',**where);return None
    source_bind={k:expected[k] for k in ('sourceId','editionId','originalSha256')}
    zero={'sourceFacts':0,'sourceInventories':0,'ownerReceipts':0,'sourceOutbox':0}
    if (not isinstance(checkpoint,dict) or set(checkpoint)!={'contract',*source_bind,'method','intakeHttpSha256',
            'checkpointId','producerStateSha256','receiverStateSha256','storageStateSha256','derived','current'} or
            checkpoint.get('contract')!='rockingest.independent-pre-reader-admission.v1' or
            any(checkpoint.get(k)!=v for k,v in source_bind.items()) or checkpoint.get('method')!=intake['method'] or
            not token(checkpoint.get('checkpointId')) or checkpoint.get('derived')!=zero or checkpoint.get('current') is not True or
            not all(valid_sha(checkpoint.get(k)) for k in ('intakeHttpSha256','producerStateSha256','receiverStateSha256','storageStateSha256')) or
            checkpoint['intakeHttpSha256']!=admission.get('originalAdmissionHttpSha256')):
        raise GateError('ordinary_replay_pre_reader_checkpoint_invalid',**where)
    try:
        original_spec=admission['originalAdmission']
        if original_spec['sha256']!=checkpoint['intakeHttpSha256']:raise ValueError
        original_intake=files.read(original_spec)
    except GateError as issue:
        if issue.issue['code']!='artifact_missing':raise
        review.need('ordinary_replay_original_http_admission_missing',**where);return None
    except (TypeError,ValueError,KeyError):
        raise GateError('ordinary_replay_original_http_admission_invalid',**where) from None
    if (not isinstance(original_intake,dict) or original_intake.get('contract')!='rockingest.independent-original-intake-http.v1' or
            original_intake.get('bind')!=source_bind or original_intake.get('method')!=intake['method'] or
            type(original_intake.get('status')) is not int or not 200<=original_intake['status']<300 or
            not valid_sha(original_intake.get('bodySha256')) or original_intake.get('admittedState')!='queued_before_reader'):
        raise GateError('ordinary_replay_original_http_admission_invalid',**where)
    fork_bind={**bind,'admissionCheckpointSha256':witness['admissionCheckpoint']['sha256'],
               **{k:checkpoint[k] for k in ('producerStateSha256','receiverStateSha256','storageStateSha256')}}
    if (not isinstance(fork,dict) or set(fork)!={'contract',*fork_bind,'processId','receiverId','beforeReader','mode','startedFromVerifiedCheckpoint'} or
            fork.get('contract')!='rockingest.independent-reader-fork.v1' or
            any(fork.get(k)!=v for k,v in fork_bind.items()) or not all(token(fork.get(k)) for k in ('processId','receiverId')) or
            fork.get('beforeReader')!=zero or fork.get('mode')!='isolated_pre_reader_checkpoint' or
            fork.get('startedFromVerifiedCheckpoint') is not True):
        raise GateError('ordinary_replay_pre_reader_fork_invalid',**where)
    original=scope['originalSha256']; checkpoint_sha=witness['admissionCheckpoint']['sha256']
    if review.admission_checkpoints.setdefault(original,checkpoint_sha)!=checkpoint_sha:
        raise GateError('ordinary_replay_pre_reader_checkpoint_differs',**where)
    fork_key=(original,side); fork_value=(fork['processId'],fork['receiverId'],witness['fork']['sha256'])
    if review.forks.setdefault(fork_key,fork_value)!=fork_value:
        raise GateError('ordinary_replay_pre_reader_fork_differs_between_sections',**where)
    # No subset or reader-only pair can be relabelled after the fact: the
    # independent run identity and exact full edition projections are sealed
    # into both its per-scope checks and the audit.
    key=(scope['originalSha256'],side)
    previous=review.full_runs.setdefault(key,(spec['sha256'],witness['runId']))
    if previous!=(spec['sha256'],witness['runId']):
        raise GateError('ordinary_replay_execution_differs_between_sector_checks',**where)
    return spec['sha256']


def load_run(files,data,scope,git_side,trust,review,side):
    where={'scope':scope['id'],'side':side}
    expected={'scope':scope['id'],'sourceId':scope['sourceId'],'editionId':scope['editionId'],
              'originalSha256':scope['originalSha256'],'section':scope['section'],
              'checkerId':trust['checkerId'],'runnerId':trust['runnerId'],'referenceSha256':trust['reference']['sha256'],
              **git_side}
    if data is None:
        review.need('runner_scope_artifacts_missing',**where)
        return None
    captured={}
    for name in ('ledger','owner','receipts','checks'):
        if name in data:
            if name!='checks':
                expected[name+'Sha256']=data[name]['sha256']
            try:
                captured[name]=files.read(data[name])
            except GateError as issue:
                if issue.issue['code']!='artifact_missing':
                    raise
        if name not in captured:
            review.need('runner_scope_artifact_missing',artifact=name,**where)
    ledger=captured.get('ledger')
    if ledger is None:
        return None
    owner=captured.get('owner')
    receipts=captured.get('receipts',[])
    checks=captured.get('checks') or {}
    if checks and all(name in data for name in ('ledger','owner','receipts')):
        if trust.get('qualificationProfile')==FULL_REPLAY:
            if replay_sha:=full_replay_binding(files,data,scope,git_side,trust,side,ledger,receipts,review):
                expected['replaySha256']=replay_sha
            else:
                return None
        if checks:check_binding(checks,expected)
    else:
        checks={}
    if ledger['versionId']!=scope['editionId'] or (owner and owner['sourceId']!=scope['sourceId']):
        raise GateError('ledger_scope_differs',**where)
    owner=owner or {'records':[],'heads':[]}
    if ledger['totalEntries']!=len(ledger['entries']):
        review.need('ledger_pagination_incomplete',**where)
    sections,accounting=source_accounting(ledger,scope,trust,review,where)
    if scope['section'] not in sections:
        review.need('ledger_section_missing_or_ambiguous',**where)
        return None
    rows=unique([row for row in ledger['entries'] if row['section']==scope['section']],ledger_row,'ambiguous_source_rows',MAX_ROWS)
    records=unique([item['record'] for item in owner['records']],lambda r:r['id'],'ambiguous_owner_records',MAX_ROWS*10)
    heads=unique(owner['heads'],lambda head:head['climb_id'],'ambiguous_owner_heads',MAX_ROWS*5)
    receipts=unique(receipts,lambda r:(r['climbId'],revision(r['revision']),r['payloadSha256']),
                    'ambiguous_producer_receipts',MAX_ROWS*30)
    row_checks=unique(checks.get('climbs',[]),lambda c:row_key(c['row']),'ambiguous_independent_climb_checks',MAX_ROWS)
    view_checks=unique(checks.get('views',[]),lambda c:(row_key(c['row']),view_key(c['view'])),
                       'ambiguous_independent_view_checks',MAX_VIEWS)
    target_checks=unique(checks.get('targets',[]),target_key,'ambiguous_independent_target_checks',MAX_ROWS)
    def omission_key(check):
        element=check.get('element')
        if not isinstance(element,str) or not MACHINE_CODE.fullmatch(element):
            raise GateError('independent_source_omission_element_invalid',**where)
        return row_key(check['row']),element
    omissions={}
    for (row,element),check in unique(checks.get('omissions',[]),omission_key,
                                      'ambiguous_independent_source_omission_checks',MAX_VIEWS).items():
        if row not in rows:
            review.need('independent_source_omission_row_missing',row=row,element=element,**where)
        omissions.setdefault(row,{})[element]=check
    projected={}
    views={}
    verified={}
    claimed=set()
    unavailable=set()
    holds=Counter()
    omission_states={}
    section=sections[scope['section']]
    for field in ('unresolved','documentaryMediaHolds'):
        values=section.get(field)
        if isinstance(values,list) and len(values)<=MAX_VIEWS:
            retain_holds(holds,None,None,values)
    for key,row in rows.items():
        accepted=owner_projection(row,heads,records,receipts,scope['id'])
        independent=row_checks.get(key)
        modes=(independent.get('aspects') or {}) if independent and independent.get('status')=='pass' else {}
        absent,omissions_bound,owner_omissions=checked_omissions(
            files,scope,review,where,row,key,records.get(row.get('climbId'),{}),
            accepted,modes if isinstance(modes,dict) else {},omissions.get(key,{}))
        omission_states[key]=owner_omissions,absent
        retain_holds(holds,key,None,child_holds(row,absent))
        projected[key]=row_projection(row,accepted)
        if row.get('ownerReceipt') and not accepted:
            review.need('owner_receipt_evidence_missing',row=key,**where)
        if independent and independent.get('status')=='pass':
            if (not accepted or not omissions_bound or not isinstance(modes,dict) or set(modes)!=ASPECTS or
                    any(value not in ('pass','verified_absence') for value in modes.values()) or
                    any(modes.get(k)!='pass' for k in ('fields','context')) or
                    independent.get('recordSha256')!=accepted['recordSha256'] or
                    independent.get('contextSha256')!=accepted['contextSha256'] or
                    independent.get('receiptPayloadSha256')!=accepted['receipt']['payloadSha256']):
                review.need('independent_climb_pass_unbound',row=key,**where)
            else:
                verified[key]=accepted
        if row.get('allViewsChecked'):
            claimed.add(key)
            if key not in verified:
                review.need('claimed_climb_verification_uncovered',row=key,**where)
        for at,view in unique(row['appearances'],ledger_view,'ambiguous_source_views',MAX_VIEWS).items():
            retain_holds(holds,key,at,view.get('issues',[]))
            summary,measurable=view_projection(view,view_checks.get((key,at)))
            views[key,at]=summary
            if not measurable:
                unavailable.add((key,at))
                review.need('view_geometry_or_occurrence_evidence_missing',row=key,view=at,**where)
    if len(views)>MAX_VIEWS:
        raise GateError('appearance_comparison_limit',**where)
    return {'rows':projected,'views':views,'holds':holds,'verified':verified,'claimed':claimed,'unavailable':unavailable,
            'viewChecks':view_checks,'targetChecks':target_checks,'climbChecks':row_checks,
            'sectionAccounting':next(s for s in accounting['sections'] if s['section']==scope['section']),
            'omissions':omission_states}


def inventory(files,scope,report):
    try:
        supplied=files.read(scope['inventory'])
    except GateError as issue:
        if issue.issue['code']=='artifact_missing':
            report.need('independent_inventory_missing',scope=scope['id'])
            return None
        raise
    expected={'scope':scope['id'],'editionId':scope['editionId'],'originalSha256':scope['originalSha256']}
    if supplied.get('bind')!=expected:
        raise GateError('independent_inventory_binding_differs',scope=scope['id'])
    rows=unique(supplied['climbs'],lambda row:row_key(row['row']),'ambiguous_independent_inventory',MAX_ROWS)
    if not rows:
        report.need('independent_inventory_empty',scope=scope['id'])
    if any(type(r.get('previouslyVerified')) is not bool for r in rows.values()):
        raise GateError('independent_inventory_verification_status_missing',scope=scope['id'])
    views={}
    for key,row in rows.items():
        present=unique(row['views'],lambda view:view_key(view['view']),'ambiguous_independent_view_inventory',MAX_VIEWS)
        for at,view in present.items():
            if not valid_sha(view.get('originalSha256')) or type(view.get('measured')) is not bool:
                report.need('independent_view_classification_missing',scope=scope['id'],row=key,view=at)
            views[key,at]=view
    if len(views)>MAX_VIEWS:
        raise GateError('independent_view_inventory_limit',scope=scope['id'])
    return rows,views


def check_population(report,expected,actual,base,scope,kind):
    for key in expected.keys()-base.keys():
        report.need('baseline_'+kind+'_missing',scope=scope,key=key)
    for key in expected.keys()-actual.keys():
        if key in base and kind!='view':
            report.fail('candidate_'+kind+'_lost',scope=scope,key=key)
        else:
            report.need('candidate_'+kind+'_missing',scope=scope,key=key)
    for key in (base.keys()|actual.keys())-expected.keys():
        report.need('independent_'+kind+'_not_in_inventory',scope=scope,key=key)


def compact(before,after):
    fields=set((before or {}).get('fieldSha256',{}))|set((after or {}).get('fieldSha256',{}))
    changed=sorted(field for field in fields if (before or {}).get('fieldSha256',{}).get(field)!=
                   (after or {}).get('fieldSha256',{}).get(field))
    without_fields=lambda record: {k:v for k,v in record.items() if k!='fieldSha256'} if record else None
    return {'changedFields':changed,'before':without_fields(before),'after':without_fields(after)}


def has_hold(holds,key):
    return sum(count for identity,count in holds.items() if identity[:3]==key)


def target_anchor(run,row,view):
    holds=sorted([[key,count] for key,count in run['holds'].items() if key[:2]==(row,view)],key=canonical)
    if view is not None:
        return digest([run['views'].get((row,view)),holds])
    if row is not None:
        return digest([run['rows'].get(row),holds])
    return digest(holds)


def asserted(view):
    return bool(view and (view['geometrySha256'] or view['visibility']=='absent'))


def changed_view_fields(before,after):
    a=(before or {}).get('rawFieldSha256',{})
    b=(after or {}).get('rawFieldSha256',{})
    return sorted(k for k in a.keys()|b.keys() if a.get(k)!=b.get(k))


def compare_source_accounting(report):
    changes=[]
    population={(source,edition) for source,edition,_ in report.source_runs}
    for source,edition in sorted(population):
        where={'sourceId':source,'editionId':edition}
        edition_diff={**where}
        for side in ('baseline','candidate'):
            subsets=report.source_runs.get((source,edition,side),{})
            by_digest={}
            for scope,projection in sorted(subsets.items()):
                item=by_digest.setdefault(digest(projection),{'scopes':[],'accounting':projection})
                item['scopes'].append(scope)
            edition_diff[side]=list(by_digest.values())
            if len(by_digest)>1:
                report.need('edition_accounting_disagrees_across_sector_runs',side=side,**where)
        if all(len(edition_diff[side])==1 for side in ('baseline','candidate')):
            before,after=(edition_diff[side][0]['accounting'] for side in ('baseline','candidate'))
            if (before['declaredUnresolvedSourceReadings'] is None)!=(after['declaredUnresolvedSourceReadings'] is None):
                report.need('edition_unresolved_readings_count_missing_on_one_side',**where)
            before_sections={row['section']:row for row in before['sections']}
            after_sections={row['section']:row for row in after['sections']}
            edition_diff['changedSections']=sorted(name for name in before_sections.keys()|after_sections.keys()
                                                  if before_sections.get(name)!=after_sections.get(name))
        changes.append(edition_diff)
    return changes


def publication_bound(view,climb):
    if view['visibility']=='absent':
        return view['absenceChecked'] and valid_sha(view['absenceSha256'])
    check=view['publicationCheck'] or {}
    owner=climb.get('owner') or {}
    receipt=owner.get('receipt') or {}
    clean=view['cleanPhoto'] or {}
    return bool(receipt and clean.get('verificationId') and
                check.get('payloadSha256')==receipt['payloadSha256'] and
                check.get('originalSha256')==view['originalSha256'] and
                check.get('preparation')==clean['verificationId'] and token(check.get('publishedRevisionId')) and
                valid_sha(check.get('publishedSha256')) and valid_sha(check.get('recordingSha256')))


def compare_scope(files,report,scope,baseline,candidate,expected,targets,inspections,affected):
    scope_id=scope['id']
    reference_rows,reference_views=expected
    check_population(report,reference_rows,candidate['rows'],baseline['rows'],scope_id,'climb')
    check_population(report,reference_views,candidate['views'],baseline['views'],scope_id,'view')
    observed={}
    row_changes,view_changes=[],[]
    unmeasured={name:[] for name in ('changed','newlyAsserted','dropped','unavailable')}
    for key in sorted(baseline['rows'].keys()|candidate['rows'].keys(),key=canonical):
        before=baseline['rows'].get(key)
        after=candidate['rows'].get(key)
        if before!=after:
            native=compact(before,after)
            owned=compact(before['owner'] if before else None,after['owner'] if after else None)
            for side in ('before','after'):
                if native[side] is not None:
                    native[side]['owner']=owned[side]
            row_changes.append({'row':key,**native,'ownerChangedFields':owned['changedFields']})
        old_omissions,_=baseline['omissions'].get(key,({},set()))
        new_omissions,confirmed=candidate['omissions'].get(key,({},set()))
        for element,sha in sorted(new_omissions.items()):
            if old_omissions.get(element)!=sha and element not in confirmed:
                report.need('new_owner_source_omission_not_independently_verified',
                            scope=scope_id,row=key,element=element,ownerOmissionSha256=sha)
    for key in sorted(reference_rows.keys()|baseline['verified'].keys(),key=canonical):
        if key not in baseline['verified']:
            if reference_rows[key]['previouslyVerified']:
                report.need('prior_verified_climb_check_missing',scope=scope_id,row=key)
            continue
        if key not in candidate['verified']:
            report.need('candidate_verified_climb_check_missing',scope=scope_id,row=key)
        if (row:=candidate['rows'].get(key)) is not None and row['owner'] and row['owner']!=baseline['verified'][key]:
            report.fail('previously_verified_climb_or_receipt_changed',scope=scope_id,row=key)
    for key in sorted(baseline['views'].keys()|candidate['views'].keys()|reference_views.keys(),key=canonical):
        row,at=key
        before=baseline['views'].get(key)
        after=candidate['views'].get(key)
        required=reference_views.get(key) or {}
        measured=required.get('measured')
        for side,view,run in (('baseline',before,baseline),('candidate',after,candidate)):
            if not view:
                continue
            if required and view['originalSha256']!=required.get('originalSha256'):
                report.fail('view_source_original_changed',scope=scope_id,row=row,view=at,side=side)
            observed_check=run['viewChecks'].get(key) or {}
            if measured is True:
                state=observed_check.get('status')
                if state not in ('pass','blocked','fail'):
                    report.need('independent_measured_view_missing',scope=scope_id,row=row,view=at,side=side)
                elif state=='pass' and (not (view['trace']=='verified' and valid_sha(view['geometrySha256'])) and
                                        not (view['visibility']=='absent' and view['absenceChecked'])):
                    report.fail('measured_view_pass_without_geometry_or_absence',scope=scope_id,row=row,view=at,side=side)
                elif side=='candidate' and state=='fail':
                    report.fail('independent_view_check_failed',scope=scope_id,row=row,view=at)
                if row in run['claimed'] and (state in ('fail','blocked') or
                                              not publication_bound(view,run['rows'].get(row) or {})):
                    report.fail('claimed_complete_view_lacks_current_publication',scope=scope_id,row=row,view=at,side=side)
                observed[side,key]=state
        if observed.get(('baseline',key))=='pass' and observed.get(('candidate',key))!='pass':
            if observed.get(('candidate',key)) in ('blocked','fail'):
                report.fail('verified_view_regressed',scope=scope_id,row=row,view=at)
            else:
                report.need('verified_view_recheck_missing',scope=scope_id,row=row,view=at)
        location={'row':row,'view':at}
        missing_sides=[side for side,view,run in (('baseline',before,baseline),('candidate',after,candidate))
                       if view is None or key in run['unavailable']]
        if measured is not True and missing_sides:
            unmeasured['unavailable'].append({**location,'sides':missing_sides})
        if before==after:
            continue
        metadata=changed_view_fields(before,after)
        change={'row':row,'view':at,'measured':measured,'before':before,'after':after,'changedMetadata':metadata,
                'beforeSha256':digest(before),'afterSha256':digest(after)}
        view_changes.append(change)
        if before is not None and after is not None and not missing_sides and row in baseline['verified']:
            report.fail('previously_verified_climb_appearance_changed',scope=scope_id,row=row,view=at)
        if measured is not True:
            category='changed'
            if before is not None and after is None or asserted(before) and not asserted(after):
                category='dropped'
            elif asserted(after) and (not asserted(before) or after['visibility']=='absent' and
                                      before['visibility']!='absent'):
                category='newlyAsserted'
            unmeasured[category].append({**location,'changedMetadata':metadata,'beforeSha256':change['beforeSha256'],
                                         'afterSha256':change['afterSha256']})
            inspected=inspections.get((scope_id,row,at))
            if (not inspected or
                    any(inspected.get(k)!=change[k] for k in ('beforeSha256','afterSha256'))):
                report.need('unmeasured_view_change_uninspected',scope=scope_id,row=row,view=at)
            elif inspected.get('status')=='fail':
                report.fail('unmeasured_view_inspection_failed',scope=scope_id,row=row,view=at)
            elif inspected.get('status')=='pass':
                if not retained(files,inspected.get('evidence')):
                    report.need('unmeasured_view_inspection_evidence_missing',scope=scope_id,row=row,view=at)
            else:
                report.need('unmeasured_view_review_unproven',scope=scope_id,row=row,view=at)
    new_holds=candidate['holds']-baseline['holds']
    cleared_holds=baseline['holds']-candidate['holds']
    for (row,view,code,anchor),count in sorted(new_holds.items(),key=lambda entry:canonical(entry[0])):
        report.fail('new_hold',scope=scope_id,row=row,view=view,holdCode=code,anchor=anchor,count=count)
    for row,view,code in targets:
        key=(row,view,code)
        before_sha=target_anchor(baseline,row,view)
        after_sha=target_anchor(candidate,row,view)
        result={'scope':scope_id,'row':row,'view':view,'holdCode':code,
                'beforeSha256':before_sha,'afterSha256':after_sha}
        report.targets.append(result)
        proof=candidate['targetChecks'].get(key)
        if has_hold(baseline['holds'],key)!=1:
            report.need('target_baseline_hold_missing_or_ambiguous',**result)
        elif has_hold(candidate['holds'],key):
            report.fail('target_hold_remains',**result)
        elif not proof or proof.get('beforeSha256')!=before_sha or proof.get('afterSha256')!=after_sha:
            report.need('independent_target_check_missing_or_unbound',**result)
        elif proof.get('status')=='fail':
            report.fail('independent_target_check_failed',**result)
        elif proof.get('status')=='pass':
            if not retained(files,proof.get('evidence')):
                report.need('independent_target_evidence_missing',**result)
        else:
            report.need('independent_target_outcome_unproven',**result)
    if not affected and (row_changes or view_changes or new_holds or cleared_holds or
                         baseline['sectionAccounting']!=candidate['sectionAccounting']):
        report.fail('change_outside_affected_sector_set',scope=scope_id)
    report.diff.append({'scope':scope_id,'rows':row_changes,'views':view_changes,'unmeasured':unmeasured,
                        'comparedClimbs':len(baseline['rows'].keys()&candidate['rows'].keys()),
                        'comparedViews':len(baseline['views'].keys()&candidate['views'].keys()),
                        'previouslyVerifiedClimbs':len(baseline['verified']),
                        'newHolds':sum(new_holds.values()),'clearedHolds':sum(cleared_holds.values())})


def retained(files,spec):
    if not spec:
        return False
    try:
        files.read(spec,decode=False)
    except GateError as issue:
        if issue.issue['code']=='artifact_missing':
            return False
        raise
    return True


def inspect_root(repo,root):
    for entry in git(repo,'worktree','list','--porcelain','-z').split(b'\0'):
        if entry.startswith(b'worktree '):
            checkout=Path(os.fsdecode(entry[len(b'worktree '):])).resolve()
            if root.is_relative_to(checkout):
                raise GateError('trusted_evidence_inside_repository_checkout')


def request_scope(request,scopes):
    if set(request)!={'contract','baseline','candidate','formats','affectedSectors','targets'} or request['contract']!=CONTRACT:
        raise GateError('change_declaration_invalid')
    formats=request['formats']
    if (not isinstance(formats,list) or not formats or any(not isinstance(f,str) or f not in READERS for f in formats)
            or len(set(formats))!=len(formats)):
        raise GateError('reader_format_outside_gate')
    affected=request['affectedSectors']
    if not isinstance(affected,list) or not affected or not all(token(item) for item in affected) or len(set(affected))!=len(affected):
        raise GateError('affected_sector_set_invalid')
    if set(affected)-scopes.keys():
        raise GateError('affected_sector_missing_from_independent_corpus',decision='inconclusive')
    if set(formats)!={scopes[key]['format'] for key in affected}:
        raise GateError('declared_format_does_not_match_affected_sectors')
    targets=unique(request['targets'],lambda t:(t['scope'],target_key(t)),'duplicate_declared_target_hold',MAX_ROWS)
    if not targets or {scope for scope,_ in targets}!=set(affected):
        raise GateError('affected_sector_requires_declared_target_hold')
    return formats,set(affected),targets


def evaluate(repo,request,trust,files,trust_sha):
    report=Comparison()
    if trust.get('contract')!=CONTRACT or not all(token(trust.get(k)) for k in ('checkerId','runnerId')):
        raise GateError('independent_checker_or_runner_identity_invalid')
    scopes=unique(trust['sectors'],lambda sector:sector['id'],'duplicate_independent_sector',MAX_SCOPES)
    scope_identities=set()
    for scope in scopes.values():
        identity=tuple(scope.get(key) for key in ('sourceId','editionId','section'))
        if (not all(map(token,(*identity,scope['id']))) or scope['format'] not in READERS or
                not valid_sha(scope.get('originalSha256')) or identity in scope_identities):
            raise GateError('independent_sector_identity_invalid')
        scope_identities.add(identity)
    formats,affected,targets=request_scope(request,scopes)
    blocked=trust.get('blockedLiteralSha256',[])
    if not isinstance(blocked,list) or len(blocked)>MAX_VIEWS or not all(map(valid_sha,blocked)):
        raise GateError('protected_literal_fingerprints_invalid')
    changes=git_changes(repo,request['baseline'],request['candidate'],formats,frozenset(blocked))
    if not changes['files']:
        report.fail('empty_reader_diff')
    if changes.get('qualification')==FULL_REPLAY:
        full_replay_roster(trust,scopes)
    else:
        for format_name in formats:
            if not any(Path(change['path']).stem in READERS[format_name] for change in changes['files']):
                report.fail('declared_format_has_no_reader_change',format=format_name)
    try:
        files.read(trust['reference'],decode=False)
    except GateError as issue:
        if issue.issue['code']!='artifact_missing':
            raise
        report.need('independent_reference_missing')
    inspection_rows=[]
    if trust.get('viewReviews'):
        try:
            inspection_rows=files.read(trust['viewReviews'])['reviews']
        except GateError as issue:
            if issue.issue['code']!='artifact_missing':
                raise
            report.need('independent_view_review_artifact_missing')
    inspected=unique(inspection_rows,lambda value:(value['scope'],row_key(value['row']),view_key(value['view'])),
                     'ambiguous_independent_view_reviews',MAX_VIEWS)
    for key,scope in sorted(scopes.items()):
        expected=inventory(files,scope,report) if scope.get('inventory') else None
        if expected is None:
            report.need('independent_scope_inventory_unavailable',scope=key)
            continue
        running={side:load_run(files,scope.get(side),scope,{'commit':request[side],'tree':changes[side+'Tree']},
                               trust,report,side) for side in ('baseline','candidate')}
        if all(running.values()):
            compare_scope(files,report,scope,running['baseline'],running['candidate'],expected,
                          [target for sector,target in targets if sector==key],inspected,key in affected)
    source_changes=compare_source_accounting(report)
    full=changes.get('qualification')==FULL_REPLAY
    if full:
        if set(report.full_runs)!={(sha,side) for sha in FULL_ORIGINALS for side in ('baseline','candidate')}:
            report.need('three_source_replay_execution_incomplete')
        if (len({run for _,run in report.full_runs.values()})!=len(report.full_runs) or
                len({fork[0] for fork in report.forks.values()})!=len(report.forks) or
                len({fork[1] for fork in report.forks.values()})!=len(report.forks)):
            report.fail('three_source_replay_execution_identity_repeated')
    decision='rejected' if report.failures else 'inconclusive' if report.missing else 'passed'
    return {'contract':CONTRACT,'decision':decision,'checkerId':trust['checkerId'],'runnerId':trust['runnerId'],
            'trustSha256':trust_sha,'baseline':request['baseline'],'candidate':request['candidate'],'git':changes,
            'comparison':report.diff,'sourceAccounting':source_changes,'targets':report.targets,
            'failures':report.failures,'missingEvidence':report.missing,
            **({'fullReplay':[{'originalSha256':sha,'side':side,'executionSha256':proof[0],'runId':proof[1],
                'admissionCheckpointSha256':report.admission_checkpoints[sha],'forkSha256':report.forks[sha,side][2],
                'processId':report.forks[sha,side][0],'receiverId':report.forks[sha,side][1]}
                for (sha,side),proof in sorted(report.full_runs.items())]} if full else {})}


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--git-dir',required=True,type=Path,help='Trusted local Git object repository, never a candidate checkout')
    parser.add_argument('--request',required=True,type=Path,help='Untrusted read-only change declaration')
    parser.add_argument('--trust',required=True,type=Path,help='Checker-owned manifest alongside the frozen inputs')
    parser.add_argument('--trust-sha256',required=True,help='Exact manifest digest supplied by the independent operator')
    args=parser.parse_args(argv)
    try:
        if not valid_sha(args.trust_sha256):
            raise GateError('independent_manifest_pin_invalid')
        path=args.trust.absolute()
        if path!=path.resolve():
            raise GateError('independent_manifest_path_not_trusted')
        repo=args.git_dir.resolve(strict=True)
        inspect_root(repo,path.parent)
        raw=file_bytes(path,MAX_FILE)
        if sha256(raw).hexdigest()!=args.trust_sha256:
            raise GateError('independent_manifest_digest_mismatch')
        result=evaluate(repo,json_bytes(file_bytes(args.request,1024*1024)),json_bytes(raw),Artifacts(path.parent),args.trust_sha256)
    except GateError as issue:
        key='failures' if issue.decision=='rejected' else 'missingEvidence'
        result={'contract':CONTRACT,'decision':issue.decision,key:[issue.issue]}
    except (OSError,ValueError,TypeError,KeyError,AttributeError,RecursionError,subprocess.TimeoutExpired):
        result={'contract':CONTRACT,'decision':'inconclusive','missingEvidence':[{'code':'gate_input_unavailable_or_malformed'}]}
    print(canonical(result).decode())
    return {'passed':0,'rejected':1,'inconclusive':2}[result['decision']]


if __name__=='__main__':
    raise SystemExit(main())
