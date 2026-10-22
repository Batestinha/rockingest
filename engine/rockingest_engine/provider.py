"""Provider adapters only. No legacy scheduler, queue or approval code is used."""
from pathlib import Path
import json
from functools import partial as bind_executor
from psycopg.types.json import Jsonb

from climbing_ingest_worker.agent_runtime import AgentRequest, native_api, subscription, strict_json
from climbing_ingest_worker.codex_environment import (
    disposable_codex_directory, prepare_codex_workspace, codex_child_process_config,
)

from . import blobs
from .subscription_client import openai_subscription, IMAGE_INSPECTION_POLICY
from . import inference_capture, connection_health
from .account_health import available_accounts, provider_retry_delay, record_success, work_retry_delay
from .native_artifact import PROTOCOL as ARTIFACT_PROTOCOL
from .db import connect, stable_id, digest, canonical


def endpoint(provider, access, value):
    if access == 'subscription':
        return None
    defaults = json.loads(Path('/app/providerRegistry.json').read_text())['providers']
    return (value or defaults[provider]['endpoint']).rstrip('/')


def configured_accounts(configuration, choice):
    return [item for item in configuration['connections'] if item['enabled'] and item.get('credential_file')
        and item['provider'] == choice['provider'] and item['access_type'] == choice['accessType']
        and endpoint(item['provider'], item['access_type'], item.get('endpoint')) ==
            endpoint(choice['provider'], choice['accessType'], choice.get('endpoint'))]


def evidence_images(directory, image_blob, region=None, original_detail=None):
    image = directory / 'evidence.png'
    image.write_bytes(blobs.read(image_blob))
    if region is None:
        return (image,)
    from PIL import Image, ImageOps
    import io
    source = io.BytesIO(blobs.read(original_detail['blob'])) if original_detail else image
    crop_region = original_detail['sourceRegion'] if original_detail else region
    with Image.open(source) as saved:
        original = ImageOps.exif_transpose(saved) if original_detail else saved
        width, height = original.size
        x, y, w, h = (crop_region[key] for key in ('x', 'y', 'width', 'height'))
        crop = original.crop((int(x*width), int(y*height), min(width, round((x+w)*width)), min(height, round((y+h)*height))))
        scale = min(4, 2400/max(crop.size))
        crop = crop.resize((max(1, round(crop.width*scale)), max(1, round(crop.height*scale))), Image.Resampling.LANCZOS)
        detail = directory / 'target-region-detail.png'
        crop.save(detail)
    return image, detail


def attach_overlays(directory, images, prompt):
    """Claude and Grok clients: the controller renders candidate overlays up front.

    Each tool turn re-reads the whole prompt, so the agent should only open the
    images it needs, never draw its own diagnostics or reread the task file.
    """
    import tempfile
    from .subscription_client import candidate_diagnostics, DIRECT_ANSWER_POLICY
    task = json.loads((directory / 'task-input.json').read_bytes())
    with tempfile.TemporaryDirectory(prefix='engine-overlays-') as scratch:
        overlays, diagnostics = candidate_diagnostics(task, directory, Path(scratch) / 'overlays')
        attached = []
        for index, path in enumerate(overlays, 1):
            target = directory / f'candidate-overlay-{index}{path.suffix}'
            target.write_bytes(path.read_bytes())
            attached.append(target)
    prompt += '\n' + DIRECT_ANSWER_POLICY
    if attached:
        prompt += ('Candidate overlay images (provisional diagnostics of the current candidate drawn on the originals, '
                   'never source evidence or approval): ' + ', '.join(p.name for p in attached) + '\n')
        if diagnostics:
            prompt += json.dumps({key: value for key, value in diagnostics.items() if key != 'images'}) + '\n'
    return images + tuple(attached), prompt


def repeated_answer(text):
    """Grok can print its final answer twice verbatim; collapse only an exact repeat of invalid output."""
    try:
        strict_json(text)
        return text
    except Exception:
        stripped = text.strip() if isinstance(text, str) else ''
        try:
            _, end = json.JSONDecoder().raw_decode(stripped)
        except ValueError:
            return text
        return stripped[:end] if stripped[end:].strip() == stripped[:end] else text


