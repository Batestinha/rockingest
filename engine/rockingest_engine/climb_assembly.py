"""Rockingest owns Raw Facts -> RockSuite Language, including the outbox gate.

The Node bundle uses the pinned shared validator and producer-owned interpretation
code. Raw Facts and their approvals stay internal; only assembled records leave.
"""
import threading
import uuid
import copy
import json
import logging
from collections import OrderedDict
from copy import deepcopy
from dataclasses import dataclass, field
import os
import subprocess
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
from dbos import DBOS
from psycopg.types.json import Jsonb

from .db import connect, enqueue, stable_id, audit
from .fact_revisions import wire_digest
from . import assembly_session
from .assembly_session import session as compiler_session
from .delivery import checked_json, token, owner_deliveries_paused, owner_pacing_wait, source_copy, retry_delay

CONTRACT = 'rocksuite.source-contribution.v2'
# v5: only climbs whose Rockingest work is all done are delivered (user, 2026-11-18).
RECIPE = 'rocksuite-climb-assembly-v5-complete-only'
BUNDLE = Path(__file__).with_name('assembly') / 'assembler.mjs'


def send_contribution(client, origin, headers, payload, payload_sha256):
    import base64
    import hashlib
    import json
    from .reader_delivery_capabilities import before_send
    before_send(client,origin,headers,payload)
    width = 256 * 1024
    data = json.dumps(payload, ensure_ascii=False, separators=(',', ':'), sort_keys=True, allow_nan=False).encode()
    maps = sum(m['kind']=='SOURCE_MAP' for r in payload['records'] for m in r['fields']['media'])
    if len(data)<=width and maps<=24:
        return client.post(origin+'/v1/climbing/climb-deliveries', headers=headers, json=payload)
    binding = {'idempotencyKey':str(payload['idempotencyKey']),'payloadSha256':payload_sha256,
               'wireSha256':hashlib.sha256(data).hexdigest(),'pageCount':(len(data)+width-1)//width}
    for index, start in enumerate(range(0,len(data),width)):
        part = data[start:start+width]
        sha = hashlib.sha256(part).hexdigest()
        receipt = checked_json(client.post(origin+'/v1/climbing/climb-delivery-pages',headers=headers,
            json={**binding,'contract':'rocksuite.delivery-page.v1','index':index,'sha256':sha,
                  'data':base64.b64encode(part).decode()}))
        if receipt!={'index':index,'sha256':sha}: raise ValueError('climb_delivery_page_receipt')
    return client.post(origin+'/v1/climbing/climb-delivery-commit',headers=headers,
                       json={**binding,'contract':'rocksuite.delivery-commit.v1'})


class EvidenceChanged(ValueError):
    """Keep the recovery code stable while identifying the failed proof gate."""
    def __init__(self,check):
        super().__init__('climb_evidence_changed')
        self.check=check


UNVERIFIED_DISABLED = 'unverified_readings_disabled'


def refusal_code(refusal):
    code = refusal.get('error') if isinstance(refusal, dict) else None
    if code == 'climb_rules_refused':
        from .owner_delivery_refusal import rule_detail
        detail=rule_detail(refusal)
        return detail.get('reason',code)
    return code


def terminal_refusal(status, refusal):
    """An owner answer that the same envelope would always get: any 422 naming its error (its rules refused this
    content: climb_rules_refused, climb_rock_kind_mismatch from owner r260, ...), or its approach ledger's 409.
    Retrying it is a loop of identical failures; it is held instead, until the climb's inputs change."""
    error = refusal_code(refusal)
    return bool(error) and error != UNVERIFIED_DISABLED and (status == 422 or status == 409 and error == 'approach_valhalla_verification_required')


def owner_refusal(db, delivery_id):
    """The owner's own error code for a refused delivery, from its superseded audit, or None."""
    row = db.execute('''SELECT details->>'detail' detail FROM audit WHERE resource_id=%s
        AND action='rocksuite.climb_delivery.superseded' ORDER BY created_at DESC LIMIT 1''', (delivery_id,)).fetchone()
    try:
        error = refusal_code(json.loads(row['detail'])) if row and row['detail'] else None
    except (ValueError, AttributeError):
        return None
    return str(error)[:120] if error else None


class CompilerFailure(ValueError):
    """The Node assembler refused the input or crashed.

    str() stays the stable code that callers compare. `detail` keeps the
    assembler's own explanation: without it 193 Cabo da Roca climbs showed only
    `climb_assembly_failed` and nobody could tell why (2026-11-18)."""
    def __init__(self, code, detail):
        super().__init__(code)
        self.detail = detail


class AssemblerTimeout(Exception):
    """The local assembler process did not finish its operation in time."""
    code = 'climb_assembler_timeout'

    def __init__(self, operation, timeout_seconds):
        super().__init__(self.code)
        self.operation = operation
        self.timeout_seconds = timeout_seconds

    def evidence(self, phase):
        return {'phase':phase,'type':type(self.__cause__).__name__,'code':self.code,'reason':str(self),
                'operation':self.operation,'timeoutSeconds':self.timeout_seconds}


DETAIL_BYTES = 2048
ASSEMBLER_TIMEOUT_SECONDS = 90


def failure_detail(stderr, returncode):
    text = (stderr or b'').decode('utf-8', 'replace').strip()
    if len(text) > DETAIL_BYTES:
        # Node prints the thrown message first and the stack after it.
        text = text[:DETAIL_BYTES // 2] + '\n…\n' + text[-DETAIL_BYTES // 2:]
    return text or ('exit %s' % returncode if returncode else 'assembler output exceeded its bound')


def compiler(operation, value, raw=None):
    """Run one assembler operation. `raw` maps input keys to values that are already JSON bytes (an owner
    proof of up to 48 MB): spliced in unparsed, they never become Python objects in the resident engine,
    where parsing them grew the process by hundreds of MiB per routing unit (OOM-killed 2026-11-19)."""
    encoded = json.dumps({'operation': operation, 'input': value}, default=str,ensure_ascii=False,separators=(',',':')).encode()
    if raw:
        head = encoded[:-2]  # without the closing braces of `input` and of the envelope
        encoded = head + (b'' if head.endswith(b'{') else b',') + b','.join(
            json.dumps(key).encode() + b':' + bytes(body) for key, body in raw.items()) + b'}}'
    if len(encoded) > 64 * 1024 * 1024:
        raise ValueError('climb_assembly_input_bound')
    command=['node','--max-old-space-size=512',str(BUNDLE)]
    code='invalid_rocksuite_climb' if operation == 'validate' else 'climb_assembly_failed'
    started=time.monotonic()
    try:
        try:
            framed=assembly_session.run(operation,command,encoded,ASSEMBLER_TIMEOUT_SECONDS)
        except assembly_session.SessionFailed as error:
            raise CompilerFailure(code,failure_detail(error.stderr,error.returncode)) from error
        except ValueError as error:
            raise CompilerFailure(code,str(error)) from error
        if framed is not None:
            try:
                return json.loads(framed)
            except ValueError as error:
                assembly_session.invalidate()
                raise CompilerFailure(code,'assembler output is not JSON') from error
        remaining=ASSEMBLER_TIMEOUT_SECONDS-(time.monotonic()-started)
        if remaining<=0:
            raise subprocess.TimeoutExpired(command,ASSEMBLER_TIMEOUT_SECONDS)
        result = subprocess.run(command, input=encoded, capture_output=True,
                                timeout=remaining, check=False)
    except subprocess.TimeoutExpired as error:
        raise AssemblerTimeout(operation,ASSEMBLER_TIMEOUT_SECONDS) from error
    if result.returncode or len(result.stdout) > 64 * 1024 * 1024:
        raise CompilerFailure(code,failure_detail(result.stderr, result.returncode))
    return json.loads(result.stdout)


def source_rebuild_held(db, source_id):
    return bool(db.execute('SELECT 1 FROM climb_source_rebuilds WHERE source_id=%s AND released_at IS NULL', (source_id,)).fetchone())


def request(db, version_id, *, unit_id=None, subjects=None, asset_id=None, climb_id=None):
    from .source_attachments import version_is_attachment
    if version_is_attachment(db, version_id):
        return  # An attachment never assembles climbs of its own (source_attachments).
    from . import facility_reading
    if facility_reading.enabled(db, version_id):
        # A facility source has no climbs: its readings and retirement feed the facility assembly instead.
        facility_reading.changed(db, version_id)
        return
    from .climb_work import enabled, changed
    if enabled(db, version_id):
        changed(db, version_id, unit_id=unit_id, subjects=subjects,asset_id=asset_id,climb_id=climb_id)
    db.execute('''INSERT INTO climb_assembly_requests(version_id,generation) VALUES(%s,1)
        ON CONFLICT(version_id) DO UPDATE SET generation=climb_assembly_requests.generation+1''', (version_id,))


# A climb's readers (approved_rows, climb_proposals.proposed_rows) find its facts from its subjects' bindings, not from
# every fact of the source: context() reads one ancestry level at a time (~5 reads per climb), and each read scanned
# all ~60.5k facts of Cabo da Roca, then filtered them by binding (a text comparison its index cannot serve). Proven
# identical on live data, every context batch of 24 climbs of three guides, rows in full (2026-11-20). On Cabo:
# approved 13.3 s -> 5.2 s, its ids 12.1 -> 3.7 s, proposed 10.2 -> 1.3 s. The approved read keeps removed facts;
# facts_subject_current (migration 065) serves it, and without that index this scope was 3.7x slower.
# Two statement texts, not "%s IS NULL OR ...": a statement psycopg has prepared runs a generic plan that cannot drop
# the unused branch.
SUBJECT_SCOPE = {
    None: "AND %s::text[] IS NULL AND %s::uuid[] IS NULL",
    'subjects': """AND %s::text[] IS NOT NULL AND f.subject_key IN (SELECT b.entity_key FROM source_entity_bindings b
             WHERE b.source_subject_id=ANY(%s::uuid[]))""",
}


def subject_scope(subjects):
    """The scope clause and its subject ids for SUBJECT_SCOPE: every fact (None), or the facts bound to these subjects.

    Only canonical ids are kept: the text comparison it replaces matched a binding only when a subject was its exact
    lowercase text, so other strings (never a binding) still match nothing."""
    if subjects is None:
        return SUBJECT_SCOPE[None], None
    import uuid
    ids = []
    for subject in subjects:
        try:
            canonical = str(uuid.UUID(str(subject)))
        except ValueError:
            continue
        if canonical == str(subject):
            ids.append(canonical)
    return SUBJECT_SCOPE['subjects'], ids


_APPROVED_SQL = '''WITH scoped_facts AS MATERIALIZED (
         SELECT f.id,f.subject_key,f.page_id FROM facts f WHERE f.version_id=%s AND NOT f.superseded
         {scope}
         AND {active}
         AND NOT {bolt_held}
        ), revisions AS MATERIALIZED (
         SELECT r.id revision_id,r.fact_id,r.sha256,r.created_at,r.observation_id,r.revision,
                f.subject_key,f.page_id
         FROM scoped_facts f JOIN LATERAL (
          SELECT r.id,r.fact_id,r.sha256,r.created_at,r.observation_id,r.revision
          FROM source_fact_revisions r WHERE r.fact_id=f.id
          AND (%s::text[] IS NULL OR r.payload->>'sourceSubjectId'=ANY(%s::text[])) OFFSET 0
         ) r ON true
        ), approvals AS MATERIALIZED (
         SELECT d.fact_id,d.fact_sha256,d.created_at decision_created_at,d.id decision_id,
                d.actor_id,d.evidence_sha256,d.request_id
         FROM scoped_facts f JOIN LATERAL (
          SELECT d.fact_id,d.fact_sha256,d.created_at,d.id,d.actor_id,d.evidence_sha256,d.request_id
          FROM decisions d WHERE d.fact_id=f.id AND d.decision='approved' AND NOT {lapsed}
          OFFSET 0
         ) d ON true
        ), reviewed AS MATERIALIZED (
         SELECT r.*,d.decision_created_at,d.decision_id,d.actor_id,d.evidence_sha256,d.request_id
         FROM revisions r JOIN approvals d ON d.fact_id=r.fact_id AND d.fact_sha256=r.sha256
        ), requests AS MATERIALIZED (
         SELECT q.id,q.authorization_id,q.payload_sha256,q.input ? 'system' automatic
         FROM (SELECT DISTINCT request_id FROM reviewed) r JOIN decision_requests q ON q.id=r.request_id
         WHERE q.state='committed'
         AND NOT EXISTS(SELECT 1 FROM deliveries old WHERE old.id=q.id AND old.state='revoked')
        ), accepted AS MATERIALIZED (
         SELECT DISTINCT ON(r.observation_id) r.revision_id,r.created_at,r.decision_id,r.actor_id,
         r.evidence_sha256,r.request_id,q.authorization_id,q.payload_sha256,q.automatic,r.subject_key,r.page_id
         FROM reviewed r JOIN requests q ON q.id=r.request_id
         ORDER BY r.observation_id,r.revision DESC,r.decision_created_at DESC LIMIT 100001
        )
        SELECT jsonb_set(jsonb_set(r.payload,'{{citation,sourceText}}','""'::jsonb),'{{citation,locator}}','{{}}'::jsonb) payload,a.*
        FROM accepted a JOIN LATERAL (
         SELECT r.payload FROM source_fact_revisions r WHERE r.id=a.revision_id OFFSET 0
        ) r ON true'''


def bolt_held_sql(alias='f'):
    from .bolt_cells import held_sql
    return held_sql(alias)


def approved_rows(db, version_id, subjects=None, *, revision_ids=False):
    """Current reviewed observations, including honest system decisions.

    An approval by a reviewer whose authority ended is history, not a current approval.
    With revision_ids, only the selected revisions' ids: the same selection without reading
    or decoding any payload. A completion's re-check under the version lock compares ids
    only; reading every payload there held Cabo's lock 20-40 s (2026-11-19)."""
    from .current_publications import active_sql
    from .retired_reviewers import lapsed
    rows=[];size=0
    scope, ids = subject_scope(subjects)
    if revision_ids:
        return [{'revision_id': r['revision_id']} for r in db.execute(
            _APPROVED_SQL.format(active=active_sql(), lapsed=lapsed('d'), scope=scope, bolt_held=bolt_held_sql('f')).split('        SELECT jsonb_set(')[0]
            + '        SELECT a.revision_id FROM accepted a', (version_id,subjects,ids,subjects,subjects)).fetchall()]
    with db.cursor(name='rocksuite_reviewed_input') as cursor:
        # Read indexed decisions within this source before loading payloads.
        # A batch approval can cover thousands of facts: decode its authorization
        # once, then fetch only the winning observation revisions. Sorting full
        # payloads or decoding the same batch input per fact stalls delivery.
        # Materialize the two source-scoped histories separately. A lateral
        # join per fact compares every revision with every approval when the
        # fact has a long history; joining both keys across the bounded sets
        # lets PostgreSQL hash them instead of repeating that cross product.
        # Keep payload filtering inside each indexed fact read: a narrow climb
        # must not decode the revision payloads of every unrelated source.
        cursor.execute(_APPROVED_SQL.format(active=active_sql(), lapsed=lapsed('d'), scope=scope, bolt_held=bolt_held_sql('f')), (version_id,subjects,ids,subjects,subjects))
        while batch:=cursor.fetchmany(128):
            # Includes approval metadata retained in Python, not just the Raw
            # Facts sent to the compiler, whose own 64 MiB input gate still applies.
            size+=sum(len(json.dumps(row,default=str,ensure_ascii=False,separators=(',',':')).encode()) for row in batch)
            if size>64*1024*1024:raise ValueError('climb_fact_byte_bound')
            rows.extend(batch)
    if len(rows) > 100000:
        raise ValueError('climb_fact_bound')
    return sorted(rows,key=lambda r:(r['created_at'],str(r['revision_id'])))


def processing_gate(db, version_id, subjects, *, approval_optional=False):
    from .climb_readiness import settled_subjects
    return set(subjects)<=settled_subjects(db,version_id,subjects,approval_optional=approval_optional)


def processing_holds(db, version_id, subjects, *, approval_optional=False):
    """The blockers of a candidate's unsettled dependencies, [] when all are settled.

    A dependency only a settled reading withholds (its identity or structure was rejected) will not settle by more
    automatic work: it says identity_unresolved:<subject>, visibly, never required_processing_pending; one a held
    review loop holds says source_review_held:<root>."""
    from .climb_readiness import settled_subjects
    why={}
    unsettled=set(subjects)-settled_subjects(db,version_id,subjects,approval_optional=approval_optional,why=why)
    if not unsettled:return []
    codes=set()
    for subject in unsettled:
        reasons=why.get(subject) or {'unknown'}
        visible={'identity_unresolved:'+subject} if 'withheld' in reasons else set()
        visible|={'source_review_held:'+r[5:] for r in reasons if r.startswith('held:')}
        codes|=visible
        # Unfinished work still says so; an unapproved fact beside a visible hold does not hide it (sidecar-f2).
        if not visible or reasons&{'open','projection','discovery','capture','unknown'}:
            codes.add('required_processing_pending')
    return sorted(codes)


def settlement_subjects(candidate):
    """Dependencies whose own source review must be settled before delivery.

    Readings the verified guide outline assigned to a place contribute only
    their reviewed facts: the outline answered their identity question. A climb
    reading the verified sector inventory matched is settled by that inventory."""
    exempt = set(candidate.get('outlineSubjects') or []) | set(candidate.get('inventorySubjects') or [])
    return [d for d in candidate['dependencies'] if d not in exempt]


def inventory_current(db, version_id, candidate):
    """Every sector inventory decision and rock placement a candidate relied on still holds."""
    from .climb_inventory import adopted, decision, current_placement
    for subject, proof in (candidate.get('climbInventory') or {}).items():
        row = adopted(db, version_id, proof['sector'])
        if proof.get('rock'):
            rocks = (row['structure'].get('rocks') or {}) if row else {}
            if rocks.get('verificationId') != proof['verificationId'] or subject not in (rocks.get('rocks') or {}):
                return False
            continue
        if not row or decision(row['structure'], subject) != ('settled', proof['verificationId']):
            return False
    placed = candidate.get('rockPlacement')
    if placed:
        row = adopted(db, version_id, placed['sector'])
        if not row or current_placement(row, placed['climb']) != (placed['rockId'], placed['verificationId']):
            return False
    return True


def bound_rows(db, version_id, candidate):
    """Current reviewed rows of a candidate's dependencies, selected as its assembly used them."""
    from .climb_work import outline_rows
    outlined = set(candidate.get('outlineSubjects') or [])
    return [*approved_rows(db, version_id, [d for d in candidate['dependencies'] if d not in outlined]),
            *outline_rows(db, version_id, outlined, candidate.get('outlineEvidence') or {}, candidate.get('outlineAccess') or {})]


class OwnerUnavailable(RuntimeError):
    """The owner's assembly snapshot could not be read for a passing reason: its API restarting, overloaded or slow."""


# The owner's API restarts for its own releases (2026-11-22 05:55:27Z, ~7 s): two climb completions fetching the
# snapshot then failed as RuntimeError and their workflows ended in ERROR. A connection failure, a timeout or a
# gateway/overload status is retried after SNAPSHOT_RETRY_WAITS; a refusal of another kind (unauthorized, unknown
# source, an oversized body) is not passing and fails at once, as before.
OWNER_TRANSIENT_STATUS = frozenset({429, 502, 503, 504})
SNAPSHOT_RETRY_WAITS = (2, 5, 10)
# The owner API answers 500 while the climbing service behind it is recreated (r2110, 2026-11-22 08:40:15: "fetch failed:
# getaddrinfo ENOTFOUND rockexplorer-climbing", "terminated: other side closed", climbing_unavailable): one completion's
# workflow ended in ERROR. A 500 naming such an upstream failure is passing; any other 500 still fails at once.
UPSTREAM_PASSING = ('climbing_unavailable', 'fetch failed', 'other side closed', 'terminated', 'ECONNREFUSED', 'ECONNRESET',
                    'ENOTFOUND', 'EAI_AGAIN', 'socket hang up')


def passing_upstream(response):
    """Whether an owner 500 says only that the service behind it was unreachable for a moment."""
    if response.status_code != 500 or len(response.content) > 65536:
        return False
    text = response.text or ''
    return any(marker in text for marker in UPSTREAM_PASSING)


def _snapshot_response(source_id, *, etag=None, sleep=time.sleep):
    url = os.environ['ROCKDB_APPROVED_DELIVERY_ORIGIN'] + '/v1/climbing/sources/' + source_id + '/assembly-snapshot'
    passing = None
    for wait in (0, *SNAPSHOT_RETRY_WAITS):
        if wait:
            sleep(wait)
        try:
            with httpx.Client(timeout=30, follow_redirects=False) as client:
                headers = {'authorization': 'Bearer ' + token('ROCKDB_APPROVED_DELIVERY_TOKEN_FILE')}
                if etag:
                    headers['if-none-match'] = etag
                response = client.get(url, headers=headers)
        except httpx.TransportError as error:
            passing = type(error).__name__
            continue
        if response.status_code in OWNER_TRANSIENT_STATUS or passing_upstream(response):
            passing = 'http_' + str(response.status_code)
            continue
        if response.status_code == 304 and etag and response.headers.get('etag', etag) == etag:
            return response
        if not response.is_success or len(response.content) > 32 * 1024 * 1024:
            error = RuntimeError('climb_identity_unavailable')
            error.detail = 'http_' + str(response.status_code)
            raise error
        return response
    error = OwnerUnavailable('owner_snapshot_unavailable')
    error.detail = passing
    raise error


def _snapshot_text(source_id, *, sleep=time.sleep):
    return _snapshot_response(source_id, sleep=sleep).text


def _checked_snapshot(source_id, body):
    if body.get('sourceId') != source_id:
        raise RuntimeError('climb_identity_mismatch')
    return body


def _snapshot_body(source_id, text):
    return _checked_snapshot(source_id, json.loads(text))


def snapshot(source_id):
    return _snapshot_body(source_id, _snapshot_text(source_id))


def changed_snapshot(source_id, etag=None):
    response = _snapshot_response(source_id, etag=etag)
    if response.status_code == 304:
        return etag, None
    return response.headers.get('etag'), _snapshot_body(source_id, response.text)


# The owner's assembly snapshot is fetched for every climb completion (~4.2 s at the owner for
# Cabo); at ~345 completions an hour it kept the owner API at ~1.1 cores (2026-11-19). A
# completion now shares it for SNAPSHOT_TTL_SECONDS while nothing Rockingest delivered,
# withdrew or had refused for that source changed (the outbox marker). Delivery, seal and
# withdrawal still read it fresh, and the owner re-verifies every delivery, so a stale
# snapshot can at worst cost a refusal, which changes the marker.
SNAPSHOT_TTL_SECONDS = 60
# Keep two Cabo-sized snapshots (13.3 MB each) or several small
# book parts hot. The byte budget bounds input retained alongside parsed views.
SNAPSHOT_CACHE_BYTES = 32 * 1024 * 1024
SNAPSHOT_CACHE_SOURCES = 8
_SNAPSHOTS = OrderedDict()
_SNAPSHOT_LOCK = threading.Lock()


@dataclass(slots=True)
class _SnapshotEntry:
    stamp: float
    marker: tuple
    raw: bytes
    view: dict | None = None
    view_lock: threading.Lock = field(default_factory=threading.Lock)


def outbox_marker(db, source_id):
    row = db.execute('''SELECT count(*) n,max(created_at) created,max(delivered_at) delivered,coalesce(sum(attempt),0) attempts,
        count(*) FILTER (WHERE state='superseded') superseded FROM climb_outbox WHERE source_id=%s''', (source_id,)).fetchone()
    return (row['n'], str(row['created']), str(row['delivered']), int(row['attempts']), row['superseded'])


def _expired_snapshots(now):
    return [_SNAPSHOTS.pop(source) for source, entry in tuple(_SNAPSHOTS.items())
            if now - entry.stamp >= SNAPSHOT_TTL_SECONDS]


def expire_snapshot_cache(*, clock=time.monotonic):
    with _SNAPSHOT_LOCK:
        retired = _expired_snapshots(clock())
    # Release large parsed graphs outside the lock.
    retired.clear()


def _cached_snapshot_entry(source_id, db, clock, parse, *, readonly=False):
    if db is None:
        with connect() as fresh:
            marker = outbox_marker(fresh, source_id)
    else:
        marker = outbox_marker(db, source_id)
    with _SNAPSHOT_LOCK:
        expired = _expired_snapshots(clock())
        previous = _SNAPSHOTS.get(source_id)
        hit = previous is not None and previous.marker == marker
        if hit:
            _SNAPSHOTS.move_to_end(source_id)
    expired.clear()
    if hit:
        return previous, None

    # Use the exact JSON for the compiler; no parse/re-encode round trip.
    # Fetching and validating it never hold the cache or entry locks.
    raw = _snapshot_text(source_id).encode('utf-8')
    body = parse(source_id, raw)
    entry = _SnapshotEntry(clock(), marker, raw, body if readonly else None)
    retired = []
    with _SNAPSHOT_LOCK:
        # A different reader may already have replaced our observed entry.
        # Return this capture to its caller, but never overwrite that newer slot.
        if _SNAPSHOTS.get(source_id) is previous:
            if previous is not None:
                retired.append(_SNAPSHOTS.pop(source_id))
            if len(raw) <= SNAPSHOT_CACHE_BYTES:
                _SNAPSHOTS[source_id] = entry
                while (len(_SNAPSHOTS) > SNAPSHOT_CACHE_SOURCES
                       or sum(len(item.raw) for item in _SNAPSHOTS.values()) > SNAPSHOT_CACHE_BYTES):
                    retired.append(_SNAPSHOTS.popitem(last=False)[1])
    return entry, body


def cached_snapshot(source_id, *, db=None, clock=time.monotonic):
    """A mutable copy of this source's briefly shared snapshot."""
    return cached_snapshot_raw(source_id, db=db, clock=clock)[0]


def cached_snapshot_raw(source_id, *, db=None, clock=time.monotonic):
    """A caller-owned mutable parse and the corresponding original JSON bytes."""
    entry, body = _cached_snapshot_entry(source_id, db, clock, _snapshot_body)
    return (body if body is not None else _snapshot_body(source_id, entry.raw)), entry.raw


def _frozen_snapshot(source_id, raw):
    from .snapshot_view import frozen
    return _checked_snapshot(source_id, frozen(raw))


def completion_snapshot(source_id, *, db=None, clock=time.monotonic):
    """One immutable parse and byte buffer per cached capture."""
    entry, _ = _cached_snapshot_entry(source_id, db, clock, _frozen_snapshot, readonly=True)
    # A mutable reader may have filled only the raw slot. This parse belongs
    # to the captured object even if it has been replaced or evicted meanwhile.
    if entry.view is None:
        with entry.view_lock:
            if entry.view is None:
                entry.view = _frozen_snapshot(source_id, entry.raw)
    return entry.view, entry.raw


BOOK_CONTAINER_KINDS = ('REGION', 'AREA', 'SECTOR')


def _holds(state, source_id):
    """Whether the owner shows this record as one the given source contributes to (live)."""
    record = state.get('record') or {}
    if any(s.get('sourceId') == source_id for s in record.get('sources') or []):
        return True
    return any(not c.get('withdrawn') and (':' + source_id + ':') in str(c.get('key') or '') for c in state.get('contributions') or [])


def book_records(source_id, *, db=None):
    """The live containers the OTHER parts of this source's declared book hold at the owner, as the assembler's
    bookRecords (sidecar-e7, 2026-11-21: a part's region and shared areas are the record any part of its book already
    holds). Empty for a source in no book. Each part's snapshot is the completion's shared one (cached_snapshot)."""
    query = """SELECT DISTINCT p2.source_id FROM source_guide_parts p JOIN source_guide_parts p2 ON p2.guide_id=p.guide_id
        AND p2.source_id<>p.source_id JOIN sources s ON s.id=p2.source_id AND s.retired_at IS NULL WHERE p.source_id=%s"""
    if db is None:
        with connect() as fresh:
            parts = [str(r['source_id']) for r in fresh.execute(query, (source_id,)).fetchall()]
    else:
        parts = [str(r['source_id']) for r in db.execute(query, (source_id,)).fetchall()]
    found = {}
    for part in sorted(parts):
        for state in cached_snapshot(part, db=db).get('records') or []:
            record = state.get('record') or {}
            if record.get('kind') in BOOK_CONTAINER_KINDS and record.get('stage') != 'ARCHIVED' and _holds(state, part):
                found.setdefault(record['id'], {'id': record['id'], 'kind': record['kind'], 'name': record.get('name'),
                                                'parentId': record.get('parentId'), 'stage': record.get('stage')})
    return [found[k] for k in sorted(found)]


UNCHANGED = 'rocksuite.climb_delivery.unchanged'


def released_context(head, records):
    """Exactly the context records the climb's last head carried that this delivery no longer does (the owner refuses any
    other set, 409 climb_context_withdrawal_required). A walk 19h stops delivering leaves this way; the owner withdraws this
    source's contribution and archives the record once no other head of the source carries it."""
    return sorted(set(head['context_ids'] if head else []) - {r['id'] for r in records})


def owner_holds(checked, head, last, release, retire, added=()):
    """Whether the owner already holds exactly what this assembly would send for its climb, so a delivery would change
    nothing there (sidecar-e7, 2026-11-20: a lapsed approval reconfirmed with the same value, a context refresh): every
    record's content is what was last sent and the owner accepted that very revision; no record is new or a reference;
    none is released or retired; and the owner's head is this source's latest complete UPSERT. Provenance alone (which
    approvals, assessments) is not a change to the owner. A removed value changes a record's content, and a record no
    longer sent is released: both go out by the ordinary rules. A record the owner holds from a sibling climb but this
    climb's head does not list is new to this climb (added): delivered. checked: [(prior, revision, content sha256,
    reference)]."""
    if not checked or release or retire or added or not head or head.get('operation') != 'UPSERT' or not last:
        return False
    if not (last.get('receipt') or {}).get('complete') or str(last.get('revision_id')) != str(head.get('revision_id')):
        return False
    return all(not reference and prior and prior['content_sha256'] == hashed and prior.get('accepted_revision') == revision
               for prior, revision, hashed, reference in checked)


def unresolved_context_identity(candidate, owner, source_id):
    """context_identity_unresolved:<record> for each record of this climb whose sources name a subject of this source
    the owner already holds under another record of the same kind.

    Serra da Freita, 2026-11-21: an outline written after delivery adopted the delivered sector, area and region as
    earlier readings of new places; the next assembly gave all three new ids, and only a colliding parking alias kept
    a second set of containers from the owner. The assembler now keeps such a place on its delivered record; this
    holds the climb, with its reason, wherever it still could not (two records for one place, another kind)."""
    aliases = dict(owner.get('aliases') or [])
    kinds = {s['record']['id']: s['record'].get('kind') for s in owner.get('records') or []}
    archived = {s['record']['id'] for s in owner.get('records') or [] if s['record'].get('stage') == 'ARCHIVED'}
    source_id = str(source_id)
    found = set()
    for record in candidate.get('records') or []:
        if 'referenceRevision' in record:
            continue
        fields = record.get('fields') or {}
        for stated in fields.get('sources') or []:
            subject = stated.get('subjectId')
            if not subject or str(stated.get('sourceId') or source_id) != source_id:
                continue
            held = aliases.get(f'climbing_ingest:{source_id}:{subject}') or aliases.get(f'{source_id}:{subject}')
            if held and held != record['id'] and kinds.get(held) and family(kinds.get(held)) == family(fields.get('kind')):
                if held in archived and record['id'] in kinds:
                    # Sent to a record the owner holds, an archived other holder is neither revived nor duplicated:
                    # a live record beside its archived twin (a merge's to settle; Cabo, 2026-11-21: region d145ff1b
                    # still owned ten legacy aliases of the live 95d03fd8), or our own archived record revived where
                    # nothing live holds the reading (a2: Rockingest's 11-19 withdrawal wave archived Ultramar, Biscaia
                    # and nine more with their climbs; no live namesake). A live other holder, or a new record of
                    # ours, still waits.
                    continue
                found.add('context_identity_unresolved:' + record['id'])
    return sorted(found)


def reparented_existing(candidate, owner):
    """context_parent_changed:<record>:<old>-><new> for each record the owner holds live that this candidate would put
    under a container the owner does not hold (Peninha, 2026-11-21: the live AREA "Peninha" d6923aee, under the
    region "Serra de Sintra" 48a640f1, would have moved under a new region "Peninha"; the climbs were never
    delivered, so changed_chain could not see it). A move between records the owner holds is the owner's to judge;
    leaving a generated placeholder, or having no parent before, is not a move."""
    owned = {s['record']['id']: s['record'] for s in owner.get('records') or []}
    # Our own generated placeholder ("Unlocated · sector"): a record of this source's snapshot that no reading names (no
    # climbing_ingest alias). Leaving it for the guide's own container is an improvement, as in changed_chain. A
    # parent outside this source's records (one it references, like a region another source or the book read) is a
    # real container: leaving it is a move.
    read = {record_id for alias, record_id in owner.get('aliases') or [] if alias.startswith('climbing_ingest:')}
    placeholder = lambda record_id: record_id in owned and record_id not in read
    found = []
    for record in candidate.get('records') or []:
        held = owned.get(record['id'])
        if 'referenceRevision' in record or not held or held.get('stage') == 'ARCHIVED':
            continue
        new, old = (record.get('fields') or {}).get('parentId'), held.get('parentId')
        if new and new != old and new not in owned and not placeholder(old):
            found.append(f"context_parent_changed:{record['id']}:{old or '-'}->{new}")
    return sorted(found)


# One person's decision per parent change the guard holds (sidecar-e7, 2026-11-21: Purgatório's group "10.5 Prison,
# Fortaleza & Terraço" becomes an area beside Tapada under the user's 11-08 four-level rule, pp. 438-439; FHM's boulders
# move to the zone sector "Grande Canhão", p400). The owner cannot judge such a move: it has no page evidence.
MOVE_DECIDED = 'climbs.parent_move_decided'
MOVE_CHAIN_LIMIT = 8


def move_digest(candidate, record_id, new_parent):
    """The identity of one parent change as this candidate states it: the moved record and the candidate's chain of
    parents above it (id, kind, name, parent), to the top. A re-read that renames, re-levels or re-parents any of them
    gives another digest, so a decision taken on one reading lapses with the next. The records' other fields (access,
    position, media) take no part: other guards judge those."""
    records = {r['id']: r for r in candidate.get('records') or []}

    def identity(place):
        record = records.get(place)
        fields = (record or {}).get('fields') or {}
        if not fields:
            # Not in this candidate, or a record it only references by revision: its id is all the move states.
            return {'id': place, 'reference': True}
        return {'id': place, 'kind': fields.get('kind'), 'name': fields.get('name'), 'parentId': fields.get('parentId')}
    chain, seen, place = [identity(record_id)], {record_id}, new_parent
    while place and place not in seen and len(chain) < MOVE_CHAIN_LIMIT:
        seen.add(place)
        chain.append(identity(place))
        place = chain[-1].get('parentId')
    return wire_digest(chain)


def _uuid(value):
    try:
        return str(uuid.UUID(str(value)))
    except ValueError:
        return None


def approved_moves(db, holds, candidate):
    """The context_parent_changed holds a person's recorded decision approves for exactly this candidate.

    Each decision is one audit row (MOVE_DECIDED, resource = the moved record) naming the owner parent it leaves, the
    candidate parent it enters and the move_digest it was taken on. The latest decision on a (record, from, to) wins,
    and it approves only while its digest is this candidate's: a re-read that changes the move lapses it. A decision
    never edits a candidate; an unapproved move still holds the climb."""
    approved = []
    for hold in holds:
        if not hold.startswith('context_parent_changed:'):
            continue
        _, record, change = hold.split(':', 2)
        old, new = change.split('->', 1)
        resource = _uuid(record)
        if not resource:
            continue
        row = db.execute('''SELECT details FROM audit WHERE resource_id=%s AND action=%s AND details->>'from'=%s
            AND details->>'to'=%s ORDER BY created_at DESC, id DESC LIMIT 1''', (resource, MOVE_DECIDED, old, new)).fetchone()
        if (row and row['details'].get('decision') == 'approved'
                and row['details'].get('digest') == move_digest(candidate, record, new)):
            approved.append(hold)
    return approved


CHAIN_KINDS = ('REGION', 'AREA', 'SECTOR', 'CLIFF', 'BOULDER')
# A boulder and a cliff are one physical rock: a kind correction keeps the rock's record (user, 2026-11-20), so a rock
# read again as the other kind is the same place, never a second record beside the first (sidecar-e7, 2026-11-21).
FAMILY = {'CLIFF': 'ROCK', 'BOULDER': 'ROCK'}


def family(kind):
    return FAMILY.get(kind, kind)


def changed_chain(candidate, delivered, aliases=None):
    """context_identity_changed:<kind>:<old>-><new> for each container kind (ROCK for cliff and boulder alike) of a
    climb the owner holds whose records
    differ from its last delivered UPSERT's (sidecar-e7, 2026-11-21: also renames like a region read again under
    another name, and anything not foreseen; a legitimate move waits with this reason for review).

    Not a change: a kind only one of the two chains has; leaving a generated placeholder ("Unlocated · sector", no
    alias and no reference: not a place the source named); a record this envelope retires as legacy context; a
    delivered record the owner has since merged into the new one (its id an alias of the new record)."""
    if not delivered:
        return []
    retired = {r['id'] for r in candidate.get('retireLegacyContext') or []}
    found = []
    for kind in dict.fromkeys(family(k) for k in CHAIN_KINDS):
        old = {r['id'] for r in delivered if family((r.get('fields') or {}).get('kind')) == kind and r['id'] != candidate['id']
               and ('referenceRevision' in r or r.get('aliases'))}
        new = {r['id'] for r in candidate.get('records') or []
               if family((r.get('fields') or {}).get('kind')) == kind and r['id'] != candidate['id']}
        if not old or not new or old == new:
            continue
        added = ','.join(sorted(new - old)) or '-'
        merged = {gone for gone in old - new if (aliases or {}).get(gone) in new}
        found += [f'context_identity_changed:{kind}:{gone}->{added}' for gone in sorted(old - new - retired - merged)]
    return found


def payload_basis(owner,climb_id):
    return next((h for h in owner['heads'] if h['climb_id']==climb_id),None)


def delivery_key(db,identifier):
    # A superseded envelope is immutable even if the same candidate becomes
    # ready again. Follow its retry chain; an active attempt retains its key.
    while (prior:=db.execute('SELECT state FROM climb_outbox WHERE id=%s',(identifier,)).fetchone()):
        if prior['state']!='superseded':break
        identifier=stable_id(identifier,'superseded')
    return identifier


def retire_superseded(db, version_id, climb_id, keep):
    """Drop a climb's earlier snapshots that nothing can read any more.

    Every reader takes the climb's newest snapshot or one an outbox or work row names.
    Each changed dependency digest wrote a new full candidate, so unreferenced history
    grew without bound (2026-11-18: 62,349 rows, 1.7 GB, 15,590 for Cabo alone), which
    squeezed the engine database's page cache."""
    return db.execute('''DELETE FROM climb_assemblies a WHERE a.version_id=%s AND a.climb_id=%s AND a.id<>%s
        AND NOT EXISTS(SELECT 1 FROM climb_outbox o WHERE o.assembly_id=a.id)
        AND NOT EXISTS(SELECT 1 FROM climb_work w WHERE w.assembly_id=a.id)''',
        (version_id, climb_id, keep)).rowcount


def held_roots(db, version_id, subject_id):
    """The held source readings (completion_policy.hold_root) this climb's current open requirements name: no more
    automatic work comes for them, so the climb says source_review_held:<root> beside whatever else it waits for.
    One indexed read of its own requirements, not the full dependency read processing_holds does."""
    from .climb_requirements import current_generation_sql
    from .climb_work import held_root_sql
    return [row['root'] for row in db.execute(f'''SELECT DISTINCT r.input->>'rootId' root FROM climb_work w
        JOIN climb_dependencies d ON d.work_id=w.id AND d.generation={current_generation_sql('w')}
        JOIN climb_requirements r ON r.id=d.requirement_id
        WHERE w.version_id=%s AND w.subject_id=%s AND d.blocking AND r.version_id=w.version_id
        AND (r.state NOT IN ('verified','absent') OR r.receipt IS NULL) AND {held_root_sql('r')} ORDER BY 1''',
        (version_id, subject_id)).fetchall()]


def label_held_roots(db, version_id, candidate):
    """A climb already blocked by assembly is not read through processing_holds again, but a held reading its
    requirements name must still say so (b9 and ingestion speed, 2026-11-20: 452 climbs on 31 held roots, 0 said it,
    showing unfinished_subject or required_processing_pending as if more work would come)."""
    held = held_roots(db, version_id, candidate['subjectId'])
    if held:
        candidate['errors'] = sorted({*candidate['errors'], *('source_review_held:' + root for root in held)})


def context_reference(record):
    """The owner's record as a context reference, exactly as core's sourceContextReference builds one: its accepted
    revision and placement, asserting nothing of its own (no sources, media, container statement or information)."""
    # Its own copy: the owner's snapshot is shared read-only between completions (completion_snapshot).
    owner_fields = {'id', 'revision', 'container', 'information', 'sourceResolution', 'ratings',
                    'review', 'verification', 'discoveryOrigins'}
    fields = copy.deepcopy({k: v for k, v in record.items() if k not in owner_fields})
    fields.update(media=[], sources=[], establishment=[], characteristics=[])
    return {'id': record['id'], 'referenceRevision': record['revision'], 'fields': fields, 'aliases': [], 'evidenceIds': [],
            'replaces': []}


def reference_book_region(db, version, candidate, owner):
    """A part of a book never asserts the book's own region: it references the owner's record (sidecar-e7, 2026-11-21).

    At the REGION level the book reading governs (16e): the region read from the book is the parent of the source's
    areas. Asserted by every part, it owed the owner a statement of the WHOLE region's guide maps (core accepts only
    PRESENT with staged pages or a verified ABSENT), which one part of a split guide can never give: 929 climbs of 13
    sources waited on container_map_assessment_pending for good (the questions answered UNRESOLVED or PRESENT), and a
    climb whose context lacked the region's name read it as "Unnamed region". Where the owner holds the region, it goes
    at its accepted revision, as an ancestor the source has no reading of always did; the areas still assert it as
    their parent. A region the owner does not hold yet is asserted as before."""
    from .climb_work import outline_structure
    from .climb_preparation import book_region_subject
    records = candidate.get('records') or []
    if not any((r.get('fields') or {}).get('kind') == 'REGION' and 'referenceRevision' not in r for r in records):
        return []
    if not outline_structure(db, version):
        return []  # Only the governed region: the outline reads from the area down, the book above it.
    subject = book_region_subject(db, version)
    if not subject:
        return []
    source = str(version['source_id'])
    held = {r['id']: r for r in owner.get('boundaryRecords') or []}
    referenced = []
    for index, record in enumerate(records):
        fields = record.get('fields') or {}
        if 'referenceRevision' in record or fields.get('kind') != 'REGION':
            continue
        if not any(s.get('sourceId') == source and s.get('subjectId') == subject for s in fields.get('sources') or []):
            continue
        current = held.get(record['id'])
        if not current or current.get('kind') != 'REGION' or current.get('stage') == 'ARCHIVED':
            continue
        records[index] = context_reference(current)
        referenced.append(record['id'])
    return referenced


# The missing parent a parentless container states, by kind (a REGION has none; nothing else has a parent to miss).
PARENT_OMISSION_ELEMENT = {'SECTOR': 'area', 'AREA': 'region', 'BOULDER': 'sector', 'CLIFF': 'sector'}


def state_parent_omissions(candidate, assessed):
    """Each parentless container of the candidate states the assessed omission of its missing parent. Only a container
    does: a walk, an approach or a parking the envelope carries has no parent (2026-11-22 09:35: KeyError 'PATH_SEGMENT'
    failed two Mito & Meca climbs on every generation)."""
    for record in candidate['records'][1:]:
        element = PARENT_OMISSION_ELEMENT.get(record['fields']['kind'])
        if record['fields']['parentId'] is None and element:
            record['fields']['parentOmission'] = next(o for o in assessed if o['element'] == element)


def remember_unchanged(db, identifier, candidate, head, records, *, complete=True):
    key = 'deliveryUnchanged' if complete else 'deliveryUnchangedPending'
    candidate[key] = {'revisionId': str(head['revision_id']), 'revision': int(head['revision'])}
    db.execute('UPDATE climb_assemblies SET candidate=%s WHERE id=%s AND candidate IS DISTINCT FROM %s',
               (Jsonb(candidate), identifier, Jsonb(candidate)))
    if not db.execute('SELECT 1 FROM audit WHERE resource_id=%s AND action=%s LIMIT 1', (identifier, UNCHANGED)).fetchone():
        audit(db, None, UNCHANGED, identifier, {'climbId': candidate['id'], 'headRevisionId': str(head['revision_id']),
                                                'records': len(records)})


def persist_candidate(db, version, candidate, raw_rows, owner, *, schedule_delivery=True, numbered_pdf_reader=None,
                      reader_section=None, reader_capabilities=frozenset(), website_photo_stability=False,
                      website_reference_snapshot=None, _current_approach=None):
    from .climb_preparation import assessment_ids
    from . import reader_delivery
    from .climb_approach_routing import active_gap_context,has_source_traces
    source_trace = has_source_traces(candidate)
    raw_basis = wire_digest([candidate['dependencySha256'], sorted(reader_capabilities)]) if source_trace else None
    raw_candidate = deepcopy(candidate) if source_trace else None
    if raw_candidate is not None and _current_approach is None:
        # Once an actual send required current calculations, keep that exact input
        # on the new recipe across pending work and subsequent assembly passes.
        saved = db.execute("""SELECT candidate->>'currentApproachBasis' basis FROM climb_assemblies
            WHERE version_id=%s AND climb_id=%s ORDER BY created_at DESC,id DESC LIMIT 1""",
            (version['id'], candidate['id'])).fetchone()
        _current_approach = bool(saved and saved['basis'] == raw_basis) or active_gap_context(candidate,owner,version['source_id'])
    if source_trace and _current_approach:
        candidate['_approachCurrent'] = True
        candidate['currentApproachBasis'] = raw_basis

    def reassemble_approach(current):
        # The legacy comparison is also the exact normal Rules 6 delivery
        # recipe. Only a newly required newer-rules envelope needs current work.
        if raw_candidate is None:
            raise EvidenceChanged('approach_comparison_recipe')
        persist_candidate(db, version, raw_candidate, raw_rows, owner,
            schedule_delivery=schedule_delivery, numbered_pdf_reader=numbered_pdf_reader,
            reader_section=reader_section, reader_capabilities=reader_capabilities,
            website_photo_stability=website_photo_stability,
            website_reference_snapshot=website_reference_snapshot, _current_approach=current)
        candidate.clear()
        candidate.update(raw_candidate)

    reference_book_region(db, version, candidate, owner)
    from .climb_processing import expose_processing, is_work, pending_element, reflect_failed_work, only_work
    publication=db.execute('''SELECT coalesce(v.publication_date,CASE WHEN v.number=1 THEN s.publication_date END) publication_date
        FROM versions v JOIN sources s ON s.id=v.source_id WHERE v.id=%s''',(version['id'],)).fetchone()
    for record in candidate.get('records',[]):
        if 'referenceRevision' not in record:
            record['publicationDate']=publication['publication_date'] if publication else None
    # A branch already blocked by assembly cannot enter the outbox. Avoid
    # repeating its full native dependency read for every pending neighbour.
    if not candidate['errors']:
        holds = processing_holds(db, version['id'], settlement_subjects(candidate),
                                 approval_optional=bool(candidate.get('proposalMode')))
        if holds:
            candidate['errors'] = sorted(set([*candidate['errors'], *holds]))
    else:
        label_held_roots(db, version['id'], candidate)
    if any(error in ('climb_location_not_established','rock_position_unresolved') for error in candidate['errors']):
        from .climb_recovery import recheck_whereabouts
        recheck_whereabouts(db,version['id'],candidate)
    if (any(error in ('source_parent_unresolved','container_ancestry_unresolved') or error.startswith('source_parent_conflict:')
            for error in candidate['errors'])
            and 'unfinished_subject:'+candidate['subjectId'] not in candidate['errors']):
        from .climb_recovery import recheck_ancestry
        recheck_ancestry(db,version['id'],candidate,raw_rows)
    if ('physical_rock_unresolved' in candidate['errors']
            and 'unfinished_subject:'+candidate['subjectId'] not in candidate['errors']):
        # An in-flight source review already owns this climb. Reopening its
        # shared ancestor readings now cannot establish its rock and repeatedly
        # waits on the same source lock for every pending neighbour. Once this
        # subject settles, a still-missing rock receives normal native recovery.
        from .climb_recovery import recheck_rock
        recheck_rock(db,version['id'],candidate)
    expose_processing(candidate)
    # Owed work does not stop preparation: maps, access and absence checks run
    # beside a pending review. Only an empty error list lets the climb out.
    preparable=only_work(candidate)
    if preparable:
        from .climb_preparation import prepare
        pending_assessments = ('pendingSourceAssessments' in reader_capabilities and bool(reader_section)
                               and not candidate.get('_workId') and reader_delivery.automatic_source(db,version))
        if pending_assessments:
            prepare(db,version,candidate,raw_rows,pending_assessments=True)
        else:
            prepare(db,version,candidate,raw_rows)
        from .climb_approach_routing import pin_physical_revisions
        pin_physical_revisions(candidate, owner)
        expose_processing(candidate)
    identifier = stable_id(version['id'], candidate['id'], candidate['dependencySha256'], RECIPE)
    assessing_beside_access = (candidate.get('_letteredTextOnly') and preparable and
        all(error.startswith('sector_access_incomplete:') or is_work(error)
            for error in candidate['errors']))
    line_pending = None
    allow_cliff = bool(reader_section and {'markedCliffPlacement','markedPublicReview'}<=reader_capabilities and
                       not any(head['climb_id']==candidate['id'] for head in owner['heads']))
    if candidate['missing'] and (only_work(candidate) or assessing_beside_access):
        from .climb_assessment import OMISSION_PENDING, omissions
        outstanding = {}
        assessed = omissions(db, version, candidate, identifier, outstanding=outstanding)
        if assessed is None:
            for element, reason in (outstanding or dict.fromkeys(candidate['missing'], OMISSION_PENDING)).items():
                if 'recovery_stalled:' + element not in candidate['errors']:
                    pending_element(candidate, element, reason)
            if ('pendingSourceAssessments' in reader_capabilities and reader_section and not candidate.get('_workId') and
                    'location' in outstanding and set(candidate['missing'])<= {'location','line'} and
                    only_work(candidate) and
                    reader_delivery.automatic_source(db,version)):
                from .reader_pending_assessments import binding
                if witness:=binding(db,version,candidate,raw_rows,'location',cliff_owner=owner if allow_cliff else None):
                    candidate.setdefault('readerDelivery',{}).setdefault('assessments',[]).append(witness)
                    candidate['errors']=[error for error in candidate['errors'] if error!='pending_work:location']
                    outstanding.pop('location',None)
                    rest={**candidate,'missing':[part for part in candidate['missing'] if part!='location']}
                    if not rest['missing']:
                        assessed = []
                    else:
                        assessed = omissions(db,version,rest,identifier,plan=False)
            if ('pendingSourceLines' in reader_capabilities and set(outstanding)=={'line'} and
                    not set(candidate['errors'])-reader_delivery.LINE_ERRORS and
                    (binding:=reader_delivery.missing_line(db,version,candidate,raw_rows,reader_section)) and
                    reader_delivery.automatic_source(db,version)):
                # A scoped pending location + line can exhaust the entire
                # remaining question set even while the wider archive stays
                # open. There are then no absence statements to verify. Do
                # not ask the omission verifier to authorize source closure
                # for an empty list; leave its full gate on every real
                # omitted element, and still require both pending witnesses.
                remaining = reader_delivery.assessed_scope(candidate,provisional_line=True)
                assessed = (omissions(db,version,remaining,identifier,plan=False)
                            if remaining['missing'] else [])
                if assessed is not None:
                    line_pending = binding
        if assessed is not None:
            candidate['records'][0]['fields']['climb']['omissions'] = assessed
            state_parent_omissions(candidate, assessed)
    if candidate.get('_workId') and not candidate['errors']:
        from .climb_requirements import manifest
        try:
            candidate['requirementProofs']=manifest(db,candidate['_workId'],candidate['_generation'])
        except ValueError as error:
            if str(error)!='climb_requirements_pending':raise
            # Pending native work is an ordinary blocker. Raising here rolls
            # back the work just planned to satisfy it, then retries forever.
            candidate['errors'].append('climb_requirements_pending')
    expose_processing(candidate)
    # The canonical topo render and its annotation check happen after delivery, in
    # the owner and RockDev's drawing export: they are not Rockingest work.
    reflect_failed_work(db, candidate)
    if candidate.get('proposalMode'):
        # Open readings, and records no person approved where the source needs one,
        # hold the climb for review of its import proposal (climb_proposals).
        from .climb_proposals import gate
        gate(db, version, candidate)
    # A place the owner holds under another record is never sent again under a new one (a duplicate container).
    moved = reparented_existing(candidate, owner)
    if moved:
        # A parent change a person approved for exactly this reading passes; every other one still holds the climb.
        passed = set(approved_moves(db, moved, candidate))
        moved = [hold for hold in moved if hold not in passed]
    identity_holds = unresolved_context_identity(candidate, owner, version['source_id']) + moved
    if identity_holds:
        candidate['errors'] = sorted({*candidate['errors'], *identity_holds})
    # Preparation and processing status participate in the immutable assembly identity.
    # The same facts becoming complete must produce a new envelope. Marks are part of
    # that identity: they are on the records before the hash, so the outbox binding matches.
    from .pending_delivery import apply as apply_pending_delivery
    if (line_pending is None and not candidate['errors'] and 'line' not in candidate['missing'] and
            'pendingSourceLines' in reader_capabilities and
            (mixed:=reader_delivery.missing_line(db,version,candidate,raw_rows,reader_section)) and
            reader_delivery.automatic_source(db,version)):
        line_pending = mixed
    if line_pending:
        reader_delivery.bind_line(candidate,line_pending)
    apply_pending_delivery(db,version,candidate,raw_rows,cliff_owner=owner if allow_cliff else None,literal_owner=owner)
    reader_delivery.keep_marked_location_combination(candidate)
    reader_delivery.keep_only_authorized_combination(candidate)
    if assessments:=(candidate.get('readerDelivery') or {}).get('assessments'):
        root=candidate['records'][0]
        root['fields']['climb'].setdefault('processing',[]).extend(item['statement'] for item in assessments)
    dependency = [candidate['dependencySha256'],candidate['records']]
    if reader_evidence:=reader_delivery.evidence_fingerprint(candidate):
        dependency.append(reader_evidence)
    if numbered_pdf_reader:
        from .climb_pdf_resume import evidence_bases
        # The basis is bound into the assembly id that the sealed outbox row references.
        candidate['numberedPdfBasis'],previous_basis = evidence_bases(numbered_pdf_reader,candidate)
        dependency.append(candidate['numberedPdfBasis'])
    candidate['dependencySha256']=wire_digest(dependency)
    identifier = stable_id(version['id'], candidate['id'], candidate['dependencySha256'], RECIPE)
    candidate.pop('_approachCurrent', None)
    used_legacy_trace = candidate.pop('_usedLegacyTrace', False)
    used_current_trace = candidate.pop('_usedCurrentTrace', False)
    current_rules = reader_delivery.assembly_fields(candidate)['rulesVersion'] >= 7
    comparison_mismatch = (used_legacy_trace and current_rules) or (used_current_trace and not current_rules)
    state = 'failed' if any(e.startswith('assembly_failed:') for e in candidate['errors']) else 'pending' if candidate['errors'] else 'ready'
    previous_candidate = "climb_assemblies.candidate"
    if website_photo_stability:
        previous_candidate += " - 'retainedPhotoPreparations' - 'deliveryUnchanged' - 'deliveryUnchangedPending'"
    db.execute(f'''INSERT INTO climb_assemblies(id,version_id,climb_id,subject_id,dependency_sha256,candidate,state)
        VALUES(%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(id) DO UPDATE SET candidate=excluded.candidate,state=excluded.state
        WHERE {previous_candidate} IS DISTINCT FROM excluded.candidate OR climb_assemblies.state IS DISTINCT FROM excluded.state''',
        (identifier, version['id'], candidate['id'], candidate['subjectId'], candidate['dependencySha256'], Jsonb(candidate), state))
    retire_superseded(db, version['id'], candidate['id'], identifier)
    refused = db.execute('''SELECT id FROM climb_outbox WHERE assembly_id=%s
            AND state='superseded' AND error_code='climb_rules_refused' ORDER BY revision DESC LIMIT 1''', (identifier,)).fetchone()
    reason = owner_refusal(db, refused['id']) if refused and not candidate['errors'] else None
    if reason=='approach_valhalla_verification_required' and used_legacy_trace and current_rules:
        reassemble_approach(True)
        return
    if refused and reason:
        from .owner_delivery_refusal import retained
        if (witness:=retained(db,refused['id'])) is not None:
            candidate['ownerDeliveryRefusals']=[witness]
    # Older workers superseded the sealed envelope when marked readings were
    # disabled. The same content can now pass after the owner enables them.
    if not candidate['errors'] and refused and reason != UNVERIFIED_DISABLED:
        # Same inputs, same envelope: the owner refused it already. Hold it as a
        # failure until a dependency changes instead of resending it each pass,
        # and say the owner's own reason (climb_rock_kind_mismatch, ...).
        candidate['errors'].append('assembly_failed:owner_rules_refused')
        if reason:
            candidate['errors'].append('owner_refused:' + reason)
        db.execute('UPDATE climb_assemblies SET state=%s,candidate=%s WHERE id=%s',('failed',Jsonb(candidate),identifier))
        return
    if candidate['errors'] or db.execute('SELECT 1 FROM climb_outbox WHERE assembly_id=%s AND state<>\'superseded\'', (identifier,)).fetchone():
        return
    # One unresolved revision of this climb at a time; unrelated climbs remain eligible.
    if db.execute("SELECT 1 FROM climb_outbox WHERE climb_id=%s AND source_id=%s AND state IN ('pending','waiting')",
                  (candidate['id'], version['source_id'])).fetchone():
        return
    used = [r for r in raw_rows if r['payload']['sourceSubjectId'] in candidate['dependencies']]
    approvals = {str(r['request_id']): {'requestId': str(r['request_id']), 'authorizationId': str(r['authorization_id']),
        'payloadSha256': r['payload_sha256'], 'actorId': str(r['actor_id']), 'kind': 'SYSTEM' if r['automatic'] else 'HUMAN'} for r in used}
    sources = {str(version['id'])}
    for row in used:
        sources.update([row['payload']['sourceVersionId'], row['payload']['citation']['sourceDocumentId']])
    source_rows = db.execute('SELECT id,sha256 FROM versions WHERE id=ANY(%s::uuid[]) ORDER BY id', (list(sources),)).fetchall()
    if len(source_rows) != len(sources) or any(not r['sha256'] for r in source_rows):
        raise ValueError('climb_source_version_unavailable')
    records, checked = [], []
    head = next((h for h in owner['heads'] if h['climb_id'] == candidate['id']), None)
    if head:
        # The places a delivered climb sits in keep their records: checked before any revision is written.
        columns = ',payload,payload_sha256,receipt,version_id' if website_photo_stability else ''
        delivered = db.execute(f'''SELECT payload->'records' records{columns}
            FROM climb_outbox WHERE source_id=%s AND climb_id=%s
            AND state='delivered' AND payload->>'operation'='UPSERT' ORDER BY revision DESC LIMIT 1''',
            (version['source_id'], candidate['id'])).fetchone()
        changed = changed_chain(candidate, delivered['records'] if delivered else None, dict(owner.get('aliases') or []))
        if changed:
            candidate['errors'] = sorted({*candidate['errors'], *changed})
            db.execute('UPDATE climb_assemblies SET state=%s,candidate=%s WHERE id=%s', ('pending', Jsonb(candidate), identifier))
            return
    approvals = sorted(approvals.values(),key=lambda row:row['requestId'])
    sources = [{'sourceDocumentId':str(row['id']),'sha256':row['sha256']} for row in source_rows]
    other_assessments = {r['assessmentId'] for r in
        [*candidate.get('approachRouting',[]),*candidate.get('traceReceipts',[]),*candidate.get('accessOmissions',[])]}
    assessments = sorted(set(assessment_ids(candidate['records'])) | other_assessments)
    if website_photo_stability and head and delivered:
        from .website_photo_stability import retained_records
        retained = retained_records(db,version,candidate,owner,head,delivered,approvals,sources,other_assessments,
                                    refresh_owner=website_reference_snapshot)
        if (retained and not db.execute("""SELECT 1 FROM climb_outbox WHERE source_id=%s AND climb_id=%s
                AND state='delivered' AND revision>=%s AND id<>%s LIMIT 1""",
                (version['source_id'],candidate['id'],delivered['payload']['revision'],
                 delivered['payload']['idempotencyKey'])).fetchone() and inventory_current(db,version['id'],candidate) and
                sorted(str(r['revision_id']) for r in bound_rows(db,version['id'],candidate)
                       if r['payload']['sourceSubjectId'] in candidate['dependencies'])==candidate['evidenceRevisionIds']):
            candidate['retainedPhotoPreparations'] = retained
            remember_unchanged(db,identifier,candidate,head,delivered['records'],complete=delivered['receipt']['complete'])
            return
        db.execute("""UPDATE climb_assemblies SET candidate=%s WHERE id=%s
            AND candidate ? 'retainedPhotoPreparations'""",(Jsonb(candidate),identifier))
    reference_context = [r for r in candidate['records'] if 'referenceRevision' in r]
    strict_pending_references = bool(website_photo_stability and reference_context and
        all(r['fields']['kind'] in ('AREA','REGION') for r in reference_context))
    if strict_pending_references and head and delivered and reader_evidence and not comparison_mismatch:
        from .website_pending_stability import unchanged_pending_context
        previous = db.execute('''SELECT o.payload,o.receipt,o.payload_sha256,o.version_id,a.candidate
            FROM climb_outbox o JOIN climb_assemblies a ON a.id=o.assembly_id
            WHERE o.source_id=%s AND o.climb_id=%s AND o.state='delivered' AND o.payload->>'revisionId'=%s''',
            (version['source_id'],candidate['id'],str(head['revision_id']))).fetchone()
        if (previous and previous['payload']==delivered['payload'] and inventory_current(db,version['id'],candidate) and
                sorted(str(r['revision_id']) for r in bound_rows(db,version['id'],candidate)
                       if r['payload']['sourceSubjectId'] in candidate['dependencies'])==candidate['evidenceRevisionIds'] and
                unchanged_pending_context(db,version,candidate,owner,head,previous,approvals,sources,assessments,
                                          refresh_owner=website_reference_snapshot) is not None):
            remember_unchanged(db,identifier,candidate,head,previous['payload']['records'],complete=False)
            return
    if numbered_pdf_reader and head:
        from .climb_pdf_resume import already_committed
        retained = db.execute("""SELECT o.id,o.payload,o.payload_sha256,o.receipt,
            a.candidate->>'numberedPdfBasis' numbered_pdf_basis
            FROM climb_outbox o JOIN climb_assemblies a ON a.id=o.assembly_id
            WHERE o.source_id=%s AND o.climb_id=%s AND o.state='delivered' ORDER BY o.revision DESC LIMIT 1""",
            (version['source_id'],candidate['id'])).fetchone()
        if already_committed(version,candidate,owner,head,retained,approvals,sources,assessments,previous_basis=previous_basis):
            remember_unchanged(db,identifier,candidate,head,candidate['records'])
            return
    for record in candidate['records']:
        if 'referenceRevision' in record:
            checked.append((None, record['referenceRevision'], None, True))
            records.append({**record,'revision':record['referenceRevision']});continue
        hashed = wire_digest(record)
        prior = db.execute('SELECT * FROM climb_record_revisions WHERE source_id=%s AND record_id=%s', (version['source_id'], record['id'])).fetchone()
        state=next((s for s in owner['records'] if s['record']['id']==record['id']),None)
        key='rocksuite:'+str(version['source_id'])+':'+record['id']
        retained_revision=retained_path_revision(prior,state,key,record,owner.get('aliases') or [])
        revision=retained_revision if retained_revision is not None else record_revision(prior,state,key,hashed)
        checked.append(({**prior,'content_sha256':hashed,'accepted_revision':revision} if retained_revision is not None else prior,
                        revision,hashed,False))
        if retained_revision is None and not comparison_mismatch and (not prior or prior['revision'] != revision or prior['content_sha256'] != hashed):
            db.execute('''INSERT INTO climb_record_revisions(source_id,record_id,revision,content_sha256) VALUES(%s,%s,%s,%s)
                ON CONFLICT(source_id,record_id) DO UPDATE SET revision=excluded.revision,content_sha256=excluded.content_sha256''',
                (version['source_id'], record['id'], revision, hashed))
        records.append({**record, 'revision': revision})
    release = released_context(head, records)
    last = db.execute('''SELECT payload->>'revisionId' revision_id,receipt FROM climb_outbox WHERE source_id=%s AND climb_id=%s
        AND state='delivered' ORDER BY revision DESC LIMIT 1''', (version['source_id'], candidate['id'])).fetchone() if head else None
    added = sorted({r['id'] for r in records} - set(head['context_ids'] if head else []) - {candidate['id']})
    if head and reader_evidence and not strict_pending_references:
        previous = db.execute('''SELECT o.payload,o.receipt,o.payload_sha256,a.candidate FROM climb_outbox o
            JOIN climb_assemblies a ON a.id=o.assembly_id WHERE o.source_id=%s AND o.climb_id=%s
            AND o.state='delivered' AND o.payload->>'revisionId'=%s''',
            (version['source_id'],candidate['id'],str(head['revision_id']))).fetchone()
        if (previous and previous['payload']['sourceDocumentId']==str(version['id']) and
                previous['payload']['records']==records and previous['receipt'].get('payloadSha256')==previous['payload_sha256'] and
                previous['receipt'].get('revisionId')==str(head['revision_id']) and
                reader_delivery.evidence_fingerprint(previous['candidate'])==reader_evidence):
            candidate['deliveryUnchangedPending']={'revisionId':str(head['revision_id']),'revision':int(head['revision'])}
            db.execute('UPDATE climb_assemblies SET candidate=%s WHERE id=%s',(Jsonb(candidate),identifier))
            return
    if owner_holds(checked, head, last, release, candidate['retireLegacyContext'], added):
        # Nothing would change at the owner: no envelope, no revision, one recorded no-op (climb_work: imported).
        remember_unchanged(db,identifier,candidate,head,records)
        return
    if used_legacy_trace and current_rules:
        reassemble_approach(True)
        return
    if used_current_trace and not current_rules:
        reassemble_approach(False)
        return
    revision = int(head['revision']) + 1 if head else 1
    delivery_id=delivery_key(db,stable_id(identifier,'delivery',str(revision),wire_digest(records),wire_digest(payload_basis(owner,candidate['id']))))
    payload = {'schemaVersion': 2, 'contract': CONTRACT, 'idempotencyKey': delivery_id,
        'sourceId': str(version['source_id']), 'sourceDocumentId': str(version['id']), 'sourceSha256': version['sha256'],
        'climbId': candidate['id'], 'revision': revision, 'revisionId': stable_id(delivery_id, 'revision'),
        'previousRevisionId': head['revision_id'] if head else None, 'operation': 'UPSERT',
        'assembly': {'id': identifier, 'recipe': RECIPE, **reader_delivery.assembly_fields(candidate),
                     'dependencySha256': candidate['dependencySha256'],
                     'completedAt': datetime.now(timezone.utc).isoformat(),
                     'assessmentIds': assessments},
        'records': records, 'approvals': approvals,
        'sources': sources,
        'releaseContextIds': release,
        'retireLegacyContext': candidate['retireLegacyContext']}
    if candidate.get('humanReview') is not None:
        payload['assembly']['humanReview'] = candidate['humanReview']
    try:
        queue(db, version, payload, owner, schedule_delivery=schedule_delivery)
    except ValueError as error:
        candidate['errors'].append(str(error))
        if getattr(error, 'detail', None):
            candidate['assemblyFailure'] = {'code': str(error), 'detail': error.detail}
        state = 'pending' if str(error) in ('climb_processing_changed','climb_evidence_changed') else 'failed'
        db.execute('UPDATE climb_assemblies SET state=%s,candidate=%s WHERE id=%s',(state,Jsonb(candidate),identifier))


def queue(db, version, payload, owner=None, *, schedule_delivery=True):
    from .source_attachments import is_attachment
    if is_attachment(db, version['source_id']):
        raise ValueError('attachment_never_delivers')
    # The outbox never accepts Raw Facts, even when invoked by recovery code.
    payload=compiler('validateGraph',{'payload':payload,'snapshot':owner if owner is not None else snapshot(str(version['source_id']))})
    assembly=db.execute('SELECT * FROM climb_assemblies WHERE id=%s',(payload['assembly']['id'],)).fetchone()
    if not assembly or assembly['state']!='ready' or str(assembly['version_id'])!=str(version['id']) or assembly['climb_id']!=payload['climbId'] or         [{k:v for k,v in r.items() if k!='revision'} for r in payload['records']]!=assembly['candidate']['records']:
        raise ValueError('climb_assembly_binding')
    if payload['operation']=='UPSERT' and not assembly['candidate'].get('retraction'):
        # A retraction (climb_retraction) sends only what the owner holds minus held values: no new evidence to gate.
        candidate=assembly['candidate'];dependencies=candidate['dependencies']
        from .climb_approach_routing import assert_current_delivery
        if payload['assembly'].get('rulesVersion', 0) >= 7:
            assert_current_delivery(db,version['id'],candidate)
        from .reader_delivery import assembly_fields
        from .reader_delivery_capabilities import RULES, flags_of
        if payload['assembly'].get('humanReview')!=candidate.get('humanReview'):
            raise ValueError('climb_assembly_binding')
        if candidate.get('readerDelivery') or candidate.get('currentApproachBasis') or payload['assembly'].get('rulesVersion',0)>=7 or flags_of(payload):
            if any(payload['assembly'].get(key)!=assembly_fields(candidate).get(key) for key in ('rulesVersion','publication')):
                raise ValueError('climb_assembly_binding')
        from .climb_proposals import review_held
        if review_held(db,version['id'],version['source_id'],candidate):
            raise ValueError('climb_review_pending')
        from .climb_processing import declared_pending
        if (not processing_gate(db,version['id'],settlement_subjects(candidate)) and not declared_pending(candidate,'source_review')) or not inventory_current(db,version['id'],candidate):
            raise ValueError('climb_processing_changed')
        if sorted(str(r['revision_id']) for r in bound_rows(db,version['id'],candidate)
                  if r['payload']['sourceSubjectId'] in dependencies)!=candidate['evidenceRevisionIds']:
            raise ValueError('climb_evidence_changed')
    db.execute('''INSERT INTO climb_outbox(id,assembly_id,source_id,version_id,climb_id,revision,payload,payload_sha256)
        VALUES(%s,%s,%s,%s,%s,%s,%s,%s)''', (payload['idempotencyKey'], payload['assembly']['id'], version['source_id'], version['id'],
        payload['climbId'], payload['revision'], Jsonb(payload), wire_digest(payload)))
    if schedule_delivery:
        from .climb_execution import DELIVERY
        enqueue(db, 'deliver_climb', f"deliver-climb:{payload['idempotencyKey']}:0", [payload['idempotencyKey'], 0], queue=DELIVERY)


def withdraw_climb(db,version,owner,head,authorization,review=None):
    if head['operation']!='UPSERT':return
    prior=db.execute("SELECT payload FROM climb_outbox WHERE payload->>'revisionId'=%s ORDER BY created_at DESC LIMIT 1",(str(head['revision_id']),)).fetchone()
    if not prior:raise ValueError('climb_withdrawal_history_unavailable')
    payload=compiler('withdraw',{'payload':prior['payload'],'snapshot':owner})
    revision=int(head['revision'])+1
    identifier=stable_id(authorization['requestId'],head['climb_id'],str(revision))
    if db.execute("SELECT 1 FROM climb_outbox WHERE id=%s AND state<>'superseded'",(identifier,)).fetchone():return
    approvals=[] if review is None else [{'requestId':str(review['request_id']),'authorizationId':str(review['authorization_id']),
        'payloadSha256':review['payload_sha256'],'actorId':str(review['actor_id']),'kind':'SYSTEM' if review['automatic'] else 'HUMAN'}]
    payload.update(schemaVersion=2,contract=CONTRACT,idempotencyKey=identifier,revision=revision,revisionId=stable_id(identifier,'revision'),previousRevisionId=head['revision_id'],
        operation='WITHDRAW',approvals=approvals,releaseContextIds=sorted(head['context_ids']),withdrawal=authorization,
        sourceDocumentId=str(version['id']),sourceSha256=version['sha256'])
    if not any(s['sourceDocumentId']==str(version['id']) for s in payload['sources']):
        payload['sources'].append({'sourceDocumentId':str(version['id']),'sha256':version['sha256']})
    for record in payload['records']:
        if record['id']==payload['climbId']:record['revision']+=1
    payload['assembly']={**payload['assembly'],'id':identifier,'dependencySha256':wire_digest(authorization),
        'completedAt':datetime.now(timezone.utc).isoformat()}
    subject=next(record for record in payload['records'] if record['id']==payload['climbId'])['fields']['sources'][0]['subjectId']
    candidate={'dependencies':[],'records':[{k:v for k,v in record.items() if k!='revision'} for record in payload['records']],
        'withdrawalRequestId':authorization['requestId'],'withdrawalSubjectId':subject,
        'evidenceRevisionIds':[str(review['revision_id'])] if review else []}
    db.execute("INSERT INTO climb_assemblies(id,version_id,climb_id,subject_id,dependency_sha256,candidate,state) VALUES(%s,%s,%s,%s,%s,%s,'ready') ON CONFLICT DO NOTHING",
        (identifier,version['id'],payload['climbId'],subject,payload['assembly']['dependencySha256'],Jsonb(candidate)))
    queue(db,version,payload,owner)


def withdraw_source(db,version,owner,withdrawal):
    for head in owner['heads']:
        withdraw_climb(db,version,owner,head,{'kind':'SOURCE_RETIRED','requestId':str(withdrawal['id']),
            'actorId':str(withdrawal['actor_id']),'reason':withdrawal['reason']})


def retracted_climbs(rows):
    subjects={}
    for r in rows:
        if r['payload']['subjectKind'] in ('problem','route','pitch'):
            subjects.setdefault(r['payload']['sourceSubjectId'],[]).append(r)
    return {subject:max(values,key=lambda r:(r['created_at'],str(r['revision_id']))) for subject,values in subjects.items()
        if values and all(r['payload']['operation']=='retract' for r in values)}


def assemble(version_id, generation):
    with connect() as db:
        from .climb_work import enabled, discover
        if enabled(db, version_id) and not db.execute('''SELECT 1 FROM versions v
            JOIN climb_withdrawal_requests w ON w.source_id=v.source_id WHERE v.id=%s''',(version_id,)).fetchone():
            discover(db, version_id)
            db.execute('UPDATE climb_assembly_requests SET completed_generation=greatest(completed_generation,%s) WHERE version_id=%s',(generation,version_id))
            return
        version = db.execute('SELECT * FROM versions WHERE id=%s AND current', (version_id,)).fetchone()
        if not version:
            return
        retirement=db.execute('SELECT * FROM climb_withdrawal_requests WHERE source_id=%s',(version['source_id'],)).fetchone()
        if retirement:
            owner=snapshot(str(version['source_id']))
            withdraw_source(db,version,owner,retirement)
            reconcile_inventory(db,version,owner)
            db.execute('UPDATE climb_assembly_requests SET completed_generation=greatest(completed_generation,%s) WHERE version_id=%s',(generation,version_id))
            return
        fresh=db.execute('SELECT generation,completed_generation FROM climb_assembly_requests WHERE version_id=%s',(version_id,)).fetchone()
        if not fresh or generation>fresh['generation'] or fresh['completed_generation']>=fresh['generation']:
            return
        # Queue delay must not require an actively ingested source to become
        # quiet. Start with the current request and current source evidence;
        # later events remain a new pass, and each climb is still rechecked
        # against its exact dependencies before sealing and delivery.
        generation=fresh['generation']
        rows = approved_rows(db, version_id)
        from .climb_readiness import settled_subjects
        pending_work = {}
        settled = sorted(settled_subjects(db, version_id, pending_work=pending_work))
        from .climb_assets import photos,plan
        plan(db,version_id)
        media,pending_media = photos(db, version_id)
        from .source_labels import labels
        label=next((s for s in labels(db) if s['sourceId']==str(version['source_id'])),None)
    owner = snapshot(str(version['source_id']))
    with connect() as db:
        reconcile_inventory(db,version,owner)
    raw = [{'sequence': i + 1, 'receivedAt': row['created_at'].isoformat(), 'fact': {**row['payload'],
        'approval': {'kind': 'system_derivation' if row['automatic'] else 'fact_decision'}}} for i, row in enumerate(rows)]
    book = book_records(str(version['source_id']))
    candidates = compiler('assemble', {'sourceId': str(version['source_id']), 'rows': raw, 'snapshot': owner,
                                      'settledSubjectIds': settled, 'photos': media, 'pendingMediaSubjects':pending_media,
                                      **({'bookRecords': book} if book else {}),
                                      **({'sourceLabel':{k:v for k,v in label.items() if k!='sourceId'}} if label else {})})
    asserted_parents={}
    for row in rows:
        fact=row['payload'];value=fact['value']
        if (fact['operation']=='upsert' and fact['field']=='subject_relation' and isinstance(value,dict)
                and value.get('relation')=='parent' and value.get('targetSourceSubjectId')):
            asserted_parents.setdefault(fact['sourceSubjectId'],set()).add(value['targetSourceSubjectId'])
    with connect() as db:
        db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))', ('climb-assembly:'+version_id,))
        # New source work requests another pass; it does not invalidate every
        # independent climb in this one. queue() binds each emitted climb to
        # current reviewed evidence and processing, and delivery checks again.
        # Only an already completed pass supersedes this in-flight snapshot.
        fresh = db.execute('SELECT completed_generation FROM climb_assembly_requests WHERE version_id=%s', (version_id,)).fetchone()
        if not fresh or fresh['completed_generation'] >= generation:
            return
        aliases=dict(owner['aliases'])
        active_climbs={aliases.get('climbing_ingest:'+str(version['source_id'])+':'+r['payload']['sourceSubjectId']) for r in rows
            if r['payload']['operation']=='upsert' and r['payload']['subjectKind'] in ('problem','route','pitch')}
        retracted=retracted_climbs(rows)
        for subject,review in retracted.items():
            canonical=aliases.get('climbing_ingest:'+str(version['source_id'])+':'+subject)
            head=next((h for h in owner['heads'] if h['climb_id']==canonical),None)
            if head and canonical not in active_climbs and processing_gate(db,version_id,[subject]):
                withdraw_climb(db,version,owner,head,{'kind':'CLIMB_RETRACTED','requestId':str(review['request_id']),
                    'actorId':str(review['actor_id']),'reason':review['payload']['retractionReason']},review)
    for candidate in candidates:
        if candidate['subjectId'] in retracted and candidate['id'] not in active_climbs:
            continue
        # Each climb commits independently. A failed branch must not roll back
        # its ready neighbours, or hold a source-sized write transaction open.
        with connect() as db:
            db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))',('climb-assembly:'+version_id,))
            fresh=db.execute('SELECT completed_generation FROM climb_assembly_requests WHERE version_id=%s',(version_id,)).fetchone()
            if not fresh or fresh['completed_generation']>=generation:return
            candidate['evidenceRevisionIds']=sorted(str(r['revision_id']) for r in rows if r['payload']['sourceSubjectId'] in candidate['dependencies'])
            candidate['mediaSha256']=wire_digest([m for m in media if m['subjectId'] in candidate['dependencies']])
            # Reuse the exact readiness computation as a scheduling projection.
            # Context-only mentions cannot claim to unblock their whole area.
            from .climb_readiness import pending_climb_work
            candidate['requiredWork']=pending_climb_work(candidate['dependencies'],pending_work,asserted_parents)
            try:
                with db.transaction():persist_candidate(db,version,candidate,rows,owner)
            except (ValueError,KeyError) as error:
                candidate['errors'].append('assembly_failed:'+str(error)[:160])
                if getattr(error,'detail',None):
                    candidate['assemblyFailure']={'code':str(error),'detail':error.detail}
                identifier=stable_id(version['id'],candidate['id'],candidate['dependencySha256'],RECIPE)
                db.execute('''INSERT INTO climb_assemblies(id,version_id,climb_id,subject_id,dependency_sha256,candidate,state)
                    VALUES(%s,%s,%s,%s,%s,%s,'failed') ON CONFLICT(id) DO UPDATE SET candidate=excluded.candidate,state='failed'
                    WHERE climb_assemblies.candidate IS DISTINCT FROM excluded.candidate OR climb_assemblies.state<>'failed' ''',
                    (identifier,version['id'],candidate['id'],candidate['subjectId'],candidate['dependencySha256'],Jsonb(candidate)))
                retire_superseded(db,version['id'],candidate['id'],identifier)
    with connect() as db:
        enqueue(db, 'advance_source', f'climb-assembly-advance:{version_id}:{generation}', [version_id, None])
        audit(db, None, 'rocksuite.assembled', version['source_id'], {'versionId': version_id, 'climbs': len(candidates),
            'pending': sum(bool(c['errors']) for c in candidates), 'recipe': RECIPE})
        db.execute('UPDATE climb_assembly_requests SET completed_generation=greatest(completed_generation,%s) WHERE version_id=%s',(generation,version_id))


