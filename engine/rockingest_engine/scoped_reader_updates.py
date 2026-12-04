"""Consume an independently pinned reader approval in the ordinary import lane."""
from hashlib import sha256
import json
import logging
import os
from pathlib import Path
import re
import stat
from time import time
from uuid import UUID

from psycopg.types.json import Jsonb

from .db import digest


CONTRACT='rockingest.scoped-reader-approval.v1'
GATE='rockingest.reader-engineering-gate.v1'
APPROVAL_FILE='ROCKINGEST_SCOPED_READER_APPROVAL_FILE'
APPROVAL_SHA='ROCKINGEST_SCOPED_READER_APPROVAL_SHA256'
FROZEN='ROCKINGEST_SCOPED_READER_FROZEN'
LIMIT=8*1024*1024
MAX_SCOPES=16
MAX_TARGETS=32
MAX_WINDOW=24*3600
MEDIA={'website':'application/zip','numbered_pdf':'application/pdf'}
LOGGER=logging.getLogger(__name__)


class Refused(ValueError):
    pass


def hex_value(value,length=64):
    return isinstance(value,str) and re.fullmatch(r'[0-9a-f]{'+str(length)+'}',value) is not None


def identifier(value):
    return isinstance(value,str) and str(UUID(value))==value


def unique_pairs(items):
    result=dict(items)
    if len(result)!=len(items):
        raise Refused('reader_approval_duplicate_key')
    return result


def open_approval(path,sha):
    if not Path(path).is_absolute() or not hex_value(sha):
        raise Refused('reader_approval_pin_required')
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,'rb') as stream:
        info=os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_mode&0o022 or not 0<info.st_size<=LIMIT:
            raise Refused('reader_approval_file_invalid')
        raw=stream.read(LIMIT+1)
    if len(raw)>LIMIT or sha256(raw).hexdigest()!=sha:
        raise Refused('reader_approval_digest_mismatch')
    return json.loads(raw,object_pairs_hook=unique_pairs)


def allowed_window(start,end,now):
    return type(start) is int and type(end) is int and 0<end-start<=MAX_WINDOW and start<=now<end


def selector(target):
    if not isinstance(target,dict) or set(target)!={'scope','row','view','holdCode','beforeSha256','afterSha256'}:
        raise Refused('reader_approval_target_invalid')
    row,view,code=target['row'],target['view'],target['holdCode']
    if (row is not None and (not isinstance(row,list) or len(row)!=3 or
            not all(isinstance(v,str) and 0<len(v)<=512 for v in row[:2]) or
            row[2] is not None and not isinstance(row[2],str)) or
            view is not None and (row is None or not isinstance(view,list) or len(view)!=3 or
            all(v is None for v in view[:2]) or
            any(v is not None and (type(v) is not int or not 1<=v<=10000) for v in view[:2]) or
            view[2] is not None and not isinstance(view[2],str)) or
            not isinstance(code,str) or not re.fullmatch(r'[A-Za-z0-9_.:>\-]{1,300}',code) or
            not all(hex_value(target[k]) for k in ('beforeSha256','afterSha256')) or
            target['beforeSha256']==target['afterSha256']):
        raise Refused('reader_approval_target_invalid')


