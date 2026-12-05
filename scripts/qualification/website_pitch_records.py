"""Stage a route's optically delimited pitches through ordinary source facts and approvals."""
from itertools import groupby
from urllib.parse import urldefrag

from psycopg.types.json import Jsonb

from rockingest_engine import blobs, roped_grades, semantics
from rockingest_engine.db import digest, stable_id
from rockingest_engine.fact_revisions import wire_digest
from rockingest_engine.website_pitch_capture import MAX_PAGES
from foreground_verified_text import register_entities
from website_pitch_topo import pitch_grades
from website_aid_stations import aid_components, aid_sequence, both_pitch_grades, upper_aid_grade
from website_linked_pitches import ordinal_without_name
from website_printed_grades import grade_key


def stage_photographed_grade(db,version,unit,entity,child,cite,line,ordinal,grade,counts,fields_for):
    proof = line.get("repeatedPitchProof")
    aid = line.get("aidStationProof")
    contact=bool(aid and aid.get("lowerContact"))
    if contact:
        words=aid["photographedPitchWords"][ordinal-1]
        reference=aid_components(aid["captionGrades"])[ordinal-1]
    elif aid:
        words=[aid["upperPhotographedGrade"]] if ordinal==2 else []
        reference=grade
    else:
        named=line.get("namedExitProof")
        words=([proof["photographedGrades"][ordinal-1]] if proof else
               [named["pitchObservations"][ordinal-1]["photographedGrade"]] if named else [])
        reference=grade
    for observed in filter(None,words):
        left,top,right,bottom = observed["box"]
        printed = observed["grade"]
        text=observed.get("printedGroup",printed)
        if heading:=observed.get("aidHeading"):
            x,y,X,Y=heading["box"]
            left,top,right,bottom=min(left,x),min(top,y),max(right,X),max(bottom,Y)
        grade_cite = {**cite,"sourceText":text,"locator":{**cite["locator"],
            "region":{"x":left,"y":top,"width":right-left,"height":bottom-top},
            "pitchOrdinal":ordinal,"photographedPitchGrade":printed}}
        # Re-seal the exact photographic reading and region, separate from the
        # table and caption citations.
        from rockingest_engine import semantics
        grade_cite["evidenceSha256"] = semantics.digest({k:v for k,v in grade_cite.items() if k!="evidenceSha256"})
        values = {"source_photo_grade":printed}
        if text!=printed:
            values["record_information"]={"schemaVersion":1,"gradeReadings":[{
                "id":"photo","kind":"PHOTO_CAPTION","text":text}]}
        if grade_key(printed)!=grade_key(reference):
            values["source_grade_finding"] = {"kind":"unclear","printed":printed,"entryGrade":reference,
                                              "page":cite["pageNumber"]}
        placement=cite["locator"]["sourceOriginalSha256"]
        if contact:
            placement+="/"+digest(observed["box"])
        fields_for(db,version,unit,entity,child,grade_cite,values,counts,placement=placement)


def grade_fields(cell):
    free,aid=roped_grades.free_and_aid(cell) or (None,None)
    if aid:
        values={"grade":free,"aid_grade":aid}
    elif roped_grades.aid_only(cell):
        values={"aid_grade":cell}
    elif roped_grades.FRENCH.fullmatch(cell) or roped_grades.roman(cell):
        values={"grade":cell}
    else:
        return {}
    if roped_grades.FRENCH.fullmatch(values.get("grade","")):
        values["grade_system"]="FRENCH"
    return values


PDF_PAGE_START = 1_000_000  # Separate from website and later gallery-supplement page numbers.


