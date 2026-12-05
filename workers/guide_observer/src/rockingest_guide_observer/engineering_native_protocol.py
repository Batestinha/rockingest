"""Bound the private reader model request and structured candidate edit plan."""
from hashlib import sha256
import json
import math
from pathlib import Path
import re
from uuid import UUID

from .engineering import OID, digest, fields, matches
from .__main__ import SHA, packed

CONTRACT = 'rockingest.reader-engineering-native.v1'
RESPONSE_CONTRACT = 'reader-edit-selectors-v2'
EXTENDED_RESPONSE_CONTRACT = 'reader-source-mapping-edits-v3'
SEARCH_RESPONSE_CONTRACT='reader-source-mapping-edits-v4'
TRACE_RESPONSE_CONTRACT='reader-source-mapping-edits-v5'
EXTENDED_PROFILE = 'reader-source-mapping-v1'
EXTERNAL_FINDING='rockingest.external-reader-finding.v1'
INVALID_REASON = 'native_reader_edit_invalid'
PATH = '/guide-engineering/v1/candidate'
ROUTING_PATH = '/guide-engineering/v1/routes'
MAX_BODY = 768*1024
MAX_READERS = 8
MAX_READER_BYTES = 48*1024
MAX_CONTEXT_BYTES = 192*1024
EXTENDED_READERS = 32
EXTENDED_READER_BYTES = 128*1024
EXTENDED_CONTEXT_BYTES = 380*1024
MAX_DIAGNOSTIC_READS=4
MAX_DIAGNOSTIC_TURNS=3
READ_PAGE_BYTES=12*1024
READ_KINDS=('code','source_projection','source_log','code_index')
SEARCH_KINDS=('code_search','code_symbols','code_window','code_symbol','source_search')
ALL_READ_KINDS=READ_KINDS+SEARCH_KINDS
TRACE_READ_KINDS=ALL_READ_KINDS+('tree_search',)
TREE_FILE_PAGE=6
TREE_MAX_SOURCE_BYTES=96*1024*1024
TREE_SCOPE_KEYS=('$tests','$production','$all')
# The benchmark mask protects answer-bearing independent corpora/scorer
# artifacts, not ordinary code. These audited extra paths are read-only;
# they are deliberately not part of the independent editable gate.
TRACE_EXTRA_READS=frozenset((
    'docs/rocksuite-climb-delivery.md','docs/CLIMB_ASSEMBLY_RUNTIME.md',
    'scripts/qualification/compare_sector_reading.py',
    'scripts/qualification/score_registered_boulder_guide.py',
    'scripts/qualification/score_sector_lines.py',
    'scripts/qualification/score_sidecar_shadow.py',
    'tests/e2e/compare_topo_partial.mjs',
    'scripts/tests/fixtures/backup-rehearsal-seed.mjs',
    'scripts/tests/fixtures/verify-restored-catalog.sql',
    'scripts/tests/fixtures/verify-restored-migration-ledger.mjs',
    'scripts/tests/fixtures/verify-restored-storage.mjs',
    'scripts/tests/fixtures/verify-source-evidence-restore.mjs',
    'workers/web_capture/tests/fixtures/index.html',
    'workers/web_capture/tests/fixtures/index_semantically_same.html',
    'workers/web_capture/tests/fixtures/page2.html',
    'workers/guide_observer/tests/test_engineering_consumer.py',
    'workers/guide_observer/tests/test_observer.py',
    'workers/guide_observer/tests/test_owner_refusal_triage.py',
    'workers/guide_observer/tests/test_proposals.py',
    'workers/guide_observer/tests/test_review.py',
    'workers/guide_observer/tests/test_supervision.py',
    'ops/production/codex-auth-import',
    'ops/production/record-subscription-cutover-acceptance',
    'ops/production/recovery-executor-launcher',
    'ops/production/recovery-executor-ssh',
    'ops/production/restricted-egress-firewall',
    'ops/production/rockingest-container-launcher',
))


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


def historical_code_path(gate,path,mode):
    if benchmark_answer_path(path):return False
    if mode=='trace-v1':
        return isinstance(path,str) and (gate.code_path(path) or path in TRACE_EXTRA_READS)
    return (gate.code_path if mode else gate.legacy_code_path)(path)

DIAGNOSIS_CAUSES=('not_applicable','undetermined','source_identity_or_binding','source_observation_unavailable',
    'reader_interpretation_or_mapping','contract_boundary_or_public_representation','test_or_invariant_conflict','outside_authorized_implementation')
DIAGNOSIS_ACTIONS=('none','retain_hold','request_scoped_evidence','external_engineering_review','independent_contract_review','no_general_change')
EMPTY_DIAGNOSIS={'cause':'not_applicable','action':'none','explanation':'','codeRefs':[],'evidenceIds':[]}
MAX_HOLDS = 4
MAX_EVIDENCE = 5
MAX_EDITS = 8
MAX_EDIT_BYTES = 4096
TICKET = re.compile(r'[!-~]{1,7000}\Z')
SHORT_CODE = re.compile(r'[a-zA-Z0-9_][a-zA-Z0-9_.:>\-]{0,299}\Z')
TEXT = {'type':'string'}
BOOLEAN = {'type':'boolean'}
NO_CODE = frozenset(('insufficient_source_evidence','outside_reader_scope','no_general_reader_change'))
MODEL = re.compile(r'[A-Za-z0-9][A-Za-z0-9._:/-]{0,159}\Z')
EFFORT = re.compile(r'[A-Za-z0-9_.-]{1,80}\Z')
NATIVE_SETTING = re.compile(r'[a-zA-Z0-9_.-]{1,80}\Z')
SUBSCRIPTION_EFFORT = {'openai':'reasoning.effort','anthropic':'effort','xai':'reasoning_effort'}
PIN_REQUIRED = 'reader_engineering_campaign_pin_required'
PIN_MISMATCH = 'reader_engineering_campaign_pin_mismatch'
PIN_UNAVAILABLE = 'reader_engineering_pinned_engineer_unavailable'
PIN_CANARY_UNAVAILABLE = 'reader_engineering_pinned_engineer_canary_unavailable'
POLICY_UNAVAILABLE = 'reader_engineering_policy_route_unavailable'
PROVIDER_MISMATCH = 'reader_engineering_provider_identity_mismatch'
# Authenticated broker-side prerequisite failures, before any inference reservation.
DIAGNOSTIC_PREREQUISITES = frozenset((
    'reader_diagnostic_git_unavailable',
    'reader_diagnostic_repository_unavailable',
    'reader_diagnostic_baseline_unavailable',
))
ROUTE_STATUS_BYTES = 80*1024
ROUTE_RECEIPT_FIELDS = ('provider','model','access','connectionId','route','reasoningSettings','commissioningSha256')