def parsed_response(attempt_id, text, usage, connection, choice, revision, *, reused_from=None):
    """Parsing failure does not discard a paid response or its reported usage."""
    with connect() as db:
        partial=db.execute("SELECT state='partial' AS partial FROM agent_attempts WHERE id=%s",(attempt_id,)).fetchone()['partial']
    if partial:
        failure=RuntimeError('provider_output_incomplete');failure.raw_output=text;failure.attempt_id=str(attempt_id)
        raise failure
    try:
        output = strict_json(repeated_answer(text))
    except Exception as error:
        with connect() as db:
            db.execute("UPDATE agent_attempts SET state='failed',error_code='provider_output_invalid_json' WHERE id=%s", (attempt_id,))
        failure = RuntimeError('provider_output_invalid_json')
        failure.raw_output = text
        failure.attempt_id = str(attempt_id)
        failure.retry_after = 1
        raise failure from error
    blob = blobs.put(canonical(output))
    with connect() as db:
        db.execute("UPDATE agent_attempts SET state='succeeded',output_blob=%s,error_code=NULL WHERE id=%s", (blob, attempt_id))
    return {'output': output, 'provider': {
        'attemptId': str(attempt_id), 'connectionId': str(connection['id']),
        'provider': connection['provider'], 'model': choice['model'],
        'reasoningSettings': choice.get('reasoningSettings', {}), 'settingsRevision': revision,
        'usage': usage, **({'reusedFromAttemptId': str(reused_from)} if reused_from else {})}}


def has_retained_response(job_id,attempt):
    """Budget admission must not parse (and lose recovery of) a malformed receipt."""
    identifier=stable_id(job_id,attempt,'provider')
    with connect() as db:
        row=db.execute('SELECT output_blob,raw_output_blob FROM agent_attempts WHERE id=%s',(identifier,)).fetchone()
        if not row:return False
        return bool(row['output_blob'] or row['raw_output_blob'] or inference_capture.recover_response(db,identifier))


def retained_response(job_id,attempt):
    """Replay the result of an immutable work item across engine upgrades.

The v2 caller validates the retained candidate with its current contract. A
changed implementation prompt never discards a completed response for the same
immutable work input, nor silently issues a replacement paid call.
"""
    identifier=stable_id(job_id,attempt,'provider')
    with connect() as db:
        row=db.execute('SELECT * FROM agent_attempts WHERE id=%s',(identifier,)).fetchone()
        if not row:return None
        if not row.get('raw_output_blob'):
            recovered=inference_capture.recover_response(db,identifier)
            if recovered:row={**row,**recovered}
        if not row.get('raw_output_blob'):return None
    return parsed_response(identifier,blobs.read(row['raw_output_blob']).decode(),row['usage'],
        row['selection']['connection'],row['selection']['choice'],row['settings_revision'],
        reused_from=row.get('reused_from_id'))


# Tasks whose results are small: the client's own structured final message is
# enough. Graphs and patches keep the file handoff for their large outputs.
DIRECT_TASKS = {'topo_verification'}


def artifact_transport(task, schema, quality_first):
    from .interpretation import DIAGNOSIS
    from .field_reconciliation import PROPOSAL,PROPOSAL_OUTPUT,REVIEW
    return quality_first and task not in DIRECT_TASKS and schema is not DIAGNOSIS and schema not in (PROPOSAL,PROPOSAL_OUTPUT,REVIEW)


def prepare_call_directory(directory, connection, prompt, *, image_blob=None, image_region=None, image_detail=None,
                           image_blobs=None, structured_input=None):
    """Write a call's images and task input into its working directory; return (images, final prompt)."""
    images = ()
    if image_blob:
        images = evidence_images(directory, image_blob, image_region, image_detail)
    if image_blobs:
        from PIL import Image, ImageOps
        import io
        for index, sha in enumerate(image_blobs):
            data = blobs.read(sha)
            with Image.open(io.BytesIO(data)) as attachment:
                suffix = {'JPEG': '.jpg', 'PNG': '.png', 'WEBP': '.webp'}.get(attachment.format)
                if suffix is None or attachment.getexif().get(274,1)!=1:
                    encoded=io.BytesIO()
                    ImageOps.exif_transpose(attachment).convert('RGB').save(encoded,format='PNG')
                    data=encoded.getvalue();suffix='.png'
            path = directory / f'context-{index + 1}{suffix}'
            path.write_bytes(data)
            images += (path,)
    if connection['access_type'] == 'subscription':
        if structured_input is not None:
            # Native tools can render the actual candidate geometry
            # without transcribing coordinates from conversational text.
            (directory/'task-input.json').write_bytes(canonical({
                'input':structured_input,
                'images':[{'attachment':i+1,'file':path.name} for i,path in enumerate(images)]}))
            if connection['provider']=='openai':
                prompt+='\nExact structured task input and original image filenames are in task-input.json in the working directory.'
            else:
                images,prompt=attach_overlays(directory,images,prompt)
        prepare_codex_workspace(directory, codex_child_process_config(), writable=False)
    return images, prompt


