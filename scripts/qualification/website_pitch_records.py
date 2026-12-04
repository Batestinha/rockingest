"""Stage a route's optically delimited pitches through ordinary source facts and approvals."""
from rockingest_engine import roped_grades
from rockingest_engine.db import stable_id
from foreground_verified_text import register_entities
from website_pitch_topo import pitch_grades
from website_printed_grades import grade_key


def stage_photographed_grade(db,version,unit,entity,child,cite,line,ordinal,grade,counts,fields_for):
    proof = line.get("repeatedPitchProof")
    aid = line.get("aidStationProof")
    if aid:
        observed = aid["upperPhotographedGrade"] if ordinal==2 else None
    else:
        observed = proof["photographedGrades"][ordinal-1] if proof else None
    if not observed:
        return
    left,top,right,bottom = observed["box"]
    printed = observed["grade"]
    grade_cite = {**cite,"sourceText":printed,"locator":{**cite["locator"],
        "region":{"x":left,"y":top,"width":right-left,"height":bottom-top},
        "pitchOrdinal":ordinal,"photographedPitchGrade":printed}}
    # Re-seal the exact photographic reading and region, separate from the
    # table and caption citations.
    from rockingest_engine import semantics
    grade_cite["evidenceSha256"] = semantics.digest({k:v for k,v in grade_cite.items() if k!="evidenceSha256"})
    values = {"source_photo_grade":printed}
    if grade_key(printed)!=grade_key(grade):
        values["source_grade_finding"] = {"kind":"unclear","printed":printed,"entryGrade":grade,
                                          "page":cite["pageNumber"]}
    fields_for(db,version,unit,entity,child,grade_cite,values,counts,placement=cite["locator"]["sourceOriginalSha256"])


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


def stage(db,version,unit,routes,proofs,counts,fields_for):
    children,absences={},{}
    for subject,(entity,entry) in routes.items():
        table=entry["table"][0]["fields"]
        expected=pitch_grades(table["Grade"])
        views=proofs.get(subject,[])
        if not expected and views:
            from website_pitch_variants import sequence
            structured=sequence(table["Grade"])
            if structured and structured[2] and not structured[1]:
                expected=structured[0]
        verified=[v for v in views if [x.replace(" ","").lower() for x in v[3]["printedPitchGrades"]]==
                  [x.replace(" ","").lower() for x in expected] and
                  (not (aid:=v[3].get("aidStationProof")) or any(
                      p["upperPhotographedGrade"] for p in aid["pairedViews"]))]
        numbers=[]
        if expected and verified and all(grade_fields(g) for g in expected):
            for i,grade in enumerate(expected,1):
                key=stable_id(entity["key"],"printed-pitch",i)
                e={"key":key,"kind":"pitch","parent_key":entity["key"],"name":"","label":"",
                   "path":[*entity["path"],"pitch",str(i)],"citation":entity["citation"]}
                child=register_entities(db,{"entities":[e]},version)[key]
                numbers.append(child)
                cite={**entity["citation"],"locator":{**entity["citation"]["locator"],
                      "printedGradeCell":table["Grade"],"pitchOrdinal":i,
                      "stationPhotos":[v[1]["locator"]["sourceOriginalSha256"] for v in verified]}}
                facts={**grade_fields(grade),"pitch_order":i,"location_description":entry["place"],
                       "subject_relation":{"schemaVersion":1,"contract":"source.subject-relation.v1",
                         "relation":"parent","targetSourceSubjectId":subject}}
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
                children[child]=subject
        sequence={"schemaVersion":1,"pitchSourceSubjectIds":numbers,"sequenceComplete":bool(numbers),
                  "statedPitchCount":len(numbers) if numbers else None}
        fields_for(db,version,unit,entity,subject,entity["citation"],{"pitch_sequence":sequence},counts)
    return children,absences