def schema_object(properties):
    return {'type':'object','additionalProperties':False,'properties':properties,'required':list(properties)}


def array(items):
    return {'type':'array','items':items}


SCHEMA = schema_object({'decision':{'type':'string','enum':['candidate','no_code','canary']},'reason':TEXT,
    'targets':array(schema_object({'workId':TEXT,'namedVariant':BOOLEAN,'evidenceIds':array(TEXT)})),
    'edits':array(schema_object({'path':TEXT,'baseSha256':TEXT,'before':TEXT,'after':TEXT}))})


def text(value, maxlength, *, empty=False):
    return isinstance(value,str) and (empty or bool(value)) and len(value.encode('utf-8'))<=maxlength


def hexsum(raw):
    return sha256(raw).hexdigest()


# No provider-supplied text can enter a refusal diagnostic.
VALIDATION_CODES = frozenset((
    'json_size','json_duplicate_key','json_nonfinite','json_syntax',
    'answer_shape','answer_decision','no_code_reason','no_code_payload',
    'candidate_reason','candidate_counts','target_shape','target_work',
    'target_duplicate','target_named_variant','target_evidence_count',
    'target_evidence_scope','target_evidence_duplicate','primary_target_missing',
    'edit_shape','edit_path','edit_base_digest','edit_snippet','edit_no_effect',
    'edit_anchor_missing','edit_anchor_ambiguous','edit_anchor_overlap','edit_result_limit',
    'answer_unreadable','read_context_shape','read_context_scope','read_context_duplicate','diagnosis_shape','diagnosis_citation',
))


class AnswerInvalid(ValueError):
    def __init__(self,code):
        assert code in VALIDATION_CODES
        self.code = code
        super().__init__('reader_model_'+code)


def strict_json(value):
    def unique(pairs):
        result = dict(pairs)
        if len(result)!=len(pairs):
            raise AnswerInvalid('json_duplicate_key')
        return result

    def nonfinite(_):
        raise AnswerInvalid('json_nonfinite')

    if not isinstance(value,(str,bytes,bytearray)) or len(value)>MAX_BODY:
        raise AnswerInvalid('json_size')
    try:
        if isinstance(value,str) and len(value.encode('utf-8'))>MAX_BODY:
            raise AnswerInvalid('json_size')
        return json.loads(value,object_pairs_hook=unique,parse_constant=nonfinite)
    except (UnicodeError,json.JSONDecodeError,RecursionError):
        raise AnswerInvalid('json_syntax') from None


def enum(values):
    return {'type':'string','enum':sorted(set(values))}


def response_schema(work_ids,evidence_ids,paths,digests,*,canary=False):
    # No unsupported conditional or length keywords in native structured mode.
    return schema_object({
        'decision':enum(['canary'] if canary else ['candidate','no_code']),
        'reason':TEXT if canary else enum(['',*NO_CODE]),
        'targets':array(schema_object({'workId':enum(work_ids),'namedVariant':BOOLEAN,
                                       'evidenceIds':array(enum(evidence_ids))})),
        'edits':array(schema_object({'path':enum(paths),'baseSha256':enum(digests),
                                     'before':TEXT,'after':TEXT})),
    })


def new_reader_path(path):
    return isinstance(path,str) and re.fullmatch(r'(?:scripts/qualification|engine/rockingest_engine)/reader_extension_[a-z][a-z0-9_]{0,60}\.py',path) is not None


def extended_schema(work_ids,evidence_ids,paths,digests,read_keys,*,canary=False,paged=False,search=False,trace=False):
    schema=response_schema(work_ids,evidence_ids,paths,[*digests,hexsum(b'')],canary=canary)
    if not canary:
        schema['properties']['decision']=enum(['candidate','no_code','read_context'])
        # New pure modules use a generic namespace, not a future implementation
        # name. Exact path/base/snippet validation happens against the pinned repo.
        schema['properties']['edits']['items']['properties']['path']=TEXT
    fields={'kind':enum(TRACE_READ_KINDS if trace else ALL_READ_KINDS if search else READ_KINDS if paged else READ_KINDS[:-1]),
            'key':TEXT,'page':{'type':'integer'}}
    if search or trace:fields.update(query=TEXT,line={'type':'integer'})
    schema['properties']['reads']=array(schema_object(fields))
    schema['required'].append('reads')
    if trace:
        schema['properties']['diagnosis']=schema_object({'cause':enum(DIAGNOSIS_CAUSES),'action':enum(DIAGNOSIS_ACTIONS),
            'explanation':TEXT,'codeRefs':array(schema_object({'path':TEXT,'line':{'type':'integer'}})),
            'evidenceIds':array(TEXT)})
        schema['required'].append('diagnosis')
    return schema


