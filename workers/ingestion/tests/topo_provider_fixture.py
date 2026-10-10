"""External provider fixture; native calls, receipts and output transactions stay real."""
from contextlib import nullcontext
import hashlib
from pathlib import Path
import tempfile
from unittest.mock import patch
from uuid import uuid4
from climbing_ingest_worker import topo_record_jobs as jobs

def provider_result(self, text: str, *, model: str = "gpt-5.6-sol", provider: str = "openai"):
    # Replace only the external provider. The native controller receipt and
    # its database binding remain part of the operational fault test.
    metadata = {"model": model, "provider": provider}
    self.provider_timeouts = []
    def completed_provider(prompt: str, **options):
        self.provider_timeouts.append(options['timeout_seconds'])
        call_id, connection_id = uuid4(), uuid4()
        metadata['callId'] = str(call_id)
        output = text(options['task']) if callable(text) else text
        # Account creation belongs to the provider fixture's administrator;
        # workflow output itself still runs with the production runtime role.
        fixture_conn = getattr(self, 'provider_fixture_connection', self.conn)
        with fixture_conn.transaction():
            fixture_conn.execute("""INSERT INTO agent_connections(id,name,provider,access_type)
                VALUES(%s,'Disposable provider fault fixture',%s,'api')""", [connection_id, provider])
            fixture_conn.execute("""INSERT INTO agent_calls(id,connection_id,model,task,job_id,settings_revision,
                state,input_sha256,finished_at,lease_expires_at)
                VALUES(%s,%s,%s,%s,%s,1,'succeeded',%s,now(),now()+interval '15 minutes')""",
                [call_id, connection_id, model, options['task'], options['run_id'],
                 hashlib.sha256(prompt.encode()).hexdigest()])
            fixture_conn.execute("INSERT INTO agent_attempt_receipts(call_id,output_sha256) VALUES(%s,%s)",
                              [call_id, hashlib.sha256(output.encode()).hexdigest()])
        return output
    class ExternalProviderFixture:
        def __enter__(inner):
            inner.temporary = tempfile.TemporaryDirectory()
            inner.patches = [
                patch.object(jobs, "disposable_codex_directory", return_value=nullcontext(Path(inner.temporary.name))),
                patch.object(jobs, "_staged_page", return_value=("page.png", None, [])),
                patch.object(jobs, "codex_child_process_config", return_value=None),
                patch.object(jobs, "prepare_codex_workspace"),
                patch.object(jobs, "_run_codex_exec_locked", side_effect=completed_provider),
                patch("climbing_ingest_worker.agent_runtime.last_attempt_metadata", return_value=metadata),
            ]
            for item in inner.patches:
                item.start()
        def __exit__(inner, *_args):
            for item in reversed(inner.patches):
                item.stop()
            inner.temporary.cleanup()
    return ExternalProviderFixture()

