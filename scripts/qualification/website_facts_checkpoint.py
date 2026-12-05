"""Exact same-reader continuation between website source facts and approval.

This checkpoint is not a fact, approval, Catalog receipt or owner assertion.
It contains only deterministic reader context, no pixel arrays/credentials.
The normal approval/owner/current media paths always execute on resume.
"""
import json
import math
import numpy as np
import re
import zlib
from collections import Counter
from hashlib import sha256
from datetime import datetime
from decimal import Decimal
from uuid import UUID

from psycopg.types.json import Jsonb
from rockingest_engine import blobs
from rockingest_engine.db import canonical,digest,foreground_unit

KIND='website_source_facts_checkpoint'
RECIPE='website-source-facts-context-v1'
MAX_RAW=48*1024**2
MAX_COMPRESSED=8*1024**2
MAX_NODES=1_500_000
MAX_DEPTH=96
HEX=re.compile(r'[a-f0-9]{64}\Z')
# Explicit ordinary downstream reader state; no generic locals(), arbitrary
# executable serialization, provider tokens, owner history or source pixels.
FIELDS=('inventory','readings','checked','documentary','documentary_holds','counts','subjects','gallery_subjects',
        'cross_listings','map_audit','printed_maps','source_grades','complete_plates','supplemental_pages',
        'unnamed_by_subject','map_rosters','checked_drawings','pending_gallery_assets','plates','composite_plates',
        'composite_pages','entries_by_subject','route_entities','context','pitch_parents','marked_subject',
        'unlocated','named_boulders','observed','shared','photographed','restrictions','sector_subject_id')


def basis(version,section,reader_basis,source_basis,capabilities,*,diagnostics=False,marked=False):
    if (diagnostics or marked or not source_basis or not HEX.fullmatch(source_basis) or
            not HEX.fullmatch(reader_basis) or not HEX.fullmatch(version['sha256'])):
        return None
    return {'recipe':RECIPE,'versionId':str(version['id']),'sourceId':str(version['source_id']),
            'archiveSha256':version['sha256'],'section':section,'readerBasis':reader_basis,
            'sourceEvidenceBasis':source_basis,'readerCapabilities':sorted(capabilities)}


# Exact finite numerical scalars from OpenCV/NumPy are ordinary reader
# measurements. Do not turn arbitrary arrays, pixel buffers, objects, or
# extended precision into checkpoint data. Preserve the scalar type on replay.
SAFE_FIELDS=set(FIELDS)|{'coreFingerprint','catalogueFingerprint','gallery_plates','documentary_errors','sheets','unnamed','authored','authored_location_by_route'}
SCALARS={v.__name__:v for v in (np.bool_,np.int8,np.int16,np.int32,np.int64,
                                  np.uint8,np.uint16,np.uint32,np.uint64,
                                  np.float16,np.float32,np.float64)}
SCALAR_NAMES={v:k for k,v in SCALARS.items()}


class CodecError(ValueError):
    def __init__(self,code):
        super().__init__(code);self.code=code


def record(report,reason,**details):
    if report is not None:report.update(reason=reason,**details)


class Budget:
    def __init__(self,report=None):
        self.nodes=0;self.text=0;self.report=report
        self.scalars=Counter()
    def visit(self,value,depth):
        self.nodes+=1
        if self.nodes>MAX_NODES or depth>MAX_DEPTH:raise CodecError('context_structure_limit')
        if type(value) is str:
            if len(value)>MAX_RAW:raise CodecError('context_raw_limit')
            self.text+=len(value.encode('utf-8'))
            if self.text>MAX_RAW:raise CodecError('context_raw_limit')
    def report_counts(self):
        if self.report is not None:
            self.report.update(nodes=self.nodes,numpyScalars=dict(self.scalars))


def encode(value,*,report=None):
    budget=Budget(report)
    def visit(v,depth):
        budget.visit(v,depth)
        if v is None or type(v) in (bool,str,int):return v
        if type(v) is float:
            if not math.isfinite(v):raise CodecError('context_nonfinite_value')
            return v
        if tag:=SCALAR_NAMES.get(type(v)):
            native=v.item()
            if type(native) is float and not math.isfinite(native):raise CodecError('context_nonfinite_value')
            budget.scalars[tag]+=1
            return ['numpy',[tag,native]]
        if isinstance(v,dict):return ['map',[[visit(k,depth+1),visit(x,depth+1)] for k,x in v.items()]]
        if isinstance(v,list):return ['list',[visit(x,depth+1) for x in v]]
        if isinstance(v,tuple):return ['tuple',[visit(x,depth+1) for x in v]]
        if isinstance(v,set):return ['set',sorted((visit(x,depth+1) for x in v),key=canonical)]
        if isinstance(v,UUID):return ['uuid',str(v)]
        if isinstance(v,datetime):return ['datetime',v.isoformat()]
        if isinstance(v,Decimal):
            if not v.is_finite():raise CodecError('context_nonfinite_value')
            return ['decimal',str(v)]
        raise CodecError('context_unsupported_array' if isinstance(v,np.ndarray) else 'context_unsupported_value')
    try:
        if not isinstance(value,dict):return visit(value,0)
        budget.visit(value,0)
        entries=[]
        for k,x in value.items():
            try:entries.append([visit(k,1),visit(x,1)])
            except CodecError:
                if report is not None and k in SAFE_FIELDS:report['field']=k
                raise
        return ['map',entries]
    finally:budget.report_counts()