@DBOS.step(name='assemble_rocksuite_climbs_once',retries_allowed=True,interval_seconds=30,max_attempts=100000,backoff_rate=1)
def assemble_once(version_id, generation):
    try:
        return assemble(version_id, generation)
    except Exception as error:
        # The delivery queue is shared by all sources. Leave this failed source
        # pending and retry as new delayed durable work, releasing the slot for
        # other sources. Already committed climbs are idempotent on replay.
        with connect() as db:
            fresh=db.execute('SELECT generation,completed_generation FROM climb_assembly_requests WHERE version_id=%s',
                             (version_id,)).fetchone()
            if fresh and fresh['generation']==generation and fresh['completed_generation']<generation:
                key=f'assemble-climbs:{version_id}:{generation}:retry:{stable_id(DBOS.workflow_id)}'
                enqueue(db,'assemble_climbs',key,[version_id,generation],queue='delivery',delay=60)
                audit(db,None,'rocksuite.assembly.deferred',version_id,
                      {'generation':generation,'reason':type(error).__name__,'retryWorkflowId':key})
        logging.getLogger(__name__).warning('Climb assembly %s generation %s deferred: %s',
                                          version_id,generation,type(error).__name__)


def reconcile_inventory(db,version,owner,*,publication_job=None):
    from .climb_publication import observation
    imported = {item['id'] for item in owner['imports']}
    revisions = {r['id']: r['revision'] for state in owner.get('records', ()) for r in (state['record'],)
                 if r['id'] in imported and 'revision' in r and r.get('visibility') == 'PUBLIC'}
    prior = db.execute('SELECT inventory,source_record_revisions,publication_observation FROM climb_reconciliation WHERE source_id=%s',
                       (version['source_id'],)).fetchone()
    observed = observation(db,version,owner)
    saved = db.execute('''INSERT INTO climb_reconciliation(source_id,inventory,source_record_revisions,publication_observation,checked_at) VALUES(%s,%s,%s,%s,now())
        ON CONFLICT(source_id) DO UPDATE SET inventory=excluded.inventory,source_record_revisions=excluded.source_record_revisions,
            publication_observation=excluded.publication_observation,checked_at=excluded.checked_at
        WHERE climb_reconciliation.inventory IS DISTINCT FROM excluded.inventory
        OR climb_reconciliation.source_record_revisions IS DISTINCT FROM excluded.source_record_revisions
        OR climb_reconciliation.publication_observation IS DISTINCT FROM excluded.publication_observation
        OR climb_reconciliation.checked_at<now()-interval '10 minutes' ''',(version['source_id'],Jsonb(owner['imports']),Jsonb(revisions),Jsonb(observed) if observed is not None else None))
    if version.get('media_type')=='application/zip':
        from .source_imports import enabled
        if enabled():
            from .documentary_publication import wake
            previous = ((prior or {}).get('publication_observation') or {})
            after = (observed or {}).get('documentaryHeads',{})
            before = previous.get('documentaryHeads',{}) if previous.get('sourceVersion')==str(version['id']) else {}
            if before!=after and saved.rowcount:
                changed = {cid for cid in before.keys()|after.keys() if before.get(cid)!=after.get(cid)}
                wake(db,version['id'],changed,exclude=publication_job)
    # Only a source that already had a ledger gets new clocks. The first stored
    # inventory is the history we already count, not a burst of new deliveries.
    if prior:
        from .progress import mark_many, owner_outcome_marks
        mark_many(db, owner_outcome_marks(prior['inventory'], prior['source_record_revisions'], owner['imports'], revisions))


