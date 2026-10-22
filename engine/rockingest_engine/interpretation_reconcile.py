"""Reconcile independently verified source readings before source completion.

Native interpretation and independent review decide whether readings conflict,
have compatible qualifiers, or concern different physical subjects.
"""
import json
from collections import defaultdict

from psycopg.types.json import Jsonb

from . import blobs,knowledge as k,interpretation_evidence as evidence
from .db import canonical,digest,stable_id
from .semantics import normalize

SCALAR_FIELDS=('grade','latitude','longitude','height','elevation','bolts','opened_at')


def candidates(db,version_id):
    rows=db.execute('''SELECT f.*,p.interpretation_id,p.target,p.revision_id AS publication_revision_id,
        p.dependency_sha256 FROM facts f
        JOIN interpretation_publications p ON p.fact_id=f.id
        WHERE f.version_id=%s AND f.ready AND NOT f.superseded AND NOT f.removed
        AND f.field=ANY(%s) ORDER BY f.subject_key,f.field,f.id''',(version_id,list(SCALAR_FIELDS))).fetchall()
    groups=defaultdict(dict)
    for row in rows:groups[(row['subject_key'],row['field'])][str(row['id'])]=row
    for (subject,field),items in groups.items():
        readings={normalize(str(r['value'])).casefold() for r in items.values()}
        if len(readings)>1:yield subject,field,list(items.values())


def prepare(db,version_id):
    """Called after all currently inventoried source work has completed."""
    from .completion_policy import enabled
    if enabled(db,version_id):
        from .field_reconciliation import prepare as prepare_fields
        return prepare_fields(db,version_id)
    created=False
    for subject,field,items in candidates(db,version_id):
        ids=sorted(str(r['id']) for r in items);signature=digest(ids)
        if db.execute('SELECT 1 FROM interpretation_reconciliations WHERE version_id=%s AND (input_sha256=%s OR output_sha256=%s)',
                      (version_id,signature,signature)).fetchone():continue
        anchors={};targets=set();readings=[];contexts=[]
        for item in items:
            source=db.execute('SELECT * FROM interpretation_units WHERE id=%s',(item['interpretation_id'],)).fetchone()
            packet=json.loads(blobs.read(source['evidence_blob']))
            revision=db.execute('SELECT graph_blob FROM interpretation_revisions WHERE id=%s',(source['revision_id'],)).fetchone()
            graph=json.loads(blobs.read(revision['graph_blob']))
            claim=next((c for c in graph['claims'] if 'claim:'+c['id']==item['target']),None)
            if not claim:raise ValueError('reconciliation_claim_provenance_missing')
            targets.update(claim['evidence'])
            for anchor in packet['anchors']:anchors[anchor['id']]=anchor
            contexts.extend(packet.get('identities',[]))
            readings.append({'factId':str(item['id']),'subjectKey':subject,'field':field,'value':item['value'],
                'claim':claim,'sourceKey':source['source_key'],'candidateEntities':graph['entities']})
        source_key='reconcile:'+signature;identifier=stable_id(version_id,k.RECIPE,source_key)
        originals=[anchors[t] for t in sorted(targets)]
        context=evidence.context_for(originals,list(anchors.values()),maximum=90000)
        packet=evidence.bundle(source_key,originals,context,title='Compare source readings',path=[],
            role='source_reconciliation',language='original',order=0)
        packet['reconciliation']={'subjectKey':subject,'field':field,'readings':readings}
        from .interpretation import identities
        packet['identities']=list({i['key']:i for i in [*contexts,*identities(db,version_id,packet)]}.values())
        page_ids=evidence.placements(db,version_id,originals)
        db.execute('''INSERT INTO interpretation_units(id,version_id,source_key,evidence_blob,page_ids,ordinal)
            SELECT %s,%s,%s,%s,%s,coalesce(max(ordinal),0)+1 FROM interpretation_units WHERE version_id=%s''',
            (identifier,version_id,source_key,blobs.put(canonical(packet)),Jsonb(page_ids),version_id))
        for anchor in packet['anchors']:
            db.execute('INSERT INTO evidence_anchors(id,interpretation_id,page_id,content_sha256,kind,data) VALUES(%s,%s,%s,%s,%s,%s)',
                (anchor['id'],identifier,anchor['pageId'],digest(anchor),anchor['kind'],Jsonb(anchor)))
        db.execute('''INSERT INTO interpretation_reconciliations(interpretation_id,version_id,subject_key,field,input_sha256,input_fact_ids)
            VALUES(%s,%s,%s,%s,%s,%s)''',(identifier,version_id,subject,field,signature,Jsonb(ids)))
        from .interpretation_publish import protected_sql
        db.execute(f'UPDATE facts f SET ready=false WHERE id=ANY(%s::uuid[]) AND NOT ({protected_sql()})',(ids,))
        created=True
    return created


def resolve(db,row):
    resolution=db.execute('SELECT * FROM interpretation_reconciliations WHERE interpretation_id=%s',(row['id'],)).fetchone()
    if not resolution:return
    outputs=db.execute('''SELECT DISTINCT f.id FROM interpretation_publications p JOIN facts f ON f.id=p.fact_id
        WHERE p.interpretation_id=%s AND f.field=%s AND f.ready AND NOT f.superseded''',(row['id'],resolution['field'])).fetchall()
    from .interpretation_publish import protected_sql
    db.execute(f'UPDATE facts f SET superseded=true,ready=false WHERE id=ANY(%s::uuid[]) AND NOT ({protected_sql()})',
               (resolution['input_fact_ids'],))
    retained=db.execute('SELECT id FROM facts WHERE id=ANY(%s::uuid[]) AND ready AND NOT superseded',
                        (resolution['input_fact_ids'],)).fetchall()
    output_ids=sorted({str(f['id']) for f in [*outputs,*retained]})
    db.execute('UPDATE interpretation_reconciliations SET output_sha256=%s,resolved_at=now() WHERE interpretation_id=%s',
               (digest(output_ids),row['id']))
