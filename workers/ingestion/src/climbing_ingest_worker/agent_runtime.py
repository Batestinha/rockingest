"""Provider-neutral execution. Only controllers validate facts or issue receipts.

Native APIs and subscription clients share exact-model, account-selection and
provenance rules. Credentials never enter task prompts, argv, or the ledger.
"""
from __future__ import annotations

import base64
import contextvars
import dataclasses
import fcntl
import hashlib
import json
import mimetypes
import math
import os
import signal
import selectors
import time
import re
import stat
import subprocess
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from contextlib import contextmanager
from datetime import datetime,timezone
from pathlib import Path
from typing import Any, Callable
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from . import task_routing, native_reasoning, agent_readiness

MAX_BYTES = 16 * 1024 * 1024
MAX_IMAGE_BYTES = 32 * 1024 * 1024
MAX_TOTAL_IMAGE_BYTES = 96 * 1024 * 1024
TASK_ROLES = {"topo_extraction": "extraction", "topo_verification": "verification",
              "runtime_review": "verification", "candidate_review": "verification",
              "parser_repair": "recovery", "targeted_repair": "recovery", "fact_correction": "verification"}
_last_result: contextvars.ContextVar[dict[str, Any]] = contextvars.ContextVar("agent_result", default={})


class AgentError(RuntimeError):
    def __init__(self, code: str, *, retryable: bool = False, retry_after_seconds: int = 0):
        self.error_code = code
        self.retryable = retryable
        self.retry_after_seconds = max(0, min(604800, retry_after_seconds))
        super().__init__(code)


class AgentNotDispatched(AgentError):
    """The controller refused the request before starting a model client."""


WAITING_CODES={'agent_auth_unavailable','agent_provider_unavailable','agent_subscription_unavailable','agent_model_unavailable',
    'agent_connection_disabled','agent_workspace_paused','agent_assignment_unavailable',
    'subscription_rate_limited','agent_test_waiting','agent_account_cooldown','agent_account_busy','agent_credential_busy',
    *agent_readiness.AUTH_ERRORS}


def is_waiting_error(error: Exception) -> bool:
    return getattr(error,'error_code',None) in WAITING_CODES


def reported_retry_delay(stdout: str, stderr: str) -> int:
    """Official clients may include a structured retry delay/reset time in their
    error event. Consume only that bounded value, never log errors."""
    delay = 0
    def bounded(seconds: float) -> None:
        nonlocal delay
        if 0 < seconds <= 604800 and math.isfinite(seconds):
            delay = max(delay, int(seconds) + 1)

    def retry_hint(value: Any, in_quota_snapshot: bool = False) -> None:
        nonlocal delay
        if isinstance(value, dict):
            for key, item in value.items():
                name = key.casefold()
                if name in {'retry_after_seconds', 'retry_after', 'retryafter', 'retry-after', 'retryafterms'}:
                    if type(item) in (int, float):
                        bounded(item / 1000 if name == 'retryafterms' else item)
                    elif name == 'retry-after' and isinstance(item, str) and item.isdecimal():
                        bounded(float(item))
                elif name in {'resets_at', 'reset_at', 'resetsat', 'resetat'}:
                    # A quota snapshot may describe an unrelated, unexhausted
                    # bucket alongside the actual 429. Its reset is not retry
                    # authority unless this bucket itself is exhausted.
                    exhausted = (type(value.get('usedPercent')) in (int, float)
                                 and value['usedPercent'] >= 100) or (
                                     type(value.get('remaining')) in (int, float) and value['remaining'] == 0)
                    if in_quota_snapshot and not exhausted:
                        continue
                    if type(item) in (int, float) and 0 < item < 100_000_000_000_000:
                        stamp = item / 1000 if item > 100_000_000_000 else item
                        bounded(stamp - time.time())
                    elif isinstance(item, str):
                        try:
                            stamp = datetime.fromisoformat(item.replace('Z', '+00:00'))
                            if stamp.tzinfo is not None:
                                bounded(stamp.timestamp() - time.time())
                        except ValueError:
                            pass
                elif isinstance(item, (dict, list)):
                    retry_hint(item, in_quota_snapshot or name in {'ratelimits', 'ratelimitsbylimitid'})
        elif isinstance(value, list):
            for item in value:
                retry_hint(item, in_quota_snapshot)
    for line in (stdout + '\n' + stderr).splitlines():
        try:
            retry_hint(json.loads(line))
        except (ValueError, RecursionError):
            pass
    return delay


def subscription_failure(stdout: str, stderr: str) -> AgentError:
    # Native clients can put their structured error on stdout and a generic
    # exit message on stderr. Retain only a fixed code, never either stream.
    text=(stdout+'\n'+stderr).casefold()
    # Claude Code validates --json-schema locally and exits 1 with only this on
    # stderr; read as an unavailable account it was retried every minute.
    if any(code in text for code in ('invalid_json_schema','invalid schema for response_format','invalid schema for response format',
                                     'is not a valid json schema')):
        return AgentError('agent_output_schema_invalid',retryable=False)
    if re.search(r'model.{0,200}(?:not supported|unsupported|not available|not found|does not exist)',text) or any(
        code in text for code in ('model_not_found','model_not_supported')):
        return AgentError('agent_model_unavailable',retryable=True)
    # Codex reports a throttled turn as "exceeded retry limit, last status: 429
    # Too Many Requests" even while the weekly quota has room. 2026-10-25 that
    # fell through to agent_subscription_unavailable, so the account was never
    # cooled down and every call kept retrying it instead of the fallbacks.
    if any(code in text for code in ('rate_limit_exceeded','usage_limit_reached','rate limit','hit your usage limit',
                                     'too many requests','status: 429')):
        return AgentError('subscription_rate_limited',retryable=True,retry_after_seconds=reported_retry_delay(stdout,stderr))
    for patterns, code in [
        (('refresh_token_reused','refresh token has already been used','refresh token reused'), 'agent_auth_refresh_reused'),
        (('token_revoked','token has been revoked','credentials revoked'), 'agent_auth_revoked'),
        (('refresh_token_expired','refresh token expired','refresh token has expired'), 'agent_auth_expired'),
        (('invalid_grant','invalid refresh token'), 'agent_auth_invalid')]:
        if any(pattern in text for pattern in patterns):
            return AgentError(code,retryable=True)
    if any(code in text for code in ('not logged in','login required','unauthorized')):
        return AgentError('agent_auth_unavailable',retryable=True)
    return AgentError('agent_subscription_unavailable',retryable=True)


MAX_TURNS=24
# Long calls fail with an API error near this age; retrying the same request repeats it.
PROVIDER_CUTOFF_SECONDS=840

# Fixed client/API error names. A diagnosis reports which appear, never the streams.
FAILURE_MARKERS=('overloaded','api_error','internal server error','service unavailable','bad gateway',
    'timed out','timeout','econnreset','socket hang up','network error','fetch failed','max turns',
    'maximum number of turns','prompt is too long','context window','aborted','sigterm','killed',
    'cancelled','canceled','permission denied','no space left','out of memory')


def failure_shape(stdout: str, stderr: str, returncode: int | None) -> str:
    """Bounded description of an unclassified client failure: exit status, result enums and markers."""
    fields=[f'rc={returncode}']
    try:result=json.loads(stdout)
    except ValueError:result=None
    if isinstance(result,dict):
        for key in ('type','subtype','stopReason','stop_reason','terminal_reason'):
            if key in result:fields.append(f"{key}={re.sub(r'[^a-z_]','',str(result[key]).casefold())[:32]}")
        for key in ('is_error','num_turns','api_error_status'):
            if type(result.get(key)) in (bool,int):fields.append(f'{key}={result[key]}')
        if 'error' in result:fields.append('error=present')
    else:
        fields.append(f'stdout_lines={len(stdout.splitlines())}')
    text=(stdout+'\n'+stderr).casefold()
    fields.append('markers='+(','.join(m.replace(' ','_') for m in FAILURE_MARKERS if m in text) or 'none'))
    return ' '.join(fields)


