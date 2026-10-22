"""Read-only qualification status; no source passages, prompts, or credentials."""
import json
from rockingest_engine.db import connect
from rockingest_engine.interpretation_views import progress
from rockingest_engine.inference_admission import reason

with connect() as db:
    db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
    paused=db.execute('SELECT paused FROM settings WHERE id=1').fetchone()['paused']
    sources=db.execute('''SELECT s.id,v.id version_id FROM sources s JOIN versions v ON v.source_id=s.id
        WHERE s.retired_at IS NULL AND v.current ORDER BY s.id''').fetchall()
    print(json.dumps({'observedAt':db.execute('SELECT now() at').fetchone()['at'],
        'paused':paused,'admissionReason':reason(),
        'sources':[{'sourceId':str(s['id']),'versionId':str(s['version_id']),
                    'progress':progress(db,s['version_id'],schema_version=3)} for s in sources]},default=str))
