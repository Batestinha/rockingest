"""Durable native response capture, separate from parsing and semantic acceptance.

Only source/request/output data is retained. Credentials and adapter stderr are
never part of these records. A recorded partial response is not a completion.
"""
from contextlib import contextmanager
from contextvars import ContextVar
import json

from . import blobs
from .db import canonical, connect

_attempt = ContextVar('rockingest_inference_attempt', default=None)
_observer = ContextVar('rockingest_inference_observer', default=None)


@contextmanager
def observe(callback):
    """Private benchmark usage capture without writing to its source database."""
    token=_observer.set(callback)
    try:yield
    finally:_observer.reset(token)


@contextmanager
def capture(attempt_id):
    token = _attempt.set(attempt_id)
    try:
        yield
    finally:
        _attempt.reset(token)


def event(data):
    attempt_id = _attempt.get()
    observer=_observer.get()
    if observer and data:observer(data)
    if not attempt_id or not data:
        return
    blob = blobs.put(data if isinstance(data, bytes) else data.encode())
    with connect() as db:
        db.execute('SELECT id FROM agent_attempts WHERE id=%s FOR UPDATE', (attempt_id,))
        db.execute('''INSERT INTO inference_events(attempt_id,ordinal,blob)
            SELECT %s,coalesce(max(ordinal),-1)+1,%s FROM inference_events WHERE attempt_id=%s''',
                   (attempt_id, blob, attempt_id))


def api_response(value):
    # Called immediately after the native HTTP response is parsed, before
    # completion/refusal/output validation in the adapter. Never receives
    # request headers, credentials or private HTTP diagnostic output.
    event(canonical({'type':'api.response','response':value})+b'\n')
    output=api_output(value)
    if _attempt.get() and output and output[0]:
        text,usage,complete=output
        with connect() as db:
            store_response(db,_attempt.get(),text,usage)
            if not complete: db.execute("UPDATE agent_attempts SET state='partial' WHERE id=%s",(_attempt.get(),))


def api_output(value):
    if isinstance(value.get('output'),list):
        parts=[part for item in value['output'] if item.get('type')=='message' for part in item.get('content',[])]
        if any(part.get('type')=='refusal' for part in parts): return None
        return ''.join(p.get('text','') for p in parts if p.get('type')=='output_text'),value.get('usage') or {},value.get('status')=='completed'
    if isinstance(value.get('content'),list):
        return ''.join(p.get('text','') for p in value['content'] if p.get('type')=='text'),value.get('usage') or {},value.get('stop_reason') in ('end_turn','stop_sequence')
    if value.get('choices'):
        choice=value['choices'][0];message=choice.get('message',{})
        if message.get('refusal'): return None
        text=message.get('content','')
        if isinstance(text,list): text=''.join(p.get('text','') for p in text if p.get('type')=='text')
        return text,value.get('usage') or {},choice.get('finish_reason')=='stop'
    if value.get('candidates'):
        choice=value['candidates'][0]
        return ''.join(p.get('text','') for p in choice.get('content',{}).get('parts',[]) if not p.get('thought')),value.get('usageMetadata') or {},choice.get('finishReason')=='STOP'
    if isinstance(value.get('message',{}).get('content'),list):
        return ''.join(p.get('text','') for p in value['message']['content'] if p.get('type')=='text'),value.get('usage',{}).get('tokens',{}),value.get('finish_reason') in ('COMPLETE','STOP_SEQUENCE')
    return None


def recorded_message(db, attempt_id):
    """Recover an official-client completion saved before its caller was lost.

    A text item is insufficient: require the client's explicit successful turn
    completion. Do not turn reasoning summaries or truncated text into output.
    """
    rows = db.execute('SELECT blob FROM inference_events WHERE attempt_id=%s ORDER BY ordinal',
                      (attempt_id,)).fetchall()
    text, complete, usage = None, False, {}
    artifact_transport,artifact_text,artifact_complete=False,None,False
    pending = b''
    for row in rows:
        pending += blobs.read(row['blob'])
        lines = pending.split(b'\n')
        pending = lines.pop()
        for line in lines:
            try:
                entry = json.loads(line)
            except (ValueError, UnicodeDecodeError):
                continue
            if entry.get('type') in ('item.completed','item.updated'):
                item = entry.get('item', {})
                if item.get('type') == 'agent_message':
                    text = item.get('text')
            elif entry.get('type') == 'turn.completed':
                complete, usage = True, entry.get('usage') or {}
            elif entry.get('type') in ('turn.failed', 'error'):
                complete = False
            elif entry.get('type')=='api.response':
                output=api_output(entry['response'])
                if output: text,usage,complete=output
            elif entry.get('type')=='rockingest.output_transport':
                artifact_transport=True
            elif entry.get('type')=='rockingest.output_artifact':
                artifact_transport=True
                artifact_text=blobs.read(entry['blob']).decode('utf-8')
                artifact_complete=bool(entry.get('complete'))
    if artifact_transport:
        # A final-message checksum is not a task result. Only the controller's
        # validated file receipt can certify transport completion. Checkpoints
        # remain unverified candidates, reusable after a killed native call.
        return (artifact_text,usage,artifact_complete) if artifact_text else None
    return (text,usage,complete) if isinstance(text,str) and text.strip() else None


def completed_message(db,attempt_id):
    result=recorded_message(db,attempt_id)
    return result[:2] if result and result[2] else None


def recover_response(db,attempt_id):
    result=recorded_message(db,attempt_id)
    if not result:return None
    text,usage,complete=result
    raw=store_response(db,attempt_id,text,usage)
    state='returned' if complete else 'partial'
    if not complete:db.execute("UPDATE agent_attempts SET state='partial' WHERE id=%s",(attempt_id,))
    return {'raw_output_blob':raw,'usage':usage,'state':state}


def store_response(db, attempt_id, text, usage, *, reused_from=None):
    raw = blobs.put(text.encode())
    db.execute('''UPDATE agent_attempts SET state='returned',raw_output_blob=%s,usage=%s::jsonb,
        reused_from_id=%s,finished_at=clock_timestamp() WHERE id=%s''',
               (raw, canonical(usage).decode(), reused_from, attempt_id))
    return raw
