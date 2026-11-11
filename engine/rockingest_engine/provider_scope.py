"""A bounded, immutable call to one already configured route.

This is an optional constraint for operator evidence reads. It supplies no
credentials, changes no settings, and grants no source review authority.
"""
from datetime import datetime, timezone
import re
from uuid import UUID

from .db import digest

PROTOCOL = 'bounded-provider-call-v1'
# Match the existing quality-first bounds in provider._invoke. The fresh saved
# setting below can only narrow this ceiling; it never expands a reviewed scope.
MAX_CALL_SECONDS = 1800
FIELDS = {'protocol', 'scopeId', 'settingsRevision', 'connectionId', 'choice',
          'credentialGenerationSha256', 'task', 'inputSha256', 'source', 'pages',
          'facts', 'expiresAt', 'maximumAttempts', 'callSeconds', 'outputTokens'}


def configured_limits(value):
    if (not isinstance(value, dict) or set(value) != {'callSeconds', 'outputTokens'} or
            type(value['callSeconds']) is not int or not 30 <= value['callSeconds'] <= MAX_CALL_SECONDS or
            type(value['outputTokens']) is not int or not 1024 <= value['outputTokens'] <= 65536):
        raise RuntimeError('provider_scope_limits_invalid')
    return value


def invocation_digest(task, prompt, schema, image_blob=None, image_region=None, *, image_blobs=None,
                      image_detail=None, structured_input=None):
    """SHA256 of canonical JSON for every semantic invoke argument, before scope metadata."""
    return digest({'task': task, 'prompt': prompt, 'schema': schema, 'image': image_blob,
                   'imageRegion': image_region, 'images': image_blobs, 'imageDetail': image_detail,
                   'structuredInput': structured_input})


def bind_invocation(scope, task, prompt, schema, job_id, image_blob=None, image_region=None, *,
                    image_blobs=None, image_detail=None, structured_input=None):
    # First bounded reader accepts only the immutable original page images.
    # A future crop protocol needs its own retained, validated derivation.
    # The inventory's inspection requirement is metadata bound into the exact
    # invocation digest; it grants no crop, candidate or publication authority.
    inspection_only = (task == 'topo_extraction' and isinstance(structured_input, dict)
                       and set(structured_input) == {'stage', 'requireImageInspection'}
                       and structured_input['stage'] == 'source_map_inventory'
                       and structured_input['requireImageInspection'] is True)
    if (str(job_id) != scope['scopeId'] or image_blob is not None or image_region is not None or
            image_detail is not None or (structured_input is not None and not inspection_only) or
            image_blobs != [p['imageBlob'] for p in scope['pages']] or
            invocation_digest(task, prompt, schema, image_blob, image_region, image_blobs=image_blobs,
                image_detail=image_detail, structured_input=structured_input) != scope['inputSha256']):
        raise RuntimeError('provider_scope_input_mismatch')


def validate(scope, task, attempt):
    if not isinstance(scope, dict) or set(scope) != FIELDS or scope['protocol'] != PROTOCOL:
        raise RuntimeError('provider_scope_invalid')
    try:
        UUID(scope['scopeId']); UUID(scope['connectionId'])
        expires = datetime.fromisoformat(scope['expiresAt'].replace('Z', '+00:00'))
        if expires.tzinfo is None:
            raise ValueError()
    except (TypeError, ValueError, AttributeError):
        raise RuntimeError('provider_scope_invalid') from None
    if (scope['task'] != task or task not in ('topo_extraction', 'topo_verification') or
            type(attempt) is not int or attempt != 0 or type(scope['maximumAttempts']) is not int or scope['maximumAttempts'] != 1 or
            type(scope['settingsRevision']) is not int or scope['settingsRevision'] < 1 or
            type(scope['callSeconds']) is not int or not 30 <= scope['callSeconds'] <= MAX_CALL_SECONDS or
            type(scope['outputTokens']) is not int or not 1024 <= scope['outputTokens'] <= 8192 or
            not isinstance(scope['choice'], dict) or
            not isinstance(scope['source'], dict) or
            set(scope['source']) != {'id', 'versionId', 'kind', 'autoPublish', 'effectiveAutoPublish'} or
            not isinstance(scope['pages'], list) or not 1 <= len(scope['pages']) <= 4 or
            not isinstance(scope['facts'], list) or len(scope['facts']) > 32):
        raise RuntimeError('provider_scope_invalid')
    if expires <= datetime.now(timezone.utc):
        raise RuntimeError('provider_scope_expired')
    try:
        UUID(scope['source']['id']); UUID(scope['source']['versionId'])
        if scope['source']['autoPublish'] is not None and type(scope['source']['autoPublish']) is not bool:
            raise ValueError()
        if scope['source']['kind'] not in ('file', 'web') or type(scope['source']['effectiveAutoPublish']) is not bool:
            raise ValueError()
        hashes = [scope['inputSha256'], scope['credentialGenerationSha256']]
        for page in scope['pages']:
            if set(page) != {'id', 'number', 'sha256', 'imageBlob', 'width', 'height'}:
                raise ValueError()
            UUID(page['id']); hashes.extend([page['sha256'], page['imageBlob']])
            if any(type(page[k]) is not int or not 1 <= page[k] <= 20000 for k in ('width', 'height')):
                raise ValueError()
            if type(page['number']) is not int or page['number'] < 1:
                raise ValueError()
        for fact in scope['facts']:
            if set(fact) != {'id', 'factSha256', 'evidenceSha256', 'decisionsSha256'}:
                raise ValueError()
            UUID(fact['id']); hashes.extend(fact[k] for k in ('factSha256', 'evidenceSha256', 'decisionsSha256'))
        if (any(not isinstance(value, str) or not re.fullmatch('[0-9a-f]{64}', value) for value in hashes) or
                len({p['id'] for p in scope['pages']}) != len(scope['pages']) or
                len({f['id'] for f in scope['facts']}) != len(scope['facts'])):
            raise ValueError()
    except (TypeError, ValueError, KeyError, AttributeError):
        raise RuntimeError('provider_scope_invalid') from None