SEAL_CHECK_SECONDS = 120


def verify_before_post(db,row):
    key=str(row['id'])
    proof(db,{'schemaVersion':1,'contract':'rocksuite.climb-seal.request.v1','idempotencyKey':key,
              'payloadSha256':row['payload_sha256']},recent=False)
    if row['payload']['operation'] in ('UPSERT','WITHDRAW'):
        db.execute('''INSERT INTO climb_seal_checks(outbox_id,payload_sha256,dependency_sha256)
            SELECT %s,%s,dependency_sha256 FROM climb_assemblies WHERE id=%s
            ON CONFLICT(outbox_id) DO UPDATE SET payload_sha256=excluded.payload_sha256,
              dependency_sha256=excluded.dependency_sha256,checked_at=now()''',(key,row['payload_sha256'],row['assembly_id']))


def proof(db, body, *, recent=True):
    """The producer seal for one queued climb delivery, after verifying it again.

    The delivery verifies everything just before posting and records that check;
    the owner's seal request for the same payload and dependency state within the
    seal lifetime then returns at once (``recent``). Repeating the full proof there
    exceeded the owner's 10 s budget (Cabo, 2026-11-15: 15 s for 24 approvals)."""
    if set(body) != {'schemaVersion', 'contract', 'idempotencyKey', 'payloadSha256'} or body['contract'] != 'rocksuite.climb-seal.request.v1' or body['schemaVersion'] != 1:
        raise ValueError('invalid_climb_seal_request')
    row = db.execute('SELECT * FROM climb_outbox WHERE id=%s AND payload_sha256=%s', (body['idempotencyKey'], body['payloadSha256'])).fetchone()
    if not row or row['state'] == 'superseded' or wire_digest(row['payload']) != row['payload_sha256']:
        raise ValueError('climb_seal_unavailable')
    # A short-lived seal from before the display policy changed must not let
    # an already queued original-with-ink bypass the new preparation gate.
    if row['payload']['operation'] == 'UPSERT' and any(media.get('preparation', {}).get('outcome') == 'ORIGINAL_PRESERVED'
           for record in row['payload'].get('records', [])
           for media in record.get('fields', {}).get('media', [])):
        raise EvidenceChanged('topo_preparation_policy')
    if row['payload']['operation']=='UPSERT' and row['payload']['assembly'].get('rulesVersion', 0)>=7:
        from .climb_approach_routing import assert_current_delivery
        comparison = db.execute('SELECT candidate FROM climb_assemblies WHERE id=%s',
                                (row['assembly_id'],)).fetchone()
        if comparison and not comparison['candidate'].get('retraction'):
            assert_current_delivery(db,row['version_id'],comparison['candidate'])
    if row['payload']['operation']=='UPSERT':
        from .source_location_evidence import hints,check as check_location_hint
        if any(hints(row['payload'])):
            assembly=db.execute('SELECT candidate FROM climb_assemblies WHERE id=%s',(row['assembly_id'],)).fetchone()
            if not assembly:
                raise EvidenceChanged('location_hint_evidence')
            if not assembly['candidate'].get('retraction'):
                try:
                    if not check_location_hint(db,row):
                        raise EvidenceChanged('location_hint_evidence')
                except ValueError as error:
                    raise EvidenceChanged('location_hint_evidence') from error
    # A withdrawal is verified the same way just before posting (snapshot, graph, authorization); repeating it
    # here exceeded the owner's 10 s seal budget for a 2,000-record source (2026-11-19).
    if recent and row['payload']['operation'] in ('UPSERT', 'WITHDRAW'):
        candidate = db.execute('SELECT * FROM climb_assemblies WHERE id=%s', (row['assembly_id'],)).fetchone()
        checked = candidate and candidate['state'] == 'ready' and db.execute('''SELECT 1 FROM climb_seal_checks
            WHERE outbox_id=%s AND payload_sha256=%s AND dependency_sha256=%s
            AND checked_at>now()-%s*interval '1 second' ''',
            (row['id'], row['payload_sha256'], candidate['dependency_sha256'], SEAL_CHECK_SECONDS)).fetchone()
        if checked:
            from .system_submitter import authorize
            references = {a['requestId']:a for a in row['payload']['approvals']}
            if references:
                grants = db.execute("""SELECT id,authorization_id,payload_sha256,
                        payload->>'submittedByPrincipalId' AS principal,payload->>'sourceId' AS source,
                        payload->>'sourceDocumentId' AS edition,payload->>'sourceSha256' AS original
                    FROM decision_requests WHERE id=ANY(%s::uuid[]) AND input->>'issuer'='PLATFORM'""",
                    (list(references),)).fetchall()
                for g in grants:
                    ref=references[str(g['id'])]
                    if ref['actorId']!=g['principal'] or ref['payloadSha256']!=g['payload_sha256'] or ref['authorizationId']!=str(g['authorization_id']):
                        raise EvidenceChanged('approval_binding')
                    authorize({'idempotencyKey':ref['requestId'],'submittedByPrincipalId':g['principal'],
                        'sourceId':g['source'],'sourceDocumentId':g['edition'],'sourceSha256':g['original']},
                        g['payload_sha256'],g['authorization_id'])
            return seal(row, candidate)
    owner=snapshot(str(row['source_id']))
    try:compiler('validateGraph',{'payload':row['payload'],'snapshot':owner})
    except ValueError as error:
        raise CompilerFailure('climb_owner_changed', getattr(error, 'detail', None) or str(error)) from error
    candidate = db.execute('SELECT * FROM climb_assemblies WHERE id=%s', (row['assembly_id'],)).fetchone()
    if not candidate or candidate['state'] != 'ready':
        raise ValueError('climb_processing_pending')
    if row['payload']['operation']=='WITHDRAW':
        withdrawal=row['payload']['withdrawal']
        if withdrawal['kind']=='PENDING_COMPLETION':
            # Rules 5: the accepted head must still fall short of a complete climb.
            from .pending_completion import verify as verify_pending
            verify_pending(db,str(row['source_id']),owner,row['payload'])
        elif withdrawal['kind']=='SOURCE_RETIRED':
            w=db.execute('SELECT w.* FROM climb_withdrawal_requests w JOIN sources s ON s.id=w.source_id WHERE w.source_id=%s AND s.retired_at IS NOT NULL',(row['source_id'],)).fetchone()
            if not w or withdrawal!={'kind':'SOURCE_RETIRED','requestId':str(w['id']),'actorId':str(w['actor_id']),'reason':w['reason']}:
                raise ValueError('climb_withdrawal_authorization_changed')
        else:
            subject=candidate['candidate']['withdrawalSubjectId']
            r=retracted_climbs(approved_rows(db,row['version_id'],[subject])).get(subject)
            if not r or not processing_gate(db,row['version_id'],[subject]) or [str(r['revision_id'])]!=candidate['candidate']['evidenceRevisionIds'] or withdrawal!=dict(kind='CLIMB_RETRACTED',requestId=str(r['request_id']),actorId=str(r['actor_id']),reason=r['payload']['retractionReason']):
                raise EvidenceChanged('withdrawal_evidence')
            from .review import proof as review_proof
            review_proof(db,{'idempotencyKey':str(r['request_id']),
                'payloadSha256':r['payload_sha256'],'authorizationId':str(r['authorization_id'])})
        return seal(row,candidate)
    if source_rebuild_held(db,row['source_id']):raise ValueError('climb_source_rebuild_held')
    if db.execute('SELECT 1 FROM climb_withdrawal_requests WHERE source_id=%s',(row['source_id'],)).fetchone():raise EvidenceChanged('source_withdrawal')
    if candidate['candidate'].get('retraction'):
        # Exactly its base delivery minus values still held: the new-evidence gates below guard nothing here.
        from .climb_retraction import verify as verify_retraction
        verify_retraction(db,row,candidate['candidate'])
        return seal(row,candidate)
    from .climb_processing import declared_pending
    if not processing_gate(db, row['version_id'], settlement_subjects(candidate['candidate'])) and not declared_pending(candidate['candidate'],'source_review'):
        raise ValueError('climb_processing_pending')
    if not inventory_current(db, row['version_id'], candidate['candidate']):
        raise EvidenceChanged('inventory')
    from .climb_proposals import review_held
    if review_held(db, row['version_id'], row['source_id'], candidate['candidate']):
        raise EvidenceChanged('human_review')
    from .climb_approach_routing import verify_receipts
    verify_receipts(db, row['version_id'], candidate['candidate'])
    deps=candidate['candidate']['dependencies']
    from .climb_work import media as climb_media,outline_structure
    outlined=set(candidate['candidate'].get('outlineSubjects') or [])
    evidence=candidate['candidate'].get('outlineEvidence') or {}
    current = bound_rows(db, row['version_id'], candidate['candidate'])
    if sorted(str(r['revision_id']) for r in current if r['payload']['sourceSubjectId'] in deps)!=candidate['candidate']['evidenceRevisionIds']:
        raise EvidenceChanged('fact_revisions')
    version_row=db.execute('SELECT * FROM versions WHERE id=%s',(row['version_id'],)).fetchone()
    from .reader_delivery import assessed_scope, recheck as check_reader_delivery
    if not check_reader_delivery(db,version_row,candidate['candidate'],current,owner):
        raise EvidenceChanged('reader_pending_evidence')
    media,pending=climb_media(db,version_row,[d for d in deps if d not in outlined or d in evidence],
                              outline_structure(db,version_row),evidence=evidence)
    if (set(pending)&set(deps) and not declared_pending(candidate['candidate'],'topo_render')) or wire_digest([m for m in media if m['subjectId'] in deps])!=candidate['candidate']['mediaSha256']:
        raise EvidenceChanged('media')
    if row['payload']['records'][0]['fields']['climb']['omissions']:
        from .climb_assessment import omissions
        version=db.execute('SELECT * FROM versions WHERE id=%s AND current',(row['version_id'],)).fetchone()
        bound = candidate['candidate']
        assessed=omissions(db,version,assessed_scope(bound) if bound.get('readerDelivery') else bound,
                           str(row['assembly_id']),plan=False) if version else None
        if assessed!=row['payload']['records'][0]['fields']['climb']['omissions']:raise EvidenceChanged('omissions')
    if not version_row['capture_closed'] and version_row['media_type']=='application/zip':
        from .website_sector_capture import current as current_sector
        for record in row['payload']['records']:
            fields = record['fields']
            maps = fields.get('container', {}).get('guideMaps', {})
            if fields['kind'] != 'SECTOR' or maps.get('status') != 'ABSENT':
                continue
            scope = current_sector(db,version_row,{'records':[record]})
            verification = db.execute('''SELECT input->'sectorCapture' AS scope FROM units WHERE id=%s
                AND version_id=%s AND kind='climb_verify_absence' AND receipt->>'absenceVerified'='true' ''',
                (maps['assessment']['assessmentId'],row['version_id'])).fetchone()
            if (not scope or not scope['complete'] or not verification or not verification['scope'] or
                    verification['scope']['evidenceSha256'] != scope['evidenceSha256']):
                raise EvidenceChanged('sector_map_omission')
    if candidate['candidate'].get('requirementProofs') is not None:
        from .climb_requirements import proofs
        expected=candidate['candidate']['requirementProofs']
        if proofs(db,[r['id'] for r in expected])!=expected:
            raise EvidenceChanged('requirement_proofs')
    actual={str(r['request_id']):r for r in current if r['payload']['sourceSubjectId'] in deps}
    if {a['requestId'] for a in row['payload']['approvals']}!=set(actual):raise EvidenceChanged('approval_set')
    for approval in row['payload']['approvals']:
        r=actual[approval['requestId']]
        if approval['kind']!=('SYSTEM' if r['automatic'] else 'HUMAN') or approval['actorId']!=str(r['actor_id']) or approval['authorizationId']!=str(r['authorization_id']) or approval['payloadSha256']!=r['payload_sha256']:
            raise EvidenceChanged('approval_binding')
    from .review import proof as review_proof
    for approval in row['payload']['approvals']:
        review_proof(db, {'idempotencyKey': approval['requestId'], 'payloadSha256': approval['payloadSha256'], 'authorizationId': approval['authorizationId']})
    return seal(row,candidate)


