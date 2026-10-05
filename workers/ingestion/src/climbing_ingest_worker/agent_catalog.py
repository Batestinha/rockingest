"""Bounded model metadata from the official, account-isolated Codex client."""
from __future__ import annotations

import json
import os
import re
import selectors
import signal
import subprocess
import time
from pathlib import Path
from typing import Any

from .agent_runtime import AgentError
from .codex_environment import (codex_child_process_config, codex_popen_kwargs,
    disposable_codex_directory, require_child_uid_reaped, stage_codex_home,
    synchronize_refreshed_codex_auth)

EFFORTS = {'none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max'}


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
        efforts = item.get('supportedReasoningEfforts')
        if isinstance(efforts, list):
            entry['reasoningEfforts'] = list(dict.fromkeys(value['reasoningEffort'] for value in efforts
                if isinstance(value, dict) and value.get('reasoningEffort') in EFFORTS))
        if item.get('defaultReasoningEffort') in EFFORTS:
            entry['defaultReasoningEffort'] = item['defaultReasoningEffort']
        modalities = item.get('inputModalities')
        if isinstance(modalities, list):
            entry['inputModalities'] = list(dict.fromkeys(value for value in modalities
                if isinstance(value, str) and value in {'text', 'image', 'audio', 'video'}))
        result[model] = entry
        if len(result) == 500:
            break
    return list(result.values())


def openai_subscription_catalog(credential_file: str) -> list[dict[str, Any]]:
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
        deadline = time.monotonic() + 22

        def send(message: dict[str, Any]) -> None:
            process.stdin.write(json.dumps(message).encode() + b'\n')
            process.stdin.flush()

        def rpc(identifier: int, method: str, params: dict[str, Any]) -> dict[str, Any]:
            nonlocal buffer, total
            send({'id': identifier, 'method': method, 'params': params})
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
