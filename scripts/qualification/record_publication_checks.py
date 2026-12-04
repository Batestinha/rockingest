"""Attach independent rendered and native checks to the exact current receiver revision and source appearance."""

class PublicationChanged(ValueError):
    """The owner no longer publishes a collected cut for the same head and source."""


def assert_current_publications(current,snapshot,rows):
    if current['sourceId']!=snapshot['sourceId']:
        raise ValueError('Publication comparison identifies a different receiver source')
    heads={h['climb_id']:h['revision_id'] for h in current['heads']}
    previous={h['climb_id']:h['revision_id'] for h in snapshot['heads']}
    if len(heads)!=len(current['heads']) or len(previous)!=len(snapshot['heads']):
        raise ValueError('Publication comparison identifies ambiguous owner heads')
    published={}
    for record in current['records']:
        for media in record['record'].get('media',[]):
            if publication:=media.get('publication'):
                for route in publication['routes']:
                    cid=route['climbId']
                    if route['labelDrawn'] and cid in publication['expectedClimbIds']:
                        cut=(cid,media['versionId'],media['sha256'])
                        published.setdefault(cut,set()).add(publication.get('photoSha256'))
    for row in rows:
        cid=row['climbId']
        cut=(cid,row['publication']['revisionId'],row['publication']['sha256'])
        if (cid not in previous or heads.get(cid)!=previous[cid] or cut not in published or
                ('cleanedSha256' in row and published[cut]!={row['cleanedSha256']})):
            raise PublicationChanged('Target drawing changed after collection; collect its current revision')
    return previous


def slot_appearances(entry, slot):
    """Keep uncertainty scoped to its photo unless the source cannot say which photo it affects."""
    views = [view for view in entry['appearances'] if type(view.get('slot')) is int and
             view['slot']==slot and view.get('visibility')!='absent']
    held = any(type(issue.get('slot')) is not int or issue['slot']==slot for issue in (entry.get('appearanceHolds') or ()))
    return views,held


def unique_trace(entry, view):
    trace = view.get('traceRequirementId')
    return bool(trace and sum(other.get('traceRequirementId')==trace for other in entry['appearances'])==1)


def exact_source_view(row, sections):
    source = row['sourceView']
    matches = [
        entry for section in sections if section['input']['section']==source['section']
        for entry in section['input']['entries']
        if (entry['place'],entry['number'])==(source['place'],row['number'])
    ]
    if len(matches)!=1:
        raise PublicationChanged('The compared source row changed or became ambiguous before attachment')
    entry, = matches
    views,held = slot_appearances(entry,source['slot'])
    if (len(views)!=1 or held or
            (entry.get('climbId'),entry.get('subjectId'))!=(row['climbId'],source['subjectId'])):
        raise PublicationChanged('The compared source appearance changed or became ambiguous before attachment')
    view, = views
    clean = view.get('cleanPhoto') or {}
    if (view.get('visibility')!='visible' or view.get('trace')!='verified' or view.get('panel') is not None or
            not unique_trace(entry,view) or
            (view['slot'],view['number'],view.get('traceRequirementId'),view.get('originalSha256'),
             clean.get('assetId'),clean.get('verificationId')) !=
            (source['slot'],row['number'],source['traceRequirementId'],row['originalSha256'],
             source['cleanedAssetId'],row['preparation'])):
        raise PublicationChanged('The compared source trace or preparation changed before attachment')
    return view


def record_views(version,reference,rows,snapshot,*,read_current=None,guard=None):
    from rockingest_engine import climb_assembly
    from rockingest_engine import climb_requirements as requirements
    from rockingest_engine.db import connect, digest
    with connect() as db:
        if guard:
            guard(db)
        edition=db.execute('''SELECT v.* FROM versions v JOIN sources s ON s.id=v.source_id
                           WHERE v.id=%s AND s.id=%s AND v.current AND s.retired_at IS NULL FOR SHARE OF v,s''',
                           (version,snapshot['sourceId'])).fetchone()
        if not edition:
            raise ValueError('Publication comparison identifies a different source edition')
        # A previous export may still be scored offline. Only a current owner
        # response can add or refresh an operational proof.
        current=(read_current or climb_assembly.snapshot)(snapshot['sourceId'])
        passing=[row for row in rows if row['passed']]
        previous=assert_current_publications(current,snapshot,passing)
        climb_assembly.reconcile_inventory(db,edition,current)
        inventory_sql='''SELECT u.input FROM source_import_sections s JOIN units u ON u.id=s.inventory_id
            WHERE s.version_id=%s'''
        if passing and all('sourceView' in row for row in passing):
            names=sorted({row['sourceView']['section'] for row in passing})
            sections=db.execute(inventory_sql+' AND s.section=ANY(%s::text[]) FOR SHARE OF s',(version,names)).fetchall()
        else:
            sections=db.execute(inventory_sql,(version,)).fetchall()
        attached=0
        for row in passing:
            cid=row['climbId']
            if 'sourceView' in row:
                view=exact_source_view(row,sections)
            else:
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
            if 'sourceFrame' in row:
                basis['sourceFrameSha256']=digest(row['sourceFrame'])
            if 'publicCardSha256' in row:
                basis['publicCardSha256']=row['publicCardSha256']
            proof=requirements.require(db,version,view['traceRequirementId'],'source_appearance_publication',basis)
            attached+=proof['receipt'] is None
            requirements.finish(db,proof['id'],'verified',receipt=basis)
        wake=db.execute("""UPDATE source_import_runs SET state='ready',due_at=now(),updated_at=now()
            WHERE version_id=%s AND state='blocked' AND outcome->>'reason'='publication_comparison_required'
            AND starts_with(input->>'step','publication:')""",(version,))
        if attached or wake.rowcount:
            db.execute("SELECT pg_notify('rockingest_source_import','')")
        return attached

