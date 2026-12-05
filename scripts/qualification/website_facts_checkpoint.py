"""Exact same-reader continuation between website source facts and approval.

This checkpoint is not a fact, approval, Catalog receipt or owner assertion.
It contains only deterministic reader context, no pixel arrays/credentials.
The normal approval/owner/current media paths always execute on resume.
"""
import json
import re
import zlib
from collections import Counter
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


def encode(value):
    # Typed containers preserve numeric/tuple dictionary keys, exact UUID and
    # page row timestamps; ordinary functions rely on those exact types.
    if value is None or type(value) in (bool,str,int,float):return value
    if isinstance(value,dict):return ['map',[[encode(k),encode(v)] for k,v in value.items()]]
    if isinstance(value,list):return ['list',[encode(v) for v in value]]
    if isinstance(value,tuple):return ['tuple',[encode(v) for v in value]]
    if isinstance(value,set):return ['set',sorted((encode(v) for v in value),key=canonical)]
    if isinstance(value,UUID):return ['uuid',str(value)]
    if isinstance(value,datetime):return ['datetime',value.isoformat()]
    if isinstance(value,Decimal):return ['decimal',str(value)]
    raise TypeError('website_checkpoint_nonserializable_context')


def decode(value):
    if value is None or type(value) in (bool,str,int,float):return value
    if not isinstance(value,list) or len(value)!=2:raise ValueError('website_checkpoint_invalid_context')
    tag,v=value
    if tag=='map':
        result={decode(k):decode(x) for k,x in v}
        if len(result)!=len(v):raise ValueError('website_checkpoint_duplicate_key')
        return result
    if tag=='list':return [decode(x) for x in v]
    if tag=='tuple':return tuple(decode(x) for x in v)
    if tag=='set':return set(decode(x) for x in v)
    if tag=='uuid':return UUID(v)
    if tag=='datetime':return datetime.fromisoformat(v)
    if tag=='decimal':return Decimal(v)
    raise ValueError('website_checkpoint_invalid_context_type')


def pack(values):
    if set(values)!=set(FIELDS):raise ValueError('website_checkpoint_context_fields')
    data=canonical(encode(values))
    if not 0<len(data)<=MAX_RAW:raise ValueError('website_checkpoint_raw_limit')
    compressed=zlib.compress(data,2)
    if len(compressed)>MAX_COMPRESSED:raise ValueError('website_checkpoint_compressed_limit')
    return compressed


def unpack(compressed):
    if not 0<len(compressed)<=MAX_COMPRESSED:raise ValueError('website_checkpoint_compressed_limit')
    stream=zlib.decompressobj();data=stream.decompress(compressed,MAX_RAW+1)
    if len(data)>MAX_RAW or not stream.eof or stream.unused_data:raise ValueError('website_checkpoint_raw_limit')
    values=decode(json.loads(data))
    if not isinstance(values,dict) or set(values)!=set(FIELDS):raise ValueError('website_checkpoint_context_fields')
    values['counts']=Counter(values['counts']);return values


def stage_one(db,scope,identifier):
    row=db.execute('''SELECT input,input_key FROM units WHERE id=%s AND version_id=%s AND kind='source_entry_inventory' ''',
                   (identifier,scope['versionId'])).fetchone()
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


def save(db,scope,stage_id,values):
    """Commit the continuation receipt in the same transaction as all facts.

    An unsupported/oversized structure declines acceleration; the ordinary
    downstream read still executes. Previous receipts are never rewritten.
    """
    if not scope or not (row:=stage_one(db,scope,stage_id)):return False
    try:
        if not matches(values,row):return False
    except (TypeError,ValueError,OverflowError,RecursionError):return False
    key=digest(scope)
    old=db.execute('SELECT receipt FROM units WHERE version_id=%s AND kind=%s AND input_key=%s',
                   (scope['versionId'],KIND,key)).fetchone()
    if old:return False
    try:data=pack(values)
    except (TypeError,ValueError,OverflowError,RecursionError):return False
    try:checksum=blobs.put(data)
    except (OSError,RuntimeError):return False
    receipt={'sha256':checksum,'compressedBytes':len(data),'stageOneInventoryId':str(stage_id),'stageOneInputKey':row['input_key']}
    unit=foreground_unit(db,scope['versionId'],KIND,key,scope)
    db.execute('UPDATE units SET receipt=%s,completed_at=now() WHERE id=%s AND receipt IS NULL',(Jsonb(receipt),unit))
    return db.execute('SELECT receipt FROM units WHERE id=%s',(unit,)).fetchone()['receipt']==receipt


def load(db,scope):
    if not scope:return None
    row=db.execute('''SELECT u.input,u.receipt,u.completed_at,u.error_code FROM units u
         JOIN versions v ON v.id=u.version_id AND v.current AND v.original_blob=v.sha256
         JOIN source_import_sections s ON s.version_id=v.id AND s.section=%s
         JOIN units head_unit ON head_unit.id=s.inventory_id AND head_unit.version_id=v.id AND head_unit.kind='source_entry_inventory'
         WHERE u.version_id=%s AND u.kind=%s AND u.input_key=%s AND v.source_id=%s AND v.sha256=%s
           AND head_unit.input->>'basis'=%s AND head_unit.input->>'sourceEvidenceBasis'=%s
           AND (head_unit.input->>'stage')::int>=1''',(scope['section'],scope['versionId'],KIND,digest(scope),scope['sourceId'],
             scope['archiveSha256'],scope['readerBasis'],scope['sourceEvidenceBasis'])).fetchone()
    if not row or row['input']!=scope or not row['completed_at'] or row['error_code']:return None
    try:
        proof=row['receipt'];checksum=proof['sha256'];size=proof['compressedBytes']
        if (not HEX.fullmatch(checksum) or type(size) is not int or not 0<size<=MAX_COMPRESSED or blobs.path(checksum).stat().st_size!=size):return None
        former=stage_one(db,scope,proof['stageOneInventoryId'])
        if not former or former['input_key']!=proof['stageOneInputKey']:return None
        values=unpack(blobs.read(checksum))
        if not matches(values,former):return None
    except (TypeError,ValueError,KeyError,AttributeError,RuntimeError,OSError,OverflowError,RecursionError,zlib.error):return None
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
