"""Keep a numbered PDF's source entries, panel traces and native preparations linked."""
from rockingest_engine import climb_assets, source_appearances
from rockingest_engine.db import connect, digest
from rockingest_engine.source_imports import reader_revision
from numbered_boulder_pdf import PRIMES


def verified_rocks(fields):
    boulders,parents={},{}
    for cell in fields:
        subject=cell['subjectId']
        if cell['number'] is None and not cell.get('mainNumber') and cell['field']=='name':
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
            subjects[rock,cell['number'].translate(PRIMES)]=cell['subjectId']
        elif cell.get('mainNumber') and cell['field']=='name':
            variants[rock,cell['mainNumber'].translate(PRIMES),cell['value']]=cell['subjectId']
    assemblies={row['subjectId']:row for row in holds}
    for photo in source['photos']:
        panels[photo['page'],photo['panel']]=photo
    valid={(v['subjectId'],v['page'],v['panel'],v['number']) for v in verified}
    for printed in source['problems']:
        rock,label=printed['rock'],printed['number']
        position=(printed['page'],printed['panel'])
        row=entries.setdefault((rock,label,None),dict(place=rock,number=label,name=printed['name'],
             source={'page':position[0],'panel':position[1]},subjectId=subjects.get((rock,label)),appearances={}))
        row['appearances'][position]=None
        for variant in printed['variants']:
            name=variant['name']
            entries[(rock,label,name)]=dict(place=rock,number=label,name=name,source={'page':position[0],'panel':position[1],
                'quote':variant['quote']},subjectId=variants.get((rock,label,name)),appearances={},namedVariant=True)
    for pos,panel in panels.items():
        for line in panel['lines']:
            row=entries.get((panel['rock'],line['number'],None))
            if row:
                row['appearances'][pos]=line
    with connect() as db:
        media=climb_assets.photos(db,version['id'])[0] if stage>=2 else []
        for row in entries.values():
            native=assemblies.get(row['subjectId'])
            if rock:=rocks.get(row['subjectId']):
                row['rock']=dict(rock)
                if native and native.get('parentRecordId'):
                    row['rock']['recordId']=native['parentRecordId']
            if native:
                row.update(climbId=native['climbId'],assemblyErrors=native['errors'],missing=native['missing'])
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
        source_appearances.inventory(db,version['id'],'numbered PDF',list(entries.values()),source['issues'],
                                     basis=digest([version['sha256'],reader_revision('application/pdf')]),stage=stage)
