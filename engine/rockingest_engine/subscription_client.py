"""Existing official-client isolation adapter, independent of legacy job tables."""
import os
import signal
import subprocess
import selectors
import time
import json
import shlex
from pathlib import Path
from climbing_ingest_worker.codex_environment import (
    codex_review_exec_args, codex_child_process_config, codex_popen_kwargs,
    create_child_handoff_file, disposable_codex_directory, read_child_handoff_file,
    require_child_uid_reaped, stage_codex_home, synchronize_refreshed_codex_auth,
    prepare_codex_workspace,
)

IMAGE_INSPECTION_POLICY = '''Image inspection runtime v3: source files are read-only. A separate disposable
image scratch directory is provided below. When magnification or rotation is needed, use Python/Pillow
to save a crop there and inspect that file with view_image. Do not print base64 image bytes into command
output. Keep final geometry in the original image coordinate frame. Use non-login shell commands.
When task-input.json is present, json.load it to read the exact input.candidate and the images list;
do not print the whole file or manually retype its coordinates. For geometry checks, draw the relevant
candidate features in a contrasting colour on a disposable copy and inspect the overlay alongside
the original at useful magnification. Check actual painted paths, branches and ends, not just labels
or endpoints. For a newly traced feature, inspect its provisional overlay before returning it.
Use supplied initial candidate overlays when available; do not regenerate an unchanged diagnostic.
If there is no candidate geometry, no overlay inspection is needed. Inspect the original source image
to determine whether it communicates factual information. An overlay is a diagnostic of the candidate,
never source evidence and never a reason to accept it.
'''

DIRECT_ANSWER_POLICY = '''Direct answer runtime v1: this task returns its JSON result as your final
message, validated against the output schema. The complete task input is in the prompt (INPUT); you do not
need to read task-input.json. Original images and any initial candidate overlays are attached. Inspect
them directly; crop or magnify only when a specific detail is unreadable at the attached size. Do not
re-render unchanged overlays. Answer once you have checked every required item.
'''

SHELL_EXECUTION_POLICY = '''The runtime uses non-login shells. Omit login or set login=false in shell tools;
do not wrap commands in a login shell (sh -l or bash -l). Source inputs and schemas are readable in the
provided task directory. Authentication directories remain unavailable to tools. If a tool cannot run,
report the technical failure; an empty JSON object is not a source interpretation or a valid task result.
'''

TOOL_FREE_CODEX_FEATURES = ('shell_tool','unified_exec','browser_use','in_app_browser','multi_agent','shell_snapshot',
                            'code_mode_host','sleep_tool','skill_mcp_dependency_install')


def tool_free_codex_args(args):
    flags = [part for feature in TOOL_FREE_CODEX_FEATURES for part in ('-c',f'features.{feature}=false')]
    # This fixed prompt reads supplied evidence only. Discovering project
    # instructions can launch a sandbox helper before the first model turn.
    return [*args[:-1],*flags,'-c','project_doc_max_bytes=0',args[-1]]


def codex_startup_failure(stdout,stderr):
    """Classify the local CLI's startup diagnostics without returning client output."""
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event,dict) and event.get('type') in ('thread.started','turn.started','turn.completed'):
            return None
    for line in stderr.splitlines():
        line = line.strip()
        if line.startswith(('Error loading config.toml:', 'Error loading configuration:')):
            return 'agent_native_cli_configuration_invalid'
        if line.startswith(('Failed to read output schema file ','Failed to parse output schema file ',
                            'Failed to parse output schema JSON:','Invalid output schema:')):
            return 'agent_output_schema_invalid'
        if (line.startswith(('sandbox setup failed:','bwrap:')) or
                'failed to load AGENTS.md instructions for environment' in line and 'fs sandbox helper failed' in line):
            return 'agent_native_cli_sandbox_unavailable'
    return None


