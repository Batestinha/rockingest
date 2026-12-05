"""Opt-in, authenticated readiness for the reader's Rules 8 delivery shapes."""
from functools import lru_cache
import json
import os
import time
from urllib.parse import urlsplit

import httpx

from .delivery import token

RULES = 8
PATH = '/v1/climbing/climb-delivery-capabilities'
CONTRACT = 'rocksuite.climb-delivery-capabilities.v1'
FLAGS = frozenset(('pendingSourceLines','markedCliffPlacement','markedPublicReview'))
NOT_READY = 'reader_delivery_owner_capability_unavailable'
OPT_IN = 'ROCKINGEST_READER_DELIVERY_RULES8'
OPT_IN_ASSESSMENTS = 'ROCKINGEST_READER_DELIVERY_RULES9'
ASSESSMENT_FLAG='pendingSourceAssessments'


def enabled():
    # Retired production ingestion stays retired. Installing the compatible
    # bundle never enables ordinary or marked intake by itself.
    return os.environ.get(OPT_IN)=='1'


def flags_of(payload):
    assembly = payload['assembly']
    root = next((record for record in payload['records'] if record['id']==payload['climbId']),{})
    marks = root.get('unverified',())
    cliff = any(mark.get('field')=='climb' and mark.get('key')=='rockId' for mark in marks)
    public = assembly.get('publication')=='MARKED_PENDING'
    processing=(root.get('fields',{}).get('climb') or {}).get('processing') or []
    line=any(item.get('element')=='line' for item in processing)
    assessment=any(item.get('sourceAssessment') for item in processing)
    return frozenset(flag for value,flag in ((line,'pendingSourceLines'),(cliff,'markedCliffPlacement'),
                                             (public,'markedPublicReview'),(assessment,ASSESSMENT_FLAG)) if value)


def unique_fields(items):
    value = dict(items)
    if len(value)!=len(items):
        raise ValueError(NOT_READY)
    return value


def read(client,origin,headers):
    parts = urlsplit(origin)
    if (parts.scheme not in ('http','https') or not parts.hostname or parts.username or parts.password or
            parts.path not in ('','/') or parts.query or parts.fragment or not headers.get('authorization','').startswith('Bearer ')):
        raise ValueError(NOT_READY)
    try:
        deadline = time.monotonic()+4
        with client.stream('GET',origin.rstrip('/')+PATH,headers=headers,timeout=3.0,follow_redirects=False) as response:
            if response.status_code!=200 or response.headers.get('content-type','').split(';',1)[0].strip()!='application/json':
                raise ValueError(NOT_READY)
            raw = bytearray()
            for block in response.iter_bytes(chunk_size=512):
                raw.extend(block)
                if len(raw)>2048 or time.monotonic()>deadline:
                    raise ValueError(NOT_READY)
        doc = json.loads(raw,object_pairs_hook=unique_fields)
    except (httpx.HTTPError,OSError,ValueError,TypeError) as error:
        raise ValueError(NOT_READY) from error
    if (not isinstance(doc,dict) or doc.get('contract')!=CONTRACT or type(doc.get('rulesVersion')) is not int or
            doc['rulesVersion'] not in (RULES,9) or
            set(doc)!=({'contract','rulesVersion',*FLAGS} if doc['rulesVersion']==RULES else {'contract','rulesVersion',*FLAGS,ASSESSMENT_FLAG}) or
            any(type(doc[key]) is not bool for key in FLAGS|({ASSESSMENT_FLAG} if doc['rulesVersion']==9 else set()))):
        raise ValueError(NOT_READY)
    return frozenset(flag for flag in FLAGS|{ASSESSMENT_FLAG} if doc.get(flag))


@lru_cache(maxsize=1)
def installed_rules():
    from .climb_assembly import AssemblerTimeout, compiler
    try:
        return compiler('deliveryRulesVersion',{})
    except (AssemblerTimeout,OSError,ValueError,RuntimeError):
        return None


def available():
    """One read for a scoped planning pass. A successful send rechecks fresh."""
    if not (enabled() or os.environ.get(OPT_IN_ASSESSMENTS)=='1') or installed_rules() not in (RULES,9):
        return frozenset()
    try:
        origin = os.environ['ROCKDB_APPROVED_DELIVERY_ORIGIN']
        headers = {'authorization':'Bearer '+token('ROCKDB_APPROVED_DELIVERY_TOKEN_FILE')}
        with httpx.Client(timeout=3,follow_redirects=False) as client:
            flags=read(client,origin,headers)
            return flags & ((FLAGS if enabled() else frozenset())|({ASSESSMENT_FLAG} if installed_rules()==9 and os.environ.get(OPT_IN_ASSESSMENTS)=='1' else set()))
    except (KeyError,OSError,ValueError,RuntimeError):
        return frozenset()


def before_send(client,origin,headers,payload):
    declared = flags_of(payload)
    rules=payload['assembly'].get('rulesVersion')
    if not declared and rules not in (RULES,9):
        return
    requires_assessment=ASSESSMENT_FLAG in declared
    if (not declared or rules!=(9 if requires_assessment else RULES) or
            installed_rules() not in (RULES,9) or
            requires_assessment and (installed_rules()!=9 or os.environ.get(OPT_IN_ASSESSMENTS)!='1') or
            bool(declared&FLAGS) and not enabled() or declared-read(client,origin,headers)):
        raise ValueError(NOT_READY)


DOCUMENTARY_PATH='/v1/climbing/climb-delivery-documentary-capability'
DOCUMENTARY_CONTRACT='rocksuite.climb-delivery-documentary-capability.v1'


def documentary_state(client,origin,headers):
    """Explicit, fresh feature negotiation. Legacy owners/invalid replies are
    unknown, not evidence for a retry. Never alter the older strict ABI."""
    parts=urlsplit(origin)
    if (parts.scheme not in ('http','https') or not parts.hostname or parts.username or parts.password or
            parts.path not in ('','/') or parts.query or parts.fragment or not headers.get('authorization','').startswith('Bearer ')):
        return 'unavailable'
    try:
        deadline=time.monotonic()+4
        raw=bytearray()
        with client.stream('GET',origin.rstrip('/')+DOCUMENTARY_PATH,
                           headers={**headers,'cache-control':'no-store'},timeout=3.,follow_redirects=False) as response:
            if response.status_code!=200 or response.headers.get('content-type','').split(';',1)[0].strip()!='application/json':
                return 'unavailable'
            for block in response.iter_bytes(chunk_size=512):
                raw.extend(block)
                if len(raw)>2048 or time.monotonic()>deadline:return 'unavailable'
        doc=json.loads(raw,object_pairs_hook=unique_fields)
        if (not isinstance(doc,dict) or set(doc)!={'contract','documentaryPhotos'} or
                doc['contract']!=DOCUMENTARY_CONTRACT or type(doc['documentaryPhotos']) is not bool):
            return 'unavailable'
        return 'enabled' if doc['documentaryPhotos'] else 'disabled'
    except (httpx.HTTPError,OSError,ValueError,TypeError):
        return 'unavailable'