def seal(row,candidate):
    now = datetime.now(timezone.utc)
    unsigned = {'schemaVersion': 1, 'contract': 'rocksuite.climb-seal.v1', 'idempotencyKey': str(row['id']),
        'payloadSha256': row['payload_sha256'], 'assemblyId': str(row['assembly_id']),
        'dependencySha256': candidate['dependency_sha256'], 'generatedAt': now.isoformat(), 'expiresAt': (now+timedelta(seconds=120)).isoformat()}
    from .reader_delivery import pending_photo_bindings, pending_assessment_bindings
    try:
        bindings = pending_photo_bindings(candidate.get('candidate') or {},row.get('payload') or {})
    except ValueError as error:
        raise EvidenceChanged('reader_pending_photo_binding') from error
    if bindings:
        unsigned['pendingPhotoBindings'] = bindings
    try:
        assessed=pending_assessment_bindings(candidate.get('candidate') or {},row.get('payload') or {})
    except ValueError as error:
        raise EvidenceChanged('reader_pending_assessment_binding') from error
    if assessed:
        unsigned['pendingAssessmentBindings']=assessed
    return {**unsigned, 'evidenceSha256': wire_digest(unsigned)}


def retained_path_revision(prior, state, key, record, aliases):
    """An identical accepted shared path needs no new contribution revision.

    Preserve local tentative revision watermarks; the outgoing unchanged
    context can cite the proven exact active owner source contribution. No
    reuse for changed values, missing prior acknowledgment, aliases/replaces
    or a different source claim.
    """
    if (not prior or not state or state['record'].get('stage')=='ARCHIVED' or
            record.get('fields',{}).get('kind')!='PATH_SEGMENT' or record.get('replaces') or
            'referenceRevision' in record or state['record'].get('id')!=record['id'] or
            state['record'].get('kind')!='PATH_SEGMENT'):
        return None
    current=[c for c in state.get('contributions',()) if c.get('key')==key]
    if len(current)!=1:
        return None
    claim,=current
    revision=claim.get('revision')
    if (type(revision) is not int or revision<=0 or
            claim.get('withdrawn') is not False or claim.get('fields')!=record['fields'] or
            claim.get('claimIds')!=record.get('evidenceIds') or
            any(claim.get(k)!=record.get(k) for k in ('publicationDate','assertedFields','unverified'))):
        return None
    mapping=dict(aliases)
    if any(mapping.get(alias)!=record['id'] for alias in record.get('aliases',())):
        return None
    if not any(c.get('mode')=='TRACE' and isinstance(c.get('gaps'),list) for c in record['fields'].get('traceComparisons',())):
        return None
    acknowledged=prior.get('accepted_revision')
    if acknowledged==revision:
        return revision
    # Owner can acknowledge an exact same-content context while deliberately
    # leaving its authoritative contribution revision unchanged (a no-op).
    # If our latest content is independently receipted, retain that exact
    # outbound revision without incrementing the invisible context again.
    if (type(acknowledged) is int and acknowledged>revision and prior.get('revision')==acknowledged and
            prior.get('content_sha256')==wire_digest(record)):
        return acknowledged
    return None


