"""Bounded model metadata from the official, account-isolated Codex client."""
from __future__ import annotations

import base64
import json
import os
import re
import selectors
import signal
import subprocess
import time
from pathlib import Path
from typing import Any

from .agent_runtime import AgentError,load_credential,strict_json
from .codex_environment import (codex_child_process_config, codex_popen_kwargs,
    disposable_codex_directory, require_child_uid_reaped, stage_codex_home,
    synchronize_refreshed_codex_auth)

def native_effort(value:Any)->bool:
    return isinstance(value,str) and bool(re.fullmatch(r'[A-Za-z0-9_.-]{1,80}',value))


# OpenAI's /v1/models lists every model the key can reach, with no capability fields: moderation, embeddings,
# speech, transcription, images, realtime, audio and search models next to the text models (96 on 2026-11-10,
# where a response test picked omni-moderation and failed). Only text models answer agent requests.
OPENAI_TEXT_FAMILY = re.compile(r'(?:ft:)?(?:gpt-|chatgpt-|chat-latest|codex-|o[0-9])', re.I)
OPENAI_NOT_AGENT = re.compile(r'moderation|embedding|(?:^|[-_.])tts(?:[-_.]|$)|whisper|transcribe|speech|dall-e|(?:^|[-_.])image'
                              r'|realtime|audio|(?:^|[-_.])live(?:[-_.]|$)|search|sora|computer-use|instruct|(?:^|[-_.])(?:davinci|babbage)(?:[-_.]|$)', re.I)


def openai_agent_model(model: Any) -> bool:
    """A model OpenAI lists that can answer agent requests (text generation through responses or chat)."""
    return isinstance(model, str) and bool(OPENAI_TEXT_FAMILY.match(model)) and not OPENAI_NOT_AGENT.search(model)


def openai_agent_catalog(items: list[Any]) -> list[Any]:
    """The text models of an OpenAI /v1/models listing, newest first (the listing's own order is not by age)."""
    kept = [item for item in items if isinstance(item, dict) and openai_agent_model(item.get('id'))]
    return sorted(kept, key=lambda item: -(item.get('created') if type(item.get('created')) is int else 0))


