"""Bound the private reader model request and structured candidate edit plan."""
from hashlib import sha256
import json
from pathlib import Path
import re
from uuid import UUID

from .engineering import OID, digest, fields, matches
from .__main__ import SHA, packed

CONTRACT = 'rockingest.reader-engineering-native.v1'
PATH = '/guide-engineering/v1/candidate'
ROUTING_PATH = '/guide-engineering/v1/routes'
MAX_BODY = 768*1024
MAX_READERS = 8
MAX_READER_BYTES = 48*1024
MAX_CONTEXT_BYTES = 192*1024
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


def strict_json(value):
    def unique(pairs):
        result = dict(pairs)
        if len(result)!=len(pairs):
            raise ValueError('reader_model_json_duplicate_key')
        return result

    def nonfinite(_):
        raise ValueError('reader_model_json_value_invalid')

    if not isinstance(value,(str,bytes,bytearray)) or len(value)>MAX_BODY:
        raise ValueError('reader_model_json_size_invalid')
    return json.loads(value,object_pairs_hook=unique,parse_constant=nonfinite)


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


def allowed_paths(gate, format_name):
    if format_name not in gate.READERS:
        raise ValueError('unknown_reader_format')
    return {f'scripts/qualification/{stem}.py' for stem in gate.READERS[format_name]}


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
    return digest(core)


def valid_uuid(value):
    try:
        return isinstance(value,str) and str(UUID(value))==value
    except ValueError:
        return False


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
    if (not fields(value,keys) or
            value['contract']!=CONTRACT or not matches(OID,value['baseline']) or
            not matches(SHA,value['primaryWorkId']) or not matches(SHA,value['key'])):
        raise ValueError('reader_model_request_invalid')
    allowed = allowed_paths(gate,value['format'])
    readers, refs, holds = (value[key] for key in ('readers','refs','holds'))
    if not (isinstance(readers,list) and 1<=len(readers)<=MAX_READERS and isinstance(refs,list) and
            1<=len(refs)<=MAX_EVIDENCE and isinstance(holds,list) and 1<=len(holds)<=MAX_HOLDS):
        raise ValueError('reader_model_input_count_invalid')
    total, paths = 0,set()
    for reader in readers:
        if (not fields(reader,'path sha256 content') or not isinstance(reader['path'],str) or
                reader['path'] not in allowed or reader['path'] in paths or not matches(SHA,reader['sha256']) or
                not text(reader['content'],MAX_READER_BYTES) or hexsum(reader['content'].encode())!=reader['sha256']):
            raise ValueError('reader_model_baseline_file_invalid')
        total += len(reader['content'].encode())
        paths.add(reader['path'])
    seen = set()
    for hold in holds:
        if (not fields(hold,'workId scope sourceId editionId originalSha256 section inventoryId itemKey row view code') or
                not all(matches(SHA,hold[key]) for key in ('workId','itemKey','originalSha256')) or
                not all(valid_uuid(hold[key]) for key in ('sourceId','editionId','inventoryId')) or
                not gate.token(hold['scope']) or not text(hold['section'],2048) or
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
    if (value['primaryWorkId'] not in seen or seen!={work for work,_ in identities} or
            total>MAX_CONTEXT_BYTES or request_key(value)!=value['key'] or len(packed(value).encode())>MAX_BODY):
        raise ValueError('reader_model_input_identity_invalid')
    return value


def parse_answer(answer, request, evidence):
    if not fields(answer,'decision reason targets edits') or not isinstance(answer['targets'],list) or not isinstance(answer['edits'],list):
        raise ValueError('reader_model_answer_invalid')
    if answer['decision']=='no_code' and isinstance(answer['reason'],str) and answer['reason'] in NO_CODE and not (answer['targets'] or answer['edits']):
        return answer
    if not (answer['decision']=='candidate' and answer['reason']=='' and 1<=len(answer['targets'])<=MAX_HOLDS and
            1<=len(answer['edits'])<=MAX_EDITS):
        raise ValueError('reader_model_answer_invalid')
    holds = {hold['workId']:hold for hold in request['holds']}
    evidence_ids = {(entry['workId'],entry['evidenceId']) for entry in evidence}
    seen = set()
    for target in answer['targets']:
        if (not fields(target,'workId namedVariant evidenceIds') or not matches(SHA,target['workId']) or
                target['workId'] not in holds or target['workId'] in seen or type(target['namedVariant']) is not bool or
                not isinstance(target['evidenceIds'],list) or not 1<=len(target['evidenceIds'])<=MAX_EVIDENCE or
                not all(matches(SHA,value) and (target['workId'],value) in evidence_ids for value in target['evidenceIds']) or
                len(set(target['evidenceIds']))!=len(target['evidenceIds'])):
            raise ValueError('reader_model_target_not_supported_by_scope')
        row = holds[target['workId']]['row']
        if target['namedVariant'] and (not row or not row[2]):
            raise ValueError('reader_model_named_variant_unavailable')
        seen.add(target['workId'])
    if request['primaryWorkId'] not in seen:
        raise ValueError('reader_model_primary_target_missing')
    readers = {reader['path']:reader for reader in request['readers']}
    for edit in answer['edits']:
        if (not fields(edit,'path baseSha256 before after') or not isinstance(edit['path'],str) or
                edit['path'] not in readers or edit['baseSha256']!=readers[edit['path']]['sha256'] or
                not text(edit['before'],MAX_EDIT_BYTES) or not text(edit['after'],MAX_EDIT_BYTES,empty=True) or
                edit['before']==edit['after'] or '\x00' in edit['after']):
            raise ValueError('reader_model_edit_invalid')
    return answer