def validate(value,installed,now):
    if (not isinstance(value,dict) or
            set(value)!={'contract','notBefore','expiresAt','checkerId','runnerId','gateSha256','gate','gateTrustJson','scopes'} or
            value['contract']!=CONTRACT or not allowed_window(value['notBefore'],value['expiresAt'],now)):
        raise Refused('reader_approval_outside_window_or_contract')
    gate=value['gate']
    if (not hex_value(value['gateSha256']) or digest(gate)!=value['gateSha256'] or gate['contract']!=GATE or
            gate['decision']!='passed' or gate['failures']!=[] or gate['missingEvidence']!=[] or
            not all(isinstance(value[k],str) and 0<len(value[k])<=256 and value[k]==gate[k] for k in ('checkerId','runnerId')) or
            not hex_value(gate['trustSha256']) or not all(hex_value(gate[k],40) for k in ('baseline','candidate')) or
            gate['baseline']==gate['candidate'] or gate['candidate']!=installed or
            not all(hex_value(gate['git'][k],40) for k in ('baselineTree','candidateTree')) or
            not gate['git']['files']):
        raise Refused('reader_approval_independent_decision_unbound')
    trust_text=value['gateTrustJson']
    if not isinstance(trust_text,str) or sha256(trust_text.encode()).hexdigest()!=gate['trustSha256']:
        raise Refused('reader_approval_independent_manifest_unbound')
    trust=json.loads(trust_text,object_pairs_hook=unique_pairs)
    if trust['contract']!=GATE or any(trust[k]!=value[k] for k in ('checkerId','runnerId')):
        raise Refused('reader_approval_independent_manifest_unbound')
    scopes=value['scopes']
    if not isinstance(scopes,list) or not 1<=len(scopes)<=MAX_SCOPES:
        raise Refused('reader_approval_scope_limit')
    seen=set()
    targets=[]
    for scope in scopes:
        if set(scope)!={'scope','sourceId','editionId','originalSha256','section','format','baselineJobId','baselineBasis',
                        'baselineReader','candidateReader','inventoryId','inventorySha256','targets'}:
            raise Refused('reader_approval_scope_invalid')
        if (scope['format'] not in MEDIA or not all(identifier(scope[k]) for k in (
                'sourceId','editionId','baselineJobId','inventoryId')) or not all(hex_value(scope[k]) for k in (
                'originalSha256','baselineBasis','baselineReader','candidateReader','inventorySha256')) or
                scope['baselineReader']==scope['candidateReader'] or
                not all(isinstance(scope[k],str) and 0<len(scope[k])<=1024 for k in ('scope','section')) or
                scope['format']=='numbered_pdf' and scope['section']!='numbered PDF' or
                scope['format']=='website' and not scope['section'].startswith(('https://','http://')) or
                not isinstance(scope['targets'],list) or not 1<=len(scope['targets'])<=MAX_TARGETS):
            raise Refused('reader_approval_scope_invalid')
        identity=(scope['editionId'],scope['section'])
        if identity in seen:
            raise Refused('reader_approval_scope_ambiguous')
        seen.add(identity)
        bindings=[entry for entry in trust['sectors'] if entry['id']==scope['scope']]
        if len(bindings)!=1 or any(bindings[0][field]!=scope[field] for field in (
                'sourceId','editionId','originalSha256','section','format')):
            raise Refused('reader_approval_independent_sector_binding_differs')
        accounting=[record for record in gate['sourceAccounting'] if
                    (record['sourceId'],record['editionId'])==(scope['sourceId'],scope['editionId'])]
        if len(accounting)!=1 or not all(any(
                scope['scope'] in snapshot['scopes'] and scope['section'] in {
                    item['section'] for item in snapshot['accounting']['sections']}
                for snapshot in accounting[0][side]) for side in ('baseline','candidate')):
            raise Refused('reader_approval_edition_scope_unbound')
        for target in scope['targets']:
            selector(target)
            if target['scope']!=scope['scope']:
                raise Refused('reader_approval_target_scope_differs')
        targets.extend(scope['targets'])
    approved=list(map(digest,targets))
    if len(approved)!=len(set(approved)) or sorted(approved)!=sorted(map(digest,gate['targets'])):
        raise Refused('reader_approval_targets_differ')
    return value


def frozen():
    return os.environ.get(FROZEN,'0')!='0'


def approval():
    path,sha=os.environ.get(APPROVAL_FILE),os.environ.get(APPROVAL_SHA)
    if path is None and sha is None:
        return None
    try:
        if not path or not sha or frozen():
            raise Refused('reader_approval_disabled_or_frozen')
        value=validate(open_approval(path,sha),os.environ.get('ROCKINGEST_ENGINE_REVISION'),int(time()))
        return sha,value
    except Refused as error:
        LOGGER.warning('%s',error)
    except (OSError,ValueError,TypeError,KeyError,AttributeError,RecursionError):
        LOGGER.warning('reader_approval_file_or_schema_invalid')
    return None


def hold_count(inventory,target):
    row,view,code=target['row'],target['view'],target['holdCode']
    if row is None:
        items=[*inventory.get('unresolved',[]),*inventory.get('documentaryMediaHolds',[])]
    else:
        entries=[r for r in inventory['entries'] if [r['place'],r['number'],r.get('name') if r.get('namedVariant') else None]==row]
        if len(entries)!=1:
            return 0
        entry,=entries
        if view is not None:
            def at(item):
                panel=item.get('panel')
                if isinstance(panel,dict):
                    panel=panel.get('panelId') or digest(panel)
                return [item.get('slot'),item.get('page'),item.get('panelId') or panel]
            appearances=[item for item in entry['appearances'] if at(item)==view]
            if len(appearances)!=1:
                return 0
            items=appearances[0].get('issues',[])
        else:
            items=[issue for field in ('assemblyErrors','sourceHolds','reviewHolds','appearanceHolds','linkedPitchHolds')
                   for issue in entry.get(field,[])]
            missing=set(entry.get('missing',[])) | {issue['element'] for issue in entry.get('pendingWork',[])}
            for element in sorted(missing):
                if (key:='pending_work:'+element) not in items:
                    items.append(key)
    return sum((item.get('code') if isinstance(item,dict) else item)==code for item in items)