def scoped_schema(request,evidence):
    work=[row['workId'] for row in evidence]; ids=[row['evidenceId'] for row in evidence]
    paths=[row['path'] for row in request['readers']];digests=[row['sha256'] for row in request['readers']]
    if request.get('accessProfile')==EXTENDED_PROFILE:
        return extended_schema(work,ids,[r['path'] for r in request['editableIndex']],
            [r['sha256'] for r in request['editableIndex']],[r['path'] for r in request['sourceIndex']]+work,
            paged=request.get('codeIndexMode')=='paged-v1',search=request.get('codeIndexMode')=='search-v1',trace=request.get('codeIndexMode')=='trace-v1')
    return response_schema(work,ids,paths,digests)


CANARY_TARGET = {'workId':'canary-work','namedVariant':False,'evidenceIds':['canary-image']}
CANARY_EDIT = {'path':'canary-reader.py','baseSha256':sha256(b'old').hexdigest(),
               'before':'old','after':'new'}
CANARY_SCHEMA = response_schema([CANARY_TARGET['workId']],CANARY_TARGET['evidenceIds'],
                                 [CANARY_EDIT['path']],[CANARY_EDIT['baseSha256']],canary=True)
EXTENDED_CANARY_EDIT={'path':'canary-new-reader.py','baseSha256':sha256(b'').hexdigest(),'before':'','after':'new helper'}
EXTENDED_CANARY_READ={'kind':'code','key':'canary-reader.py','page':0}
EXTENDED_CANARY_SCHEMA=extended_schema([CANARY_TARGET['workId']],CANARY_TARGET['evidenceIds'],
    [CANARY_EDIT['path'],EXTENDED_CANARY_EDIT['path']],[CANARY_EDIT['baseSha256'],EXTENDED_CANARY_EDIT['baseSha256']],
    [EXTENDED_CANARY_READ['key']],canary=True)
PAGED_CANARY_READ={'kind':'code_index','key':'apps','page':0}
PAGED_CANARY_SCHEMA=extended_schema([CANARY_TARGET['workId']],CANARY_TARGET['evidenceIds'],
    [CANARY_EDIT['path'],EXTENDED_CANARY_EDIT['path']],[CANARY_EDIT['baseSha256'],EXTENDED_CANARY_EDIT['baseSha256']],
    [EXTENDED_CANARY_READ['key']],canary=True,paged=True)
SEARCH_CANARY_READ={'kind':'code_search','key':'canary-reader.py','page':0,'query':'threshold','line':0}
SEARCH_CANARY_WINDOW={'kind':'code_window','key':'canary-reader.py','page':0,'query':'','line':7}
SEARCH_CANARY_SCHEMA=extended_schema([CANARY_TARGET['workId']],CANARY_TARGET['evidenceIds'],
    [CANARY_EDIT['path'],EXTENDED_CANARY_EDIT['path']],[CANARY_EDIT['baseSha256'],EXTENDED_CANARY_EDIT['baseSha256']],
    [EXTENDED_CANARY_READ['key']],canary=True,search=True)
TRACE_CANARY_READ={'kind':'tree_search','key':'$tests','page':0,'query':'threshold','line':0}
TRACE_CANARY_SCHEMA=extended_schema([CANARY_TARGET['workId']],CANARY_TARGET['evidenceIds'],
    [CANARY_EDIT['path'],EXTENDED_CANARY_EDIT['path']],[CANARY_EDIT['baseSha256'],EXTENDED_CANARY_EDIT['baseSha256']],
    [EXTENDED_CANARY_READ['key']],canary=True,trace=True)


def expanded_contract(mode):
    return TRACE_RESPONSE_CONTRACT if mode=='trace-v1' else SEARCH_RESPONSE_CONTRACT if mode=='search-v1' else EXTENDED_RESPONSE_CONTRACT





def gate_module(path, expected):
    """Load only the separately pinned gateway policy executable."""
    import os
    import stat
    import types

    if not matches(SHA,expected):
        raise ValueError('reader_gate_pin_invalid')
    path = Path(path).absolute()
    if path!=path.resolve(strict=True):
        raise ValueError('reader_gate_path_invalid')
    fd = os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,'rb') as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o022 or info.st_size>1024*1024:
            raise ValueError('reader_gate_path_invalid')
        raw = stream.read(1024*1024+1)
    if len(raw)>1024*1024 or hexsum(raw)!=expected:
        raise ValueError('reader_gate_pin_differs')
    module = types.ModuleType('trusted_reader_gate')
    module.__file__ = str(path)
    exec(compile(raw,str(path),'exec'),module.__dict__)
    return module


def allowed_paths(gate, format_name, profile=None):
    if format_name not in gate.READERS:
        raise ValueError('unknown_reader_format')
    paths={f'scripts/qualification/{stem}.py' for stem in gate.READERS[format_name]}
    if profile==EXTENDED_PROFILE:
        if getattr(gate,'EXTENDED_PROFILE',None)!=profile:
            raise ValueError('authoritative_reader_write_profile_unavailable')
        paths|=gate.extended_paths(format_name)
    elif profile is not None:
        raise ValueError('unknown_reader_write_profile')
    return paths


def reference_id(ref):
    return {key:ref[key] for key in ('workId','itemKey','evidenceId','snapshot')}


def valid_engineer(value):
    return (fields(value,'provider model effort') and isinstance(value['provider'],str) and
            value['provider'] in SUBSCRIPTION_EFFORT and matches(MODEL,value['model']) and
            matches(EFFORT,value['effort']) and value['effort']!='model_default')


def engineer_settings(engineer):
    return {SUBSCRIPTION_EFFORT[engineer['provider']]:engineer['effort']}


def provider_matches(receipt,engineer):
    return (isinstance(receipt,dict) and
            (receipt.get('provider'),receipt.get('model'),receipt.get('access'),receipt.get('reasoningSettings'))==
            (engineer['provider'],engineer['model'],'subscription',engineer_settings(engineer)))


def route_receipt(value):
    return {field:value.get(field) for field in ROUTE_RECEIPT_FIELDS}


