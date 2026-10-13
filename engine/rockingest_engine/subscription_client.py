"""Existing official-client isolation adapter, independent of legacy job tables."""
import os
import signal
import subprocess
from pathlib import Path
from climbing_ingest_worker.codex_environment import (
    codex_review_exec_args, codex_child_process_config, codex_popen_kwargs,
    create_child_handoff_file, disposable_codex_directory, read_child_handoff_file,
    require_child_uid_reaped, stage_codex_home, synchronize_refreshed_codex_auth,
)

def openai_subscription(
    prompt: str, *, timeout_seconds: int, cwd: Path | None, run_id: str,
    model_override: str, reasoning_effort: str | None = None,
    output_schema: Path | None = None, images: tuple[Path, ...] = (),
    credential_file: str,
) -> str:
    cwd = cwd or Path.cwd()
    command = ["codex"]
    model = model_override
    child = codex_child_process_config()
    with disposable_codex_directory(prefix="codex-runtime-review-") as isolated_root:
        isolated_root.chmod(0o711)
        runtime_root = isolated_root / "runtime"
        child_environment = stage_codex_home(child, runtime_root, canonical_auth_path=Path(credential_file))
        output_path = create_child_handoff_file(isolated_root, child)
        args = codex_review_exec_args(
            command,
            cwd=cwd,
            output_path=output_path,
            codex_home=Path(child_environment["CODEX_HOME"]),
            model=model,
            reasoning_effort=reasoning_effort,
            output_schema=output_schema,
            images=images,
            canonical_auth_path=Path(credential_file),
        )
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
                from climbing_ingest_worker.agent_runtime import bounded_communicate
                stdout, stderr = bounded_communicate(process, prompt, timeout_seconds)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait(timeout=10)
                stdout, stderr = '', ''
                details = stderr or stdout or f"codex exec timed out after {timeout_seconds}s"
                if len(details) > 4000:
                    details = "[truncated]\n" + details[-4000:]
                raise RuntimeError(f"codex exec timed out after {timeout_seconds}s\n{details}")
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
        return text.strip()