def unclassified_failure(provider: str, stdout: str, stderr: str, returncode: int | None,
                         elapsed: float = 0) -> AgentError:
    print(f'{provider} unclassified failure: {failure_shape(stdout,stderr,returncode)}',file=sys.stderr,flush=True)
    try:result=json.loads(stdout)
    except ValueError:result=None
    # A turn cap is the page's size, not the account: let recovery split the work.
    if isinstance(result,dict) and (result.get('subtype')=='error_max_turns' or (
            type(result.get('num_turns')) is int and result['num_turns']>=MAX_TURNS)):
        return AgentError('agent_incomplete_output',retryable=True)
    # A usage limit is the account's state, not the work: cool the account down
    # and let routing use a fallback until it resets.
    if isinstance(result,dict) and result.get('api_error_status')==429:
        return AgentError('subscription_rate_limited',retryable=True,retry_after_seconds=reported_retry_delay(stdout,stderr))
    # The provider API failed the turn. Retry once; a repeat on the same request
    # is treated by recovery like other capacity limits and replanned smaller.
    if isinstance(result,dict) and result.get('terminal_reason')=='api_error':
        return AgentError('agent_provider_cutoff' if elapsed>=PROVIDER_CUTOFF_SECONDS else 'agent_provider_error',
                          retryable=True)
    return AgentError('agent_subscription_unavailable',retryable=True)


@dataclass(frozen=True)
class AgentRequest:
    task: str
    prompt: str
    job_id: str
    cwd: Path
    timeout_seconds: int = 900
    images: tuple[Path, ...] = ()
    output_schema: dict[str, Any] | None = None
    reasoning_settings: dict[str, Any] | None = None
    max_output_tokens: int = 16384
    expect_json: bool = True
    require_image_inspection: bool = False
    response_observer: Callable[[dict[str, Any]], None] | None = dataclasses.field(default=None,repr=False,compare=False)
    client_metadata_observer: Callable[[dict[str, Any]], None] | None = dataclasses.field(default=None,repr=False,compare=False)


@dataclass(frozen=True)
class AgentResult:
    text: str
    usage: dict[str, Any]
    connection_id: str
    provider: str
    access_type: str
    model: str
    call_id: str
    settings_revision: int
    reasoning_effort: str = 'model_default'
    reasoning_budget: int | None = None
    reasoning_settings: dict[str, Any] | None = None

    def metadata(self) -> dict[str, Any]:
        return {"connectionId": self.connection_id, "provider": self.provider,
                "accessType": self.access_type, "model": self.model,
                "callId": self.call_id, "settingsRevision": self.settings_revision,
                "reasoningEffort":self.reasoning_effort,"reasoningBudget":self.reasoning_budget,"reasoningSettings":self.reasoning_settings}


def last_attempt_metadata() -> dict[str, Any]:
    return dict(_last_result.get())


def canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def client_usage_metadata(result: dict[str, Any]) -> dict[str, Any]:
    """Nonsecret numeric client counters only; never stdout, stderr or task text."""
    def counters(value):
        if not isinstance(value, dict): return {}
        return {key: number for key, number in list(value.items())[:64]
                if isinstance(key, str) and re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,79}', key)
                and type(number) in (int, float) and 0 <= number < 1e15}
    usage = result.get('modelUsage')
    inspection = result.get('imageInspection')
    inspection = {'required': inspection.get('required'), 'complete': inspection.get('complete'),
                  'readAttachments': inspection.get('readAttachments')} if isinstance(inspection, dict) else None
    valid_inspection = bool(inspection is not None and type(inspection['required']) is int and
        0 <= inspection['required'] <= 32 and type(inspection['complete']) is bool and
        isinstance(inspection['readAttachments'], list) and len(inspection['readAttachments']) <= 32 and
        all(type(index) is int and 1 <= index <= inspection['required'] for index in inspection['readAttachments']))
    return {'usage': counters(result.get('usage')),
        **({'imageInspection': inspection} if valid_inspection else {}),
        'modelUsage': {name: counters(value) for name, value in list(usage.items())[:32]
                      if isinstance(name, str) and re.fullmatch(r'[A-Za-z0-9_.:-]{1,100}', name)} if isinstance(usage, dict) else {},
        'numTurns': result.get('num_turns', result.get('numTurns'))
            if type(result.get('num_turns', result.get('numTurns'))) is int and
                0 <= result.get('num_turns', result.get('numTurns')) <= MAX_TURNS else None}


def observe_client_metadata(request: AgentRequest, result: dict[str, Any]) -> None:
    if request.client_metadata_observer is None:
        return
    try:
        request.client_metadata_observer(client_usage_metadata(result))
    except Exception:
        # Accounting must never discard a paid completion. The normal response
        # is still returned for durable storage; expose only this fixed code.
        print('client_usage_metadata_capture_unavailable', file=sys.stderr, flush=True)


def strict_json(text: str) -> Any:
    if len(text.encode()) > MAX_BYTES:
        raise AgentError("agent_output_too_large")
    def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise AgentError("agent_duplicate_json_key")
            result[key] = value
        return result
    try:
        return json.loads(text, object_pairs_hook=unique,
                          parse_constant=lambda _: (_ for _ in ()).throw(AgentError("agent_invalid_json")))
    except (ValueError, RecursionError) as error:
        raise AgentError("agent_invalid_json", retryable=True) from error


def load_credential(file: str | None) -> dict[str, Any]:
    if not file:
        raise AgentError("agent_auth_unavailable", retryable=True)
    path = Path(file)
    root = Path("/etc/topomare/rockingest/secrets")
    if not path.is_absolute() or root not in path.parents or path.resolve() != path:
        raise AgentError("agent_credential_path_rejected")
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or stat.S_IMODE(info.st_mode) != 0o400:
            raise AgentError("agent_credential_permissions")
        with os.fdopen(descriptor, "r", closefd=False) as stream:
            value = strict_json(stream.read(1024 * 1024 + 1))
        if not isinstance(value, dict):
            raise AgentError("agent_credential_invalid")
        return value
    finally:
        os.close(descriptor)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req: Any, fp: Any, code: Any, msg: Any, headers: Any, newurl: Any) -> None:
        raise AgentError("agent_endpoint_redirect_rejected")


def api_post(url: str, headers: dict[str, str], payload: dict[str, Any], timeout: int) -> dict[str, Any]:
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
        raise AgentError("agent_endpoint_invalid")
    request = urllib.request.Request(url, data=canonical(payload),
                                    headers={"Content-Type": "application/json", **headers}, method="POST")
    try:
        with urllib.request.build_opener(NoRedirect).open(request, timeout=timeout) as response:
            value = strict_json(response.read(MAX_BYTES + 1).decode())
    except urllib.error.HTTPError as error:
        # Provider bodies can echo source data or credentials; never record them.
        code = "agent_auth_unavailable" if error.code in {401, 403} else (
            "subscription_rate_limited" if error.code == 429 else (
                "agent_provider_unavailable" if error.code >= 500 else "agent_request_rejected"))
        delay=0
        retry_after=error.headers.get('Retry-After','') if error.headers else ''
        try:
            delay=int(retry_after)
        except ValueError:
            try:
                from email.utils import parsedate_to_datetime
                delay=max(0,int((parsedate_to_datetime(retry_after)-datetime.now(timezone.utc)).total_seconds()))
            except (TypeError,ValueError,OverflowError):pass
        raise AgentError(code, retryable=error.code in {401, 403, 429} or error.code >= 500, retry_after_seconds=delay) from None
    except (TimeoutError, urllib.error.URLError):
        raise AgentError("agent_provider_unavailable", retryable=True) from None
    if not isinstance(value, dict):
        raise AgentError("agent_invalid_response", retryable=True)
    return value


