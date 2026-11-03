"""Read a PDF again from the start after its first reading is found to be wrong.

One-off and run by hand. Published facts are withdrawn as ordinary revisions, the
old source is retired, and the file starts as a new source held back from
automatic publishing until its result has been checked.
"""
import json
import sys

from .db import audit, connect
from .intake import accept
from .place_positions import BATCH, deliver
from .sector_split import _approved_fact, _revise


def withdraw(db, version, reason):
    """Remove everything a version published, one delivery per batch. Returns the count."""
    visibility = db.execute('SELECT fact_visibility FROM sources WHERE id=%s', (version['source_id'],)).fetchone()['fact_visibility']
    facts = db.execute('''SELECT * FROM facts WHERE version_id=%s AND NOT superseded AND NOT removed
        AND delivery_revision_id IS NOT NULL ORDER BY id''', (version['id'],)).fetchall()
    changes = []
    for fact in facts:
        if _approved_fact(db, fact):
            _revise(db, fact, fact['value'], visibility, changes, removed=True, verification_note=reason)
    for start in range(0, len(changes), BATCH):
        rows = db.execute('SELECT * FROM facts WHERE id=ANY(%s::uuid[]) ORDER BY id', (changes[start:start + BATCH],)).fetchall()
        deliver(db, version, rows, f'{reason} ({start // BATCH + 1})')
    return len(changes)


def restart(db, source, version, generation):
    """A new source for the same file. The old identity stays with the old source."""
    new = accept(db, str(source['actor_id']), f"{source['identity']}:{generation}", 'file', source['display_name'],
                 original=version['original_blob'], media=version['media_type'])
    db.execute('UPDATE sources SET auto_publish=false WHERE id=%s', (new['id'],))
    audit(db, None, 'source.read_again', new['id'], {'previousSourceId': str(source['id']), 'generation': generation})
    return new


def retire(db, source):
    db.execute('UPDATE sources SET retired_at=coalesce(retired_at,now()),monitor_minutes=NULL,next_check_at=NULL WHERE id=%s', (source['id'],))
    audit(db, None, 'source.retired', source['id'], {'reason': 'Read again as a new source'})


def rerun(db, name, generation, reason):
    source = db.execute("SELECT * FROM sources WHERE display_name=%s AND kind='file' AND retired_at IS NULL ORDER BY created_at LIMIT 1", (name,)).fetchone()
    version = db.execute('SELECT * FROM versions WHERE source_id=%s AND current', (source['id'],)).fetchone()
    withdrawn = withdraw(db, version, reason)
    new = restart(db, source, version, generation)
    # A source with deliveries on their way is retired after they arrive.
    if not withdrawn:
        retire(db, source)
    return {'source': name, 'previous': str(source['id']), 'new': str(new['id']), 'withdrawn': withdrawn, 'retired': not withdrawn}


if __name__ == '__main__':
    generation, reason = sys.argv[1], sys.argv[2]
    with connect() as database:
        for filename in sys.argv[3:]:
            print(json.dumps(rerun(database, filename, generation, reason)), flush=True)
