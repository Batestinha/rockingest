"""Isolated bridge fixture mounted only by the production-capability contract."""
import json
import os
from pathlib import Path
import stat
import sys

assert os.environ.get('ROCKINGEST_CANDIDATE_BRIDGE_QUALIFICATION') == '1'
request = json.load(sys.stdin)
workspace = Path(request['cwd'])
assert workspace.is_dir() and workspace.stat().st_uid == 62010
assert stat.S_IMODE(workspace.stat().st_mode) == 0o501
images = [Path(value) for value in request['images']]
assert len(images) == 2 and all(image.is_file() and image.is_relative_to(workspace) for image in images)
assert all(image.stat().st_uid == 62010 and stat.S_IMODE(image.stat().st_mode) == 0o400 for image in images)
assert {str(image.relative_to(workspace)) for image in images} == {'feedback.png', 'rendered-page-images/page-0001.png'}
if request['prompt'] == 'provider-unavailable':
    sys.stderr.write('agent_provider_unavailable')
    raise SystemExit(1)
print(json.dumps({'text': '{"result":"provider-response"}', 'metadata': {
    'provider': 'isolated-fixture', 'accessType': 'api', 'model': 'fixture',
    'connectionId': '00000000-0000-4000-8000-000000000001',
    'callId': '00000000-0000-4000-8000-000000000002', 'settingsRevision': 1}}))