def validated_images(request: AgentRequest) -> list[tuple[str, bytes]]:
    if len(request.images) > 16:
        raise AgentError("agent_image_size_rejected")
    result = []
    total = 0
    for path in request.images:
        resolved = path.resolve()
        if not path.is_absolute() or resolved != path or not resolved.is_relative_to(request.cwd.resolve()):
            raise AgentError("agent_image_path_rejected")
        info = resolved.stat()
        total += info.st_size
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= MAX_IMAGE_BYTES or total > MAX_TOTAL_IMAGE_BYTES:
            raise AgentError("agent_image_size_rejected")
        with resolved.open("rb") as stream:
            data = stream.read(MAX_IMAGE_BYTES + 1)
        if len(data) != info.st_size:
            raise AgentError("agent_image_size_rejected")
        media = mimetypes.guess_type(str(path))[0]
        if media not in {"image/png", "image/jpeg", "image/webp", "image/gif"}:
            raise AgentError("agent_image_format_rejected")
        result.append((media, data))
    return result


def image_content(request: AgentRequest) -> list[tuple[str, str]]:
    return [(media, base64.b64encode(data).decode("ascii")) for media, data in validated_images(request)]


def request_settings(connection:dict[str,Any],model:str,request:AgentRequest)->dict[str,Any]:
    settings=request.reasoning_settings if request.reasoning_settings is not None else {}
    entry=next((v for v in connection.get('capabilities',{}).get('modelCatalog',{}).get('entries',[]) if v['model']==model),{})
    if native_reasoning.settings_error(connection['provider'],model,connection['access_type'],entry,settings):
        raise AgentNotDispatched('agent_reasoning_effort_invalid')
    return settings


def native_api(connection: dict[str, Any], model: str, request: AgentRequest) -> tuple[str, dict[str, Any]]:
    def observed_post(*args, **kwargs):
        value=api_post(*args, **kwargs)
        if request.response_observer is not None: request.response_observer(value)
        return value
    parameters=native_reasoning.expand(request_settings(connection,model,request))
    credential = load_credential(connection["credential_file"]) if connection.get("credential_file") else {}
    key = credential.get("apiKey", "")
    if not isinstance(key, str) or not key and connection['provider']!='compatible':
        raise AgentError("agent_auth_unavailable", retryable=True)
    images = image_content(request)
    provider = connection["provider"]
    endpoint = connection.get("endpoint")
    if endpoint:
        parsed=urllib.parse.urlsplit(endpoint)
        local=(provider=='compatible' and parsed.scheme=='http' and parsed.hostname=='rockingest-local-model'
            and parsed.port==8000 and parsed.path.rstrip('/')=='/v1')
        if parsed.username or parsed.password or parsed.query or parsed.fragment or (parsed.scheme!='https' and not local):
            raise AgentError("agent_endpoint_invalid")
    if provider == "openai":
        content = [{"type": "input_text", "text": request.prompt}] + [
            {"type": "input_image", "image_url": f"data:{media};base64,{data}"} for media, data in images]
        payload: dict[str, Any] = {"model": model, "input": [{"role": "user", "content": content}],
                                   "max_output_tokens": request.max_output_tokens, "store": False}
        if request.output_schema:
            payload["text"] = {"format": {"type": "json_schema", "name": "rockingest_result",
                                           "schema": request.output_schema, "strict": True}}
        payload.update(parameters)
        payload['service_tier']='default'
        value = observed_post((endpoint or "https://api.openai.com/v1").rstrip("/") + "/responses",
                         {"Authorization": f"Bearer {key}"}, payload, request.timeout_seconds)
        if value.get("status") != "completed":
            raise AgentError("agent_incomplete_output", retryable=True)
        blocks = [block for item in value.get("output", []) if item.get("type") == "message"
                  for block in item.get("content", [])]
        if any(block.get("type") == "refusal" for block in blocks):
            raise AgentError("agent_refusal")
        return "".join(block.get("text", "") for block in blocks if block.get("type") == "output_text"), value.get("usage", {})
    if provider == "anthropic":
        content = [{"type": "text", "text": request.prompt}] + [
            {"type": "image", "source": {"type": "base64", "media_type": media, "data": data}} for media, data in images]
        payload = {"model": model, "max_tokens": request.max_output_tokens,
                   "messages": [{"role": "user", "content": content}]}
        output_config:dict[str,Any]={}
        if request.output_schema:
            output_config["format"] = {"type": "json_schema", "schema": request.output_schema}
        output_config.update(parameters.pop('output_config',{}))
        if output_config:payload["output_config"]=output_config
        payload.update(parameters)
        payload['service_tier']='standard_only'
        value = observed_post((endpoint or "https://api.anthropic.com/v1").rstrip("/") + "/messages",
                         {"x-api-key": key, "anthropic-version": "2023-06-01"}, payload, request.timeout_seconds)
        if value.get("stop_reason") != "end_turn":
            raise AgentError("agent_incomplete_output", retryable=True)
        return "".join(block.get("text", "") for block in value.get("content", []) if block.get("type") == "text"), value.get("usage", {})
    if provider == "google":
        parts = [{"text": request.prompt}] + [{"inlineData": {"mimeType": media, "data": data}} for media, data in images]
        generation: dict[str, Any] = {"maxOutputTokens": request.max_output_tokens}
        generation.update(parameters)
        if request.output_schema:
            generation.update(responseMimeType="application/json", responseJsonSchema=request.output_schema)
        value = observed_post((endpoint or "https://generativelanguage.googleapis.com/v1beta").rstrip("/") +
                         "/models/" + urllib.parse.quote(model.removeprefix("models/"), safe="") + ":generateContent",
                         {"x-goog-api-key": key}, {"contents": [{"role": "user", "parts": parts}],
                         "generationConfig": generation}, request.timeout_seconds)
        candidates = value.get("candidates", [])
        if not candidates or candidates[0].get("finishReason") != "STOP":
            raise AgentError("agent_incomplete_output", retryable=True)
        return "".join(part.get("text", "") for part in candidates[0].get("content", {}).get("parts", []) if not part.get("thought")), value.get("usageMetadata", {})
    if provider == 'cohere':
        content=[{'type':'text','text':request.prompt}]+[{'type':'image_url','image_url':{'url':f'data:{media};base64,{data}'}} for media,data in images]
        payload={'model':model,'messages':[{'role':'user','content':content}],'max_tokens':request.max_output_tokens}
        if request.output_schema:payload['response_format']={'type':'json_object','schema':request.output_schema}
        payload.update(parameters)
        value=observed_post((endpoint or task_routing.registry()['providers'][provider]['endpoint']).rstrip('/')+'/v2/chat',
            {'Authorization':f'Bearer {key}'},payload,request.timeout_seconds)
        if value.get('finish_reason') not in {'COMPLETE','STOP_SEQUENCE'}:raise AgentError('agent_incomplete_output',retryable=True)
        return ''.join(v.get('text','') for v in value.get('message',{}).get('content',[]) if v.get('type')=='text'),value.get('usage',{}).get('tokens',{})
    if provider in task_routing.registry()['providers'] and task_routing.registry()['providers'][provider]['protocol']=='chat':
        prompt=request.prompt
        if request.output_schema:prompt+='\nReturn only JSON matching this schema: '+canonical(request.output_schema).decode()
        content = [{"type": "text", "text": prompt}] + [
            {"type": "image_url", "image_url": {"url": f"data:{media};base64,{data}"}} for media, data in images]
        payload = {"model": model, "messages": [{"role": "user", "content": content if images else prompt}],
                   "max_tokens": request.max_output_tokens}
        payload.update(parameters)
        if request.output_schema:
            if provider in {'compatible','xai','mistral','meta','qwen'}:
                payload["response_format"] = {"type": "json_schema", "json_schema": {
                    "name": "rockingest_result", "strict": True, "schema": request.output_schema}}
            elif provider in {'deepseek','kimi','zai'}:payload['response_format']={'type':'json_object'}
        value = observed_post((endpoint or task_routing.registry()['providers'][provider]['endpoint']).rstrip("/") + "/chat/completions", {"Authorization": f"Bearer {key}"} if key else {},
                         payload, request.timeout_seconds)
        choices = value.get("choices", [])
        if not choices or choices[0].get("finish_reason") != "stop":
            raise AgentError("agent_incomplete_output", retryable=True)
        if choices[0].get("message", {}).get("refusal"):
            raise AgentError("agent_refusal")
        result=choices[0].get("message", {}).get("content", "")
        if isinstance(result,list):result=''.join(block.get('text','') for block in result if block.get('type')=='text')
        return result,value.get("usage", {})
    raise AgentError("agent_provider_unsupported")