def valid_route_receipt(value):
    if not (fields(value,' '.join(ROUTE_RECEIPT_FIELDS)) and
            isinstance(value['provider'],str) and value['provider'] in SUBSCRIPTION_EFFORT and
            matches(MODEL,value['model']) and value['access']=='subscription' and valid_uuid(value['connectionId']) and
            all(matches(SHA,value[key]) for key in ('route','commissioningSha256'))):
        return False
    settings = value['reasoningSettings']
    return (isinstance(settings,dict) and len(settings)<=16 and
            all(matches(NATIVE_SETTING,key) and (type(setting) is bool or
                type(setting) is int and -2**31<=setting<2**31 or matches(EFFORT,setting))
                for key,setting in settings.items()) and len(packed(settings).encode())<=512)


def request_key(value):
    core = [CONTRACT,value['baseline'],value['format'],value['primaryWorkId'],value['holds'],
        [(item['path'],item['sha256']) for item in value['readers']],[reference_id(ref) for ref in value['refs']]]
    if 'routeEpoch' in value:
        core += [value['routeEpoch'],[hexsum(ref['capability'].encode()) for ref in value['refs']]]
    if 'engineer' in value:
        core.append(value['engineer'])
    if 'policySha256' in value:
        core.append({'policySha256':value['policySha256']})
    if 'responseContract' in value:
        core.append({'responseContract':value['responseContract'],'previousInvalid':value.get('previousInvalid')})
    if 'accessProfile' in value:
        core.append({'accessProfile':value['accessProfile'],'sourceIndexSha256':value['sourceIndexSha256'],
                     'editableIndex':value['editableIndex']})
        if 'externalFinding' in value:core.append({'externalFinding':value['externalFinding']})
        if 'codeIndexMode' in value:core.append({'codeIndexMode':value['codeIndexMode']})
    return digest(core)


def valid_uuid(value):
    try:
        return isinstance(value,str) and str(UUID(value))==value
    except ValueError:
        return False


# Diagnostic observations are not successful provider receipts. In particular,
# a journal reservation with no receipt cannot assert that a provider ran.
UNCERTAIN_OUTCOMES = frozenset(('agent_timeout','native_failure','unsettled','response_recorded'))

def valid_uncertain_calls(value):
    return (isinstance(value,list) and len(value)<=16 and
            all(fields(row,'attemptId kind provider model route access outcome dispatch elapsedSeconds deadlineSeconds receiptSha256') and
                valid_uuid(row['attemptId']) and row['kind'] in ('engineering_canary','reader_engineering') and
                (row['provider'] is None or isinstance(row['provider'],str) and row['provider'] in SUBSCRIPTION_EFFORT) and
                (row['model'] is None or matches(MODEL,row['model'])) and
                (row['route'] is None or matches(SHA,row['route'])) and
                row['access'] in (None,'subscription','api') and isinstance(row['outcome'],str) and row['outcome'] in UNCERTAIN_OUTCOMES and
                row['dispatch'] in ('unconfirmed','not_dispatched','response_recorded','unsettled') and
                (row['elapsedSeconds'] is None or type(row['elapsedSeconds']) in (int,float) and
                 math.isfinite(row['elapsedSeconds']) and 0<=row['elapsedSeconds']<=3600) and
                (row['deadlineSeconds'] is None or type(row['deadlineSeconds']) is int and 15<=row['deadlineSeconds']<=300) and
                (row['receiptSha256'] is None or matches(SHA,row['receiptSha256'])) for row in value) and
            len({row['attemptId'] for row in value})==len(value))