def current(db, scope, task, attempt, settings, *, needs_vision, read_only=False):
    """Resolve credentials only from current settings and verify exact inputs."""
    from . import connection_health, provider
    from climbing_ingest_worker.task_routing import access_checked
    validate(scope, task, attempt)
    saved = db.execute('SELECT revision,configuration,paused,interpretation_limits FROM settings WHERE id=1' +
                       ('' if read_only else ' FOR SHARE')).fetchone()
    if not saved or saved['paused']:
        raise RuntimeError('administrative_pause')
    if saved['revision'] != scope['settingsRevision'] or settings['revision'] != saved['revision']:
        raise RuntimeError('provider_scope_settings_changed')
    # The caller cannot narrow or replace global settings and keep their revision.
    if saved['configuration'] != settings['configuration']:
        raise RuntimeError('provider_scope_settings_changed')
    if 'interpretation_limits' in settings:
        configured_limits(settings['interpretation_limits'])
    limits = configured_limits(saved['interpretation_limits'])
    if any(scope[key] > limits[key] for key in ('callSeconds', 'outputTokens')):
        raise RuntimeError('provider_scope_limit_exceeded')
    policy = saved['configuration']['routing']['tasks'].get(task, {})
    if scope['choice'] not in [policy.get('primary'), *policy.get('fallbacks', [])]:
        raise RuntimeError('provider_scope_route_unavailable')
    account = next((a for a in provider.configured_accounts(saved['configuration'], scope['choice'])
                    if a['id'] == scope['connectionId']), None)
    if (account is None or not access_checked(account, scope['choice']['model'],
            scope['choice'].get('reasoningSettings', {}), needs_vision) or
            digest(connection_health.generation(account)) != scope['credentialGenerationSha256']):
        raise RuntimeError('provider_scope_route_unavailable')
    health = db.execute('SELECT state,credential_generation FROM connection_health WHERE connection_id=%s',
                        (account['id'],)).fetchone()
    if health and (health['state'] != 'available' or health['credential_generation'] != connection_health.generation(account)):
        raise RuntimeError('provider_scope_route_unavailable')
    source = scope['source']
    row = db.execute('''SELECT s.id,s.kind,s.auto_publish,s.retired_at,v.current FROM sources s
        JOIN versions v ON v.source_id=s.id WHERE s.id=%s AND v.id=%s''',
                     (source['id'], source['versionId'])).fetchone()
    if (not row or row['retired_at'] or not row['current'] or row['auto_publish'] != source['autoPublish'] or
            row['kind'] != source['kind'] or
            (row['auto_publish'] if row['auto_publish'] is not None else row['kind'] == 'file') != source['effectiveAutoPublish']):
        raise RuntimeError('provider_scope_source_changed')
    for page in scope['pages']:
        if set(page) != {'id', 'number', 'sha256', 'imageBlob', 'width', 'height'}:
            raise RuntimeError('provider_scope_invalid')
        row = db.execute('SELECT number,sha256,image_blob,width,height FROM pages WHERE id=%s AND version_id=%s',
                         (page['id'], source['versionId'])).fetchone()
        if not row or dict(row) != {k: page[v] for k, v in (
                ('number', 'number'), ('sha256', 'sha256'), ('image_blob', 'imageBlob'), ('width', 'width'), ('height', 'height'))}:
            raise RuntimeError('provider_scope_evidence_changed')
    for fact in scope['facts']:
        if set(fact) != {'id', 'factSha256', 'evidenceSha256', 'decisionsSha256'}:
            raise RuntimeError('provider_scope_invalid')
        row = db.execute('''SELECT fact_sha256,evidence_sha256,inherited_decision_id FROM facts
            WHERE id=%s AND version_id=%s AND NOT superseded AND NOT removed''',
                         (fact['id'], source['versionId'])).fetchone()
        if not row or (row['fact_sha256'], row['evidence_sha256']) != (fact['factSha256'], fact['evidenceSha256']):
            raise RuntimeError('provider_scope_facts_changed')
        decisions = db.execute('''SELECT id::text,actor_id::text,decision,fact_sha256,evidence_sha256,value,note
            FROM decisions WHERE fact_id=%s OR id=%s ORDER BY id''',
                              (fact['id'], row['inherited_decision_id'])).fetchall()
        if digest(decisions) != fact['decisionsSha256']:
            raise RuntimeError('provider_scope_decisions_changed')
    return {'connection': account, 'choice': scope['choice'], 'executionScope': scope}


def prior_matches(prior, selection, scope):
    if not prior:
        return
    before = prior.get('selection') or {}
    if (before.get('executionScope') != scope or before.get('choice') != selection['choice'] or
            (before.get('connection') or {}).get('id') != selection['connection']['id'] or
            str(prior['connection_id']) != scope['connectionId'] or
            prior['provider'] != scope['choice']['provider'] or prior['model'] != scope['choice']['model'] or
            prior['task'] != scope['task'] or prior['settings_revision'] != scope['settingsRevision']):
        raise RuntimeError('provider_scope_prior_mismatch')
