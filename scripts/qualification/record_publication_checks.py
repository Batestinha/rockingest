"""Attach independent rendered and native checks to the exact current receiver revision and source appearance."""

def record_views(version,reference,rows,snapshot):
    from rockingest_engine import climb_assembly
    from rockingest_engine import climb_requirements as requirements
    from rockingest_engine.db import connect
    with connect() as db:
        edition=db.execute('SELECT * FROM versions WHERE id=%s AND source_id=%s AND current',
                           (version,snapshot['sourceId'])).fetchone()
        if not edition:
            raise ValueError('Publication comparison identifies a different source edition')
        # A previous export may still be scored offline. Only a current owner
        # response can add or refresh an operational proof.
        current=climb_assembly.snapshot(snapshot['sourceId'])
        heads={h['climb_id']:h['revision_id'] for h in current['heads']}
        previous={h['climb_id']:h['revision_id'] for h in snapshot['heads']}
        published={}
        for record in current['records']:
            for media in record['record'].get('media',[]):
                if publication:=media.get('publication'):
                    for route in publication['routes']:
                        cid=route['climbId']
                        if route['labelDrawn'] and cid in publication['expectedClimbIds']:
                            cut=(cid,media['versionId'],media['sha256'])
                            published.setdefault(cut,set()).add(publication.get('photoSha256'))
        climb_assembly.reconcile_inventory(db,edition,current)
        sections=db.execute('''SELECT u.input FROM source_import_sections s JOIN units u ON u.id=s.inventory_id
            WHERE s.version_id=%s''',(version,)).fetchall()
        for row in rows:
            if not row["passed"]:
                continue
            cid=row['climbId']
            cut=(cid,row['publication']['revisionId'],row['publication']['sha256'])
            if (heads.get(cid)!=previous[cid] or cut not in published or
                    ('cleanedSha256' in row and published[cut]!={row['cleanedSha256']})):
                raise ValueError('Target drawing changed after collection; collect its current revision')
            view,=[v for s in sections for e in s['input']['entries'] if e.get('climbId')==row['climbId']
                   for v in e['appearances'] if v['number']==row['number'] and v.get('originalSha256')==row['originalSha256']
                   and v.get('trace')=='verified' and v.get('cleanPhoto',{}).get('verificationId')==row['preparation']]
            ack=db.execute("""SELECT payload_sha256 FROM climb_outbox WHERE version_id=%s AND climb_id=%s AND state='delivered'
                AND receipt->>'payloadSha256'=payload_sha256 AND receipt->>'revisionId'=%s""",(version,cid,previous[cid])).fetchone()
            if not ack or row.get('payloadSha256',ack['payload_sha256'])!=ack['payload_sha256']:
                raise ValueError('Receiver head lacks its matching payload receipt')
            basis={k:row[k] for k in ('climbId','preparation','originalSha256')}
            basis['payloadSha256']=ack['payload_sha256']
            basis.update(reference=reference,publishedSha256=row['publication']['sha256'],
                         publishedRevisionId=row['publication']['revisionId'],
                         recordingSha256=row['nativeRecording']['recordingSha256'])
            proof=requirements.require(db,version,view['traceRequirementId'],'source_appearance_publication',basis)
            requirements.finish(db,proof['id'],'verified',receipt=basis)
        db.execute("""UPDATE source_import_runs SET state='ready',due_at=now(),updated_at=now()
            WHERE version_id=%s AND state='blocked' AND outcome->>'reason'='publication_comparison_required'
            AND starts_with(input->>'step','publication:')""",(version,))
        db.execute("SELECT pg_notify('rockingest_source_import','')")