def record_revision(prior, accepted, key, hashed):
    """The contribution revision to send for one record.

    The owner refuses a revision below its own, and an equal revision with other contents. Withdrawing a
    contribution raises its revision by one, and once no live contribution names this source the owner leaves
    the record out of the assembly snapshot. A hidden record therefore goes out at least two above the last
    revision the owner accepted. Cabo, 2026-11-19: four withdrawn approaches were re-sent at revision 2
    against the owner's 3 and refused 130 times as "A supporting record changed after assembly".
    A visible withdrawn contribution is raised once, not again on every assembly."""
    mine = [c for c in (accepted or {}).get('contributions', []) if c['key'] == key]
    owner = max([c['revision'] for c in mine], default=0)
    base = max(prior['revision'] if prior else 0, owner)
    floor = prior['accepted_revision'] + 2 if accepted is None and prior and prior.get('accepted_revision') else 0
    if not prior or prior['content_sha256'] != hashed:
        return max(base + 1, floor)
    if any(c['withdrawn'] for c in mine) and base <= owner:
        return owner + 1
    return max(base, floor)


def accepted(db,row,receipt):
    """Record the owner's acceptance; the caller asks for assembly once this has committed."""
    compiler('receipt',receipt)
    if any(receipt[k]!=row['payload'][k] for k in ('idempotencyKey','climbId','revisionId','revision','operation')) or receipt['payloadSha256']!=row['payload_sha256']:
        raise RuntimeError('climb_receipt_mismatch')
    from .climb_assets import acknowledge_maps
    acknowledge_maps(db,row['payload'])
    saved = db.execute("UPDATE climb_outbox SET state='delivered',receipt=%s,error_code=NULL,delivered_at=now() WHERE id=%s AND state<>'delivered'",(Jsonb(receipt),row['id']))
    from .source_imports import enabled
    if enabled() and saved.rowcount:
        from .documentary_publication import wake
        wake(db,row['version_id'],{row['climb_id']})
    # The owner now holds these revisions. A withdrawal accepts only the climb's own record.
    for record in row['payload']['records']:
        if 'referenceRevision' in record or receipt['operation']=='WITHDRAW' and record['id']!=row['payload']['climbId']:
            continue
        db.execute('''UPDATE climb_record_revisions SET accepted_revision=greatest(coalesce(accepted_revision,0),%s)
            WHERE source_id=%s AND record_id=%s''',(record['revision'],row['source_id'],record['id']))
    if receipt['operation']=='WITHDRAW' and (row['payload'].get('withdrawal') or {}).get('kind')=='PENDING_COMPLETION':
        # Withheld, not finished: the climb keeps working toward a complete delivery.
        db.execute('''UPDATE climb_work SET state='pending',generation=generation+1,last_progress_at=now(),updated_at=now()
            WHERE source_id=%s AND climb_id=%s''',(row['source_id'],row['climb_id']))
        candidate=db.execute('SELECT subject_id FROM climb_assemblies WHERE id=%s',(row['assembly_id'],)).fetchone()
        return [str(candidate['subject_id'])] if candidate else None
    from .climb_retraction import is_retraction
    if receipt['operation']=='UPSERT' and is_retraction(db,row['assembly_id']):
        # The owner holds the climb minus its held values; its work still waits for what it waited for.
        return None
    db.execute('''UPDATE climb_work SET state=%s,last_progress_at=now(),updated_at=now()
        WHERE source_id=%s AND climb_id=%s AND state<>%s''',
        ('imported' if receipt['operation']=='UPSERT' and receipt['complete'] else 'pending' if receipt['operation']=='UPSERT' else 'withdrawn',row['source_id'],row['climb_id'],
         'imported' if receipt['operation']=='UPSERT' and receipt['complete'] else 'pending' if receipt['operation']=='UPSERT' else 'withdrawn'))
    candidate=db.execute('SELECT subject_id FROM climb_assemblies WHERE id=%s',(row['assembly_id'],)).fetchone()
    return [str(candidate['subject_id'])] if candidate else None