def candidate_diagnostics(task, input_directory, scratch):
    """Render a reviewer's exact input before spending a native tool turn."""
    payload = task.get('input', {})
    from .native_validate import CONTRACT
    if (payload.get('validationContract') != CONTRACT
            or payload.get('responseKind') not in ('review_interpretation', 'inspect_interpretation', 'diagnose_interpretation')
            or not payload.get('candidate', {}).get('features')):
        return (), None
    from .native_overlay import render
    try:
        receipt = render(task, payload['candidate'], input_directory, scratch)
    except (OSError, ValueError, KeyError, TypeError) as error:
        from .geometry_review import POLICY, KINDS
        required = set(payload.get('requiredChecks', []))
        if (payload.get('source', {}).get('geometryReviewPolicy') == POLICY
                and any(f['kind'] in KINDS and 'feature:' + f['id'] in required
                        for f in payload['candidate']['features'])):
            # A new-policy line check requires its diagnostic delivery. A
            # renderer failure is technical work, never semantic acceptance.
            raise RuntimeError('geometry_comparison_unavailable') from error
        # A diagnostic cannot become a new prerequisite for source review.
        # Invalid geometry remains for the native reviewer to reject.
        return (), {'diagnosticOnly': True, 'renderError': type(error).__name__,
                    'semanticReviewRequired': True}
    return tuple(Path(item['overlay']) for item in receipt['images']), receipt


def capture_communicate(process, prompt, timeout_seconds, checkpoint_callback=None):
    """Spool official-client events while the call runs, not after JSON parsing.

    Buffer writes for two seconds or 32 KiB to avoid a database write per token.
    Stderr stays bounded and private to the adapter; it is never persisted.
    """
    from .inference_capture import event
    output, error, checkpoint = bytearray(), bytearray(), bytearray()
    payload = memoryview(prompt.encode())
    deadline = time.monotonic() + timeout_seconds
    flushed = time.monotonic()
    with selectors.DefaultSelector() as selector:
        for stream in (process.stdout, process.stderr):
            os.set_blocking(stream.fileno(), False)
            selector.register(stream, selectors.EVENT_READ)
        os.set_blocking(process.stdin.fileno(), False)
        selector.register(process.stdin, selectors.EVENT_WRITE)
        try:
            while selector.get_map():
                if time.monotonic() >= deadline:
                    raise subprocess.TimeoutExpired(process.args, timeout_seconds)
                for key, _ in selector.select(min(1, max(0, deadline-time.monotonic()))):
                    stream = key.fileobj
                    if stream is process.stdin:
                        if payload:
                            size = os.write(stream.fileno(), payload[:65536])
                            payload = payload[size:]
                        if not payload:
                            selector.unregister(stream)
                            stream.close()
                    else:
                        chunk = os.read(stream.fileno(), 65536)
                        if not chunk:
                            selector.unregister(stream)
                            continue
                        (output if stream is process.stdout else error).extend(chunk)
                        if stream is process.stdout:
                            checkpoint.extend(chunk)
                        if len(output)+len(error) > 4*1024*1024:
                            raise RuntimeError('provider_response_too_large')
                if len(checkpoint) >= 32768 or time.monotonic()-flushed >= 2:
                    if checkpoint:event(bytes(checkpoint)); checkpoint.clear()
                    if checkpoint_callback:checkpoint_callback()
                    flushed = time.monotonic()
            process.wait(timeout=max(.1, deadline-time.monotonic()))
        finally:
            if checkpoint:
                event(bytes(checkpoint))
    return output.decode('utf-8', errors='replace'), error.decode('utf-8', errors='replace')

