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

IMAGE_INSPECTION_POLICY = '''Image inspection runtime v2: source files are read-only. A separate disposable
image scratch directory is provided below. When magnification or rotation is needed, use Python/Pillow
to save a crop there and inspect that file with view_image. Do not print base64 image bytes into command
output. Keep final geometry in the original image coordinate frame. Use non-login shell commands.
When task-input.json is present, json.load it to read the exact input.candidate and the images list;
do not print the whole file or manually retype its coordinates. For geometry checks, draw the relevant
candidate features in a contrasting colour on a disposable copy and inspect the overlay alongside
the original at useful magnification. Check actual painted paths, branches and ends, not just labels
or endpoints. For a newly traced feature, inspect its provisional overlay before returning it.
An overlay is a diagnostic of the candidate, never source evidence and never a reason to accept it.
'''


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
    credential_file: str, artifact_output: bool = False,
) -> str:
    cwd = cwd or Path.cwd()
    command = ["codex"]
    model = model_override
    child = codex_child_process_config()
    with disposable_codex_directory(prefix="codex-runtime-review-") as isolated_root, \
         disposable_codex_directory(prefix="codex-image-scratch-") as scratch:
        isolated_root.chmod(0o711)
        artifact_path=None;artifact_body=None;artifact_hash=None
        if artifact_output and output_schema is not None:
            from . import native_artifact
            artifact_path=native_artifact.prepare_workspace(scratch,child)
        else:
            prepare_codex_workspace(scratch, child, writable=True)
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
Use Python/json to build and validate the result; save valid JSON checkpoints as work advances.
After checking the result, compute its SHA-256 from the file bytes and return only {{"sha256":"..."}}.
Do not print or recopy the task JSON into the final message. The application reads the exact file.
'''
            input_path=cwd/'task-input.json'
            if input_path.is_file():
                from .native_validate import CONTRACT
                task=json.loads(input_path.read_text())
                if task.get('input',{}).get('validationContract')==CONTRACT:
                    validation_command=' '.join(shlex.quote(str(part)) for part in (
                        'python',Path(__file__).with_name('native_validate.py'),
                        input_path,artifact_path,output_schema))
                    prompt+=f'''\nBefore the checksum receipt, run this read-only structural check:
{validation_command}
Correct structural defects in the result file within this call, preserving supported source information.
This check does not assess semantic accuracy. Continue to inspect the source; never invent facts,
discard supported records or change the task input to make validation pass.
'''
                    if images:
                        overlay_command=' '.join(shlex.quote(str(part)) for part in (
                            'python',Path(__file__).with_name('native_overlay.py'),input_path,artifact_path,scratch))
                        prompt+=f'''\nUse the supplied overlay renderer instead of retyping coordinates or writing a drawing script:
{overlay_command}
For review/diagnosis it renders input.candidate immediately. For extraction/correction, write the result
file first; it renders that graph or applies that exact patch to input.candidate. It prints the original
and overlay filenames. Open each relevant overlay with view_image and compare it with the original.
Inspect the full path, including bends, before final submission. If you change geometry, render and
inspect again. Pink paths and cyan boxes are provisional diagnostics, never source markings or approval.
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
            images=images,
            canonical_auth_path=Path(credential_file),
            scratch=scratch,
        )
        if images:
            prompt = IMAGE_INSPECTION_POLICY + f"Image scratch directory: {scratch}\n\n" + prompt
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
            from climbing_ingest_worker.agent_runtime import subscription_failure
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