def step_for(scope):
    return 'numbered_pdf' if scope['format']=='numbered_pdf' else 'website:'+scope['section']


def scoped_job(db,scope,approval_sha,permit,reader_revision,submit):
    """Re-open one settled, independently checked ordinary reader job."""
    version=scope['editionId']
    step=step_for(scope)
    installed=reader_revision(MEDIA[scope['format']])
    if installed!=scope['candidateReader']:
        raise Refused('reader_approval_installed_reader_differs')
    row=db.execute("""SELECT v.id FROM versions v JOIN sources s ON s.id=v.source_id
        WHERE v.id=%s AND v.source_id=%s AND v.current AND v.sha256=%s AND v.original_blob=v.sha256
          AND s.retired_at IS NULL AND v.media_type=%s FOR SHARE OF v,s""",
        (version,scope['sourceId'],scope['originalSha256'],MEDIA[scope['format']])).fetchone()
    if not row:
        raise Refused('reader_approval_current_edition_differs')
    db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))',(version+step,))
    baseline=db.execute("""SELECT * FROM source_import_runs
        WHERE id=%s AND version_id=%s AND basis=%s AND input->>'step'=%s AND input->>'reader'=%s AND input->>'sha256'=%s
          AND (%s='numbered_pdf' OR input->>'section'=%s) FOR UPDATE""",
        (scope['baselineJobId'],version,scope['baselineBasis'],step,scope['baselineReader'],
         scope['originalSha256'],step,scope['section'])).fetchone()
    if not baseline:
        raise Refused('reader_approval_baseline_job_differs')
    raw={k:v for k,v in baseline['input'].items() if k not in ('reader','readerApproval')}
    inputs={k:v for k,v in raw.items() if k not in ('step','sha256')}
    data={**raw,'reader':installed}
    existing=db.execute("""SELECT id,input,state,attempts,outcome FROM source_import_runs
        WHERE version_id=%s AND basis=%s AND state<>'superseded' FOR UPDATE""",(version,digest(data))).fetchone()
    previous=(existing['input'].get('readerApproval') or {}) if existing else {}
    renewing=(previous and previous['sha256']!=approval_sha and previous['baselineJobId']==scope['baselineJobId'] and
              existing['state']=='ready' and existing['attempts']==0 and existing['outcome'] is None)
    if existing and not renewing:
        return str(existing['id'])
    expected_states=('superseded',) if renewing else ('completed','blocked')
    if (baseline['state'] not in expected_states or baseline['due_at'] is not None or
            db.execute("""SELECT 1 FROM source_import_runs WHERE version_id=%s AND input->>'step'=%s
                 AND id<>%s AND (%s::uuid IS NULL OR id<>%s) AND state<>'superseded' LIMIT 1""",
                 (version,step,scope['baselineJobId'],existing['id'] if renewing else None,
                  existing['id'] if renewing else None)).fetchone()):
        raise Refused('reader_approval_exact_scope_has_unsettled_or_newer_work')
    inventory=db.execute("""SELECT u.input FROM source_import_sections s JOIN units u
        ON u.id=s.inventory_id AND u.version_id=s.version_id AND u.kind='source_entry_inventory'
        WHERE s.version_id=%s AND s.section=%s AND s.inventory_id=%s FOR SHARE OF s,u""",
        (version,scope['section'],scope['inventoryId'])).fetchone()
    if (not inventory or inventory['input'].get('section')!=scope['section'] or
            digest(inventory['input'])!=scope['inventorySha256'] or
            any(hold_count(inventory['input'],target)!=1 for target in scope['targets'])):
        raise Refused('reader_approval_current_inventory_or_holds_differ')
    admission={
        'sha256':approval_sha,'gateSha256':permit['gateSha256'],'trustSha256':permit['gate']['trustSha256'],
        'baselineCommit':permit['gate']['baseline'],'candidateCommit':permit['gate']['candidate'],
        'baselineJobId':scope['baselineJobId'],'inventoryId':scope['inventoryId'],'inventorySha256':scope['inventorySha256'],
        'notBefore':permit['notBefore'],'expiresAt':permit['expiresAt'],'scope':scope['scope'],
        'section':scope['section'],'targets':scope['targets']}
    if renewing:
        db.execute("""UPDATE source_import_runs SET input=jsonb_set(input,'{readerApproval}',%s)
                   WHERE id=%s""",
                   (Jsonb({**admission,'previousApprovalSha256':previous['sha256']}),existing['id']))
        return str(existing['id'])
    return submit(db,version,step,approval=admission,**inputs)