def catalog_entries(items: list[Any], *, codex: bool = False, google: bool = False) -> list[dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for item in items[:2000]:
        if not isinstance(item, dict):
            continue
        model = item.get('model') if codex else item.get('name') if google else item.get('id')
        if not isinstance(model, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:/-]{0,159}', model):
            continue
        name = item.get('displayName') or item.get('display_name') or model
        entry: dict[str, Any] = {'model': model, 'displayName': name[:200] if isinstance(name, str) and name else model}
        for source in ('created_at','created'):
            released=item.get(source)
            if type(released) is int and released>0 or isinstance(released,str) and len(released)<80:
                entry['releasedAt']=released
                break
        for field in ('family','modelClass','releaseChannel'):
            if isinstance(item.get(field),str) and len(item[field])<80:
                entry[field]=item[field]
        if isinstance(item.get('generation'),list) and all(type(n) is int and 0<=n<10000 for n in item['generation'][:4]):
            entry['generation']=item['generation'][:4]
        efforts = item.get('supportedReasoningEfforts')
        if isinstance(efforts, list):
            entry['reasoningEfforts'] = list(dict.fromkeys(value['reasoningEffort'] for value in efforts
                if isinstance(value, dict) and native_effort(value.get('reasoningEffort'))))[:40]
        if native_effort(item.get('defaultReasoningEffort')):
            entry['defaultReasoningEffort'] = item['defaultReasoningEffort']
        modalities = item.get('inputModalities')
        if isinstance(modalities, list):
            entry['inputModalities'] = list(dict.fromkeys(value for value in modalities
                if isinstance(value, str) and value in {'text', 'image', 'audio', 'video'}))
        caps=item.get('capabilities') or {}
        native=(caps.get('effort') or {}).get('supported_levels')
        if isinstance(native,list):entry['reasoningEfforts']=list(dict.fromkeys(v for v in native if native_effort(v)))[:40]
        for source,target in [('inputTokenLimit','contextWindow'),('max_input_tokens','contextWindow'),('context_length','contextWindow'),('outputTokenLimit','outputLimit'),('max_tokens','outputLimit'),('max_output_tokens','outputLimit')]:
            if type(item.get(source))==int and 0<item[source]<=100000000:entry[target]=item[source]
        if isinstance(caps.get('image_input'),dict) and isinstance(caps['image_input'].get('supported'),bool):
            entry['inputModalities']=['text','image'] if caps['image_input']['supported'] else ['text']
        if isinstance(caps.get('vision'),bool):entry['inputModalities']=['text','image'] if caps['vision'] else ['text']
        if isinstance(caps.get('structured_outputs'),dict):entry['structuredOutput']=caps['structured_outputs'].get('supported') is True
        result[model] = entry
        if len(result) == 500:
            break
    return list(result.values())


def public_identity(value: Any) -> dict[str, Any]:
    """Export only display fields from authenticated provider metadata."""
    value=value if isinstance(value,dict) else {}
    email=value.get('email')
    email=email.strip() if isinstance(email,str) else None
    if not email or len(email)>254 or not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+',email):email=None
    plan=value.get('planType') or value.get('subscriptionType') or value.get('plan')
    return {'email':email,'source':'provider','plan':plan[:120] if isinstance(plan,str) else None}


def openai_session_identity(credential_file: str) -> dict[str,Any]:
    """Display-only fallback from this commissioned session's provider ID token.

    The token is not used here to authenticate, authorize or identify an account.
    Only email and a reported plan can leave the private credential consumer.
    """
    empty=public_identity({})
    try:
        credential=load_credential(credential_file)
        if credential.get('OPENAI_API_KEY') or credential.get('apiKey'):return empty
        tokens=credential.get('tokens')
        token=(tokens.get('id_token') if isinstance(tokens,dict) else None) or credential.get('id_token')
        if not isinstance(token,str) or len(token)>65536 or token.count('.')!=2:return empty
        body=token.split('.')[1]
        claims=strict_json(base64.urlsafe_b64decode(body+'='*(-len(body)%4)).decode())
        if not isinstance(claims,dict):return empty
        profile=claims.get('https://api.openai.com/profile')
        auth=claims.get('https://api.openai.com/auth')
        return public_identity({'email':claims.get('email') or (profile.get('email') if isinstance(profile,dict) else None),
            'planType':auth.get('chatgpt_plan_type') if isinstance(auth,dict) else None})
    except (AgentError,OSError,ValueError,UnicodeError):
        return empty


def openai_subscription_catalog(credential_file: str, identity: dict[str,Any] | None = None) -> list[dict[str, Any]]:
    from .agent_runtime import openai_renewal_lease
    with openai_renewal_lease(credential_file):
        return _openai_subscription_query(credential_file, identity)


def openai_subscription_rate_limits(credential_file: str) -> dict[str, Any]:
    """Read quota metadata through the same isolated official client, no turn."""
    from .agent_runtime import openai_renewal_lease
    with openai_renewal_lease(credential_file):
        return _openai_subscription_query(credential_file, rate_limits=True)


def openai_redeem_usage_reset(credential_file: str, idempotency_key: str) -> str:
    """Spend one banked usage reset. The same key never spends a second one."""
    from .agent_runtime import openai_renewal_lease
    with openai_renewal_lease(credential_file):
        return _openai_subscription_query(credential_file, reset_key=idempotency_key).get('outcome','')


def _openai_subscription_query(credential_file: str, identity: dict[str,Any] | None = None,
                               *, rate_limits: bool = False, reset_key: str | None = None) -> Any:
    if identity is not None:identity.update(openai_session_identity(credential_file))
    child = codex_child_process_config()
    with disposable_codex_directory(prefix='agent-catalog-') as workspace:
        workspace.chmod(0o711)
        environment = stage_codex_home(child, workspace / 'runtime', canonical_auth_path=Path(credential_file))
        process = subprocess.Popen(['codex', 'app-server', '--listen', 'stdio://'],
            cwd=workspace, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            start_new_session=True, **{**codex_popen_kwargs(child), 'env': environment})
        selector = selectors.DefaultSelector()
        selector.register(process.stdout, selectors.EVENT_READ)
        selector.register(process.stderr, selectors.EVENT_READ)
        buffer = b''
        total = 0
        deadline = time.monotonic() + (8 if rate_limits else 30 if reset_key else 22)

        def send(message: dict[str, Any]) -> None:
            process.stdin.write(json.dumps(message).encode() + b'\n')
            process.stdin.flush()

        def rpc(identifier: int, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
            nonlocal buffer, total
            send({'id': identifier, 'method': method, **({'params': params} if params is not None else {})})
            while time.monotonic() < deadline:
                while b'\n' in buffer:
                    line, buffer = buffer.split(b'\n', 1)
                    message = json.loads(line)
                    if message.get('id') != identifier:
                        continue
                    if 'error' in message:
                        raise AgentError('agent_catalog_unavailable')
                    result = message.get('result')
                    if not isinstance(result, dict):
                        raise AgentError('agent_catalog_invalid')
                    return result
                for key, _ in selector.select(max(0, min(1, deadline - time.monotonic()))):
                    chunk = os.read(key.fileobj.fileno(), 65536)
                    if not chunk:
                        selector.unregister(key.fileobj)
                        if key.fileobj is process.stdout:
                            raise AgentError('agent_catalog_unavailable')
                    total += len(chunk)
                    if total > 2 * 1024 * 1024:
                        raise AgentError('agent_catalog_too_large')
                    if key.fileobj is process.stdout:
                        buffer += chunk
            raise AgentError('agent_catalog_timeout')

        try:
            rpc(1, 'initialize', {'clientInfo': {'name': 'rockingest', 'title': 'Rockingest', 'version': '1.0'}})
            send({'method': 'initialized', 'params': {}})
            if rate_limits:
                return rpc(101, 'account/rateLimits/read')
            if reset_key:
                return rpc(102, 'account/rateLimitResetCredit/consume', {'idempotencyKey': reset_key})
            if identity is not None:
                catalog_deadline=deadline
                deadline=min(deadline,time.monotonic()+3)
                try:
                    reported=public_identity(rpc(100, 'account/read', {'refreshToken':False}).get('account'))
                    identity.update({key:value for key,value in reported.items() if value is not None})
                except (AgentError,ValueError):pass
                finally:deadline=catalog_deadline
            items: list[Any] = []
            cursor = None
            cursors = set()
            for page in range(5):
                result = rpc(page + 2, 'model/list', {'limit': 100, 'includeHidden': False, 'cursor': cursor})
                if not isinstance(result.get('data'), list):
                    raise AgentError('agent_catalog_invalid')
                items.extend(result['data'][:500])
                cursor = result.get('nextCursor')
                if cursor is None:
                    break
                if not isinstance(cursor, str) or len(cursor) > 2048 or cursor in cursors:
                    raise AgentError('agent_catalog_invalid')
                cursors.add(cursor)
            return catalog_entries(items, codex=True)
        finally:
            try:
                if process.poll() is None:
                    os.killpg(process.pid, signal.SIGTERM)
                    try:
                        process.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        os.killpg(process.pid, signal.SIGKILL)
                        process.wait(timeout=3)
                require_child_uid_reaped(child)
                synchronize_refreshed_codex_auth(environment, child)
            finally:
                selector.close()
                for stream in (process.stdin, process.stdout, process.stderr):
                    stream.close()