def linked_pitch_itinerary(entry, pitch_count):
    readings = entry.get('linkedPitchReadings') or []
    if len(readings) != 1 or not pitch_count:
        return None,{}
    reading, = readings
    identity = reading['routeIdentity']
    records = [row.get('publisherRecord') or {} for row in entry['table']]
    if ((identity['place'],identity['number'],identity['name']) != (entry['place'],entry['label'],entry['name']) or
            not records or any(r.get(key)!=identity[key] for r in records
                               for key in ('collection','sourceSectorId','sourceRowId')) or
            reading['catalogueCitations'] != [r['citation'] for r in entry['table']] or
            sorted(reading['printedPitchOrdinals']) != list(range(1,pitch_count+1))):
        return None,{}
    facts = {pitch['ordinal']:pitch for pitch in reading['pitches']}
    for joint in reading['jointPitches']:
        if joint['relationships']:
            facts.update((ordinal,joint) for ordinal in joint['ordinals'])
    return reading,facts


def register_linked_pdf_page(db,version,document,layout,pdf_page,document_index):
    digest_sha = document['sha256']
    number = PDF_PAGE_START+MAX_PAGES*document_index+pdf_page
    original_url = urldefrag(document['finalUrl'])[0]
    identifier = stable_id(version['id'],'linked-pitch-pdf-page',digest_sha,original_url,pdf_page)
    unit = stable_id(identifier,'unit')
    url = original_url+'#page='+str(pdf_page)
    text = layout['pageText'][pdf_page]
    title = layout['title'] or 'Publisher pitch guide'
    receipt = {'originalSha256':digest_sha,'sourcePdfPage':pdf_page,'textSha256':blobs.put(text.encode())}
    db.execute("""INSERT INTO units(id,version_id,kind,input_key,input,receipt,completed_at)
        VALUES(%s,%s,'foreground_capture',%s,%s,%s,now()) ON CONFLICT DO NOTHING""",
        (unit,version['id'],str(identifier),Jsonb({'sourceUrl':url}),Jsonb(receipt)))
    db.execute("""INSERT INTO pages(id,version_id,unit_id,number,title,text,url,blob,sha256)
        VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
        (identifier,version['id'],unit,number,title,text,url,digest_sha,digest_sha))
    page = db.execute('SELECT * FROM pages WHERE id=%s',(identifier,)).fetchone()
    if not page or (page['number'],page['blob'],page['sha256'],page['url'],page['text']) != (number,digest_sha,digest_sha,url,text):
        raise ValueError('linked_pitch_pdf_page_identity_conflict')
    return page,unit


def stage_linked_detail(db,version,entity,child,reading,pitch,ordinal,grade,layouts,indices,retained,counts,fields_for):
    document = reading['document']
    sha = document['sha256']
    identity = sha,urldefrag(document['finalUrl'])[0]
    evidence = []
    for page_number,lines in groupby(pitch['lines'],key=lambda line:line['page']):
        siblings = list(lines)
        key = identity,page_number
        if key not in retained:
            retained[key] = register_linked_pdf_page(db,version,document,layouts[sha],page_number,indices[identity])
        page,pdf_unit = retained[key]
        quote = '\n'.join(line['text'] for line in siblings)
        cite = semantics.citation(page,quote)
        boxes = [line['boxPoints'] for line in siblings]
        bounds = [min(box[0] for box in boxes),min(box[1] for box in boxes),
                  max(box[2] for box in boxes),max(box[3] for box in boxes)]
        cite['locator'].update(linkedPitchDocument=document,sourcePdfPage=page_number,pdfRegionPoints=bounds,
                               pdfPageSizePoints=siblings[0]['pageSizePoints'],pdfTextLines=siblings,
                               catalogueRoute=reading['routeIdentity'],publisherLinks=reading['publisherLinks'],
                               catalogueCitations=reading['catalogueCitations'],routeHeading=reading['heading'],
                               pitchOrdinal=ordinal,sourcePitchOrdinals=pitch.get('ordinals',[ordinal]),
                               pitchRelationships=pitch['relationships'],printedPdfPitchGrade=pitch.get('grade'),
                               printedPdfChapterGradeLines=reading['summaryGradeLines'],nativeTablePitchGrade=grade)
        cite['evidenceSha256'] = semantics.digest({key:value for key,value in cite.items() if key!='evidenceSha256'})
        fields_for(db,version,pdf_unit,entity,child,cite,{'source_description':quote},counts,
                   placement='linked-pitch-document:'+sha+':'+str(page_number))
        evidence.append({'id':str(page['id']),'sha256':sha,'textSha256':wire_digest(page['text']),
                         'sourcePdfPage':page_number,'heading':pitch['lines'][0]})
    return evidence if ordinal_without_name(pitch) else []


def document_indices(documents,supplementary=()):
    original=set(documents)-set(supplementary)
    # An appended registered PDF cannot change the page-number identity of
    # previously imported linked originals.
    return {key:i for i,key in enumerate([*sorted(original),*sorted(set(supplementary))])}


def stage_development(db,version,entity,subject,entry,layouts,indices,retained,counts,fields_for):
    selected=entry.get('linkedHistoryReadings') or []
    if len(selected)!=1:
        return
    history=selected[0];document=history['document'];sha=document['sha256']
    identity=sha,urldefrag(document['finalUrl'])[0]
    if (identity not in indices or sha not in layouts or history['kind']!='DEVELOPMENT' or
            history['page'] not in layouts[sha]['pageText']):
        raise ValueError('linked_history_document_receipt_missing')
    page_no=history['page'];key=identity,page_no
    if key not in retained:
        retained[key]=register_linked_pdf_page(db,version,document,layouts[sha],page_no,indices[identity])
    page,pdf_unit=retained[key]
    siblings=history['lines'];quote='\n'.join(line['text'] for line in siblings)
    if (' '.join(quote.split())!=' '.join(history['text'].split()) or
            not history['text'] or ' '.join(quote.split()) not in ' '.join(page['text'].split())):
        raise ValueError('linked_history_source_literal_changed')
    boxes=[line['boxPoints'] for line in siblings]
    cite=semantics.citation(page,quote)
    cite['locator'].update(linkedPitchDocument=document,sourcePdfPage=page_no,
        pdfRegionPoints=[min(x[0] for x in boxes),min(x[1] for x in boxes),max(x[2] for x in boxes),max(x[3] for x in boxes)],
        pdfPageSizePoints=siblings[0]['pageSizePoints'],pdfTextLines=siblings,
        catalogueRoute=history['routeIdentity'],publisherLinks=history['publisherLinks'],
        catalogueCitations=history['catalogueCitations'],routeHeading=history['routeHeading'],
        developmentHeading=history['heading'],nextChapterHeading=history['nextHeading'])
    cite['evidenceSha256']=semantics.digest({k:v for k,v in cite.items() if k!='evidenceSha256'})
    fields_for(db,version,pdf_unit,entity,subject,cite,{'record_information':{'schemaVersion':1,'history':[
        {'id':'development:'+digest([sha,history['routeIdentity']['sourceRowId']]),'kind':'DEVELOPMENT','text':history['text']}]}},
        counts,placement='linked-pdf-development:'+sha+':'+str(page_no))


def stage(db,version,unit,routes,proofs,counts,fields_for,*,linked_layouts=None,linked_documents=(),supplementary_documents=()):
    children,absences={},{}
    layouts = linked_layouts or {}
    indices = document_indices(linked_documents,supplementary_documents)
    retained = {}
    for subject,(entity,entry) in routes.items():
        if layouts:
            stage_development(db,version,entity,subject,entry,layouts,indices,retained,counts,fields_for)
        table=entry["table"][0]["fields"]
        views=proofs.get(subject,[])
        contact=any(v[3].get("aidStationProof",{}).get("lowerContact") for v in views)
        expected=aid_sequence(table["Grade"]) if contact else pitch_grades(table["Grade"])
        if not expected and views and not contact:
            from website_pitch_variants import sequence
            structured=sequence(table["Grade"])
            if structured and structured[2] and not structured[1]:
                expected=structured[0]
            elif any(v[3].get("namedExitProof") for v in views):
                from website_named_exit import named_exit
                if choice:=named_exit(table["Grade"]):
                    expected=choice["grades"]
        verified=[v for v in views if [x.replace(" ","").lower() for x in v[3]["printedPitchGrades"]]==
                  [x.replace(" ","").lower() for x in expected] and
                  (not (aid:=v[3].get("aidStationProof")) or (both_pitch_grades(aid["pairedViews"],expected)
                      if contact else any(p["upperPhotographedGrade"] for p in aid["pairedViews"])))]
        numbers=[]
        typed=[expected[0],upper_aid_grade(expected[1])] if contact and expected else expected
        if expected and verified and all(grade_fields(g) for g in typed):
            linked,descriptions = linked_pitch_itinerary(entry,len(expected)) if layouts else (None,{})
            for i,grade in enumerate(expected,1):
                key=stable_id(entity["key"],"printed-pitch",i)
                e={"key":key,"kind":"pitch","parent_key":entity["key"],"name":"","label":"",
                   "path":[*entity["path"],"pitch",str(i)],"citation":entity["citation"]}
                child=register_entities(db,{"entities":[e]},version)[key]
                numbers.append(child)
                cite={**entity["citation"],"locator":{**entity["citation"]["locator"],
                      "printedGradeCell":table["Grade"],"pitchOrdinal":i,
                      "stationPhotos":[v[1]["locator"]["sourceOriginalSha256"] for v in verified]}}
                facts={**grade_fields(typed[i-1]),"pitch_order":i,"location_description":entry["place"],
                       "subject_relation":{"schemaVersion":1,"contract":"source.subject-relation.v1",
                         "relation":"parent","targetSourceSubjectId":subject}}
                if grade!=typed[i-1]:
                    facts["record_information"]={"schemaVersion":1,"gradeReadings":[{
                        "id":"table","kind":"TABLE","text":grade}]}
                fields_for(db,version,unit,e,child,cite,facts,counts)
                for image_unit,source,values,line in verified:
                    points=line["pitchSegments"][i-1]
                    photo_cite={**source,"locator":{**source["locator"],"pitchOrdinal":i,
                                "sourceStations":[points[0],points[-1]],"printedPitchGrade":grade}}
                    drawing={**values["topo_line"],"geometry":{"type":"polyline","points":[{"x":x,"y":y} for x,y in points]}}
                    fields_for(db,version,image_unit,e,child,photo_cite,
                               {"rock_photo":values["rock_photo"],"topo_line":drawing},counts,placement=source["locator"]["sourceOriginalSha256"])
                    stage_photographed_grade(db,version,image_unit,e,child,photo_cite,line,i,grade,counts,fields_for)
                absences[child]={"pitch":i,"routeName":entity["name"],"place":entry["place"],"grade":grade,
                    "routeSubjectId":subject,"tableCitations":[x["citation"] for x in entry["table"]],
                    "originals":sorted({v[1]["locator"]["sourceOriginalSha256"] for v in verified}|
                                    {x["citation"]["sourceSha256"] for x in [*entry["table"],*entry["overview"]]}),
                    "views":[{"source":v[1]["locator"]["sourceOriginalSha256"],"label":v[3]["label"],
                              "from":v[3]["pitchSegments"][i-1][0],"to":v[3]["pitchSegments"][i-1][-1]} for v in verified]}
                if detail := descriptions.get(i):
                    sha = linked['document']['sha256']
                    linked_numbering = stage_linked_detail(db,version,e,child,linked,detail,i,grade,layouts,
                                                           indices,retained,counts,fields_for)
                    if linked_numbering:
                        absences[child]['originals'] = sorted({*absences[child]['originals'],sha})
                        absences[child]['linkedNumberedPages'] = linked_numbering
                children[child]=subject
        sequence={"schemaVersion":1,"pitchSourceSubjectIds":numbers,"sequenceComplete":bool(numbers),
                  "statedPitchCount":len(numbers) if numbers else None}
        fields_for(db,version,unit,entity,subject,entity["citation"],{"pitch_sequence":sequence},counts)
    return children,absences
