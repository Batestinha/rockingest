"""Fixture seeded only inside the isolated engine validation database."""
import io
import json
from PIL import Image, ImageDraw
from dbos import DBOS
from rockingest_engine.db import APP, database_url, migrate, connect
from rockingest_engine import blobs, intake, workflows

DBOS(config={'name': APP, 'system_database_url': database_url(), 'application_version': 'engine-v1', 'executor_id': 'seed'})
DBOS.listen_queues([])
DBOS.launch()
migrate()
DBOS.register_queue('capture', worker_concurrency=1, global_concurrency=1)
DBOS.register_queue('extract', worker_concurrency=1, global_concurrency=1)
image = Image.new('RGB', (1600, 500), 'white')
ImageDraw.Draw(image).text((40, 40), 'Moedinhas 7A+ Cabo da Roca climbing source evidence', fill='black', font_size=40)
data = io.BytesIO()
image.save(data, format='PNG')
sha = blobs.put(data.getvalue())
with connect() as db:
    source = intake.accept(db, None, 'crash-fixture:' + sha, 'file', 'Crash fixture', original=sha, media='image/png')
    unit = db.execute("SELECT u.* FROM units u JOIN versions v ON v.id=u.version_id WHERE v.source_id=%s AND u.kind='file'", (source['id'],)).fetchone()
    print(json.dumps({'sourceId': str(source['id']), 'unitId': str(unit['id']), 'workflowId': unit['workflow_id']}), flush=True)
DBOS.destroy()