def wake(row, *, subjects=None, climb_id=None):
    """Ask for assembly after a delivery outcome has committed, in its own transaction.

    The source's assembly request row is shared by all of its work. Waiting for it
    inside the outcome's transaction once timed out and rolled the outcome back, so a
    superseded revision stayed waiting with no attempt scheduled and held every later
    revision of its climb (Cabo da Roca, 2026-11-15). The climb itself is still woken
    when the shared row stays busy."""
    try:
        with connect() as db:
            db.execute("SET LOCAL statement_timeout='20s'")
            request(db, row['version_id'], subjects=subjects, climb_id=climb_id)
    except Exception as error:
        logging.getLogger(__name__).warning('climb delivery %s wake deferred: %s', row['id'], type(error).__name__)
        with connect() as db:
            db.execute('''UPDATE climb_work SET generation=generation+1,updated_at=now()
                WHERE source_id=%s AND (climb_id=%s OR subject_id::text=ANY(%s))''',
                (row['source_id'], row['climb_id'], list(subjects or [])))


# A pending or waiting delivery older than this with no scheduled attempt is resumed.
RESUME_AFTER_MINUTES = 10


def resume_deliveries(db):
    """Every pending or waiting climb delivery keeps a scheduled attempt.

    A delivery whose own failure handling could not commit ended without a next
    attempt; its waiting revision then held every later revision of the climb.
    Resuming repeats only the ordinary delivery: the receipt lookup, freshness
    checks and seal decide again.

    Scheduled deliveries and this window's resumes are excluded before the
    bound: otherwise 64 older, scheduled rows hide every stranded one behind
    them."""
    from .climb_execution import DELIVERY
    queues = [DELIVERY, 'delivery', 'climbs']
    active = sorted({w['workflow_uuid'].split(':')[1] for w in db.execute('''SELECT workflow_uuid FROM dbos.workflow_status
        WHERE queue_name=ANY(%s) AND status IN ('ENQUEUED','PENDING')
        UNION ALL SELECT workflow_uuid FROM dbos.workflow_status WHERE status='DELAYED' AND queue_name=ANY(%s)''',
        (queues, queues)).fetchall() if w['workflow_uuid'].startswith('deliver-climb:')})
    window = int(time.time())//(RESUME_AFTER_MINUTES*60)
    rows = db.execute('''SELECT o.id,o.attempt FROM climb_outbox o WHERE o.state IN ('pending','waiting')
        AND o.created_at<now()-%s*interval '1 minute' AND NOT o.id::text=ANY(%s::text[])
        AND NOT EXISTS(SELECT 1 FROM dbos.workflow_status w
            WHERE w.workflow_uuid='deliver-climb:'||o.id::text||':'||o.attempt::text||':resumed:'||%s::text)
        ORDER BY o.created_at LIMIT 64''', (RESUME_AFTER_MINUTES, active, window)).fetchall()
    resumed = []
    for row in rows:
        key = f"deliver-climb:{row['id']}:{row['attempt']}:resumed:{window}"
        enqueue(db, 'deliver_climb', key, [str(row['id']), row['attempt']], queue=DELIVERY)
        resumed.append(str(row['id']))
    if resumed:
        audit(db, None, 'rocksuite.climb_delivery.resumed', None, {'deliveries': resumed, 'reason': 'no_scheduled_attempt'})
    return resumed