# Seconds between a running client's ticks (bounded_communicate's tick callback).
TICK_SECONDS = 10


def bounded_communicate(process: subprocess.Popen, prompt: str, timeout: int, tick: Callable[[], None] | None = None) -> tuple[str, str]:
    """Drain both pipes while writing stdin; enforce the limit before buffering.

    tick, when given, runs about every TICK_SECONDS while the client runs."""
    assert process.stdin and process.stdout and process.stderr
    started=time.monotonic();output={'stdout':bytearray(),'stderr':bytearray()};pending=memoryview(prompt.encode())
    ticked=started
    with selectors.DefaultSelector() as selector:
        for stream,label in ((process.stdin,'stdin'),(process.stdout,'stdout'),(process.stderr,'stderr')):
            os.set_blocking(stream.fileno(),False)
            selector.register(stream,selectors.EVENT_WRITE if label=='stdin' else selectors.EVENT_READ,label)
        while selector.get_map():
            if time.monotonic()-started>=timeout:
                raise AgentError('agent_timeout',retryable=True)
            if tick and time.monotonic()-ticked>=TICK_SECONDS:
                ticked=time.monotonic();tick()
            for key,_ in selector.select(min(1,max(.01,timeout-(time.monotonic()-started)))):
                if key.data=='stdin':
                    try:written=os.write(key.fileobj.fileno(),pending[:65536])
                    except BrokenPipeError:written=len(pending)
                    pending=pending[written:]
                    if not pending:selector.unregister(key.fileobj);key.fileobj.close()
                else:
                    chunk=os.read(key.fileobj.fileno(),65536)
                    if not chunk:selector.unregister(key.fileobj);key.fileobj.close();continue
                    output[key.data].extend(chunk)
                    if sum(map(len,output.values()))>MAX_BYTES:raise AgentError('agent_output_too_large')
        process.wait(timeout=max(.01,timeout-(time.monotonic()-started)))
    return bytes(output['stdout']).decode(errors='replace'),bytes(output['stderr']).decode(errors='replace')


def credential_account(provider: str, value: dict[str,Any]) -> str | None:
    if provider=='anthropic':
        oauth=value.get('claudeAiOauth',{})
        stable=oauth.get('accountUuid') or value.get('accountUuid')
        tokens=[oauth.get('accessToken')]
        refresh=oauth.get('refreshToken')
    elif provider=='xai':
        # Entries per issuer and client; one user_id is the stable account.
        entries=[entry for entry in value.values() if isinstance(entry,dict) and entry.get('refresh_token')]
        oauth=max(entries,key=lambda entry:str(entry.get('expires_at') or '')) \
            if len({entry.get('user_id') for entry in entries})==1 else {}
        stable=oauth.get('user_id')
        tokens=[oauth.get('key')]
        refresh=oauth.get('refresh_token')
    elif provider=='openai':
        oauth=value.get('tokens',{})
        stable=value.get('account_id') or oauth.get('account_id') or value.get('email')
        tokens=[value.get('id_token'),value.get('access_token'),oauth.get('id_token'),oauth.get('access_token')]
        refresh=value.get('refresh_token') or oauth.get('refresh_token')
    else:
        stable=value.get('account_id') or value.get('email')
        tokens=[value.get('id_token'),value.get('access_token')]
        refresh=value.get('refresh_token')
    if stable:return str(stable)
    for token in tokens:
        if isinstance(token,str) and token.count('.')==2:
            try:
                body=token.split('.')[1]
                claims=strict_json(base64.urlsafe_b64decode(body+'='*(-len(body)%4)).decode())
                if isinstance(claims,dict) and isinstance(claims.get('sub'),str):return claims['sub']
            except Exception:pass
    # A provider that keeps an opaque refresh credential unchanged can refresh
    # its access token without changing this connection's commissioned account.
    return 'refresh:'+hashlib.sha256(refresh.encode()).hexdigest() if isinstance(refresh,str) and refresh else None


def grok_image_inspection(grok_home: Path, cwd: Path, images: tuple[Path, ...]) -> dict[str, Any]:
    """Evidence that the read-only native client opened every required original.

    This is transport evidence, not proof that the model interpreted it well.
    Return attachment numbers only, never source text, paths or credentials.
    """
    required = {str(path.resolve()): index for index, path in enumerate(images, 1)}
    inspected, calls, budget = set(), {}, MAX_BYTES
    try:
        for stream in sorted((grok_home / 'sessions').glob('**/updates.jsonl')):
            with stream.open('rb') as source:
                while line := source.readline(budget + 1):
                    budget -= len(line)
                    if budget < 0:
                        raise ValueError('inspection_stream_limit')
                    try:
                        event = json.loads(line)
                    except ValueError:
                        continue
                    event = event.get('params', event)
                    update = event.get('update', event)
                    if not isinstance(update, dict) or update.get('sessionUpdate') not in ('tool_call', 'tool_call_update'):
                        continue
                    identity = update.get('toolCallId')
                    if not isinstance(identity, str):
                        continue
                    call = calls.setdefault((str(stream), identity), {})
                    raw = update.get('rawInput')
                    if isinstance(raw, dict):
                        target = raw.get('file_path', raw.get('path', raw.get('target_file')))
                        if isinstance(target, str):
                            call['path'] = str((cwd / target).resolve())
                    for key in ('kind', 'status'):
                        if key in update:
                            call[key] = update[key]
                    if call.get('kind') == 'read' and call.get('status') == 'completed' and call.get('path') in required:
                        inspected.add(required[call['path']])
    except (OSError, ValueError, TypeError, AttributeError):
        return {'required': len(images), 'readAttachments': sorted(inspected), 'complete': False}
    return {'required': len(images), 'readAttachments': sorted(inspected), 'complete': len(inspected) == len(images)}


def grok_turn_shape(grok_home: Path, cwd: Path) -> str:
    """Summarize an unfinished Grok session's tool calls from its update stream, without any text."""
    counts: dict[str, int] = {}
    calls: dict[str, dict[str, str]] = {}
    def note(key: str) -> None:
        key = re.sub(r'[^A-Za-z0-9_.:/-]', '', key)[:64]
        counts[key] = counts.get(key, 0) + 1
    def path_class(value: Any) -> str:
        if not isinstance(value, str) or not value: return 'none'
        path = Path(value) if Path(value).is_absolute() else cwd / value
        place = 'cwd' if path.resolve().is_relative_to(cwd.resolve()) else 'outside'
        exists = 'file' if path.is_file() else 'dir' if path.is_dir() else 'missing'
        return f'{place}:{exists}:{path.suffix.casefold()[:6] or "-"}'
    try:
        for stream in sorted((grok_home / 'sessions').glob('**/updates.jsonl')):
            for line in stream.read_text(errors='replace').splitlines():
                try: event = json.loads(line)
                except ValueError: note('unparsed'); continue
                # Grok 1.0.49 wraps each ACP update in a JSON-RPC notification.
                if isinstance(event, dict) and isinstance(event.get('params'), dict): event = event['params']
                update = event.get('update', event) if isinstance(event, dict) else {}
                if not isinstance(update, dict): continue
                if 'sessionUpdate' not in update:
                    # An unrecognized layout: field names and event types only, never values.
                    label = next((str(update[k]) for k in ('type', 'kind', 'event') if isinstance(update.get(k), str)), '')
                    note(label[:24] + ':' + '.'.join(sorted(map(str, update))[:6]))
                    continue
                kind = str(update['sessionUpdate'])
                if kind.startswith('tool_call'):
                    call = calls.setdefault(str(update.get('toolCallId', len(calls))), {})
                    raw = update.get('rawInput') if isinstance(update.get('rawInput'), dict) else {}
                    target = raw.get('file_path', raw.get('path', raw.get('target_file')))
                    if raw and 'target' not in call:
                        # Without a path, name only the input fields, never their values.
                        call['target'] = path_class(target) if target else '.'.join(sorted(map(str, raw))[:4])
                    # A tool title starts with the tool's label; keep only that bare word.
                    label = str(update.get('title') or '').split(' ', 1)[0]
                    if re.fullmatch(r'[A-Za-z_]{1,16}', label): call.setdefault('tool', label)
                    if update.get('kind'): call['kind'] = str(update['kind'])
                    if update.get('status'): call['status'] = str(update['status'])
                elif kind not in ('agent_message_chunk', 'agent_thought_chunk', 'user_message_chunk'):
                    note(kind)
    except OSError:
        note('unreadable')
    for call in calls.values():
        note(':'.join(call.get(k, '-') for k in ('tool', 'kind', 'status', 'target')))
    return 'shape=' + (','.join(f'{k}*{n}' for k, n in sorted(counts.items())[:24]) or 'empty')