def invoke(task, prompt, schema, job_id, attempt, settings, image_blob=None, image_region=None, *, route_offset=0, image_blobs=None, image_detail=None, quality_first=False, structured_input=None, health_probe=None):
    # Session lock only; no transaction/source lock is held across inference.
    # Duplicate DBOS deliveries and different jobs with identical inputs share
    # the first durable response instead of paying for simultaneous calls.
    key=digest({'task':task,'prompt':prompt,'schema':schema,'image':image_blob,
                'images':image_blobs,'region':image_region,'detail':image_detail,
                'structuredInput':structured_input, 'healthProbe':health_probe,
                **({'responseTransport':ARTIFACT_PROTOCOL} if artifact_transport(task,schema,quality_first) else {})})
    with connect() as lock:
        lock.autocommit=True
        lock.execute('SELECT pg_advisory_lock(hashtextextended(%s,0))',(key,))
        try:
            return _invoke(task,prompt,schema,job_id,attempt,settings,image_blob,image_region,
                route_offset=route_offset,image_blobs=image_blobs,image_detail=image_detail,quality_first=quality_first,
                structured_input=structured_input,health_probe=health_probe)
        finally:
            lock.execute('SELECT pg_advisory_unlock(hashtextextended(%s,0))',(key,))


def _invoke(task, prompt, schema, job_id, attempt, settings, image_blob=None, image_region=None, *, route_offset=0, image_blobs=None, image_detail=None, quality_first=False, structured_input=None, health_probe=None):
    attempt_id = stable_id(job_id, attempt, 'provider')
    limits=settings.get('interpretation_limits') or {'callSeconds':1200,'outputTokens':32768}
    limits={'callSeconds':max(30,min(1800,int(limits['callSeconds']))),
            'outputTokens':max(1024,min(65536,int(limits['outputTokens'])))} if quality_first else {'callSeconds':240,'outputTokens':12000}
    request_data = {'prompt': prompt, 'schema': schema, 'image': image_blob,
                         **({'healthProbe':health_probe} if health_probe else {}),
                         **({'structuredInputBlob':blobs.put(canonical(structured_input))} if structured_input is not None else {}),
                         **({'execution':limits} if quality_first else {}),
                         **({'responseTransport':ARTIFACT_PROTOCOL} if artifact_transport(task,schema,quality_first) else {}),
                         **({'imageInspectionPolicy':IMAGE_INSPECTION_POLICY} if artifact_transport(task,schema,quality_first) and (image_blob or image_blobs) else {}),
                         **({'images': image_blobs} if image_blobs else {}),
                         **({'imageDetail': image_detail} if image_detail else {}),
                         **({'imageRegion': image_region, 'detailRecipe': 'visual-detail-v1'} if image_region else {})}
    prompt_sha = digest(request_data)
    restored = None
    with connect() as db:
        prior = db.execute('SELECT * FROM agent_attempts WHERE id=%s', (attempt_id,)).fetchone()
        if prior and prior['prompt_sha256'] != prompt_sha:
            raise RuntimeError('provider_input_changed')
        if prior and prior['output_blob']:
            return {'output': json.loads(blobs.read(prior['output_blob'])), 'provider': {
                'attemptId': str(attempt_id), 'connectionId': str(prior['connection_id']), 'provider': prior['provider'], 'model': prior['model'],
                'settingsRevision': prior['settings_revision'], 'reasoningSettings': prior['reasoning_settings'], 'usage': prior['usage'],
                **({'reusedFromAttemptId':str(prior['reused_from_id'])} if prior.get('reused_from_id') else {})}}
        if prior and not prior.get('raw_output_blob'):
            recovered = inference_capture.recover_response(db, attempt_id)
            if recovered:
                prior = {**prior,**recovered}
        if prior and prior.get('raw_output_blob'):
            connection, choice = prior['selection']['connection'], prior['selection']['choice']
            restored = (blobs.read(prior['raw_output_blob']).decode(), prior['usage'], connection,
                        choice, prior['settings_revision'], prior.get('reused_from_id'))
        if prior and prior['state'] == 'failed' and restored is None:
            # A worker may die after recording this failure but before its unit
            # schedules recovery. Replay the durable outcome; another provider
            # call must have its own attempt, routing choice and activity record.
            error = RuntimeError(prior['error_code'] or 'provider_execution_failed')
            cooldown = db.execute('''SELECT extract(epoch FROM until_at-now())::int AS seconds
                FROM cooldowns WHERE key=%s AND until_at>now()''',
                ('provider:' + str(prior['connection_id']),)).fetchone()
            error.retry_after = max(1, cooldown['seconds']) if cooldown else 60
            raise error
        if prior and prior['selection']:
            connection, choice, revision = prior['selection']['connection'], prior['selection']['choice'], prior['settings_revision']
        else:
            configuration, revision = settings['configuration'], settings['revision']
            routing = configuration['routing']
            policy = routing['tasks'][task]
            from climbing_ingest_worker.task_routing import ordered_choices,primary_count
            choices = ordered_choices(policy,job_id)
            if not choices:
                raise RuntimeError('provider_route_unconfigured')
            start = 0 if quality_first or primary_count(policy)>1 else (attempt + route_offset) % len(choices)
            choices = choices[start:] + choices[:start]
            limited = db.execute('''SELECT key,greatest(0,ceil(extract(epoch FROM until_at-now())))::int AS seconds,
                reason FROM cooldowns''').fetchall()
            limited += connection_health.states(db)
            route_accounts={a['id'] for option in choices for a in configured_accounts(configuration,option)}
            limited=[r for r in limited if r['key'].removeprefix('provider:') in route_accounts]
            if health_probe:
                limited = [r for r in limited if not (r['key']=='provider:'+health_probe['connectionId']
                           and r.get('reason') in connection_health.AUTH_ERRORS)]
            cooldowns = {row['key']: row['seconds'] for row in limited if row['seconds'] > 0}
            chosen = None
            for choice in choices:
                accounts = configured_accounts(configuration, choice)
                if primary_count(policy)>1 and not health_probe:
                    from climbing_ingest_worker.task_routing import access_checked
                    accounts=[a for a in accounts if access_checked(a,choice['model'],
                        choice.get('reasoningSettings',{}),bool(image_blob or image_blobs))]
                if health_probe:
                    accounts = [a for a in accounts if a['id']==health_probe['connectionId']]
                preferences = [*choice.get('accountPreferences', []), routing.get('preferredAccountId')]
                available = available_accounts(accounts, preferences, limited)
                if available:
                    chosen = available[0], choice
                    break
            if not chosen:
                auth_blocked=any(r.get('reason') in connection_health.AUTH_ERRORS for r in limited)
                error = RuntimeError('provider_authentication_required' if auth_blocked else
                                     'provider_rate_limited' if cooldowns else 'provider_account_unavailable')
                error.retry_after = max(1, min(cooldowns.values(), default=60))
                raise error
            connection, choice = chosen
        if restored is None and not any(item['id'] == connection['id'] and item['enabled'] and item.get('credential_file') == connection.get('credential_file') for item in settings['configuration']['connections']):
            raise RuntimeError('provider_account_unavailable')
        if restored is None and not connection_health.admits(db,connection,health_probe):
            error=RuntimeError('provider_authentication_required');error.retry_after=60
            raise error
        active=db.execute('SELECT receipt FROM units WHERE id=%s FOR UPDATE',(job_id,)).fetchone()
        if restored is None and active and active['receipt'] is not None:
            raise RuntimeError('work_item_superseded')
        db.execute('''INSERT INTO agent_attempts(id,unit_id,attempt,task,connection_id,provider,model,settings_revision,
                      reasoning_settings,prompt_sha256,state,selection,credential_generation) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'running',%s,%s) ON CONFLICT DO NOTHING''',
                   (attempt_id, job_id, attempt, task, connection['id'], connection['provider'], choice['model'], revision,
                    Jsonb(choice.get('reasoningSettings', {})), prompt_sha, Jsonb({'connection': connection, 'choice': choice}),
                    connection_health.generation(connection)))
        fingerprint = digest({'task': task, 'request': request_data, 'route': {
            key: choice.get(key) for key in ('provider','model','accessType','endpoint','reasoningSettings')},
            'account': str(connection['id'])})
        db.execute('''UPDATE agent_attempts SET request_blob=coalesce(request_blob,%s),
            request_fingerprint=coalesce(request_fingerprint,%s) WHERE id=%s''',
                   (blobs.put(canonical(request_data)), fingerprint, attempt_id))
        if restored is None:
            # Recovery can advance a DBOS attempt after the old worker saved a
            # successful turn event but before it saved raw_output_blob. Recover
            # that response across attempts/jobs before making another call.
            for interrupted in db.execute('''SELECT id FROM agent_attempts a
                WHERE request_fingerprint=%s AND id<>%s AND raw_output_blob IS NULL
                AND EXISTS(SELECT 1 FROM inference_events e WHERE e.attempt_id=a.id)
                ORDER BY created_at''',(fingerprint,attempt_id)).fetchall():
                inference_capture.recover_response(db,interrupted['id'])
            saved = db.execute('''SELECT id,raw_output_blob,usage,state FROM agent_attempts
                WHERE request_fingerprint=%s AND id<>%s AND raw_output_blob IS NOT NULL
                ORDER BY created_at LIMIT 1''', (fingerprint, attempt_id)).fetchone()
            if saved:
                text = blobs.read(saved['raw_output_blob']).decode()
                inference_capture.store_response(db, attempt_id, text, saved['usage'], reused_from=saved['id'])
                if saved['state']=='partial': db.execute("UPDATE agent_attempts SET state='partial' WHERE id=%s",(attempt_id,))
                restored = (text, saved['usage'], connection, choice, revision, saved['id'])
    if restored is not None:
        text, usage, connection, choice, revision, reused_from = restored
        return parsed_response(attempt_id, text, usage, connection, choice, revision, reused_from=reused_from)
    try:
        with disposable_codex_directory(prefix='engine-extraction-') as directory:
            images, prompt = prepare_call_directory(directory, connection, prompt, image_blob=image_blob,
                image_region=image_region, image_detail=image_detail, image_blobs=image_blobs,
                structured_input=structured_input)
            request = AgentRequest(task=task, prompt=prompt, job_id=job_id, cwd=directory,
                                   timeout_seconds=limits['callSeconds'], images=images, output_schema=schema,
                                   reasoning_settings=choice.get('reasoningSettings', {}), max_output_tokens=limits['outputTokens'],
                                   response_observer=inference_capture.api_response)
            with inference_capture.capture(str(attempt_id)):
                if connection['access_type'] == 'api':
                    text, usage = native_api(connection, choice['model'], request)
                else:
                    executor=bind_executor(openai_subscription,artifact_output=True) if artifact_transport(task,schema,quality_first) else openai_subscription
                    text, usage = subscription(connection, choice['model'], request, executor)
            with connect() as db:
                completed=inference_capture.completed_message(db,attempt_id)
                if completed and not usage: usage=completed[1]
                inference_capture.store_response(db, attempt_id, text, usage)
                record_success(db, connection['id'])
    except Exception as error:
        # The official client can finish its turn before a wrapper/process
        # teardown fails. Recover that completion before considering a retry.
        with connect() as db:
            completed=inference_capture.completed_message(db,attempt_id)
            inference_capture.recover_response(db,attempt_id)
        if completed:
            return parsed_response(attempt_id,*completed,connection,choice,revision)
        code = str(getattr(error, 'error_code', 'provider_execution_failed'))
        if len(code) > 100 or not all(c.isalnum() or c == '_' for c in code):
            code = 'provider_execution_failed'
        delay = provider_retry_delay(connection, code, getattr(error, 'retry_after_seconds', 0))
        retry = delay or 60
        with connect() as db:
            partial=db.execute("SELECT raw_output_blob FROM agent_attempts WHERE id=%s AND state='partial'",(attempt_id,)).fetchone()
            if partial:
                error.raw_output=blobs.read(partial['raw_output_blob']).decode();error.attempt_id=str(attempt_id)
            db.execute("UPDATE agent_attempts SET state=CASE WHEN state='partial' THEN state ELSE 'failed' END,error_code=%s,finished_at=now() WHERE id=%s", (code, attempt_id))
            auth_failure=connection_health.failed(db,connection,code)
            if delay or 'rate_limit' in code:
                delay = max(60, delay)
                db.execute('''INSERT INTO cooldowns(key,until_at,reason) VALUES(%s,now()+make_interval(secs=>%s),%s)
                    ON CONFLICT(key) DO UPDATE SET until_at=greatest(cooldowns.until_at,excluded.until_at),reason=excluded.reason''',
                           ('provider:' + connection['id'], delay, code))
            if delay or 'rate_limit' in code or auth_failure:
                limited = db.execute('''SELECT key,greatest(0,ceil(extract(epoch FROM until_at-now())))::int AS seconds
                    FROM cooldowns WHERE until_at>now()''').fetchall()+connection_health.states(db)
                policy = settings['configuration']['routing']['tasks'][task]
                eligible = {a['id'] for option in [policy['primary'], *policy.get('fallbacks', [])] if option
                            for a in configured_accounts(settings['configuration'], option)}
                retry = work_retry_delay(eligible, limited)
        error.retry_after = retry
        raise
    return parsed_response(attempt_id, text, usage, connection, choice, revision)
