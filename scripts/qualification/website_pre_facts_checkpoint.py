"""Completed deterministic optical/context stage. No source facts or owner assertions."""
import json,zlib,re
from hashlib import sha256
from psycopg.types.json import Jsonb
from rockingest_engine import blobs
from rockingest_engine.db import canonical,digest,foreground_unit
from website_facts_checkpoint import encode,pack_fields,unpack_fields,CodecError,record,edition_current,MAX_COMPRESSED

KIND='website_pre_facts_optical_checkpoint'
FIELDS=('coreFingerprint','catalogueFingerprint','gallery_plates','readings','checked','inventory','documentary_errors','sheets','photographed',
        'named_boulders','observed','shared','unnamed','authored','unlocated','authored_location_by_route','map_rosters')
HEX=re.compile('[0-9a-f]{64}')

def basis(scope):
    return {**scope,'recipe':'website-pre-facts-optical-context-v1'} if scope else None

def pack(value,report=None):
    return pack_fields(value,FIELDS,report)

def unpack(raw):
    return unpack_fields(raw,FIELDS)

def save(db,scope,values,put,report=None):
    if not scope:
        record(report,'scope_unavailable');return False
    if not edition_current(db,scope):
        record(report,'edition_identity_unavailable');return False
    try:compressed=pack(values,report)
    except CodecError as exc:
        record(report,exc.code);return False
    except (TypeError,ValueError,OverflowError,RecursionError,zlib.error):
        record(report,'context_encoding_failed');return False
    expected={'sha256':sha256(compressed).hexdigest(),'compressedBytes':len(compressed)}
    old=db.execute('SELECT input,receipt,completed_at,error_code FROM units WHERE version_id=%s AND kind=%s AND input_key=%s',
                   (scope['versionId'],KIND,digest(scope))).fetchone()
    if old:
        if old['input']!=scope or old['error_code'] or bool(old['completed_at'])!=bool(old['receipt']):
            record(report,'retained_unit_conflict');return False
        if old['receipt']:
            accepted=old['receipt']==expected
            record(report,'already_retained' if accepted else 'checkpoint_receipt_conflict');return accepted
    try:
        if put(compressed)!=expected['sha256']:
            record(report,'checkpoint_blob_identity_invalid');return False
    except (OSError,RuntimeError):
        record(report,'checkpoint_blob_write_failed');return False
    unit=foreground_unit(db,scope['versionId'],KIND,digest(scope),scope)
    db.execute('UPDATE units SET receipt=%s,completed_at=now() WHERE id=%s AND input=%s AND receipt IS NULL AND completed_at IS NULL AND error_code IS NULL',(Jsonb(expected),unit,Jsonb(scope)))
    accepted=db.execute('SELECT receipt FROM units WHERE id=%s',(unit,)).fetchone()['receipt']==expected
    record(report,'retained' if accepted else 'checkpoint_receipt_conflict')
    return accepted


def load(db,scope,report=None):
    if not scope:
        record(report,'scope_unavailable');return None
    row=db.execute('''SELECT u.input,u.receipt,u.completed_at,u.error_code FROM units u
        JOIN versions v ON v.id=u.version_id AND v.current AND v.original_blob=v.sha256
        WHERE u.version_id=%s AND u.kind=%s AND u.input_key=%s AND v.source_id=%s AND v.sha256=%s''',
        (scope['versionId'],KIND,digest(scope),scope['sourceId'],scope['archiveSha256'])).fetchone()
    if not row or row['input']!=scope or not row['completed_at'] or row['error_code']:
        record(report,'retained_unit_unavailable');return None
    try:
        r=row['receipt'];sha=r['sha256'];size=r['compressedBytes']
        if not HEX.fullmatch(sha) or type(size) is not int or not 0<size<=MAX_COMPRESSED or blobs.path(sha).stat().st_size!=size:
            record(report,'checkpoint_blob_identity_invalid');return None
        value=unpack(blobs.read(sha));record(report,'resumed',compressedBytes=size);return value
    except CodecError as exc:
        record(report,exc.code);return None
    except (TypeError,ValueError,KeyError,AttributeError,OSError,RuntimeError,OverflowError,RecursionError,zlib.error):
        record(report,'checkpoint_read_failed');return None

def gallery_identity(plates):
    return {slot:{'original':p['original'],'pageNumber':p['pageNumber'],'gallery':p['gallery'],
           'supplementReceipt':p['supplementReceipt'],
           'originalReading':{k:p['reading'][k] for k in ('originalSha256','pixels','slot','sourceUrl','frozenManifestSha256')}}
            for slot,p in plates.items()}

def fingerprint(value):
    try:return sha256(canonical(encode(value))).hexdigest()
    except (TypeError,ValueError,OverflowError,RecursionError):return None

def validate(values,fresh,errors,catalogue):
    """Fresh stock gallery reopens every exact original before a refinement is reused."""
    try:
        if (not values['coreFingerprint'] or values['coreFingerprint']!=fingerprint(fresh) or
            not values['catalogueFingerprint'] or values['catalogueFingerprint']!=catalogue or
            gallery_identity(values['gallery_plates'])!=gallery_identity(fresh) or values['documentary_errors']!=errors):return False
        checked=values['checked'];all_rows=values['readings']['tableClimbs']
        # Reconstruct ordinary reader aliases instead of inventing new catalogue objects.
        bound=[]
        for entry in checked:
            rows=[r for r in all_rows if r==entry]
            if len(rows)!=1:return False
            bound.append(rows[0])
        values['checked']=bound
        for p in values['gallery_plates'].values():
            for reading in (p['reading'].get('pendingRepeatedInk') or {}).values():
                if reading['originalSha256']!=p['original']['original']:return False
                for a in reading['attachments']:
                    crop=a['crop'];sha=crop['sha256']
                    if crop['sourceOriginalSha256']!=reading['originalSha256'] or not HEX.fullmatch(sha):return False
                    blobs.read(sha)
        return True
    except (TypeError,ValueError,KeyError,AttributeError,OSError,RuntimeError,RecursionError):return False
