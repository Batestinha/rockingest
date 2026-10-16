"""Ask native reviewers to check retained geographic evidence exactly once.

No facts or locations are authored by this upgrade. New/active interpretations
already receive the geographic contract; only completed legacy units with source
location cues need a focused coverage check.
"""
import json
import re
from . import blobs, knowledge as k
from .db import audit

RECIPE='source-geographic-coverage-v1'
CUES=re.compile(r'\b(?:GPS|EPSG|WGS\s*84|UTM|coordenadas?|coordinates?|latitude|longitude)\b|'
                r'https?://[^\s]*(?:maps\.|google\.[^/]+/maps|openstreetmap|geo:)|'
                r'[-+]?\d{1,2}[.,]\d{3,}\s*[,; ]\s*[-+]?\d{1,3}[.,]\d{3,}|'
                r'\d{1,3}\s*°',re.I)

def refresh(db,version_id):
    from .interpretation import graph_for,save_findings,next_review
    rows=db.execute('''SELECT i.* FROM interpretation_units i WHERE i.version_id=%s AND i.state='complete'
        AND i.revision_id IS NOT NULL AND NOT EXISTS(SELECT 1 FROM audit a WHERE a.resource_id=i.id
          AND a.action='interpretation.geography_upgraded' AND a.details->>'recipe'=%s)
        AND NOT EXISTS(SELECT 1 FROM units u WHERE u.input->>'interpretationId'=i.id::text AND u.receipt IS NULL)
        ORDER BY i.ordinal FOR UPDATE OF i''',(version_id,RECIPE)).fetchall()
    for row in rows:
        packet=json.loads(blobs.read(row['evidence_blob']));graph=graph_for(db,row)
        # Every newly produced claim explicitly carries spatial (possibly null).
        native_contract=bool(graph['claims']) and all('spatial' in c for c in graph['claims'])
        map_anchors={f['anchorId'] for f in graph['features'] if f['kind'] in ('map_marker','access_path','boundary')}
        anchors=[a for a in packet['anchors'] if a['id'] in packet['targets'] and
                 (CUES.search(a.get('text','')) or a['id'] in map_anchors)]
        if anchors and not native_contract:
            issues=[k.finding('coverage:'+a['id'],'record','geographic_coverage_not_checked',
                'Check all source geographic information and its subject/role with the current location contract. Retain explicit unknown CRS/accuracy, relative descriptions and sector-only scope. Correct omissions using native interpretation; if there is no geographic observation, explain that finding from the source.',[a['id']]) for a in anchors]
            save_findings(db,row,row['revision_id'],issues,'geography_upgrade')
            next_review(db,row,packet,graph,cycle=RECIPE)
            db.execute('UPDATE interpretation_units SET completed_at=NULL WHERE id=%s',(row['id'],))
            db.execute("UPDATE interpretation_runs SET state='active',completed_at=NULL WHERE version_id=%s",(version_id,))
            db.execute('UPDATE versions SET complete_at=NULL WHERE id=%s',(version_id,))
        audit(db,None,'interpretation.geography_upgraded',row['id'],{'recipe':RECIPE,'reviewedAnchors':[a['id'] for a in anchors] if not native_contract else [],
            'candidateChanged':False,'humanApprovalCreated':False})