def parse_request(gate,value):
    keys = 'contract key baseline format primaryWorkId holds readers refs'
    if isinstance(value,dict) and 'routeEpoch' in value:
        if not matches(SHA,value['routeEpoch']):
            raise ValueError('reader_model_route_epoch_invalid')
        keys += ' routeEpoch'
    if isinstance(value,dict) and 'engineer' in value:
        if not valid_engineer(value['engineer']) or 'routeEpoch' not in value:
            raise ValueError('reader_model_engineer_pin_invalid')
        keys += ' engineer'
    if isinstance(value,dict) and 'policySha256' in value:
        if not matches(SHA,value['policySha256']) or 'routeEpoch' not in value or 'engineer' in value:
            raise ValueError('reader_model_policy_pin_invalid')
        keys += ' policySha256'
    expanded=isinstance(value,dict) and value.get('accessProfile')==EXTENDED_PROFILE
    if isinstance(value,dict) and 'accessProfile' in value:
        if (not expanded or value.get('responseContract')!=expanded_contract(value.get('codeIndexMode')) or
                not matches(SHA,value.get('sourceIndexSha256')) or not isinstance(value.get('sourceIndex'),list) or
                not all(fields(row,'path blob byteSize') and historical_code_path(gate,row['path'],value.get('codeIndexMode')) and matches(OID,row['blob']) and
                        type(row['byteSize']) is int and 0<=row['byteSize']<=gate.MAX_FILE for row in value['sourceIndex']) or
                len(value['sourceIndex'])>4000 or len({r['path'] for r in value['sourceIndex']})!=len(value['sourceIndex']) or
                digest(value['sourceIndex'])!=value['sourceIndexSha256']):
            raise ValueError('reader_model_read_catalog_invalid')
        if not isinstance(value.get('editableIndex'),list):raise ValueError('reader_model_edit_catalog_invalid')
        keys+=' accessProfile sourceIndex sourceIndexSha256 editableIndex'
        if 'codeIndexMode' in value:
            if value['codeIndexMode'] not in ('paged-v1','search-v1','trace-v1'):raise ValueError('reader_model_read_catalog_invalid')
            keys+=' codeIndexMode'
    external=value.get('externalFinding') if expanded else None
    if isinstance(value,dict) and 'externalFinding' in value:
        if (not expanded or not fields(external,'contract findingId sourceId editionId originalSha256 snapshot evidenceSetSha256') or
                external['contract']!=EXTERNAL_FINDING or not all(matches(SHA,external[k]) for k in ('findingId','originalSha256','snapshot','evidenceSetSha256')) or
                not all(valid_uuid(external[k]) for k in ('sourceId','editionId'))):
            raise ValueError('reader_model_external_finding_invalid')
        keys+=' externalFinding'
    if isinstance(value,dict) and 'responseContract' in value:
        if value['responseContract']!=(expanded_contract(value.get('codeIndexMode')) if expanded else RESPONSE_CONTRACT):
            raise ValueError('reader_model_response_contract_invalid')
        keys += ' responseContract'
        if 'previousInvalid' in value:
            if expanded:raise ValueError('expanded_reader_no_prior_retry_authority')
            old = value['previousInvalid']
            if not fields(old,'key resultSha256') or not all(matches(SHA,old[k]) for k in old):
                raise ValueError('reader_model_previous_invalid_identity')
            keys += ' previousInvalid'
    if (not fields(value,keys) or
            value['contract']!=CONTRACT or not matches(OID,value['baseline']) or
            not matches(SHA,value['primaryWorkId']) or not matches(SHA,value['key'])):
        raise ValueError('reader_model_request_invalid')
    allowed = allowed_paths(gate,value['format'],value.get('accessProfile'))
    max_readers,max_bytes,max_context=(EXTENDED_READERS,EXTENDED_READER_BYTES,EXTENDED_CONTEXT_BYTES) if expanded else (MAX_READERS,MAX_READER_BYTES,MAX_CONTEXT_BYTES)
    index={row['path']:row for row in value.get('sourceIndex',[])}
    if expanded:allowed|={path for path in index if new_reader_path(path)}
    editable={}
    if expanded:
        for row in value['editableIndex']:
            if (not fields(row,'path sha256') or row['path'] not in allowed or row['path'] not in index or
                    row['path'] in editable or not matches(SHA,row['sha256'])):raise ValueError('reader_model_edit_catalog_invalid')
            editable[row['path']]=row['sha256']
        if not editable or len(editable)>EXTENDED_READERS or set(editable)!=set(index)&allowed:
            raise ValueError('reader_model_edit_catalog_invalid')
    readers, refs, holds = (value[key] for key in ('readers','refs','holds'))
    if not (isinstance(readers,list) and 1<=len(readers)<=max_readers and isinstance(refs,list) and
            1<=len(refs)<=MAX_EVIDENCE and isinstance(holds,list) and 1<=len(holds)<=MAX_HOLDS):
        raise ValueError('reader_model_input_count_invalid')
    total, paths = 0,set()
    for reader in readers:
        if (not fields(reader,'path sha256 content') or not isinstance(reader['path'],str) or
                reader['path'] not in allowed or reader['path'] in paths or not matches(SHA,reader['sha256']) or
                not text(reader['content'],max_bytes,empty=expanded) or hexsum(reader['content'].encode())!=reader['sha256']):
            raise ValueError('reader_model_baseline_file_invalid')
        if expanded:
            known=index.get(reader['path'])
            if (reader['content'] and (not known or known['byteSize']!=len(reader['content'].encode()) or
                    editable.get(reader['path'])!=reader['sha256']) or not reader['content']):
                raise ValueError('reader_model_baseline_file_invalid')
        total += len(reader['content'].encode())
        paths.add(reader['path'])
    seen = set()
    for hold in holds:
        if (not fields(hold,'workId scope sourceId editionId originalSha256 section inventoryId itemKey row view code') or
                not all(matches(SHA,hold[key]) for key in ('workId','itemKey','originalSha256')) or
                not all(valid_uuid(hold[key]) for key in ('sourceId','editionId')) or
                not (valid_uuid(hold['inventoryId']) and text(hold['section'],2048) or
                     external and hold['inventoryId'] is None and hold['section'] is None and
                     all(hold[k]==external[k] for k in ('sourceId','editionId','originalSha256'))) or
                not gate.token(hold['scope']) or
                not matches(SHORT_CODE,hold['code']) or hold['workId'] in seen):
            raise ValueError('reader_model_hold_invalid')
        gate.target_key({'row':hold['row'],'view':hold['view'],'code':hold['code']})
        seen.add(hold['workId'])
    bindings, identities = {hold['workId']:hold for hold in holds},set()
    for ref in refs:
        if (not fields(ref,'workId itemKey evidenceId snapshot capability') or
                not all(matches(SHA,ref[key]) for key in ('workId','itemKey','evidenceId','snapshot')) or
                not matches(TICKET,ref['capability']) or ref['workId'] not in bindings or
                bindings[ref['workId']]['itemKey']!=ref['itemKey'] or (ref['workId'],ref['evidenceId']) in identities):
            raise ValueError('reader_model_evidence_handle_invalid')
        identities.add((ref['workId'],ref['evidenceId']))
    if external and (len(holds)!=1 or holds[0]['workId']!=value['primaryWorkId'] or
            holds[0]['inventoryId'] is not None or holds[0]['section'] is not None or
            any(ref['snapshot']!=external['snapshot'] for ref in refs)):
        raise ValueError('reader_model_external_finding_scope_invalid')
    if (value['primaryWorkId'] not in seen or seen!={work for work,_ in identities} or
            total>max_context or request_key(value)!=value['key'] or len(packed(value).encode())>MAX_BODY):
        raise ValueError('reader_model_input_identity_invalid')
    return value


def code_index_roots(request):
    return {'.',*(row['path'].split('/',1)[0] for row in request['sourceIndex'] if '/' in row['path'])}


def index_bytes(request,root):
    if root not in code_index_roots(request):
        raise ValueError('reader_code_index_scope')
    paths=(row for row in request['sourceIndex'] if (('/' not in row['path']) if root=='.' else row['path'].startswith(root+'/')))
    return ('\n'.join(packed(row) for row in paths)+'\n').encode()