def decode(value):
    budget=Budget()
    def visit(x,depth):
        budget.visit(x,depth)
        if x is None or type(x) in (bool,str,int):return x
        if type(x) is float:
            if not math.isfinite(x):raise CodecError('context_nonfinite_value')
            return x
        if not isinstance(x,list) or len(x)!=2:raise CodecError('context_invalid_encoding')
        tag,v=x
        if tag=='numpy':
            if not isinstance(v,list) or len(v)!=2 or v[0] not in SCALARS:raise CodecError('context_invalid_scalar')
            kind,raw=v;dtype=SCALARS[kind]
            if dtype is np.bool_:
                if type(raw) is not bool:raise CodecError('context_invalid_scalar')
            elif issubclass(dtype,np.integer):
                limits=np.iinfo(dtype)
                if type(raw) is not int or not limits.min<=raw<=limits.max:raise CodecError('context_invalid_scalar')
            elif type(raw) is not float or not math.isfinite(raw) or abs(raw)>float(np.finfo(dtype).max):
                raise CodecError('context_invalid_scalar')
            result=dtype(raw)
            if result.item()!=raw:raise CodecError('context_invalid_scalar')
            return result
        if tag=='map':
            result={visit(k,depth+1):visit(y,depth+1) for k,y in v}
            if len(result)!=len(v):raise CodecError('context_duplicate_key')
            return result
        if tag=='list':return [visit(y,depth+1) for y in v]
        if tag=='tuple':return tuple(visit(y,depth+1) for y in v)
        if tag=='set':
            result={visit(y,depth+1) for y in v}
            if len(result)!=len(v):raise CodecError('context_duplicate_key')
            return result
        if tag=='uuid':return UUID(v)
        if tag=='datetime':return datetime.fromisoformat(v)
        if tag=='decimal':
            result=Decimal(v)
            if not result.is_finite():raise CodecError('context_nonfinite_value')
            return result
        raise CodecError('context_invalid_encoding')
    return visit(value,0)


def pack_fields(values,fields,report=None):
    if not isinstance(values,dict) or set(values)!=set(fields):raise CodecError('context_field_roster')
    data=canonical(encode(values,report=report))
    if report is not None:report['rawBytes']=len(data)
    if not 0<len(data)<=MAX_RAW:raise CodecError('context_raw_limit')
    compressed=zlib.compress(data,2)
    if report is not None:report['compressedBytes']=len(compressed)
    if not 0<len(compressed)<=MAX_COMPRESSED:raise CodecError('context_compressed_limit')
    return compressed


def unpack_fields(compressed,fields):
    if not 0<len(compressed)<=MAX_COMPRESSED:raise CodecError('context_compressed_limit')
    stream=zlib.decompressobj();data=stream.decompress(compressed,MAX_RAW+1)
    if len(data)>MAX_RAW or not stream.eof or stream.unused_data:raise CodecError('context_raw_limit')
    values=decode(json.loads(data))
    if not isinstance(values,dict) or set(values)!=set(fields):raise CodecError('context_field_roster')
    return values


def pack(values,report=None):
    return pack_fields(values,FIELDS,report)


def unpack(compressed):
    values=unpack_fields(compressed,FIELDS)
    values['counts']=Counter(values['counts']);return values


def edition_current(db,scope):
    return db.execute('''SELECT 1 FROM versions WHERE id=%s AND source_id=%s AND current AND original_blob=sha256 AND sha256=%s''',
                      (scope['versionId'],scope['sourceId'],scope['archiveSha256'])).fetchone() is not None


def stage_one(db,scope,identifier):
    row=db.execute('''SELECT u.input,u.input_key FROM units u JOIN versions v ON v.id=u.version_id
          WHERE u.id=%s AND u.version_id=%s AND u.kind='source_entry_inventory'
            AND v.current AND v.source_id=%s AND v.sha256=%s AND v.original_blob=v.sha256''',
                   (identifier,scope['versionId'],scope['sourceId'],scope['archiveSha256'])).fetchone()
    if not row:return None
    value=row['input']
    return row if (value.get('section')==scope['section'] and value.get('stage')==1 and
                   value.get('basis')==scope['readerBasis'] and value.get('sourceEvidenceBasis')==scope['sourceEvidenceBasis'] and
                   digest(value)==row['input_key']) else None


def matches(values,row):
    observed=row['input']
    return (digest(values['inventory'])==digest(observed['entries']) and
            digest(values['readings']['unresolvedLegends'])==digest(observed['unresolved']) and
            digest(values['documentary_holds'])==digest(observed.get('documentaryMediaHolds',[])) and values['marked_subject'] is None)


