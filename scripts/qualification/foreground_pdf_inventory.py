"""Keep a numbered PDF's source entries, panel traces and native preparations linked."""
from rockingest_engine import climb_assets, source_appearances
from rockingest_engine.db import connect, digest
from rockingest_engine.source_imports import reader_revision
from rockingest_engine.source_pdf_scan_resume import PENDING
from numbered_boulder_pdf import PRIMES


def verified_rocks(fields):
    boulders,parents={},{}
    for cell in fields:
        subject=cell['subjectId']
        if cell.get('subjectKind')=='boulder' and cell['field'] in ('name','source_label'):
            rock=boulders.setdefault(subject,dict(sourceSubjectId=subject,kind='boulder',
                citation={'page':cell['page'],'pageId':cell['pageId'],'printedLabel':cell['rock']}))
            if cell['field']=='name':
                rock['name']=cell['value']
        elif not cell.get('layout') and cell['number'] is None and not cell.get('mainNumber') and cell['field']=='name':
            boulders.setdefault(subject,dict(sourceSubjectId=subject,name=cell['value'],kind='boulder',
                                            citation={'page':cell['page'],'printedLabel':cell['rock']}))
        elif cell['field']=='subject_relation' and cell['value']['relation']=='parent':
            parents.setdefault(subject,set()).add(cell['value']['targetSourceSubjectId'])
    return {subject:boulders[parent] for subject,targets in parents.items() if len(targets)==1
            for parent in targets if parent in boulders}