def diagnostic_identity(read):
    return (read['kind'],read['key'],read['page'],read.get('query',''),read.get('line',0))


def ordinary_test_path(path):
    parts=path.split('/')
    name=parts[-1].lower()
    return any(part.lower() in ('test','tests','__tests__') for part in parts[:-1]) or name.startswith('test_') or any(
        token in name for token in ('.test.','.spec.','_test.'))


def tree_scope(request,key):
    rows=request['sourceIndex']
    if key in TREE_SCOPE_KEYS:
        return [r for r in rows if key=='$all' or ordinary_test_path(r['path'])==(key=='$tests')]
    if not isinstance(key,str) or not re.fullmatch(r'[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*',key):
        return []
    return [r for r in rows if r['path'].startswith(key+'/')]


def search_selection(read,request,works):
    mode=request.get('codeIndexMode')
    search=mode in ('search-v1','trace-v1')
    if not fields(read,'kind key page'+(' query line' if search else '')):
        return False
    kind,key,page=read['kind'],read['key'],read['page']
    if not isinstance(key,str) or type(page) is not int or not 0<=page<=4000:
        return False
    paths={row['path'] for row in request['sourceIndex']}
    query,line=read.get('query',''),read.get('line',0)
    if not isinstance(query,str) or len(query.encode())>96 or not all(ch.isprintable() for ch in query) or type(line) is not int or not 0<=line<=100000:
        return False
    if kind=='tree_search':
        scope=tree_scope(request,key) if mode=='trace-v1' else []
        return bool(scope and query.isascii() and 2<=len(query) and line==0 and sum(row['byteSize'] for row in scope)<=TREE_MAX_SOURCE_BYTES)
    if kind in ('code_search','source_search'):
        return search and 2<=len(query) and line==0 and key in (paths if kind=='code_search' else works)
    if kind=='code_symbols':
        return search and key in paths and not query and not line
    if kind=='code_window':
        return search and key in paths and not query and line>0 and page==0
    if kind=='code_symbol':
        return search and key in paths and re.fullmatch(r'[A-Za-z_$][A-Za-z0-9_$]*',query) is not None and page==0
    if query or line:return False
    if kind=='code':return key in paths
    if kind=='code_index':return mode in ('paged-v1','search-v1','trace-v1') and key in code_index_roots(request)
    return kind in ('source_projection','source_log') and key in works


def valid_diagnostics(rows,request):
    if not isinstance(rows,list) or len(rows)>MAX_DIAGNOSTIC_TURNS:return False
    paths={r['path']:r for r in request['sourceIndex']}
    holds={r['workId']:r for r in request['holds']}
    offered={(r['workId'],r['evidenceId'],r['snapshot']) for r in request['refs']}
    attempts=set();seen=set()
    for index,row in enumerate(rows,1):
        if (not fields(row,'turn attemptId route nativeResponseSha256 requestsSha256 resultsSha256 pages') or
                row['turn']!=index or not valid_uuid(row['attemptId']) or row['attemptId'] in attempts or
                not all(matches(SHA,row[k]) for k in ('route','nativeResponseSha256','requestsSha256','resultsSha256')) or
                not isinstance(row['pages'],list) or not 1<=len(row['pages'])<=MAX_DIAGNOSTIC_READS):return False
        attempts.add(row['attemptId'])
        for page in row['pages']:
            common='kind key page byteSize start end nextPage pageSha256 sha256'
            kind=page.get('kind') if isinstance(page,dict) else None
            code=kind in ('code','code_window','code_symbol')
            search_code=kind in ('code_search','code_symbols')
            subtree=kind=='code_index'
            cross=kind=='tree_search'
            mode=request.get('codeIndexMode')
            if not fields(page,common+(' query line' if mode in ('search-v1','trace-v1') else '')+
                          (' baseline blob'+(' selectedLine' if kind=='code_symbol' else '') if code else ' baseline blob fileByteSize fileSha256' if search_code else ' baseline catalogueSha256' if subtree else ' baseline catalogueSha256 scopeSha256 matchingFileCount locations' if cross else ' sourceId editionId originalSha256 inventoryId itemKey snapshot evidenceId')):return False
            if not search_selection({k:page[k] for k in ('kind','key','page')+ (('query','line') if mode in ('search-v1','trace-v1') else ())},
                                    request,set(holds)):return False
            if (page['kind'] not in TRACE_READ_KINDS or type(page['page']) is not int or page['page']<0 or
                    not all(type(page[k]) is int for k in ('byteSize','start','end')) or
                    not 0<=page['start']<=page['end']<=page['byteSize'] or page['end']-page['start']>READ_PAGE_BYTES+3 or
                    (not cross and page['nextPage']!=(page['page']+1 if page['end']<page['byteSize'] and kind not in ('code_window','code_symbol') else None)) or
                    not all(matches(SHA,page[k]) for k in ('sha256','pageSha256'))):return False
            key=diagnostic_identity(page)
            if key in seen:return False
            seen.add(key)
            if code:
                known=paths.get(page['key'])
                if not known or page['baseline']!=request['baseline'] or (page['blob'],page['byteSize'])!=(known['blob'],known['byteSize']):return False
                if kind=='code_symbol' and (type(page['selectedLine']) is not int or not 1<=page['selectedLine']<=100000 or
                        (page['line'] and page['selectedLine']!=page['line'])):return False
            elif search_code:
                known=paths.get(page['key'])
                if not known or page['baseline']!=request['baseline'] or (page['blob'],page['fileByteSize'])!=(known['blob'],known['byteSize']) or not matches(SHA,page['fileSha256']):return False
            elif cross:
                scope=tree_scope(request,page['key']); offered_paths={r['path']:r for r in scope}
                count=page['matchingFileCount']; locations=page['locations']; offset=page['page']*TREE_FILE_PAGE
                if (page['baseline']!=request['baseline'] or page['catalogueSha256']!=request['sourceIndexSha256'] or
                        page['scopeSha256']!=digest(scope) or type(count) is not int or not 0<=count<=len(scope) or
                        page['start']!=0 or page['end']!=page['byteSize'] or not isinstance(locations,list) or
                        len(locations)!=min(TREE_FILE_PAGE,max(0,count-offset)) or (offset and offset>=count) or
                        page['nextPage']!=(page['page']+1 if offset+len(locations)<count else None)):return False
                seen_paths=set()
                for loc in locations:
                    if (not fields(loc,'path blob lines') or loc['path'] in seen_paths or
                            loc['path'] not in offered_paths or loc['blob']!=offered_paths[loc['path']]['blob'] or
                            not isinstance(loc['lines'],list) or not 1<=len(loc['lines'])<=8 or
                            not all(type(line) is int and 1<=line<=100000 for line in loc['lines']) or
                            sorted(set(loc['lines']))!=loc['lines']):return False
                    seen_paths.add(loc['path'])
            elif subtree:
                if (request.get('codeIndexMode') not in ('paged-v1','search-v1','trace-v1') or page['key'] not in code_index_roots(request) or
                        page['baseline']!=request['baseline'] or page['catalogueSha256']!=request['sourceIndexSha256']):return False
                raw=index_bytes(request,page['key'])
                if (len(raw)!=page['byteSize'] or hexsum(raw)!=page['sha256'] or
                        hexsum(raw[page['start']:page['end']])!=page['pageSha256']):return False
            else:
                known=holds.get(page['key'])
                if (not known or any(page[k]!=known[k] for k in ('sourceId','editionId','originalSha256','inventoryId','itemKey')) or
                        (page['key'],page['evidenceId'],page['snapshot']) not in offered):return False
    return True