def save(db,scope,stage_id,values,report=None):
    """Commit the bounded checkpoint alongside the facts; never rewrite a receipt."""
    if not scope:
        record(report,'scope_unavailable');return False
    if not (row:=stage_one(db,scope,stage_id)):
        record(report,'stage_one_identity_unavailable');return False
    try:
        if not matches(values,row):
            record(report,'stage_one_context_mismatch');return False
    except (TypeError,ValueError,OverflowError,RecursionError):
        record(report,'stage_one_context_invalid');return False
    key=digest(scope)
    old=db.execute('SELECT input,receipt,completed_at,error_code FROM units WHERE version_id=%s AND kind=%s AND input_key=%s',
                   (scope['versionId'],KIND,key)).fetchone()
    if old:
        if old['input']!=scope or old['error_code'] or bool(old['completed_at'])!=bool(old['receipt']):
            record(report,'retained_unit_conflict');return False
        if old['receipt']:
            record(report,'already_retained');return False
    try:data=pack(values,report)
    except CodecError as exc:
        record(report,exc.code);return False
    except (TypeError,ValueError,OverflowError,RecursionError,zlib.error):
        record(report,'context_encoding_failed');return False
    try:checksum=blobs.put(data)
    except (OSError,RuntimeError):
        record(report,'checkpoint_blob_write_failed');return False
    if checksum!=sha256(data).hexdigest():
        record(report,'checkpoint_blob_identity_invalid');return False
    receipt={'sha256':checksum,'compressedBytes':len(data),'stageOneInventoryId':str(stage_id),'stageOneInputKey':row['input_key']}
    unit=foreground_unit(db,scope['versionId'],KIND,key,scope)
    db.execute('UPDATE units SET receipt=%s,completed_at=now() WHERE id=%s AND input=%s AND receipt IS NULL AND completed_at IS NULL AND error_code IS NULL',(Jsonb(receipt),unit,Jsonb(scope)))
    accepted=db.execute('SELECT receipt FROM units WHERE id=%s',(unit,)).fetchone()['receipt']==receipt
    record(report,'retained' if accepted else 'checkpoint_receipt_conflict')
    return accepted


def load(db,scope,report=None):
    if not scope:
        record(report,'scope_unavailable');return None
    row=db.execute('''SELECT u.input,u.receipt,u.completed_at,u.error_code FROM units u
         JOIN versions v ON v.id=u.version_id AND v.current AND v.original_blob=v.sha256
         JOIN source_import_sections s ON s.version_id=v.id AND s.section=%s
         JOIN units head_unit ON head_unit.id=s.inventory_id AND head_unit.version_id=v.id AND head_unit.kind='source_entry_inventory'
         WHERE u.version_id=%s AND u.kind=%s AND u.input_key=%s AND v.source_id=%s AND v.sha256=%s
           AND head_unit.input->>'basis'=%s AND head_unit.input->>'sourceEvidenceBasis'=%s
           AND (head_unit.input->>'stage')::int>=1''',(scope['section'],scope['versionId'],KIND,digest(scope),scope['sourceId'],
             scope['archiveSha256'],scope['readerBasis'],scope['sourceEvidenceBasis'])).fetchone()
    if not row or row['input']!=scope or not row['completed_at'] or row['error_code']:
        record(report,'retained_unit_unavailable');return None
    try:
        proof=row['receipt'];checksum=proof['sha256'];size=proof['compressedBytes']
        if (not HEX.fullmatch(checksum) or type(size) is not int or not 0<size<=MAX_COMPRESSED or blobs.path(checksum).stat().st_size!=size):
            record(report,'checkpoint_blob_identity_invalid');return None
        former=stage_one(db,scope,proof['stageOneInventoryId'])
        if not former or former['input_key']!=proof['stageOneInputKey']:
            record(report,'stage_one_identity_unavailable');return None
        values=unpack(blobs.read(checksum))
        if not matches(values,former):
            record(report,'stage_one_context_mismatch');return None
    except CodecError as exc:
        record(report,exc.code);return None
    except (TypeError,ValueError,KeyError,AttributeError,RuntimeError,OSError,OverflowError,RecursionError,zlib.error):
        record(report,'checkpoint_read_failed');return None
    record(report,'resumed',compressedBytes=size)
    return values


def reopen_rendered(db,version,section,values):
    """Rebuild only proven durable in-memory frame projections, no rendering."""
    from rockingest_engine.website_catalog_frames import registered_input,projection_unit,projected_asset
    result={};ids=set();occurrences=set()
    for row in values['inventory']:
        for view in row['appearances']:
            if not view.get('galleryFrame'):continue
            occurrence=digest([view['slot'],view['originalSha256'],view['galleryFrame']])
            if occurrence in occurrences:continue
            if not (p:=registered_input(db,version,section,view)):return None
            key=(p['stagedFrameSha256'],None,None)
            if not (verified:=projected_asset(db,projection_unit(db,version,p),p)):return None
            proof,_=verified
            if key in result and result[key]!=proof:return None
            result[key]=proof;ids.add(proof['assetId']);occurrences.add(occurrence)
    return result if ids==values['pending_gallery_assets'] else None
