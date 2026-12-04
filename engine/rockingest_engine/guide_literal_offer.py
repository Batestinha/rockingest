"""Attest a completed native job without giving the observer a signing key."""
from hashlib import sha256
import hmac
import os
from pathlib import Path
import re
from time import time
from uuid import UUID

from .db import canonical, digest


CONTRACT = 'rockingest.guide-marked-literal.v1'
FIELD = 'pdfDescription'
HOLD = 'native_pdf_entry_reading_unchecked'
SECTION = 'numbered PDF'
RECIPE = 'guide-marked-literal-v1'
NOTE = 'AI-assisted source reading. Independent human review is required.'
STEP = 'guide_marked_literal:'
PATH = '/guide-delivery/v1/offers'
TOKEN = 'x-guide-delivery-token'
STAMP = re.compile(r'[a-f0-9]{64}\Z')
ASCII_ID = re.compile(r'[A-Za-z0-9._:/-]{1,200}\Z')
LOCATION = {'captureItemKey','accountingKey','line','entryLine','endLine','byteSpan'}
NATIVE = {'attemptId','canaryId','provider','model','route','access','nativeResponseSha256','startedAt'}
MAX_BODY = 18_000
OFFER_SECONDS = 86400


def sha(value):
    return isinstance(value,str) and STAMP.fullmatch(value) is not None


def identifier(value):
    try:
        return isinstance(value,str) and str(UUID(value))==value
    except ValueError:
        return False


def text(value,max_length):
    return (isinstance(value,str) and 0<len(value)<=max_length and
            all(ch.isprintable() or ch in '\r\n\t' for ch in value))


def fresh(started,now):
    return type(started) is int and 0<=now-started<=OFFER_SECONDS


def key_file(path):
    with Path(path).open('rb') as stream:
        value=stream.read(80).strip().decode('ascii')
    if not sha(value):
        raise ValueError('guide_marked_signing_key_invalid')
    return bytes.fromhex(value)


def signed(key,payload):
    return {'offer':payload,'signature':hmac.digest(key,canonical(payload),'sha256').hex()}


def unwrap(value,key):
    if not isinstance(value,dict) or set(value)!={'offer','signature'} or not sha(value['signature']):
        raise ValueError('guide_marked_offer_invalid')
    payload=value['offer']
    if not isinstance(payload,dict) or not hmac.compare_digest(signed(key,payload)['signature'],value['signature']):
        raise ValueError('guide_marked_signature_invalid')
    checked=validate(payload)
    return checked,digest(checked)


def validate(value):
    expected={'contract','sourceId','editionId','editionSha256','inventoryId','section','field','holdCode',
              'place','number','page','location','pageSha256','evidenceId','jobKey','native','quote'}
    if (set(value)!=expected or value['contract']!=CONTRACT or value['field']!=FIELD or value['holdCode']!=HOLD or
            value['section']!=SECTION or not all(identifier(value[k]) for k in ('sourceId','editionId','inventoryId'))
            or not all(sha(value[k]) for k in ('editionSha256','pageSha256','evidenceId','jobKey')) or
            not text(value['place'],80) or not text(value['number'],24) or not text(value['quote'],1500) or
            type(value['page']) is not int or not 1<=value['page']<=200):
        raise ValueError('guide_marked_offer_scope_invalid')
    loc=value['location']
    if (not isinstance(loc,dict) or set(loc)!=LOCATION or not all(sha(loc[k]) for k in ('captureItemKey','accountingKey'))
            or not all(type(loc[k]) is int and 1<=loc[k]<=180 for k in ('line','entryLine','endLine'))
            or not loc['entryLine']<loc['line']<=loc['endLine'] or not isinstance(loc['byteSpan'],list)
            or len(loc['byteSpan'])!=2 or not all(type(n) is int and 0<=n<=100_000 for n in loc['byteSpan'])
            or loc['byteSpan'][0]>=loc['byteSpan'][1]):
        raise ValueError('guide_marked_offer_locator_invalid')
    native=value['native']
    if (not isinstance(native,dict) or set(native)!=NATIVE or not identifier(native['attemptId'])
            or not identifier(native['canaryId']) or not sha(native['nativeResponseSha256'])
            or native['provider'] not in ('openai','anthropic','xai') or native['access'] not in ('subscription','api')
            or type(native['startedAt']) is not int or not all(
                isinstance(native[k],str) and ASCII_ID.fullmatch(native[k]) for k in ('route','model'))):
        raise ValueError('guide_marked_native_binding_invalid')
    return value


def from_receipt(case,receipt):
    """Only the broker calls this, after committing its actual audited receipt."""
    path=os.environ.get('GUIDE_MARKED_BROKER_SIGNING_KEY_FILE')
    if not path or (case['kind'],case['field'],case['section'],case.get('holdCode'))!=('held',FIELD,SECTION,HOLD):
        return None
    output=receipt.get('output') or {}
    checks=receipt.get('checks') or {}
    provider=receipt.get('provider') or {}
    if (receipt['status']!='literal_supported' or output.get('decision')!='propose' or
            not fresh(provider.get('startedAt'),int(time())) or not NATIVE<=provider.keys()):
        return None
    location=case.get('sourceLocation',{})
    citations=checks.get('citations',[])
    if len(citations)!=1:
        return None
    cite=citations[0]
    quote=cite.get('quote')
    if (cite.get('check')!='semantic_literal_bound' or cite.get('subject')!='matched' or
            cite.get('representation')!='page-text' or cite.get('readSha256')!=cite.get('sourceSha256') or
            cite.get('itemKey')!=location.get('captureItemKey') or cite.get('byteSpan')!=location.get('byteSpan') or
            not isinstance(quote,str) or not isinstance(output.get('value'),str) or
            output['value'].replace('\r\n','\n')!=quote.replace('\r\n','\n')):
        return None
    payload={**{k:case[k] for k in ('sourceId','editionId','editionSha256','inventoryId','section',
                                    'field','holdCode','place','number','page')},
             'contract':CONTRACT,'location':location,'quote':quote,'pageSha256':cite['sourceSha256'],
             'evidenceId':cite['evidenceId'],'jobKey':receipt['key'],'native':{k:provider[k] for k in NATIVE}}
    return signed(key_file(path),validate(payload))