def grok_failure_note(grok_home: Path, cwd: Path, stdout: str, stderr: str, returncode: int | None, elapsed: float) -> str:
    """One bounded line for a Grok call that exited non-zero: its result enums and markers plus its tool outcomes.

    A cancelled turn (rc 1, stopReason=cancelled, num_turns reported as the cap) left no trace of what it did: on
    2026-11-21 live sessions showed 2-4 tool calls, one a refused read of the client's own prompt copy outside cwd.
    """
    return (f'xai failed turn: {failure_shape(stdout, stderr, returncode)} elapsed={int(elapsed)} '
            f'{grok_turn_shape(grok_home, cwd)}')


def grok_runtime_note(cwd: Path, images: tuple[Path, ...]) -> str:
    """What the Grok client can actually do, appended to its prompt (hotfix 17a, 2026-11-21).

    The shared direct-answer policy says images are "attached" and may be cropped or magnified. Grok has only read_file:
    nothing is attached, nothing can be cropped, written or run. Its cancelled turns spent their 24 turns guessing
    /home/workdir/attachments/image.png, reading the working directory itself and re-reading an image with offset/limit,
    then the client cancelled them (train 17's failed-turn lines)."""
    names = ', '.join(path.name if path.resolve().is_relative_to(cwd.resolve()) else str(path) for path in images)
    return ('\nRuntime for this client: your only tool is read_file. Nothing is attached and nothing can be cropped, '
            'magnified, written or run; there is no shell and no Python, so do not look for programs, skills or other files. ' + (f'The original images are these files in your working directory: {names}. '
            'Open each once with read_file, with no offset or limit. ' if images else '') +
            'The complete task input is INPUT above: do not read task-input.json, and never read a directory. '
            'When every required image has been read, return the JSON result.')


def gemini_read_policy_pattern(root: Path) -> str:
    path=re.escape(json.dumps(str(root.resolve())+'/')[:-1])+r'(?![^"\n]*(?:\.\.|\\))[^"\n]+"'
    filename=r'"file_path"\s*:\s*'+path
    pair=r'(?:'+filename+r'|"(?:start_line|end_line)"\s*:\s*[0-9]+)'
    return r'^(?=[\s\S]*'+filename+r')\{\s*'+pair+r'(?:\s*,\s*'+pair+r'){0,2}\s*\}$'


@contextmanager
def credential_lock(target, purpose, timeout=5):
    """Cross-container lease beside the commissioned cache; contains no secrets."""
    target=Path(target)
    descriptor=os.open(target.with_name('.'+purpose+'.lock'),os.O_RDONLY|os.O_CREAT|os.O_NOFOLLOW,0o400)
    try:
        info=os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_uid!=0 or stat.S_IMODE(info.st_mode)!=0o400:
            raise AgentError('agent_credential_permissions')
        deadline=time.monotonic()+timeout
        while True:
            try:fcntl.flock(descriptor,fcntl.LOCK_EX|fcntl.LOCK_NB);break
            except BlockingIOError:
                if time.monotonic()>=deadline:
                    raise AgentError('agent_credential_busy',retryable=True,retry_after_seconds=5) from None
                time.sleep(.05)
        yield
    finally:os.close(descriptor)


_subscription_slots = contextvars.ContextVar('subscription_slots', default=frozenset())

# Seconds before a Grok access token's expiry from which its client may renew.
# Beyond the longest call (the 1200 s interpretation budget) plus slack, so a call
# started before it never renews in flight while another client renews.
XAI_RENEWAL_MARGIN = 2700


def xai_renewal_due(credential_file: str, margin: int = XAI_RENEWAL_MARGIN) -> bool:
    """Whether the official Grok client may renew this sign-in now.

    Unreadable, ambiguous or undated sign-ins count as due: serializing is always safe."""
    try:
        entries = [v for v in json.loads(Path(credential_file).read_text()).values() if isinstance(v, dict)]
        if len(entries) != 1:
            return True
        stamp = re.fullmatch(r'(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.\d+)?Z', entries[0]['expires_at'])
        expires = datetime.strptime(stamp.group(1), '%Y-%m-%dT%H:%M:%S').replace(tzinfo=timezone.utc).timestamp()
        return expires - time.time() < margin
    except Exception:
        return True


def parallel_subscription(connection) -> bool:
    """Calls on one sign-in may run side by side: never while its client may renew.

    OpenAI has its own renewal lease (openai_renewal_lease). A Grok sign-in carries
    its expiry, so its calls share the account except near renewal; Grok was held
    to one call at a time with every other provider unusable (2026-11-19)."""
    if connection['access_type'] != 'subscription' or connection['provider'] == 'openai':
        return True
    return connection['provider'] == 'xai' and not xai_renewal_due(connection['credential_file'])


@contextmanager
def subscription_slot(connection, timeout=5):
    """Reserve before dispatch; nested execution reuses this thread's lease."""
    if parallel_subscription(connection):
        yield
        return
    key = str(Path(connection['credential_file']).parent)
    held = _subscription_slots.get()
    if key in held:
        yield
        return
    with credential_lock(connection['credential_file'], 'subscription', timeout=timeout):
        token = _subscription_slots.set(held | {key})
        try:
            yield
        finally:
            _subscription_slots.reset(token)


def synchronize_subscription_cache(connection, credential, cache_file):
    """Keep rotations even after failed inference; never overwrite a newer login.

    Returns the credential the commissioned file now holds from this client: the
    rotation it wrote, or credential when there was nothing to write. A later
    write-back of the same client passes that value, so a second rotation lands too."""
    provider=connection['provider'];target=Path(connection['credential_file'])
    refreshed=cache_file.read_bytes()
    if refreshed==canonical(credential):return credential
    value=strict_json(refreshed.decode())
    if not isinstance(value,dict):raise AgentError('agent_credential_invalid')
    if provider=='anthropic' and 'accountUuid' in credential and 'accountUuid' not in value:
        value['accountUuid']=credential['accountUuid']
    # The client writes its cache in its own formatting, so once it has rotated, its bytes
    # never equal the canonical form written back: compare content, or every write-back
    # tick rewrote the same credential (every ~10 s for the rest of the renewing call, 2026-11-20).
    if value==credential:return credential
    account=credential_account(provider,credential)
    if account!=credential_account(provider,value):raise AgentError('agent_credential_account_changed')
    if not account:return credential
    with credential_lock(target,'credential-write'):
        if load_credential(str(target))!=credential:return credential
        temporary=target.with_name(target.name+'.'+str(uuid4())+'.tmp')
        try:
            fd=os.open(temporary,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o400)
            with os.fdopen(fd,'wb') as stream:
                stream.write(canonical(value));stream.flush();os.fsync(stream.fileno())
            os.replace(temporary,target)
            directory_fd=os.open(target.parent,os.O_RDONLY|os.O_DIRECTORY)
            try:os.fsync(directory_fd)
            finally:os.close(directory_fd)
        finally:temporary.unlink(missing_ok=True)
    return value