def citation_visible(request,pages,path,line,raw):
    """Only an actually supplied original code line may support diagnosis."""
    if not isinstance(raw,bytes):return False
    lines=raw.splitlines(keepends=True)
    if not 1<=line<=len(lines):return False
    supplied=next((reader for reader in request['readers'] if reader['path']==path),None)
    if supplied and supplied['sha256']==hexsum(raw) and supplied['content'].encode()==raw:
        return True
    start=sum(len(value) for value in lines[:line-1]);end=start+len(lines[line-1])
    for page in pages:
        if (page['kind'] in ('code','code_window','code_symbol') and page['key']==path and
                page['sha256']==hexsum(raw) and page['start']<=start<=end<=page['end'] and
                hexsum(raw[page['start']:page['end']])==page['pageSha256']):
            return True
        if page['kind']=='tree_search' and any(loc['path']==path and line in loc['lines'] for loc in page['locations']):
            # Independent original line still has the literal term claimed in
            # the exact authenticated tree-search result.
            if page['query'].casefold() in lines[line-1].decode('utf-8').casefold():return True
    return False


def diagnosis_shape(value,request,evidence,reason,read_citation=None):
    if not fields(value,'cause action explanation codeRefs evidenceIds'):
        raise AnswerInvalid('diagnosis_shape')
    cause,action,note=value['cause'],value['action'],value['explanation']
    if (cause not in DIAGNOSIS_CAUSES[1:] or action not in DIAGNOSIS_ACTIONS[1:] or
            not text(note,360,empty=cause=='undetermined') or not all(ch.isprintable() for ch in note) or
            re.search(r'(?i)https?://|bearer\s|[a-f0-9]{32,}|[A-Za-z0-9_-]{48,}',note) or
            not isinstance(value['codeRefs'],list) or len(value['codeRefs'])>4 or
            not isinstance(value['evidenceIds'],list) or len(value['evidenceIds'])>MAX_EVIDENCE or
            (reason=='outside_reader_scope')!=(action in ('external_engineering_review','independent_contract_review'))):
        raise AnswerInvalid('diagnosis_shape')
    primary={entry['evidenceId'] for entry in evidence if entry['workId']==request['primaryWorkId']}
    ids=value['evidenceIds']
    if not all(isinstance(eid,str) and eid in primary for eid in ids) or len(set(ids))!=len(ids):
        raise AnswerInvalid('diagnosis_citation')
    if not ids and cause not in ('undetermined','source_observation_unavailable'):
        raise AnswerInvalid('diagnosis_citation')
    paths={row['path'] for row in request['sourceIndex']};seen=set()
    for ref in value['codeRefs']:
        if (not fields(ref,'path line') or not isinstance(ref['path'],str) or ref['path'] not in paths or
                type(ref['line']) is not int or not 1<=ref['line']<=100000 or (ref['path'],ref['line']) in seen or
                read_citation is None or not read_citation(ref['path'],ref['line'])):
            raise AnswerInvalid('diagnosis_citation')
        seen.add((ref['path'],ref['line']))
    if not seen and cause in ('reader_interpretation_or_mapping','contract_boundary_or_public_representation','test_or_invariant_conflict','outside_authorized_implementation'):
        raise AnswerInvalid('diagnosis_citation')