def retraction_row(db,row):
    """A delivered retraction wakes nothing: its climb's work is unchanged, and a wake without subjects would ask
    for the whole version."""
    from .climb_retraction import is_retraction
    return is_retraction(db,row['assembly_id'])


@DBOS.step(name='deliver_rocksuite_climb_once')
def deliver_once(delivery_id, attempt):
    with connect() as db:
        row = db.execute('SELECT * FROM climb_outbox WHERE id=%s', (delivery_id,)).fetchone()
        if not row or row['state'] in ('delivered', 'superseded'):
            return
        if owner_deliveries_paused(db):
            enqueue(db, 'deliver_climb', f'deliver-climb:{delivery_id}:held:{int(time.time())//300}', [delivery_id, attempt], queue='climb-delivery', delay=300)
            return
        rest = owner_pacing_wait(db)
        if rest:
            enqueue(db, 'deliver_climb', f'deliver-climb:{delivery_id}:paced:{int(time.time())}', [delivery_id, attempt], queue='climb-delivery', delay=rest)
            return
    try:
        # An acknowledgement lost after acceptance is reconciled before source
        # freshness checks. The receipt proves past acceptance, never new approval.
        with httpx.Client(timeout=30,follow_redirects=False) as client:
            response=client.get(os.environ['ROCKDB_APPROVED_DELIVERY_ORIGIN']+'/v1/climbing/climb-deliveries/'+delivery_id+'/receipt',
                params={'payloadSha256':row['payload_sha256']},headers={'authorization':'Bearer '+token('ROCKDB_APPROVED_DELIVERY_TOKEN_FILE')})
        if response.is_success:
            with connect() as db:subjects=accepted(db,row,checked_json(response));quiet=retraction_row(db,row)
            if not quiet:wake(row,subjects=subjects)
            return
        if response.status_code!=404:raise RuntimeError('climb_receipt_lookup_pending')
        from . import owner_delivery_refusal
        if row.get('error_code')==owner_delivery_refusal.RULE_RECEIPT_PENDING:
            with connect() as db:
                witness=owner_delivery_refusal.retained(db,row['id'])
                if not witness or not owner_delivery_refusal.settle_rule(db,row,witness):
                    return
                if witness['reason']==owner_delivery_refusal.DOCUMENTARY_DISABLED and owner_delivery_refusal.documentary_payload(row):
                    enqueue(db,'deliver_climb',f'deliver-climb:{delivery_id}:documentary:{attempt+1}',[delivery_id,attempt+1],
                            queue=DELIVERY,delay=owner_delivery_refusal.CAPABILITY_RECHECK_SECONDS)
                    return
                quiet=retraction_row(db,row)
            if not quiet:wake(row,climb_id=row['climb_id'])
            return
        if row.get('error_code')==owner_delivery_refusal.DOCUMENTARY_HELD:
            from .reader_delivery_capabilities import documentary_state
            with connect() as db:
                if not owner_delivery_refusal.verified_documentary_hold(db,row):
                    return
            with httpx.Client(timeout=3,follow_redirects=False) as cap_client:
                state=documentary_state(cap_client,os.environ['ROCKDB_APPROVED_DELIVERY_ORIGIN'],
                    {'authorization':'Bearer '+token('ROCKDB_APPROVED_DELIVERY_TOKEN_FILE')})
            if state!='enabled':
                with connect() as db:
                    enqueue(db,'deliver_climb',f'deliver-climb:{delivery_id}:documentary:{attempt+1}',[delivery_id,attempt+1],
                            queue=DELIVERY,delay=owner_delivery_refusal.CAPABILITY_RECHECK_SECONDS)
                return
        compiler('validate', row['payload'])
        with connect() as db:
            verify_before_post(db,row)
            ids = [s['sourceDocumentId'] for s in row['payload']['sources']]
            missing = db.execute('''SELECT v.* FROM versions v WHERE id=ANY(%s::uuid[])
                AND NOT EXISTS(SELECT 1 FROM source_copy_receipts r WHERE r.version_id=v.id) ORDER BY id LIMIT 1''', (ids,)).fetchone()
        if missing:
            receipt = source_copy(missing)
            if receipt:
                with connect() as db:
                    db.execute('INSERT INTO source_copy_receipts(version_id,receipt) VALUES(%s,%s) ON CONFLICT DO NOTHING', (missing['id'], Jsonb(receipt)))
            raise RuntimeError('source_copy_pending')
        with httpx.Client(timeout=120, follow_redirects=False) as client:
            response=send_contribution(client,os.environ['ROCKDB_APPROVED_DELIVERY_ORIGIN'],
                {'authorization':'Bearer '+token('ROCKDB_APPROVED_DELIVERY_TOKEN_FILE')},row['payload'],row['payload_sha256'])
            refusal=response.json() if response.status_code in (409,422) and len(response.content)<65536 else {}
            if response.status_code==409 and refusal.get('error') in ('climb_revision_conflict','SOURCE_REVISION_CONFLICT','DELIVERY_CONFLICT','climb_context_withdrawal_required'):
                # Keep the owner's own reason: three complete Cabo climbs were superseded 130 times on 2026-11-19
                # with nothing but this code to show for it.
                error=RuntimeError('climb_owner_changed');error.detail=json.dumps(refusal,sort_keys=True)[:DETAIL_BYTES]
                raise error
            # The owner's rules (shared package 2.1.0) or its approach ledger refused the
            # assembled climb. Retrying the same envelope cannot succeed.
            if response.status_code==422 and refusal_code(refusal)==UNVERIFIED_DISABLED:
                raise RuntimeError(UNVERIFIED_DISABLED)
            if terminal_refusal(response.status_code, refusal):
                if response.status_code==409 and refusal_code(refusal)=='approach_valhalla_verification_required':
                    from . import owner_delivery_refusal
                    witness=owner_delivery_refusal.approach(response.status_code,
                        owner_delivery_refusal.response_body(response),row)
                    error=CompilerFailure('climb_rules_refused',json.dumps({'error':owner_delivery_refusal.APPROACH}))
                    error.owner_refusal=witness
                    raise error
                from . import owner_delivery_refusal
                detail=owner_delivery_refusal.rule_detail(refusal)
                if detail is not None:
                    error=CompilerFailure('climb_rules_refused',json.dumps(detail,sort_keys=True))
                    error.owner_refusal=owner_delivery_refusal.rule(response.status_code,refusal,row)
                    if error.owner_refusal:
                        try:
                            latest=client.get(os.environ['ROCKDB_APPROVED_DELIVERY_ORIGIN']+'/v1/climbing/climb-deliveries/'+delivery_id+'/receipt',
                                params={'payloadSha256':row['payload_sha256']},headers={'authorization':'Bearer '+token('ROCKDB_APPROVED_DELIVERY_TOKEN_FILE')})
                            if latest.is_success:
                                with connect() as db:subjects=accepted(db,row,checked_json(latest));quiet=retraction_row(db,row)
                                if not quiet:wake(row,subjects=subjects)
                                return
                        except (ValueError,RuntimeError,httpx.HTTPError):
                            latest=None
                        if latest is None or latest.status_code!=404:
                            from .owner_delivery_refusal import RULE_RECEIPT_PENDING
                            with connect() as db:
                                if owner_delivery_refusal.retain_pending_rule(db,row,error.owner_refusal):
                                    documentary=(error.owner_refusal['reason']==owner_delivery_refusal.DOCUMENTARY_DISABLED
                                                 and owner_delivery_refusal.documentary_payload(row))
                                    enqueue(db,'deliver_climb',f'deliver-climb:{delivery_id}:{attempt+1}',[delivery_id,attempt+1],
                                            queue=DELIVERY,delay=owner_delivery_refusal.CAPABILITY_RECHECK_SECONDS if documentary else retry_delay(RULE_RECEIPT_PENDING,attempt))
                            return
                        if (error.owner_refusal['reason']==owner_delivery_refusal.DOCUMENTARY_DISABLED and
                                owner_delivery_refusal.documentary_payload(row)):
                            with connect() as db:
                                if owner_delivery_refusal.hold_documentary(db,row,error.owner_refusal):
                                    enqueue(db,'deliver_climb',f'deliver-climb:{delivery_id}:documentary:{attempt+1}',[delivery_id,attempt+1],
                                            queue=DELIVERY,delay=owner_delivery_refusal.CAPABILITY_RECHECK_SECONDS)
                            return
                    raise error
                raise CompilerFailure('climb_rules_refused', json.dumps(refusal,sort_keys=True)[:DETAIL_BYTES])
            receipt=checked_json(response)
        with connect() as db:subjects=accepted(db,row,receipt);quiet=retraction_row(db,row)
        if not quiet:wake(row,subjects=subjects)
        return
    except Exception as error:
        code = str(error) if isinstance(error, (ValueError, RuntimeError)) else 'climb_service_unavailable'
        if code in ('climb_evidence_changed','climb_owner_changed','invalid_rocksuite_climb','climb_rules_refused'):
            with connect() as db:
                witness=getattr(error,'owner_refusal',None)
                from . import owner_delivery_refusal
                if witness and witness.get('contract')==owner_delivery_refusal.RULE_CONTRACT:
                    # A real terminal rule refusal cannot supersede a concurrent
                    # successful receipt or another immutable sealed body.
                    if not owner_delivery_refusal.supersede_rule(db,row,witness):
                        return
                    quiet=retraction_row(db,row)
                else:
                    db.execute("UPDATE climb_outbox SET state='superseded',error_code=%s WHERE id=%s", (code, delivery_id))
                    if witness:
                        owner_delivery_refusal.retain(db,row,witness)
                if not witness or witness.get('contract')!=owner_delivery_refusal.RULE_CONTRACT:
                    audit(db,None,'rocksuite.climb_delivery.superseded',delivery_id,
                          {'reason':code,**({'check':error.check} if isinstance(error,EvidenceChanged) else {}),
                           **({'detail':error.detail} if getattr(error,'detail',None) else {})})
                    quiet=retraction_row(db,row)
            if not quiet:wake(row,climb_id=row['climb_id'])
            return
        with connect() as db:
            if row.get('error_code') in ('owner_rule_refusal_receipt_pending','owner_documentary_capability_held'):
                code=row['error_code']
            db.execute("UPDATE climb_outbox SET state='waiting',attempt=%s,error_code=%s WHERE id=%s AND state IN ('pending','waiting')", (attempt+1, code[:200], delivery_id))
            enqueue(db, 'deliver_climb', f'deliver-climb:{delivery_id}:{attempt+1}', [delivery_id, attempt+1], queue='climb-delivery', delay=retry_delay(code, attempt))
