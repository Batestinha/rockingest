"""Provider adapters only. No legacy scheduler, queue or approval code is used."""
from pathlib import Path
import json
from psycopg.types.json import Jsonb

from climbing_ingest_worker.agent_runtime import AgentRequest, native_api, subscription, strict_json
from climbing_ingest_worker.codex_environment import (
    disposable_codex_directory, prepare_codex_workspace, codex_child_process_config,
)

from . import blobs
from .subscription_client import openai_subscription
from .db import connect, stable_id, digest, canonical


def endpoint(provider, access, value):
    if access == 'subscription':
        return None
    defaults = json.loads(Path('/app/providerRegistry.json').read_text())['providers']
    return (value or defaults[provider]['endpoint']).rstrip('/')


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


def invoke(task, prompt, schema, job_id, attempt, settings, image_blob=None, image_region=None, *, route_offset=0, image_blobs=None, image_detail=None):
    attempt_id = stable_id(job_id, attempt, 'provider')
    prompt_sha = digest({'prompt': prompt, 'schema': schema, 'image': image_blob,
                         **({'images': image_blobs} if image_blobs else {}),
                         **({'imageDetail': image_detail} if image_detail else {}),
                         **({'imageRegion': image_region, 'detailRecipe': 'visual-detail-v1'} if image_region else {})})
    with connect() as db:
        prior = db.execute('SELECT * FROM agent_attempts WHERE id=%s', (attempt_id,)).fetchone()
        if prior and prior['prompt_sha256'] != prompt_sha:
            raise RuntimeError('provider_input_changed')
        if prior and prior['output_blob']:
            return {'output': json.loads(blobs.read(prior['output_blob'])), 'provider': {
                'connectionId': str(prior['connection_id']), 'provider': prior['provider'], 'model': prior['model'],
                'settingsRevision': prior['settings_revision'], 'reasoningSettings': prior['reasoning_settings'], 'usage': prior['usage']}}
        if prior and prior['state'] == 'failed':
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
            choices = [item for item in [policy['primary'], *policy.get('fallbacks', [])] if item]
            if not choices:
                raise RuntimeError('provider_route_unconfigured')
            start = (attempt + route_offset) % len(choices)
            choices = choices[start:] + choices[:start]
            limited = db.execute('SELECT key,extract(epoch FROM until_at-now())::int AS seconds FROM cooldowns WHERE until_at>now()').fetchall()
            cooldowns = {row['key']: row['seconds'] for row in limited}
            chosen = None
            for choice in choices:
                accounts = [item for item in configuration['connections'] if item['enabled'] and item.get('credential_file')
                    and item['provider'] == choice['provider'] and item['access_type'] == choice['accessType']
                    and endpoint(item['provider'], item['access_type'], item.get('endpoint')) == endpoint(choice['provider'], choice['accessType'], choice.get('endpoint'))]
                preferences = [*choice.get('accountPreferences', []), routing.get('preferredAccountId')]
                accounts.sort(key=lambda item: preferences.index(item['id']) if item['id'] in preferences else len(preferences))
                available = [item for item in accounts if 'provider:' + item['id'] not in cooldowns]
                if available:
                    chosen = available[0], choice
                    break
            if not chosen:
                error = RuntimeError('provider_rate_limited' if cooldowns else 'provider_account_unavailable')
                error.retry_after = max(1, min(cooldowns.values(), default=60))
                raise error
            connection, choice = chosen
        if not any(item['id'] == connection['id'] and item['enabled'] and item.get('credential_file') == connection.get('credential_file') for item in settings['configuration']['connections']):
            raise RuntimeError('provider_account_unavailable')
        db.execute('''INSERT INTO agent_attempts(id,unit_id,attempt,task,connection_id,provider,model,settings_revision,
                      reasoning_settings,prompt_sha256,state,selection) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'running',%s) ON CONFLICT DO NOTHING''',
                   (attempt_id, job_id, attempt, task, connection['id'], connection['provider'], choice['model'], revision,
                    Jsonb(choice.get('reasoningSettings', {})), prompt_sha, Jsonb({'connection': connection, 'choice': choice})))
    try:
        with disposable_codex_directory(prefix='engine-extraction-') as directory:
            images = ()
            if image_blob:
                images = evidence_images(directory, image_blob, image_region, image_detail)
            if image_blobs:
                from PIL import Image
                import io
                for index, sha in enumerate(image_blobs):
                    data = blobs.read(sha)
                    with Image.open(io.BytesIO(data)) as attachment:
                        suffix = {'JPEG': '.jpg', 'PNG': '.png', 'WEBP': '.webp'}[attachment.format]
                    path = directory / f'context-{index + 1}{suffix}'
                    path.write_bytes(data)
                    images += (path,)
            if connection['access_type'] == 'subscription':
                prepare_codex_workspace(directory, codex_child_process_config(), writable=False)
            request = AgentRequest(task=task, prompt=prompt, job_id=job_id, cwd=directory,
                                   timeout_seconds=240, images=images, output_schema=schema,
                                   reasoning_settings=choice.get('reasoningSettings', {}), max_output_tokens=12000)
            if connection['access_type'] == 'api':
                text, usage = native_api(connection, choice['model'], request)
            else:
                text, usage = subscription(connection, choice['model'], request, openai_subscription)
            output = strict_json(text)
            blob = blobs.put(canonical(output))
            with connect() as db:
                db.execute("UPDATE agent_attempts SET state='succeeded',output_blob=%s,usage=%s,finished_at=now() WHERE id=%s",
                           (blob, Jsonb(usage), attempt_id))
    except Exception as error:
        code = str(getattr(error, 'error_code', 'provider_execution_failed'))
        if len(code) > 100 or not all(c.isalnum() or c == '_' for c in code):
            code = 'provider_execution_failed'
        delay = int(getattr(error, 'retry_after_seconds', 0) or 0)
        with connect() as db:
            db.execute("UPDATE agent_attempts SET state='failed',error_code=%s,finished_at=now() WHERE id=%s", (code, attempt_id))
            if delay or 'rate_limit' in code:
                delay = max(60, delay)
                db.execute('''INSERT INTO cooldowns(key,until_at,reason) VALUES(%s,now()+make_interval(secs=>%s),%s)
                    ON CONFLICT(key) DO UPDATE SET until_at=greatest(cooldowns.until_at,excluded.until_at),reason=excluded.reason''',
                           ('provider:' + connection['id'], delay, code))
        error.retry_after = delay or 60
        raise
    return {'output': output, 'provider': {
        'connectionId': connection['id'], 'provider': connection['provider'], 'model': choice['model'],
        'reasoningSettings': choice.get('reasoningSettings', {}), 'settingsRevision': revision, 'usage': usage}}