def register_inventory(version, source, fields=(), verified=(), holds=(), stage=0):
    entries,panels,subjects,variants={},{},{},{}
    rocks=verified_rocks(fields)
    for cell in fields:
        rock=cell['rock'].translate(PRIMES)
        if cell['field']=='source_label' and cell['number']:
            key=cell.get('sector'),rock,cell['number'].translate(PRIMES),cell.get('name') if cell.get('sector') else None
            subjects[key]=cell['subjectId']
        elif cell.get('mainNumber') and cell['field']=='name':
            variants[rock,cell['mainNumber'].translate(PRIMES),cell['value']]=cell['subjectId']
    assemblies={row['subjectId']:row for row in holds}
    for photo in source['photos']:
        panels[photo['page'],photo['panel']]=photo
    valid={(v['subjectId'],v['page'],v['panel'],v['number']) for v in verified}
    for printed in source['problems']:
        rock,label=printed['rock'],printed['number']
        position=(printed['page'],printed['panel'])
        table=printed.get('sourceTable')
        sector=printed['sector'] if table else None
        key=sector,rock,label,printed['name'] if table else None
        row=entries.setdefault(key,dict(place=rock,number=label,name=printed['name'],
             source={'page':position[0],'panel':position[1]},subjectId=subjects.get(key),appearances={}))
        if table:
            row['sourceRowKey']=digest(key)
            row['source'].setdefault('table',table)
            row['source']['sector']=sector
            row.setdefault('sourceHolds',[]).extend(printed['sourceHolds'])
            row['missing']=sorted({'photograph','line','location',*(('grade',) if not printed['grade'] else ())})
        else:
            row['appearances'][position]=None
        for variant in printed['variants']:
            name=variant['name']
            entries[(None,rock,label,name)]=dict(place=rock,number=label,name=name,source={'page':position[0],'panel':position[1],
                'quote':variant['quote']},subjectId=variants.get((rock,label,name)),appearances={},namedVariant=True)
    for printed in source.get('unassignedTableRows',()):
        table = printed['sourceTable']
        rock,number = printed['rock'],printed['number']
        key = ('unassigned',table['pageId'],printed['panel'],rock,number)
        entries[key] = dict(place=rock,number=number,name=printed['name'],subjectId=None,appearances={},
            sourceRowKey=digest(key),source={'page':printed['page'],'panel':printed['panel'],'table':table,
                'unassignedScope':printed['unassignedScope']},sourceHolds=printed['sourceHolds'],
            missing=sorted({'photograph','line','location',*(('grade',) if not printed['grade'] else ())}))
        if scope:=printed.get('printedScope'):
            entries[key]['source']['printedScope'] = scope
    for pos,panel in panels.items():
        for line in panel['lines']:
            row=entries.get((None,panel['rock'],line['number'],None))
            if row:
                row['appearances'][pos]=line
    with connect() as db:
        media=climb_assets.photos(db,version['id'])[0] if stage>=2 else []
        for key,row in entries.items():
            native=assemblies.get(row['subjectId'])
            if rock:=rocks.get(row['subjectId']):
                row['rock']=dict(rock)
                if native and native.get('parentRecordId'):
                    row['rock']['recordId']=native['parentRecordId']
            if native:
                row.update(climbId=native['climbId'],assemblyErrors=native['errors'],missing=native['missing'])
                if key[0]:
                    omissions=native.get('sourceOmissions') or []
                    verified_elements={o['element'] for o in omissions}
                    missing_grade={'grade'} if any(h['code']=='lettered_table_grade_unverified' for h in row['sourceHolds']) else set()
                    row['missing']=sorted((set(row['missing'])|{'photograph','line','location'}|missing_grade)-verified_elements)
                    if verified_elements:
                        settled={'photograph':'lettered_table_source_photo_unverified','line':'lettered_table_source_line_unverified',
                                 'location':'lettered_table_rock_location_unverified'}
                        row['sourceHolds']=[h for h in row['sourceHolds'] if h['code'] not in
                                            {settled[e] for e in verified_elements if e in settled}]
                        row['sourceOmissions']=omissions
                if native.get('pendingWork'):
                    row['pendingWork']=native['pendingWork']
            views=[]
            for (page,index),line in sorted(row['appearances'].items()):
                photo=panels.get((page,index),{})
                sha=photo.get('originalPhotoSha256')
                view=dict(slot=index,page=page,number=row['number'],originalSha256=sha,trace='awaiting_reader')
                if stage:
                    accepted=line and (row['subjectId'],page,index,row['number']) in valid
                    issues=[] if accepted else [{'code':'numbered_panel_trace_unverified','page':page,'panel':index}]
                    evidence=dict(originalSha256=sha,page=page,panel=index,frame=photo.get('frame'),
                                  subjectId=row['subjectId'],number=row['number'],reader=reader_revision('application/pdf'))
                    requirement=source_appearances.trace(db,version['id'],digest([row['place'],row['number'],page,index]),
                        evidence,line['points'] if accepted else None,issues)
                    view.update(trace='verified' if accepted else 'blocked',traceRequirementId=requirement,issues=issues)
                clean={m['media']['assetId']:m['media']['preparation'] for m in media if m['subjectId']==row['subjectId']
                       and m.get('drawing') and m['drawing'].get('label')==row['number'] and m['media'].get('preparation')
                       and m['media']['preparation']['originalSha256']==sha and page in m['media']['preparation']['sourcePages']}
                if len(clean)==1:
                    asset,preparation=next(iter(clean.items()))
                    view['cleanPhoto']={'assetId':asset,'verificationId':preparation['verificationId']}
                views.append(view)
            row['appearances']=views
        basis = digest([version['sha256'],reader_revision('application/pdf')])
        issues = source['issues']
        if progress:=source.get('scanReading'):
            previous = db.execute('''SELECT u.input->>'basis' basis,
                jsonb_path_query_first(u.input,'$.unresolved[*] ? (@.code == $kind)', jsonb_build_object('kind', %s::text)) pending
                FROM source_import_sections s JOIN units u ON u.id=s.inventory_id
                WHERE s.version_id=%s AND s.section='numbered PDF' FOR UPDATE OF s''',(PENDING,version['id'])).fetchone()
            # Only refine this reader's provisional prefix. An earlier complete
            # snapshot stays current until the new reader has finished its scan.
            if previous and (previous['basis']!=basis or not previous['pending'] or
                    previous['pending']['scanReading']['processedPageThrough']>progress['processedPageThrough']):
                return
            issues = [*issues,{'code':PENDING,'scanReading':progress}]
        source_appearances.inventory(db,version['id'],'numbered PDF',list(entries.values()),issues,basis=basis,stage=stage)