# Seconds before access-token expiry from which an OpenAI client may renew.
OPENAI_RENEWAL_MARGIN = 1800


def openai_renewal_due(credential_file: str, margin: int = OPENAI_RENEWAL_MARGIN) -> bool:
    """Whether the official client may rotate this ChatGPT refresh token now.

    Unreadable or undated tokens count as due: serializing is always safe. A
    missing file has nothing to renew; the client reports that itself.
    """
    path = Path(credential_file)
    if not path.exists():
        return False
    try:
        token = json.loads(path.read_text())['tokens']['access_token']
        payload = token.split('.')[1]
        expires = json.loads(base64.urlsafe_b64decode(payload + '=' * (-len(payload) % 4)))['exp']
        return float(expires) - time.time() < margin
    except Exception:
        return True


@contextmanager
def openai_renewal_lease(credential_file: str):
    """OpenAI calls on one account run in parallel, except near renewal.

    Two clients renewing the same rotating refresh token at once make the
    provider treat it as reuse and revoke the sign-in. Only the holder of this
    lease may start a client while renewal is due; the renewed token is written
    back before the lease ends, so the next caller sees it as current.
    """
    if not openai_renewal_due(credential_file):
        yield
        return
    with credential_lock(credential_file, 'subscription'):
        yield


# One native client per process. After every call the controller kills every process of its one child
# UID (codex_environment.require_child_uid_reaped, a security boundary), so a second client running in
# the same process was SIGKILLed whenever the first call ended (rc=-9; two calls per worker in the
# 3-slot trial, 2026-11-20 05:23). A second concurrent call is refused before its client starts.
_native_client = threading.Lock()


@contextmanager
def native_client_slot():
    if not _native_client.acquire(blocking=False):
        raise AgentNotDispatched('agent_native_client_busy', retryable=True, retry_after_seconds=5)
    try:
        yield
    finally:
        _native_client.release()


def subscription(connection: dict[str, Any], model: str, request: AgentRequest,
                 openai_executor: Callable[..., str] | None) -> tuple[str, dict[str, Any]]:
    if connection['provider']=='openai':
        with openai_renewal_lease(connection['credential_file']), native_client_slot():
            return _subscription(connection,model,request,openai_executor)
    # Official clients rotate opaque refresh tokens. Two disposable homes may
    # not refresh the same generation concurrently. Other accounts can proceed.
    load_credential(connection['credential_file'])
    with subscription_slot(connection), native_client_slot():
        return _subscription(connection,model,request,openai_executor)


