"""Bounded reusable projections for source-only PDF inventories."""
from collections import OrderedDict
from threading import RLock

from fastapi import HTTPException

from .db import canonical

MAX_PDF_ENTRIES = 4096
MAX_PDF_ITEMS = 8192
MAX_PROJECTED_BYTES = 32 * 1024**2


class ProjectionCache:
    def __init__(self):
        self.lock = RLock()
        self.entries = OrderedDict()
        self.used = 0

    def get(self, key):
        with self.lock:
            if key not in self.entries:
                return None
            self.entries.move_to_end(key)
            return self.entries[key][0]

    def store(self, key, value, size):
        if key is None:
            return value
        with self.lock:
            if key in self.entries:
                return self.entries[key][0]
            while self.entries and (self.used+size>MAX_PROJECTED_BYTES or len(self.entries)>=4):
                _,(_,removed)=self.entries.popitem(last=False)
                self.used-=removed
            self.entries[key] = value,size
            self.used+=size
        return value


cache = ProjectionCache()


def key(edition, inventory, bound, projection):
    if edition['media_type']!='application/pdf' or not bound.get('inventory_revision'):
        return None
    return (projection,str(edition['source_id']),str(edition['id']),edition['sha256'],str(inventory),
            bound['section'],bound['inventory_revision'])


def source_only(db, edition, inventory):
    """Owner acknowledgements and verifier output cannot decorate these entries."""
    row = db.execute("""SELECT NOT EXISTS (
        SELECT 1 FROM jsonb_array_elements(u.input->'entries') AS row(entry)
        WHERE entry->>'subjectId' IS NOT NULL OR entry->>'climbId' IS NOT NULL
          OR entry->'appearances'->0 IS NOT NULL OR entry->'documentaryPhotos'->0 IS NOT NULL
      ) AS source_only FROM units u WHERE u.version_id=%s AND u.id=%s""",(edition['id'],inventory)).fetchone()
    return row and row['source_only']


def no_current_facts(db, edition):
    return not db.execute("""SELECT 1 FROM facts WHERE version_id=%s AND ready AND NOT removed AND NOT superseded
                         AND NOT uncertain LIMIT 1""",(edition['id'],)).fetchone()


def page_revisions(db, edition):
    # The unit and page row versions change if the capture binding or geometry
    # changes in place. No page text, image, or JSON geometry is loaded here.
    return tuple((str(row['id']),row['page_revision'],str(row['unit_id']),row['capture_revision']) for row in db.execute(
        """SELECT p.id,p.xmin::text AS page_revision,p.unit_id,u.xmin::text AS capture_revision
           FROM pages p JOIN units u ON u.id=p.unit_id AND u.version_id=p.version_id
           WHERE p.version_id=%s ORDER BY p.number,p.id LIMIT 201""",(edition['id'],)).fetchall())


def projection_bytes(values):
    size=0
    for value in values:
        size+=len(canonical(value))+1
        if size>MAX_PROJECTED_BYTES:
            raise HTTPException(422,'guide_observer_projection_byte_limit')
    return size