def openai_subscription(
    prompt: str, *, timeout_seconds: int, cwd: Path | None, run_id: str,
    model_override: str, reasoning_effort: str | None = None,
    output_schema: Path | None = None, images: tuple[Path, ...] = (),
    credential_file: str, artifact_output: bool = False, tool_free: bool = False,
) -> str:
    cwd = cwd or Path.cwd()
    if tool_free and artifact_output:
        raise ValueError('tool_free_subscription_requires_native_json')
    if not tool_free:
        prompt=SHELL_EXECUTION_POLICY+'\n'+prompt
    command = ["codex"]
    model = model_override
    child = codex_child_process_config()
    with disposable_codex_directory(prefix="codex-runtime-review-") as isolated_root, \
         disposable_codex_directory(prefix="codex-image-scratch-") as scratch:
        isolated_root.chmod(0o711)
        artifact_path=None;artifact_body=None;artifact_hash=None
        input_path=cwd/'task-input.json';task=None;diagnostics=None;native_images=images
        if not tool_free and output_schema is not None and input_path.is_file():
            # Render before ownership transfer: the controller has no write
            # override into child-owned scratch. Everything is disposable.
            task=json.loads(input_path.read_text())
            overlays,diagnostics=candidate_diagnostics(task,cwd,scratch/'initial-candidate-overlays')
            native_images=images+overlays
        if artifact_output and output_schema is not None:
            from . import native_artifact
            artifact_path=native_artifact.prepare_workspace(scratch,child)
        elif not tool_free:
            prepare_codex_workspace(scratch, child, writable=True)
            if output_schema is not None:
                prompt+='\n'+DIRECT_ANSWER_POLICY
                if diagnostics is not None:
                    manifest={**diagnostics,'attachments':[
                        {'attachment':len(images)+index,'file':str(path)}
                        for index,path in enumerate(native_images[len(images):],1)]}
                    prompt+='Initial candidate overlays, attached after all original source images:\n'+json.dumps(manifest)+'\n'
                    prompt+='These are provisional candidate diagnostics, never source evidence or approval.\n'
        runtime_root = isolated_root / "runtime"
        child_environment = stage_codex_home(child, runtime_root, canonical_auth_path=Path(credential_file))
        output_path = create_child_handoff_file(isolated_root, child)
        def checkpoint_artifact():
            nonlocal artifact_body,artifact_hash
            if artifact_path is None:return
            from . import native_artifact
            import hashlib
            body=native_artifact.snapshot(artifact_path,child)
            if body is not None:
                sha=hashlib.sha256(body).hexdigest()
                if sha!=artifact_hash:
                    native_artifact.record(body)
                    artifact_body,artifact_hash=body,sha
        native_schema=output_schema
        if artifact_output and output_schema is not None:
            from . import native_artifact,inference_capture
            from .db import canonical
            native_schema=isolated_root/'receipt-schema.json'
            native_schema.write_bytes(canonical(native_artifact.RECEIPT_SCHEMA));native_schema.chmod(0o444)
            prompt+=f'''\nSTRUCTURED OUTPUT HANDOFF:
Write the task's complete JSON result into {artifact_path}. Its full schema is {output_schema}.
The final-message schema describes only a small receipt, not the task result. All task records,
coordinates, checks and findings belong in that file. Preserve every field required by the task schema.
Use Python/json to build the result; save valid JSON checkpoints as work advances.
After checking the result, return only {{"sha256":"..."}} for its exact file bytes.
Do not print or recopy the task JSON into the final message. The application reads the exact file.
'''
            if task is not None:
                from .native_validate import CONTRACT
                if task.get('input',{}).get('validationContract')==CONTRACT:
                    prompt+='''\nTASK FILE LAYOUT:
task-input.json is an envelope: load it, then assign payload = document["input"].
candidate, source, requiredChecks, findings and baseRevision are inside payload, not the document root.
Use payload["source"]["targets"] for exact coverage IDs and payload["source"]["anchors"] for their
literal evidence. Other anchors are read-only context: do not add coverage entries or claims for them.
Read IDs and values from this file rather than reconstructing them from memory. document["images"]
contains the original image filenames. This is the same task shown in the prompt, not another input.
'''
                    finish_command=' '.join(shlex.quote(str(part)) for part in (
                        'python',Path(__file__).with_name('native_finish.py'),
                        input_path,artifact_path,output_schema,scratch/'result-diagnostics'))
                    prompt+=f'''\nA single supplied helper validates the exact result, applies a patch for diagnostic rendering,
and prints its SHA-256. Write the result and run this command in the SAME tool invocation:
{finish_command}
It runs in the clean child environment. Do not discover helper paths, configure PYTHONPATH, run separate
schema/patch validators, or make a separate checksum command. If structurallyValid is false, correct
the reported structural defects and rerun it. Preserve supported source information. Mechanical
validation never establishes semantic accuracy, accepts a fact or grants human approval.
Do not change the task input, invent facts or discard supported records to make validation pass.
Use the helper's sha256 in the final small receipt, without recopying the task result.
'''
                    if diagnostics is not None:
                        manifest={**diagnostics,'attachments':[
                            {'attachment':len(images)+index,'file':str(path)}
                            for index,path in enumerate(native_images[len(images):],1)]}
                        prompt+='\nInitial candidate diagnostics, already attached after all original source images:\n'+json.dumps(manifest)+'\n'
                        prompt+='Inspect relevant initial overlays before deciding geometry checks. These are provisional candidate diagnostics, never source evidence. Original source attachment numbers and evidence anchor IDs are unchanged.\n'
                    if images:
                        prompt+='''\nThe same helper renders the exact result's candidate geometry and prints original/overlay filenames.
For new or changed geometry, open each relevant overlay with view_image and compare its full paths,
bends and ends with the original. If you change geometry again, rerun the helper and inspect it again.
An unchanged candidateSha256 reuses the initial overlay inspection; do not regenerate or reopen it.
No overlay work is needed when the result has no geometry. Pink paths and cyan boxes are provisional
diagnostics, never source markings or approval. The original source still determines factual meaning.
'''
            inference_capture.event(canonical({'type':'rockingest.output_transport',
                'protocol':native_artifact.PROTOCOL})+b'\n')
        args = codex_review_exec_args(
            command,
            cwd=cwd,
            output_path=output_path,
            codex_home=Path(child_environment["CODEX_HOME"]),
            model=model,
            reasoning_effort=reasoning_effort,
            output_schema=native_schema,
            images=native_images,
            canonical_auth_path=Path(credential_file),
            scratch=None if tool_free else scratch,
        )
        if tool_free:
            args = tool_free_codex_args(args)
        if images and artifact_path is not None:
            prompt = IMAGE_INSPECTION_POLICY + f"Image scratch directory: {scratch}\n\n" + prompt
        elif images and not tool_free:
            prompt = f"Source images are read-only. Image scratch directory, if a crop is needed: {scratch}\n\n" + prompt
        process: subprocess.Popen[str] | None = None
        try:
            popen_kwargs = codex_popen_kwargs(child)
            popen_kwargs["env"] = child_environment
            process = subprocess.Popen(
                args,
                cwd=cwd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                start_new_session=True,
                **popen_kwargs,
            )
            try:
                stdout, stderr = capture_communicate(process, prompt, timeout_seconds,checkpoint_artifact)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait(timeout=10)
                stdout, stderr = '', ''
                from climbing_ingest_worker.agent_runtime import AgentError
                raise AgentError('agent_timeout')
        finally:
            try:
                if process is not None:
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    process.wait(timeout=10)
            finally:
                # Run only after Codex exits, so its own bwrap/unshare setup is
                # not interrupted. The service has a private PID namespace and
                # one dedicated child UID, making this a complete survivor sweep.
                require_child_uid_reaped(child)
                checkpoint_artifact()
                synchronize_refreshed_codex_auth(child_environment, child)
                if process is not None:
                    for stream in (getattr(process,'stdin',None),getattr(process,'stdout',None),getattr(process,'stderr',None)):
                        if stream is not None and not stream.closed:stream.close()
        assert process is not None
        returncode = process.returncode if process.returncode is not None else 0
        if returncode != 0:
            from climbing_ingest_worker.agent_runtime import AgentError, subscription_failure
            if tool_free and (code := codex_startup_failure(stdout,stderr)):
                raise AgentError(code,retryable=False)
            raise subscription_failure(stdout,stderr)
        text = (
            read_child_handoff_file(output_path, child).decode("utf-8", errors="replace")
            if output_path.stat().st_size > 0
            else stdout
        )
        if not text.strip():
            raise RuntimeError("Codex runtime review returned an empty response.")
        if artifact_path is not None:
            from . import native_artifact
            result=native_artifact.validate_receipt(text.strip(),artifact_body)
            native_artifact.record(artifact_body,complete=True)
            return result
        return text.strip()