def _subscription(connection: dict[str, Any], model: str, request: AgentRequest,
                 openai_executor: Callable[..., str] | None) -> tuple[str, dict[str, Any]]:
    from .codex_environment import (codex_child_process_config, codex_popen_kwargs,
        disposable_codex_directory, prepare_codex_workspace, require_child_uid_reaped)
    settings=request_settings(connection,model,request)
    if connection["provider"] == "openai":
        if openai_executor is None:
            from .codex_review import _run_openai_subscription_exec_locked
            openai_executor = _run_openai_subscription_exec_locked
        with disposable_codex_directory(prefix="agent-schema-") as directory:
            schema_path = None
            if request.output_schema:
                schema_path = directory / "schema.json"
                schema_path.write_bytes(canonical(request.output_schema))
                schema_path.chmod(0o444)
                prepare_codex_workspace(directory, codex_child_process_config(), writable=False)
            return openai_executor(request.prompt, timeout_seconds=request.timeout_seconds,
                cwd=request.cwd, run_id=request.job_id, model_override=model,
                reasoning_effort=settings.get("reasoning.effort"), output_schema=schema_path,
                images=request.images, credential_file=connection["credential_file"]), {}
    child = codex_child_process_config()
    credential = load_credential(connection["credential_file"])
    provider = connection["provider"]
    with disposable_codex_directory(prefix="agent-subscription-") as directory:
        directory.chmod(0o711)
        home = directory / "home"
        home.mkdir(mode=0o700)
        env = {**child.environment, "HOME": str(home), "NO_BROWSER": "true",
               "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC":"1","DISABLE_AUTOUPDATER":"1",
               "GEMINI_TELEMETRY_ENABLED":"false","GEMINI_TELEMETRY_LOG_PROMPTS":"false"}
        prompt = request.prompt + ("\nReturn only the complete JSON result." if request.expect_json else "\nReturn only the requested artifact.")
        if request.require_image_inspection:
            prompt += '\nBefore returning structured output, use read_file to inspect EVERY listed original image. A placeholder or a plan to read the images is not a completed inspection.'
        if request.output_schema:
            prompt += "\nOutput schema: " + canonical(request.output_schema).decode()
        for image in request.images:
            if not image.resolve().is_relative_to(request.cwd.resolve()):
                raise AgentError("agent_image_path_rejected")
            prompt += f"\nInspect original image: {image}"
        if provider == "anthropic":
            env['CLAUDE_CODE_MAX_OUTPUT_TOKENS']=str(request.max_output_tokens)
            if 'MAX_THINKING_TOKENS' in settings:
                env['MAX_THINKING_TOKENS']=str(settings['MAX_THINKING_TOKENS'])
            cache = home / ".claude"
            cache.mkdir(mode=0o700)
            cache_file = cache / ".credentials.json"
            cache_file.write_bytes(canonical(credential))
            config_file = home / ".claude.json"
            config_file.write_text('{"hasCompletedOnboarding":true}')
            config_file.chmod(0o600)
            os.chown(config_file, child.uid, child.gid)
            # Not --bare: bare mode never reads the subscription's OAuth cache.
            # The disposable home has no hooks, plugins or memory to skip.
            args = ["claude", "-p", "--model", model, "--output-format", "json",
                    '--tools','Read','--no-session-persistence','--max-turns',str(MAX_TURNS),
                    "--allowedTools", f"Read({request.cwd}/**)", "--disallowedTools", f'Read({home}/**),Read(/etc/**),Read(/run/**),Read(/proc/**)',
                    '--permission-prompts','none']
            client_settings={'availableModels':[model],'fallbackModel':[],'switchModelsOnFlag':False}
            if 'alwaysThinkingEnabled' in settings:client_settings['alwaysThinkingEnabled']=settings['alwaysThinkingEnabled']
            args += ['--settings',canonical(client_settings).decode()]
            if 'CLAUDE_CODE_DISABLE_ADAPTIVE_THINKING' in settings:
                env['CLAUDE_CODE_DISABLE_ADAPTIVE_THINKING']='1' if settings['CLAUDE_CODE_DISABLE_ADAPTIVE_THINKING'] else '0'
            if 'effort' in settings:args += ['--effort',settings['effort']]
            if request.output_schema:
                args += ["--json-schema", canonical(request.output_schema).decode()]
        elif provider == "xai":
            cache = home / ".grok"
            cache.mkdir(mode=0o700)
            cache_file = cache / "auth.json"
            cache_file.write_bytes(canonical(credential))
            env.update({"GROK_HOME": str(cache), "GROK_DISABLE_AUTOUPDATER": "1", "GROK_EXTERNAL_OTEL": "false"})
            # Deny wins over every allow and covers shell reads too; the
            # client's own credential cache stays outside what tools may read.
            config_file = cache / "config.toml"
            prompt_file = directory / "prompt.txt"
            # Grok rereads its own prompt file; a refused read cancels the whole turn.
            config_file.write_text('[cli]\nauto_update = false\n\n[features]\ntelemetry = "off"\n\n[permission]\n'
                'allow = ' + json.dumps([f"Read({request.cwd}/**)", f"Read({prompt_file})"]) + '\n'
                'deny = ' + json.dumps([f"Read({home}/**)", "Read(/etc/**)", "Read(/run/**)", "Read(/proc/**)"]) + '\n')
            config_file.chmod(0o600)
            os.chown(config_file, child.uid, child.gid)
            prompt += grok_runtime_note(request.cwd, tuple(request.images))
            prompt_file.write_text(prompt)
            prompt_file.chmod(0o444)
            prompt = ""
            args = ["grok", "--prompt-file", str(prompt_file), "--model", model, "--output-format", "json",
                    # Tool search offers integrations that dontAsk then refuses, which cancels the turn.
                    "--tools", "read_file", "--disallowed-tools", "search_tool,use_tool",
                    "--max-turns", str(MAX_TURNS), "--disable-web-search", "--no-subagents",
                    "--no-plan", "--permission-mode", "dontAsk", "--leader-socket", str(cache / "leader.sock")]
            if "reasoning_effort" in settings:
                args += ["--reasoning-effort", settings["reasoning_effort"]]
            if request.output_schema:
                args += ["--json-schema", canonical(request.output_schema).decode()]
        elif provider == "google":
            cache = home / ".gemini"
            cache.mkdir(mode=0o700)
            cache_file = cache / "oauth_creds.json"
            cache_file.write_bytes(canonical(credential))
            settings_file = cache / "settings.json"
            settings_value:dict[str,Any]={"security":{"auth":{"selectedType":"oauth-personal"}},
                "telemetry":{"enabled":False,"logPrompts":False},"privacy":{"usageStatisticsEnabled":False},
                "model":{"maxSessionTurns":MAX_TURNS}}
            if settings:
                settings_value['modelConfigs']={'customOverrides':[{'match':{'model':model},
                    'modelConfig':{'generateContentConfig':native_reasoning.expand(settings)}}]}
            settings_file.write_bytes(canonical(settings_value))
            settings_file.chmod(0o600)
            os.chown(settings_file, child.uid, child.gid)
            policies=cache/'policies';policies.mkdir(mode=0o700)
            # Highest priority denies every tool except source-local reads. The
            # official client handles OAuth privately; tools cannot read its cache.
            policy=policies/'rockingest.toml'
            allowed_pattern=gemini_read_policy_pattern(request.cwd)
            policy.write_text('[[rule]]\ntoolName="*"\ndecision="deny"\npriority=900\n\n'+
                '[[rule]]\ntoolName="read_file"\nargsPattern='+json.dumps(allowed_pattern)+
                '\ndecision="allow"\npriority=999\n')
            for owned in (policies,policy):os.chown(owned,child.uid,child.gid)
            policy.chmod(0o400)
            # -p takes a prompt argument; stdin remains the source of task text.
            args = ["gemini", "--prompt", 'Follow the source review instructions on stdin.',
                    "--model", model, "--output-format", "json"]
        else:
            raise AgentError("agent_subscription_unsupported")
        cache_file.chmod(0o600)
        os.chown(cache, child.uid, child.gid)
        os.chown(cache_file, child.uid, child.gid)
        # Hand the home over last: the controller cannot write into a
        # child-owned directory without DAC override, only read it.
        os.chown(home, child.uid, child.gid)
        process = None
        # What the commissioned file holds from this client: the credential it was
        # given, then each rotation written back.
        written = [credential]
        def write_back():
            written[0] = synchronize_subscription_cache(connection, written[0], cache_file)
        tick = None
        if provider == "xai":
            # Grok renews in flight when its token expires during a call. Until the
            # renewal reaches the commissioned file, every other call on the sign-in
            # waits (renewal is exclusive); written back only at the end, a call that
            # ran on for 18 more minutes held all Grok work (2026-11-19, 21:48-22:06).
            # Once the file holds the renewed token, other calls run beside this one.
            def tick():
                try:
                    write_back()
                except Exception:
                    pass  # e.g. the client is mid-write: the next tick or the final write-back retries
        try:
            process = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, start_new_session=True, cwd=request.cwd,
                **{**codex_popen_kwargs(child), "env": env})
            started=time.monotonic()
            stdout, stderr = (bounded_communicate(process,prompt,request.timeout_seconds,tick=tick) if tick
                              else bounded_communicate(process,prompt,request.timeout_seconds))
            elapsed=time.monotonic()-started
            if process.returncode:
                if provider=='xai':
                    print(grok_failure_note(cache,request.cwd,stdout,stderr,process.returncode,elapsed),file=sys.stderr,flush=True)
                failure=subscription_failure(stdout,stderr)
                if failure.error_code=='agent_subscription_unavailable':
                    failure=unclassified_failure(provider,stdout,stderr,process.returncode,elapsed)
                raise failure
            result = strict_json(stdout)
            if isinstance(result, dict):
                if provider == 'xai' and request.require_image_inspection:
                    result['imageInspection'] = grok_image_inspection(cache, request.cwd, request.images)
                observe_client_metadata(request, result)
            if not isinstance(result, dict) or result.get("is_error") or result.get("error"):
                raise unclassified_failure(provider,stdout,stderr,process.returncode,elapsed)
            # A turn or output cap is the page's size, not the account: let recovery split the work.
            if provider=='xai' and result.get('stopReason')!='end_turn':
                # The stop reason is a client enum, never task text; keep it bounded for diagnosis.
                reason=re.sub(r'[^a-z_]','',str(result.get('stopReason')).casefold())[:32]
                print(f'xai unfinished turn: stopReason={reason or "none"} {grok_turn_shape(cache,request.cwd)}',
                      file=sys.stderr,flush=True)
                raise AgentError('agent_incomplete_output', retryable=True)
            structured = result.get("structured_output", result.get("structuredOutput"))
            text = canonical(structured).decode() if structured is not None else result.get("result", result.get("response", result.get("text", "")))
            if provider == 'xai' and request.require_image_inspection and not result['imageInspection']['complete']:
                error = AgentError('agent_images_uninspected')
                error.raw_output, error.usage = text, result.get('usage', {})
                raise error
            if provider=='anthropic' and any(key!=model for key in result.get('modelUsage',{})):
                raise AgentError('agent_model_substituted')
            # Grok reports its serving variant, e.g. grok-4.7-build for grok-4.7.
            if provider=='xai' and any(key!=model and not key.startswith(model+'-') for key in result.get('modelUsage',{})):
                raise AgentError('agent_model_substituted')
            if provider=='google':
                reported_models=result.get('stats',{}).get('models',{})
                if isinstance(reported_models,dict) and reported_models and any(key!=model for key in reported_models):
                    raise AgentError('agent_model_substituted')
            return text, result.get("usage", {})
        except subprocess.TimeoutExpired:
            raise AgentError("agent_timeout", retryable=True) from None
        finally:
            if process and process.poll() is None:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait(timeout=10)
            require_child_uid_reaped(child)
            if process:write_back()


def reported_usage(raw: Any) -> dict[str, int]:
    # Provider responses are untrusted. Keep only bounded counters, never an
    # arbitrary response field (which could echo prompts or credentials).
    if not isinstance(raw,dict):return {}
    names={'input_tokens','output_tokens','prompt_tokens','completion_tokens','total_tokens',
           'promptTokenCount','candidatesTokenCount','totalTokenCount','thoughtsTokenCount',
           'cachedContentTokenCount','cache_creation_input_tokens','cache_read_input_tokens',
           'cached_input_tokens','reasoning_output_tokens'}
    return {key:value for key,value in raw.items() if key in names and type(value)==int and 0<=value<=10**12}