def parse_answer(answer, request, evidence, *, read_file=None,read_citation=None):
    extended=request.get('accessProfile')==EXTENDED_PROFILE
    trace=request.get('responseContract')==TRACE_RESPONSE_CONTRACT
    if not fields(answer,'decision reason targets edits'+(' reads' if extended else '')+(' diagnosis' if trace else '')) or not isinstance(answer['targets'],list) or not isinstance(answer['edits'],list):
        raise AnswerInvalid('answer_shape')
    if trace and answer['decision']!='no_code' and answer['diagnosis']!=EMPTY_DIAGNOSIS:
        raise AnswerInvalid('diagnosis_shape')
    if extended:
        reads=answer['reads']
        if not isinstance(reads,list):raise AnswerInvalid('read_context_shape')
        if answer['decision']=='read_context':
            if answer['reason']!='' or answer['targets'] or answer['edits'] or not 1<=len(reads)<=MAX_DIAGNOSTIC_READS:
                raise AnswerInvalid('read_context_shape')
            paths={row['path'] for row in request['sourceIndex']}
            works={row['workId'] for row in evidence}
            seen=set()
            for read in reads:
                if not search_selection(read,request,works):
                    raise AnswerInvalid('read_context_scope')
                selected=diagnostic_identity(read)
                if selected in seen:raise AnswerInvalid('read_context_duplicate')
                seen.add(selected)
            return answer
        if reads:raise AnswerInvalid('read_context_shape')
    if answer['decision']=='no_code':
        if not isinstance(answer['reason'],str) or answer['reason'] not in NO_CODE:
            raise AnswerInvalid('no_code_reason')
        if answer['targets'] or answer['edits']:
            raise AnswerInvalid('no_code_payload')
        if trace:diagnosis_shape(answer['diagnosis'],request,evidence,answer['reason'],read_citation)
        return answer
    if answer['decision']!='candidate':
        raise AnswerInvalid('answer_decision')
    if answer['reason']!='':
        raise AnswerInvalid('candidate_reason')
    if not 1<=len(answer['targets'])<=MAX_HOLDS or not 1<=len(answer['edits'])<=MAX_EDITS:
        raise AnswerInvalid('candidate_counts')
    holds = {hold['workId']:hold for hold in request['holds']}
    evidence_ids = {(entry['workId'],entry['evidenceId']) for entry in evidence}
    seen = set()
    for target in answer['targets']:
        if not fields(target,'workId namedVariant evidenceIds') or type(target['namedVariant']) is not bool:
            raise AnswerInvalid('target_shape')
        if not matches(SHA,target['workId']) or target['workId'] not in holds:
            raise AnswerInvalid('target_work')
        if target['workId'] in seen:
            raise AnswerInvalid('target_duplicate')
        if not isinstance(target['evidenceIds'],list) or not 1<=len(target['evidenceIds'])<=MAX_EVIDENCE:
            raise AnswerInvalid('target_evidence_count')
        if not all(matches(SHA,value) and (target['workId'],value) in evidence_ids for value in target['evidenceIds']):
            raise AnswerInvalid('target_evidence_scope')
        if len(set(target['evidenceIds']))!=len(target['evidenceIds']):
            raise AnswerInvalid('target_evidence_duplicate')
        row = holds[target['workId']]['row']
        if target['namedVariant'] and (not row or not row[2]):
            raise AnswerInvalid('target_named_variant')
        seen.add(target['workId'])
    if request['primaryWorkId'] not in seen:
        raise AnswerInvalid('primary_target_missing')
    readers = {reader['path']:reader for reader in request['readers']}
    initial_paths=set(readers)
    ranges = {}
    for edit in answer['edits']:
        if not fields(edit,'path baseSha256 before after'):
            raise AnswerInvalid('edit_shape')
        path=edit['path']
        if not isinstance(path,str):raise AnswerInvalid('edit_path')
        reader=readers.get(path)
        deferred=next((r for r in request.get('editableIndex',[]) if r['path']==path),None) if path not in initial_paths else None
        if reader is None or deferred is not None:
            if deferred and read_file is not None:
                try:raw=read_file(path,edit)
                except (OSError,ValueError,TypeError,KeyError,UnicodeError):raise AnswerInvalid('edit_path') from None
                if not isinstance(raw,bytes) or len(raw)>EXTENDED_READER_BYTES or hexsum(raw)!=deferred['sha256']:
                    raise AnswerInvalid('edit_base_digest')
                reader={'path':path,'sha256':deferred['sha256'],'content':raw.decode('utf-8')}
            elif (extended and new_reader_path(path) and not any(row['path']==path for row in request['sourceIndex']) and
                    edit['before']=='' and edit['baseSha256']==hexsum(b'')):
                reader={'path':path,'sha256':hexsum(b''),'content':''}
            else:raise AnswerInvalid('edit_path')
            readers[path]=reader
        if edit['baseSha256']!=reader['sha256']:
            raise AnswerInvalid('edit_base_digest')
        new_file=(request.get('accessProfile')==EXTENDED_PROFILE and reader['content']=='')
        if (not new_file and not text(edit['before'],MAX_EDIT_BYTES) or new_file and edit['before']!='' or
                not text(edit['after'],MAX_EDIT_BYTES,empty=not new_file) or '\x00' in edit['after']):
            raise AnswerInvalid('edit_snippet')
        if edit['before']==edit['after']:
            raise AnswerInvalid('edit_no_effect')
        if request.get('responseContract') in (RESPONSE_CONTRACT,EXTENDED_RESPONSE_CONTRACT,SEARCH_RESPONSE_CONTRACT,TRACE_RESPONSE_CONTRACT):
            original,before,after = (reader['content'].encode(),edit['before'].encode(),edit['after'].encode())
            if new_file:
                if edit['path'] in ranges:raise AnswerInvalid('edit_anchor_overlap')
                ranges[edit['path']]=[(0,0,after)];continue
            start = original.find(before)
            if start<0:
                raise AnswerInvalid('edit_anchor_missing')
            if original.find(before,start+1)>=0:
                raise AnswerInvalid('edit_anchor_ambiguous')
            ranges.setdefault(edit['path'],[]).append((start,start+len(before),after))
    for path,operations in ranges.items():
        original = readers[path]['content'].encode()
        chunks,position = [],0
        for start,end,replacement in sorted(operations):
            if start<position:
                raise AnswerInvalid('edit_anchor_overlap')
            chunks.extend((original[position:start],replacement))
            position=end
        chunks.append(original[position:])
        new=b''.join(chunks)
        if new==original or len(new)>(EXTENDED_READER_BYTES if request.get('accessProfile')==EXTENDED_PROFILE else MAX_READER_BYTES):
            raise AnswerInvalid('edit_result_limit')
    return answer
