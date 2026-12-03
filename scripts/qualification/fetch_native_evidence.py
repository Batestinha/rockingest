"""Collect only the native recordings for the verifier's exact published cuts."""
import base64
import hashlib
import json
import os
import re
import ssl
import tempfile
import time
from urllib.parse import urlsplit
from uuid import UUID

import httpx


NATIVE_PATH = '/v1/providers/rockdb-explorer/climbing-native-evidence'
BATCH_SIZE = 4
MAX_CUTS = 512
MAX_RESPONSE = 32 * 1024**2
MAX_EXPORT = 256 * 1024**2
MAX_RECORDING = 200_000 * 26 + 128
CUT_FIELDS = ('climb', 'revision', 'png', 'background')
ROW_FIELDS = set(CUT_FIELDS) | {'line', 'semanticLayer', 'operation', 'recording', 'layerPixels', 'bytes', 'markup'}
SHA256 = re.compile(r'[a-f0-9]{64}')


def canonical_uuid(value):
    try:
        return isinstance(value, str) and str(UUID(value)) == value
    except ValueError:
        return False


def valid_sha(value):
    return isinstance(value, str) and SHA256.fullmatch(value) is not None


def cut_identity(cut):
    return tuple(cut[field] for field in CUT_FIELDS)


def validate_rows(payload, cuts):
    if (not isinstance(payload, dict) or set(payload) != {'schemaVersion', 'recordings'} or
            type(payload['schemaVersion']) is not int or payload['schemaVersion'] != 1 or
            not isinstance(payload['recordings'], list) or len(payload['recordings']) != len(cuts)):
        raise ValueError('RockDev returned an incomplete or unsupported native evidence batch')
    expected = {cut_identity(cut) for cut in cuts}
    rows = {}
    for row in payload['recordings']:
        if not isinstance(row, dict) or set(row) != ROW_FIELDS or not all(isinstance(row[k], str) for k in CUT_FIELDS):
            raise ValueError('RockDev returned a malformed native recording')
        identity = cut_identity(row)
        if identity not in expected or identity in rows:
            raise ValueError('RockDev returned an unexpected or duplicate native cut')
        markup = row['markup']
        if (any(not canonical_uuid(row[k]) for k in ('line', 'semanticLayer', 'operation')) or
                not valid_sha(row['recording']) or type(row['layerPixels']) is not int or
                not 0 < row['layerPixels'] <= 2**53-1 or
                not isinstance(markup, dict) or not isinstance(markup.get('image'), dict) or
                markup['image'].get('sha256') != row['background'] or
                not isinstance(row['bytes'], str) or len(row['bytes']) > 4*((MAX_RECORDING+2)//3)):
            raise ValueError('RockDev returned unattributable native evidence')
        try:
            raw = base64.b64decode(row['bytes'], validate=True)
        except ValueError as error:
            raise ValueError('RockDev returned invalid native recording bytes') from error
        if not 0 < len(raw) <= MAX_RECORDING or hashlib.sha256(raw).hexdigest() != row['recording']:
            raise ValueError('RockDev native recording checksum mismatch')
        rows[identity] = row
    return [rows[cut_identity(cut)] for cut in cuts]


def request_batch(client, cuts, deadline):
    remaining = deadline-time.monotonic()
    if remaining <= 0:
        raise TimeoutError('Native evidence collection exceeded the observer deadline')
    with client.stream('POST', NATIVE_PATH, json={'publications': cuts}, headers={'accept-encoding': 'identity'},
                       timeout=min(25, remaining)) as response:
        if response.status_code != 200:
            raise ValueError(f'RockDev native evidence request failed with HTTP {response.status_code}')
        if response.headers.get('content-type', '').split(';', 1)[0].strip().lower() != 'application/json':
            raise ValueError('RockDev returned an unexpected native evidence media type')
        if response.headers.get('content-encoding', 'identity').lower() != 'identity':
            raise ValueError('RockDev returned unexpectedly compressed native evidence')
        body = bytearray()
        for chunk in response.iter_bytes(chunk_size=64*1024):
            if time.monotonic() >= deadline:
                raise TimeoutError('Native evidence collection exceeded the observer deadline')
            if len(body)+len(chunk) > MAX_RESPONSE:
                raise ValueError('RockDev native evidence response exceeds its byte limit')
            body.extend(chunk)
    return validate_rows(json.loads(body), cuts)


def collect(client, cuts, destination, deadline):
    if not 0 < len(cuts) <= MAX_CUTS:
        raise ValueError(f'Expected between 1 and {MAX_CUTS} published cuts')
    for cut in cuts:
        if (set(cut) != set(CUT_FIELDS) or not isinstance(cut['climb'], str) or not 0 < len(cut['climb']) <= 200 or
                not canonical_uuid(cut['revision']) or not all(valid_sha(cut[k]) for k in ('png', 'background'))):
            raise ValueError('The photo audit contains an invalid published cut')
    if len({(cut['climb'],cut['revision']) for cut in cuts}) != len(cuts):
        raise ValueError('The photo audit repeats a climb revision')
    if destination.exists():
        raise FileExistsError(destination)
    size = 0
    with tempfile.NamedTemporaryFile(dir=destination.parent, prefix='.native-recordings-') as staged:
        for offset in range(0, len(cuts), BATCH_SIZE):
            for row in request_batch(client, cuts[offset:offset+BATCH_SIZE], deadline):
                line = json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode() + b'\n'
                size += len(line)
                if size > MAX_EXPORT:
                    raise ValueError('RockDev native evidence export exceeds its byte limit')
                staged.write(line)
        staged.flush()
        os.fsync(staged.fileno())
        os.link(staged.name, destination)


def fetch_native_evidence(origin, token, ca, cuts, destination, deadline):
    peer = urlsplit(origin)
    if (peer.scheme != 'https' or not peer.hostname or peer.path.rstrip('/') not in ('', '/api') or
            peer.username or peer.password or peer.query or peer.fragment):
        raise ValueError('RockDev native evidence requires an HTTPS service origin')
    with httpx.Client(base_url=origin.rstrip('/'), verify=ssl.create_default_context(cafile=ca),
                      headers={'authorization': 'Bearer '+token.read_text().strip()},
                      follow_redirects=False, trust_env=False) as client:
        collect(client, cuts, destination, deadline)