def execute_agent(database_url: str, request: AgentRequest,
                  openai_executor: Callable[..., str] | None = None,
                  assignment_override: dict[str, Any] | None = None) -> AgentResult:
    _last_result.set({})
    deadline=time.monotonic()+request.timeout_seconds
    if not 1<=request.timeout_seconds<=3600 or not 1<=request.max_output_tokens<=65536 or len(request.prompt.encode())>MAX_BYTES:
        raise AgentError('agent_input_rejected')
    images = validated_images(request)
    with psycopg.connect(database_url, row_factory=dict_row) as conn:
        settings = conn.execute("SELECT * FROM processing_settings WHERE singleton").fetchone()
    if not settings:
        raise AgentError("agent_settings_unavailable", retryable=True)
    digest = hashlib.sha256(canonical({"task": request.task, "prompt": request.prompt,
        "schema": request.output_schema, "images": [hashlib.sha256(data).hexdigest() for _, data in images]})).hexdigest()
    case_key=hashlib.sha256(canonical({'task':request.task,'evidence':[hashlib.sha256(data).hexdigest() for _,data in images] if images else request.job_id})).hexdigest()
    del images
    last_error: AgentError | None = None
    with psycopg.connect(database_url,row_factory=dict_row) as conn:
        if assignment_override:
            account=dict(conn.execute('SELECT * FROM agent_connections WHERE id=%s AND enabled',
                [assignment_override['connectionId']]).fetchone() or {})
            choices=[(account,{**assignment_override,'basis':'test'})] if account else []
        elif settings.get('routing'):
            preview=task_routing.selection(conn,settings['routing'],request.task,needs_vision=bool(request.images),
                output_tokens=request.max_output_tokens,input_bytes=len(request.prompt.encode()))
            task_routing.queue_configured_checks(conn,preview,needs_vision=bool(request.images))
            choices=[]
            for candidate in preview['candidates']:
                if not candidate['available'] or not candidate['accessChecked']:continue
                account=dict(conn.execute('SELECT * FROM agent_connections WHERE id=%s',[candidate['connectionId']]).fetchone() or {})
                choices.append((account,candidate))
        else:choices=[]
    if not choices:raise AgentError('agent_assignment_unavailable',retryable=True)
    attempted_accounts=set()
    for connection,choice in choices[:12]:
        remaining=int(deadline-time.monotonic())
        if remaining<1:break
        if str(connection.get('id')) in attempted_accounts:continue
        native_settings=choice.get('reasoningSettings')
        if native_settings is None:raise AgentError('agent_reasoning_effort_invalid')
        configured_effort,budget=native_reasoning.legacy_fields(connection['provider'],native_settings)
        output_tokens=native_reasoning.output_limit(connection['provider'],native_settings,request.max_output_tokens)
        if output_tokens>65536:continue
        effective_request=dataclasses.replace(request,reasoning_settings=native_settings,timeout_seconds=remaining,max_output_tokens=output_tokens)
        selection_reason='test' if assignment_override else 'preferred' if choice.get('basis')=='primary' else 'fallback'
        selection_evidence={key:choice[key] for key in ('basis','reason','assessed','passed','failed','position') if key in choice}
        with agent_readiness.account_lease(database_url,str(connection['id'])) as acquired:
            if not acquired:
                last_error=AgentError('agent_account_busy',retryable=True)
                continue
            with psycopg.connect(database_url, row_factory=dict_row) as conn:
                with conn.transaction():
                    conn.execute("UPDATE agent_calls SET state='interrupted',error_code='agent_interrupted',finished_at=now() WHERE state='running' AND lease_expires_at<now()")
                    paused = conn.execute("SELECT value_json FROM runtime_settings WHERE key='automation.safeModeEnabled'").fetchone()
                    control = conn.execute("SELECT state FROM source_automation_controls WHERE singleton").fetchone()
                    if paused and paused["value_json"] is True or control and control["state"] == "suspended":
                        raise AgentError("agent_workspace_paused", retryable=True)
                    if not connection:
                        last_error = AgentError("agent_connection_disabled", retryable=True)
                        continue
                    # Serialize claiming work with disconnect, which holds the same row lock.
                    current=conn.execute('SELECT * FROM agent_connections WHERE id=%s FOR UPDATE',
                                         [connection['id']]).fetchone()
                    if not current or not current['enabled'] or (not current['credential_file'] and not task_routing.local_account(current)):
                        last_error=AgentError('agent_connection_disabled',retryable=True)
                        continue
                    connection=dict(current)
                    reason=agent_readiness.unavailable_reason(connection)
                    if reason:
                        last_error=AgentError(reason,retryable=True)
                        continue
                    if assignment_override and assignment_override.get('connectionRevision',connection['configuration_revision'])!=connection['configuration_revision']:
                        last_error=AgentError('agent_check_superseded')
                        continue
                    model = choice["model"]
                    try:request_settings(connection,model,effective_request)
                    except AgentError as error:
                        last_error=error
                        continue
                    config_key=task_routing.configuration_key(connection,model,native_settings)
                    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:/-]{0,159}',model):raise AgentError('agent_model_invalid')
                    call_id = str(uuid4())
                    conn.execute("""INSERT INTO agent_calls(id,task,job_id,connection_id,model,reasoning_effort,selection_reason,
                        settings_revision,state,input_sha256,reserved_usd,lease_expires_at,reasoning_budget,configuration_key,case_key,routing_evidence,reasoning_settings)
                        VALUES(%s,%s,%s,%s,%s,%s,%s,%s,'running',%s,0,now()+(%s * interval '1 second'),%s,%s,%s,%s,%s)""",
                        [call_id,request.task,request.job_id,connection['id'],model,configured_effort,selection_reason,
                         settings['revision'],digest,effective_request.timeout_seconds+60,budget if budget is not None and budget>=0 else None,config_key,case_key,Jsonb(selection_evidence),Jsonb(native_settings)])
            try:
                text, usage = native_api(connection,model,effective_request) if connection['access_type']=='api' else subscription(
                    connection,model,effective_request,openai_executor)
                usage=reported_usage(usage)
                if not isinstance(text, str) or not text.strip():
                    raise AgentError("agent_empty_output", retryable=True)
                if request.expect_json:
                    strict_json(text)
                if request.output_schema:
                    from jsonschema import validate, ValidationError
                    try:
                        validate(strict_json(text), request.output_schema)
                    except ValidationError:
                        raise AgentError("agent_schema_mismatch", retryable=True) from None
                with psycopg.connect(database_url) as conn:
                    completed=conn.execute("UPDATE agent_calls SET state='succeeded',usage=%s,finished_at=now() WHERE id=%s AND state='running'", [Jsonb(usage),call_id])
                    if completed.rowcount!=1:raise AgentError('agent_attempt_lease_lost',retryable=True)
                    conn.execute("INSERT INTO agent_attempt_receipts(call_id,output_sha256) VALUES(%s,%s)", [call_id, hashlib.sha256(text.strip().encode()).hexdigest()])
                    agent_readiness.record_success(conn,connection)
                result = AgentResult(text.strip(), usage, str(connection["id"]), connection["provider"],
                                     connection["access_type"], model, call_id, settings["revision"],configured_effort,budget,native_settings)
                _last_result.set(result.metadata())
                return result
            except Exception as error:
                last_error = error if isinstance(error, AgentError) else AgentError("agent_execution_failed", retryable=True)
                with psycopg.connect(database_url) as conn:
                    conn.execute("UPDATE agent_calls SET state='failed',error_code=%s,finished_at=now() WHERE id=%s AND state='running'", [last_error.error_code, call_id])
                    model_specific=last_error.error_code in agent_readiness.MODEL_ERRORS
                    agent_readiness.record_failure(conn,connection,last_error.error_code,last_error.retry_after_seconds)
                if not model_specific:attempted_accounts.add(str(connection['id']))
                if not last_error.retryable and not model_specific:
                    raise last_error from None
    raise last_error or AgentError("agent_assignment_unavailable", retryable=True)


def main() -> None:
    # Private stdin/stdout bridge for the Node controller; never a public endpoint.
    try:
        data = strict_json(sys.stdin.read(MAX_BYTES + 1))
        request = AgentRequest(task=data["task"], prompt=data["prompt"], job_id=data["jobId"],
            cwd=Path(data["cwd"]), timeout_seconds=data.get("timeoutSeconds", 900),
            images=tuple(Path(path) for path in data.get("images", [])), output_schema=data.get("outputSchema"),
            reasoning_settings=data.get('reasoningSettings'),max_output_tokens=data.get('maxOutputTokens',16384),
            expect_json=data.get('expectJson',True))
        result = execute_agent(os.environ["DATABASE_URL"], request)
        sys.stdout.write(json.dumps({"text": result.text, "metadata": result.metadata(), "usage": result.usage}))
    except Exception as error:
        sys.stderr.write(error.error_code if isinstance(error, AgentError) else "agent_execution_failed")
        sys.exit(1)


if __name__ == "__main__":
    main()
