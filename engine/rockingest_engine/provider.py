"""Provider adapters only. No legacy scheduler, queue or approval code is used."""
from pathlib import Path
import json
from functools import partial as bind_executor
from contextlib import ExitStack
from psycopg.types.json import Jsonb

from climbing_ingest_worker.agent_runtime import AgentRequest, native_api, subscription, strict_json
from climbing_ingest_worker.codex_environment import (
    disposable_codex_directory, prepare_codex_workspace, codex_child_process_config,
)

from . import blobs
from .subscription_client import openai_subscription, IMAGE_INSPECTION_POLICY
from . import inference_capture, connection_health
from .account_health import (ANTHROPIC_HINTLESS_REASON, provider_retry_delay,
                             repeated_subscription_limit_delay, record_success, work_retry_delay)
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


def has_eligible_alternative(db, settings, job_id, failed):
    """Use the next attempt's normal configured/adaptive admission choices.

    A second connection using the same subscription credential is not an
    independent way to complete the work. Current cooldowns and route rests
    are evaluated by the same options function as provider admission.
    """
    from . import model_learning, provider_admission
    row = db.execute('''SELECT r.*,u.id unit_id,u.version_id FROM provider_admissions r
        LEFT JOIN units u ON u.id=r.work_id WHERE r.work_id=%s''', (job_id,)).fetchone()
    if not row or row.get('health_probe'):
        return False
    request = {**row, 'attempt': row['attempt'] + 1, 'pinned': None}
    configuration = settings['configuration']
    model_learning.decorate(db, configuration, [request])
    failed_key = provider_admission.exclusive_key(failed)
    return any(str(account['id']) != str(failed['id']) and
               (not failed_key or provider_admission.exclusive_key(account) != failed_key)
               for account, _ in provider_admission.options(
                   configuration, request, provider_admission.limits(db)))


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
    """Direct clients: render exact candidate comparisons before inference.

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
            prompt += json.dumps({'candidateComparisons': [
                {'attachment': len(images) + index, 'file': path.name,
                 'anchorId': detail['anchorId'], 'features': detail['features'],
                 'kind': detail.get('kind', 'whole_image_overlay')}
                for index, (path, detail) in enumerate(zip(attached, diagnostics.get('images', [])), 1)]}) + '\n'
    return images + tuple(attached), prompt


def repeated_answer(text):
    """Collapse identical complete JSON copies, never choose between different answers."""
    try:
        strict_json(text)
        return text
    except Exception:
        stripped = text.strip() if isinstance(text, str) else ''
        try:
            value, end = json.JSONDecoder().raw_decode(stripped)
        except ValueError:
            return text
        if not isinstance(value, (dict, list)):
            return text
        first = stripped[:end]
        remaining = stripped[end:].strip()
        while remaining.startswith(first):
            remaining = remaining[len(first):].strip()
        return first if not remaining else text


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
            from .model_learning import record_execution
            from .model_trials import integrity_failure
            record_execution(db, attempt_id)
            integrity_failure(db, attempt_id, 'provider_output_invalid_json')
        failure = RuntimeError('provider_output_invalid_json')
        failure.raw_output = text
        failure.attempt_id = str(attempt_id)
        failure.retry_after = 1
        raise failure from error
    blob = blobs.put(canonical(output))
    with connect() as db:
        db.execute("UPDATE agent_attempts SET state='succeeded',output_blob=%s,error_code=NULL WHERE id=%s", (blob, attempt_id))
        from .model_learning import record_execution
        record_execution(db, attempt_id)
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
DIRECT_TASKS = {'topo_verification', 'topo_escalation'}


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
    if structured_input is not None:
        # Every transport receives the same exact geometry diagnostics.
        # OpenAI's native client renders them inside its isolated scratch.
        (directory/'task-input.json').write_bytes(canonical({
            'input':structured_input,
            'images':[{'attachment':i+1,'file':path.name} for i,path in enumerate(images)]}))
        if connection['provider']=='openai' and connection['access_type']=='subscription':
            prompt+='\nExact structured task input and original image filenames are in task-input.json in the working directory.'
        else:
            images,prompt=attach_overlays(directory,images,prompt)
    if connection['access_type'] == 'subscription':
        prepare_codex_workspace(directory, codex_child_process_config(), writable=False)
    return images, prompt


# A call that ended with these left its work item without an answer. Its reply
# (incomplete or unparsable) is replayed for the same request on the same route.
# Providers that answer correctly but slowly get the configured interpretation budget on every call.
SLOW_PROVIDERS = frozenset({'xai'})
UNANSWERED = ('agent_timeout', 'agent_incomplete_output', 'agent_output_too_large', 'agent_provider_cutoff',
              'provider_output_incomplete', 'provider_output_invalid_json')


def retry_route_offset(db, task, job_id, settings):
    """Where a work item's next call starts among its task's equal primaries.

    An incomplete reply is kept as evidence and replayed for the same request on
    the same route instead of paying for it again, so a retry on that route can
    never finish. With equal primaries a work item always started on its own
    primary (Cabo da Roca, 2026-11-15: ink-region parts replayed one OpenAI
    timeout for ten hours and held their topos). The next call therefore starts
    at the route after the one whose own last real call went unanswered. A
    single primary already moves on with each attempt."""
    from climbing_ingest_worker.task_routing import ordered_choices, primary_count
    policy = (((settings.get('configuration') or {}).get('routing') or {}).get('tasks') or {}).get(task)
    if not policy or primary_count(policy) < 2:
        return 0
    last = db.execute('''SELECT provider,model FROM agent_attempts WHERE unit_id=%s::uuid AND reused_from_id IS NULL
        AND (state='partial' OR state='failed' AND error_code=ANY(%s)) ORDER BY created_at DESC LIMIT 1''',
        (str(job_id), list(UNANSWERED))).fetchone()
    if not last:
        return 0
    for index, choice in enumerate(ordered_choices(policy, job_id)):
        if (choice['provider'], choice['model']) == (last['provider'], last['model']):
            return index + 1
    return 0


def invoke(task, prompt, schema, job_id, attempt, settings, image_blob=None, image_region=None, *, route_offset=0, image_blobs=None, image_detail=None, quality_first=False, structured_input=None, health_probe=None, execution_scope=None):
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
            with ExitStack() as admission:
                return _invoke(task,prompt,schema,job_id,attempt,settings,image_blob,image_region,
                    route_offset=route_offset,image_blobs=image_blobs,image_detail=image_detail,quality_first=quality_first,
                    structured_input=structured_input,health_probe=health_probe,admission_session=lock,admission=admission,
                    execution_scope=execution_scope)
        finally:
            lock.execute('SELECT pg_advisory_unlock(hashtextextended(%s,0))',(key,))
            # Return the call's freed image and output buffers to the host.
            from .memory_trim import trim
            trim()


def call_fingerprint(task, request_data, choice, connection, execution_scope=None):
    reusable={k:v for k,v in request_data.items() if k!='executionScope'} if execution_scope is not None else request_data
    return digest({'task':task,'request':reusable,
        **({'scopedRoute':{'settingsRevision':execution_scope['settingsRevision'],
            'credentialGenerationSha256':execution_scope['credentialGenerationSha256']}} if execution_scope is not None else {}),
        'route':{key:choice.get(key) for key in ('provider','model','accessType','endpoint','reasoningSettings')},
        'account':str(connection['id'])})


def _invoke(task, prompt, schema, job_id, attempt, settings, image_blob=None, image_region=None, *, route_offset=0, image_blobs=None, image_detail=None, quality_first=False, structured_input=None, health_probe=None, admission_session=None, admission=None, execution_scope=None):
    attempt_id = stable_id(job_id, attempt, 'provider')
    if execution_scope is not None and 'interpretation_limits' in settings:
        from . import provider_scope
        provider_scope.configured_limits(settings['interpretation_limits'])
    limits=settings.get('interpretation_limits') or {'callSeconds':1200,'outputTokens':32768}
    limits={'callSeconds':max(30,min(1800,int(limits['callSeconds']))),
            'outputTokens':max(1024,min(65536,int(limits['outputTokens'])))} if quality_first or task=='parser_repair' else {'callSeconds':240,'outputTokens':12000}
    if execution_scope is not None:
        from . import provider_scope
        provider_scope.validate(execution_scope, task, attempt)
        provider_scope.bind_invocation(execution_scope, task, prompt, schema, job_id, image_blob, image_region,
            image_blobs=image_blobs, image_detail=image_detail, structured_input=structured_input)
        if health_probe is not None or route_offset or not quality_first:
            raise RuntimeError('provider_scope_invalid')
        limits={key:execution_scope[key] for key in ('callSeconds','outputTokens')}
    request_data = {'prompt': prompt, 'schema': schema, 'image': image_blob,
                         **({'healthProbe':health_probe} if health_probe else {}),
                         **({'structuredInputBlob':blobs.put(canonical(structured_input))} if structured_input is not None else {}),
                         **({'execution':limits} if quality_first else {}),
                         **({'executionScope':execution_scope} if execution_scope is not None else {}),
                         **({'responseTransport':ARTIFACT_PROTOCOL} if artifact_transport(task,schema,quality_first) else {}),
                         **({'imageInspectionPolicy':IMAGE_INSPECTION_POLICY} if artifact_transport(task,schema,quality_first) and (image_blob or image_blobs) else {}),
                         **({'images': image_blobs} if image_blobs else {}),
                         **({'imageDetail': image_detail} if image_detail else {}),
                         **({'imageRegion': image_region, 'detailRecipe': 'visual-detail-v1'} if image_region else {})}
    prompt_sha = digest(request_data)
    restored = None
    cached_route = None
    with connect() as db:
        prior = db.execute('SELECT * FROM agent_attempts WHERE id=%s', (attempt_id,)).fetchone()
        constrained = None
        if execution_scope is not None:
            constrained = provider_scope.current(db, execution_scope, task, attempt, settings,
                                                  needs_vision=bool(image_blob or image_blobs))
            provider_scope.prior_matches(prior, constrained, execution_scope)
        if prior and task=='parser_repair' and not quality_first:
            # Learning uses the configured bounded budget. Pin it per attempt,
            # separately from semantic input identity, so a budget change never
            # discards a paid response. Interrupted legacy calls keep their cap.
            limits=(prior['selection'] or {}).get('execution') or {'callSeconds':240,'outputTokens':12000}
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
        if execution_scope is not None and prior and restored is None:
            # An interrupted one-shot call may have spent its allowance. Only a
            # retained response can complete it; never issue a second native call.
            raise RuntimeError('provider_scope_interrupted')
        if restored is None and prior is None and execution_scope is None and health_probe is None:
            # Paid retained responses are local evidence, not new inference.
            # An account circuit/budget must not prevent salvaging the exact
            # current route's response for another identical native job.
            from .provider_admission import options
            current=db.execute('SELECT configuration FROM settings WHERE id=1').fetchone()
            request={'task':task,'work_id':job_id,'attempt':attempt,'route_offset':route_offset,
                'quality_first':quality_first,'needs_vision':bool(image_blob or image_blobs)}
            enabled_accounts={a['id']:a for a in (current or settings)['configuration']['connections'] if a['enabled']}
            for account, route in options(settings['configuration'],request,[]):
                if account['id'] not in enabled_accounts or enabled_accounts[account['id']].get('credential_file')!=account.get('credential_file'):
                    continue
                candidate_fingerprint=call_fingerprint(task,request_data,route,account)
                saved=db.execute('''SELECT id,raw_output_blob FROM agent_attempts
                    WHERE request_fingerprint=%s AND raw_output_blob IS NOT NULL ORDER BY created_at LIMIT 1''',
                    (candidate_fingerprint,)).fetchone()
                if saved:
                    cached_route=(account,route,settings['revision'])
                    break
        if restored is None and cached_route is None:
            from .provider_admission import reserve
            if not route_offset and execution_scope is None and health_probe is None and not quality_first:
                route_offset = retry_route_offset(db, task, job_id, settings)
            connection, choice, revision = admission.enter_context(reserve(admission_session,
                task, job_id, attempt, settings, needs_vision=bool(image_blob or image_blobs),
                quality_first=quality_first, route_offset=route_offset, health_probe=health_probe,
                pinned=prior['selection'] if prior and prior['selection'] else constrained,
                execution_scope=execution_scope))
            if prior and prior['selection']:
                revision = prior['settings_revision']
        elif cached_route is not None:
            connection, choice, revision = cached_route
        else:
            connection, choice, revision = prior['selection']['connection'], prior['selection']['choice'], prior['settings_revision']
        if restored is None and not any(item['id'] == connection['id'] and item['enabled'] and item.get('credential_file') == connection.get('credential_file') for item in settings['configuration']['connections']):
            raise RuntimeError('provider_account_unavailable')
        if restored is None and not connection_health.admits(db,connection,health_probe):
            error=RuntimeError('provider_authentication_required');error.retry_after=60
            raise error
        active=db.execute('SELECT receipt FROM units WHERE id=%s FOR UPDATE',(job_id,)).fetchone()
        if restored is None and active and active['receipt'] is not None:
            raise RuntimeError('work_item_superseded')
        from .model_learning import trace
        learning = trace(db, job_id, attempt, task, settings['configuration'])
        db.execute('''INSERT INTO agent_attempts(id,unit_id,attempt,task,connection_id,provider,model,settings_revision,
                      reasoning_settings,prompt_sha256,state,selection,credential_generation) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'running',%s,%s) ON CONFLICT DO NOTHING''',
                   (attempt_id, job_id, attempt, task, connection['id'], connection['provider'], choice['model'], revision,
                    Jsonb(choice.get('reasoningSettings', {})), prompt_sha, Jsonb({'connection': connection, 'choice': choice,
                        **({'learning': learning} if learning else {}),
                        **({'executionScope':execution_scope} if execution_scope is not None else {}),
                        **({'execution':limits} if task=='parser_repair' and not quality_first else {})}),
                    connection_health.generation(connection)))
        # An immutable attempt binds its complete authorization scope above.
        # Renewed operator expiry/batch IDs do not change the source question:
        # reuse paid evidence only for the same semantic input and exact route.
        fingerprint = call_fingerprint(task,request_data,choice,connection,execution_scope)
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
            elif execution_scope is not None and db.execute('''SELECT 1 FROM agent_attempts
                WHERE request_fingerprint=%s AND id<>%s LIMIT 1''', (fingerprint, attempt_id)).fetchone():
                # Renewing an authorization cannot turn an uncertain paid call
                # into another launch. Reconcile the original attempt first.
                raise RuntimeError('provider_scope_interrupted')
    if restored is not None:
        text, usage, connection, choice, revision, reused_from = restored
        return parsed_response(attempt_id, text, usage, connection, choice, revision, reused_from=reused_from)
    if (connection['provider'] in SLOW_PROVIDERS and not quality_first and execution_scope is None
            and task != 'parser_repair'):
        # Grok answers, slowly. A fixed 240 s cut off every image-heavy topo check it was given (2026-11-19: 53 of 53
        # timeouts at 240 s, while its interpretation calls on the configured budget finish, p90 9 min). The user keeps
        # Grok as the working provider ("grok surely works even if slowly"), so it gets that budget, never less.
        budget = settings.get('interpretation_limits') or {'callSeconds': 1200, 'outputTokens': 32768}
        limits = {'callSeconds': max(limits['callSeconds'], min(1800, int(budget['callSeconds']))),
                  'outputTokens': max(limits['outputTokens'], min(65536, int(budget['outputTokens'])))}
    try:
        with disposable_codex_directory(prefix='engine-extraction-') as directory:
            images, prompt = prepare_call_directory(directory, connection, prompt, image_blob=image_blob,
                image_region=image_region, image_detail=image_detail, image_blobs=image_blobs,
                structured_input=structured_input)
            request = AgentRequest(task=task, prompt=prompt, job_id=job_id, cwd=directory,
                                   timeout_seconds=limits['callSeconds'], images=images, output_schema=schema,
                                   reasoning_settings=choice.get('reasoningSettings', {}), max_output_tokens=limits['outputTokens'],
                                   require_image_inspection=bool((structured_input or {}).get('requireImageInspection')),
                                   response_observer=inference_capture.api_response,
                                   client_metadata_observer=(lambda value: inference_capture.event(canonical({
                                       'type':'subscription.metadata','metadata':value})+b'\n')) if execution_scope is not None else None)
            with inference_capture.capture(str(attempt_id)):
                if connection['access_type'] == 'api':
                    from . import provider_spend
                    with connect() as db:
                        provider_spend.reserve(db,connection,attempt_id,choice['model'],
                            provider_spend.maximum_input(request),request.max_output_tokens)
                    text, usage = native_api(connection, choice['model'], request)
                    with connect() as db:
                        provider_spend.settle(db,attempt_id,usage)
                else:
                    executor=bind_executor(openai_subscription,artifact_output=True) if artifact_transport(task,schema,quality_first) else openai_subscription
                    text, usage = subscription(connection, choice['model'], request, executor)
            with connect() as db:
                completed=inference_capture.completed_message(db,attempt_id)
                if completed and not usage: usage=completed[1]
                inference_capture.store_response(db, attempt_id, text, usage)
                record_success(db, connection['id'])
                from .provider_circuits import succeeded
                succeeded(db,connection['id'])
    except Exception as error:
        if getattr(error, 'error_code', None) == 'agent_images_uninspected' and isinstance(getattr(error, 'raw_output', None), str):
            # Retain the paid response and usage, but never replay an uninspected
            # placeholder as a completed native answer after a workflow retry.
            with connect() as db:
                inference_capture.store_response(db, attempt_id, error.raw_output, error.usage)
                db.execute("UPDATE agent_attempts SET state='partial' WHERE id=%s", (attempt_id,))
        # The official client can finish its turn before a wrapper/process
        # teardown fails. Recover that completion before considering a retry.
        with connect() as db:
            completed=inference_capture.completed_message(db,attempt_id)
            inference_capture.recover_response(db,attempt_id)
        code = str(getattr(error, 'error_code', 'provider_execution_failed'))
        if connection['access_type'] == 'api':
            from .provider_spend import settle
            with connect() as db:
                captured=db.execute('SELECT usage FROM agent_attempts WHERE id=%s',(attempt_id,)).fetchone()
                settle(db,attempt_id,(captured or {}).get('usage'),code)
        if completed:
            return parsed_response(attempt_id,*completed,connection,choice,revision)
        if len(code) > 100 or not all(c.isalnum() or c == '_' for c in code):
            code = 'provider_execution_failed'
        delay = provider_retry_delay(connection, code, getattr(error, 'retry_after_seconds', 0))
        retry = delay or 60
        with connect() as db:
            partial=db.execute("SELECT raw_output_blob FROM agent_attempts WHERE id=%s AND state='partial'",(attempt_id,)).fetchone()
            if partial:
                error.raw_output=blobs.read(partial['raw_output_blob']).decode();error.attempt_id=str(attempt_id)
            db.execute("UPDATE agent_attempts SET state=CASE WHEN state='partial' THEN state ELSE 'failed' END,error_code=%s,finished_at=now() WHERE id=%s", (code, attempt_id))
            from .model_learning import record_execution
            record_execution(db, attempt_id)
            auth_failure=connection_health.failed(db,connection,code)
            from .provider_circuits import failed as transport_failed
            transport_failed(db,connection,code)
            hintless_claude = (code == 'subscription_rate_limited' and connection['provider'] == 'anthropic'
                               and connection['access_type'] == 'subscription'
                               and not getattr(error, 'retry_after_seconds', 0))
            delay = repeated_subscription_limit_delay(db, connection, code, delay,
                native_hint=bool(getattr(error, 'retry_after_seconds', 0)),
                other_route=(lambda: has_eligible_alternative(db, settings, job_id, connection))
                    if health_probe is None and execution_scope is None else None)
            if code != 'agent_credential_busy' and (delay or 'rate_limit' in code):
                delay = max(60, delay)
                db.execute('''INSERT INTO cooldowns(key,until_at,reason) VALUES(%s,now()+make_interval(secs=>%s),%s)
                    ON CONFLICT(key) DO UPDATE SET until_at=greatest(cooldowns.until_at,excluded.until_at),
                        reason=CASE WHEN excluded.reason=%s AND cooldowns.until_at>=excluded.until_at
                                    THEN cooldowns.reason ELSE excluded.reason END''',
                           ('provider:' + connection['id'], delay,
                            ANTHROPIC_HINTLESS_REASON if hintless_claude else code, ANTHROPIC_HINTLESS_REASON))
            if delay or 'rate_limit' in code or auth_failure:
                limited = db.execute('''SELECT key,greatest(0,ceil(extract(epoch FROM until_at-now())))::int AS seconds
                    FROM cooldowns WHERE until_at>now()''').fetchall()+connection_health.states(db)
                policy = settings['configuration']['routing']['tasks'][task]
                eligible = {a['id'] for option in [policy['primary'], *policy.get('fallbacks', [])] if option
                            for a in configured_accounts(settings['configuration'], option)}
                retry = work_retry_delay(eligible, limited)
            from .recovery import MODEL_REJECTIONS
            if code in MODEL_REJECTIONS:
                from .provider_admission import reject_route
                reject_route(db, connection, choice, code)
                retry = 5  # the next attempt takes the next configured route
        error.retry_after = retry
        raise
    return parsed_response(attempt_id, text, usage, connection, choice, revision)
