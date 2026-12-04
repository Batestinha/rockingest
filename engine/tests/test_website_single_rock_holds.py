from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import json
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from rockingest_engine import source_appearances
from rockingest_engine.db import digest
from rockingest_engine.web_sector_reading import caption_rows, cited
from website_entry_inventory import inventory_rows, record_traces
from website_observed_rocks import record_single_number_rock_holds
from website_unnamed import name_evidence


PHOTO = "c"*64
MAP = "d"*64
GROUP = "North ledges"
NUMBER = "47"
SUBJECT = "source-subject-47"
TRACE = "trace-evidence-47"


def original():
    primary = "https://publisher.test/ledges"
    gallery = {"index":8,"title":GROUP+"- traverse","slug":"traverse.jpg","caption":NUMBER+"\t?\t?"}
    fields = {"#":NUMBER,"Route Name":"?","Grade":"?","Type":"Boulder","Sub Sector":GROUP}
    publisher = {"sourceRowId":"published-row-47","sourceSectorId":"source-sector",
                 "collection":"catalogue"}
    entry = {"place":GROUP,"label":NUMBER,"name":None,"table":[],"legends":[]}
    documents = []
    for language,url,checksum in (("en",primary,"e"*64),("pt","https://publisher.test/pt/ledges","f"*64)):
        table = {"kind":"row","key":"row","headers":list(fields),"cellValues":list(fields.values()),
                 "sourceUrl":url,"sourceSha256":checksum,"domPath":"main table tr"}
        block = {"kind":"photo","key":"gallery","galleryItem":deepcopy(gallery),"sourceUrl":url,
                 "sourceSha256":checksum,"domPath":"main figure img"}
        doc = {"url":url,"language":language,"originalSha256":checksum,"blocks":[table,block]}
        documents.append(doc)
        entry["table"].append({"fields":dict(fields),"publisherRecord":dict(publisher),"citation":cited(table,doc)})
        [caption] = caption_rows(gallery["caption"])
        entry["legends"].append({**caption,"slot":9,"slug":gallery["slug"],"citation":cited(block,doc)})
    line = {"label":NUMBER,"points":[[.4,.75],[.43,.30]],"colour":"blue"}
    mark = {"label":NUMBER,"ocr":NUMBER,"ocrConfidence":98,"glyph":NUMBER,"glyphScore":.95,
            "x":.4,"y":.75,"radiusPixels":12,"colour":"blue"}
    plates = {9:{"reading":{"originalSha256":PHOTO,"lines":[line],"marks":[mark],
                           "registration":{"region":"background","peerSlot":8,"inliers":490}},
                 "gallery":gallery,"original":{"original":PHOTO}}}
    rows = inventory_rows({"tableClimbs":[entry],"legendOnlyReadings":[]},primary)
    with patch("website_entry_inventory.source_appearances.trace",return_value=TRACE):
        record_traces(None,"edition",rows,plates,{(SUBJECT,9,NUMBER):{"type":"polyline","points":line["points"]}},
                      {(GROUP,NUMBER,None):SUBJECT})
    rows[0]["assemblyErrors"] = ["physical_rock_unresolved"]
    rows[0]["appearances"][0]["cleanPhoto"] = {"assetId":"verified-photo","verificationId":"clean-verification"}
    named = [{"subsection":GROUP,"name":"Warm-up boulder","slot":7,"originalSha256":"b"*64,
              "editions":{d["url"]:"warm-up-photo" for d in documents},"routes":["22","23"]},
             {"subsection":"Unrelated","name":"Other boulder","slot":4,"originalSha256":"6"*64,
              "editions":{},"routes":[NUMBER]}]
    map_rosters = [{"markerName":"Boulder "+GROUP,"mapSha256":MAP,"ordinal":3,
                    "description":"22\t?\t?\n23\t?\t?\n"+NUMBER+"\t?\t?"}]
    return rows,documents,[entry],plates,named,map_rosters,MAP


def with_comparison_rocks():
    fixture = original()
    rows,docs,_,plates,named,*_ = fixture
    principal = "A / NORTH LEDGES Um bloco extraprumado no topo da falésia."
    warmup = "Warm-up boulder 22 ? ? 23 ? ?"
    known_number = "17"
    for doc in docs:
        def block(key, text, photo=None):
            return {"key":key,"kind":"photo" if photo else "text","text":text,"domPath":"main "+key,
                    "sourceUrl":doc["url"],"sourceSha256":doc["originalSha256"],
                    **({"galleryItem":photo} if photo else {})}
        doc["blocks"][1]["galleryItem"]["binding"] = ["gallery","source-sector"]
        gallery = {"index":5,"title":GROUP,"slug":"principal.jpg","caption":known_number+"\t?\t?",
                   "binding":["gallery","source-sector"]}
        doc["blocks"].extend([block("description",principal),block("principal-photo",GROUP,gallery),
            block("warm-up-photo",warmup,{"index":6,"binding":["gallery","source-sector"]})])
    doc = docs[1]
    for number,name,quote,key,subject,record in [
        (known_number,GROUP,principal,"description","source-principal","owner-principal"),
        ("22","Warm-up boulder",warmup,"warm-up-photo","source-warmup","owner-warmup"),
    ]:
        locator = {"sourceUrl":doc["url"],"sourceSha256":doc["originalSha256"],
                   "domPath":"main "+key,"publishedSectorRecord":"source-sector"}
        if key=="warm-up-photo":
            locator["captionedBoulder"] = deepcopy(named[0])
        citation = {"pageId":"publisher-page","sourceDocumentId":"edition","sourceText":quote,"locator":locator,
                    "evidenceSha256":digest({"pageId":"publisher-page","sha256":doc["originalSha256"],"quote":quote})}
        rows.append({"place":GROUP,"number":number,"subjectId":"source-climb-"+number,"appearances":[],
                     "rock":{"kind":"boulder","name":name,"sourceSubjectId":subject,"recordId":record,"citation":citation}})
    photo = doc["blocks"][3]
    plates[6] = {"gallery":photo["galleryItem"],"original":{"original":"a"*64},"reading":{"originalSha256":"a"*64}}
    rows[1]["appearances"].append({"number":known_number,"slot":6,"visibility":"visible","trace":"verified",
                                    "traceRequirementId":"trace-principal","originalSha256":"a"*64,"source":cited(photo,doc)})
    owner = {"sourceId":"source","records":[{"record":{
        "id":row["rock"]["recordId"],"stage":"DEVELOPMENT_ADVANCED","kind":"BOULDER",
        "sources":[{"sourceId":"source","subjectId":row["rock"]["sourceSubjectId"]}]}} for row in rows[1:]]}
    return fixture,owner


class SingleNumberRockHoldTests(unittest.TestCase):
    def test_description_and_named_gallery_find_two_distinct_source_rocks(self):
        fixture,owner = with_comparison_rocks()
        rows = fixture[0]
        known = deepcopy(rows[1:])
        record_single_number_rock_holds(*fixture,owner=owner)
        observation = rows[0]["appearances"][0]["physicalRockObservation"]
        self.assertEqual([r["name"] for r in observation["namedCandidates"]],[GROUP,"Warm-up boulder"])
        first,second = observation["namedCandidates"]
        self.assertEqual([(r["sourceSubjectId"],r["recordId"]) for r in (first,second)],
                         [("source-principal","owner-principal"),("source-warmup","owner-warmup")])
        self.assertEqual(first["citation"],rows[1]["rock"]["citation"])
        self.assertEqual(first["verifiedPhotos"],[{"slot":6,"number":"17","originalSha256":"a"*64,
            "traceRequirementId":"trace-principal","source":rows[1]["appearances"][0]["source"]}])
        self.assertEqual(second["printedNumbers"],["22","23"])
        self.assertNotIn("rock",rows[0])
        self.assertEqual(rows[1:],known)
        rows.reverse()
        record_single_number_rock_holds(*fixture,owner=owner)
        self.assertEqual(rows[-1]["appearances"][0]["physicalRockObservation"],observation)

    def test_conflicting_or_unsupported_principal_identity_is_not_offered(self):
        for problem in ("wrong-quote","wrong-section","foreign-document","foreign-owner","owner-collision",
                        "physical-container","conflicting-rock-id","conflicting-name"):
            with self.subTest(problem=problem):
                fixture,owner = with_comparison_rocks()
                rows,docs,*_ = fixture
                rock = rows[1]["rock"]
                if problem=="wrong-quote":
                    docs[1]["blocks"][2]["text"] += " Tornou-se a referência."
                elif problem=="wrong-section":
                    rows[1]["place"] = "Unrelated"
                elif problem=="foreign-document":
                    rock["citation"]["locator"]["sourceSha256"] = "0"*64
                elif problem=="foreign-owner":
                    owner["records"][0]["record"]["sources"][0]["sourceId"] = "other"
                elif problem=="owner-collision":
                    other = deepcopy(owner["records"][0])
                    other["record"]["id"] = "duplicate-owner"
                    owner["records"].append(other)
                elif problem=="physical-container":
                    owner["records"][0]["record"]["kind"] = "SECTOR"
                else:
                    sibling = deepcopy(rows[1])
                    sibling["subjectId"] = "other-climb"
                    sibling["number"] = "18"
                    if problem=="conflicting-rock-id":
                        sibling["rock"]["recordId"] = "other-rock"
                    else:
                        sibling["rock"]["name"] = "Another rock"
                    rows.append(sibling)
                record_single_number_rock_holds(*fixture,owner=owner)
                observation = rows[0]["appearances"][0]["physicalRockObservation"]
                self.assertEqual([r["name"] for r in observation["namedCandidates"]],["Warm-up boulder"])

    def test_reports_totals_for_bounded_candidates_and_printed_numbers(self):
        fixture,owner = with_comparison_rocks()
        rows,_,_,_,named,*_ = fixture
        for number in map(str,range(100,118)):
            sibling = deepcopy(rows[1])
            sibling.update(number=number,subjectId="sibling-"+number,appearances=[])
            rows.append(sibling)
        for i in range(8):
            named.append({"name":f"Z Boulder {i}","subsection":GROUP,"slot":i+15,
                          "originalSha256":"8"*64,"editions":{},"routes":[]})
        record_single_number_rock_holds(*fixture,owner=owner)
        observation = rows[0]["appearances"][0]["physicalRockObservation"]
        self.assertEqual(observation["namedCandidateCount"],10)
        self.assertTrue(observation["namedCandidatesTruncated"])
        self.assertEqual(len(observation["namedCandidates"]),8)
        principal = observation["namedCandidates"][0]
        self.assertEqual(principal["printedNumberCount"],19)
        self.assertTrue(principal["printedNumbersTruncated"])
        self.assertEqual(len(principal["printedNumbers"]),16)

    def test_source_description_remains_without_a_verified_photo_or_owner_record(self):
        fixture,owner = with_comparison_rocks()
        rows = fixture[0]
        rows[1]["appearances"][0]["source"]["domPath"] = "another frame"
        del owner["records"][0]
        record_single_number_rock_holds(*fixture,owner=owner)
        principal = rows[0]["appearances"][0]["physicalRockObservation"]["namedCandidates"][0]
        self.assertEqual(principal["name"],GROUP)
        self.assertEqual(principal["citation"],rows[1]["rock"]["citation"])
        self.assertNotIn("recordId",principal)
        self.assertEqual(principal["verifiedPhotos"],[])

    def test_conflicting_named_proof_does_not_fall_back_to_the_gallery_hint(self):
        fixture,owner = with_comparison_rocks()
        rows = fixture[0]
        sibling = deepcopy(rows[2])
        sibling.update(number="23",subjectId="sibling-23")
        sibling["rock"]["recordId"] = "other-owner-warmup"
        rows.append(sibling)
        record_single_number_rock_holds(*fixture,owner=owner)
        observation = rows[0]["appearances"][0]["physicalRockObservation"]
        self.assertEqual([r["name"] for r in observation["namedCandidates"]],[GROUP])

    def test_verified_trace_and_background_match_leave_physical_identity_held(self):
        fixture = original()
        rows = fixture[0]
        record_single_number_rock_holds(*fixture)
        row, = rows
        view, = row["appearances"]
        evidence = view["physicalRockObservation"]
        self.assertEqual(row["assemblyErrors"],["physical_rock_unresolved"])
        self.assertNotIn("rock",row)
        self.assertNotIn("sharedRockObservation",row)
        self.assertEqual(view["trace"],"verified")
        self.assertEqual(view["issues"],[])
        self.assertEqual(evidence["hold"],"single_number_physical_identity_unresolved")
        self.assertEqual((evidence["slot"],evidence["number"],evidence["originalSha256"]),(9,NUMBER,PHOTO))
        self.assertEqual(evidence["traceRequirementId"],TRACE)
        self.assertEqual(evidence["publisherRowId"],"published-row-47")
        self.assertEqual(evidence["lastVerified"],"numbered_trace_and_clean_photo")
        self.assertIn("route-bearing surface",evidence["nextEvidence"])
        self.assertEqual([r["table"]["language"] for r in evidence["publisherPlacements"]],["en","pt"])
        self.assertEqual([r["gallery"]["domPath"] for r in evidence["publisherPlacements"]],["main figure img"]*2)
        self.assertEqual(evidence["mapScope"],{"kind":"subsection_roster","mapSha256":MAP,
            "markerName":"Boulder "+GROUP,"placemarkOrdinal":3,"listedNumberCount":3,"quote":NUMBER+"\t?\t?"})
        self.assertEqual([r["name"] for r in evidence["namedCandidates"]],["Warm-up boulder"])
        self.assertEqual(evidence["namedCandidates"][0]["printedNumbers"],["22","23"])
        self.assertNotIn("overlap",evidence)
        self.assertNotIn("samePhotographedFace",evidence)
        key = digest(rows)
        record_single_number_rock_holds(*fixture)
        self.assertEqual(digest(rows),key)

    def test_untrusted_or_unverified_placements_do_not_gain_the_diagnostic(self):
        for problem in ("forged-table","forged-legend","swapped-image","different-row","blocked-trace","different-scope","duplicate-row"):
            with self.subTest(problem=problem):
                fixture = original()
                rows,docs,entries,plates,*_ = fixture
                view = rows[0]["appearances"][0]
                if problem=="forged-table":
                    entries[0]["table"][0]["citation"]["sourceSha256"] = "0"*64
                if problem=="forged-legend":
                    entries[0]["legends"][1]["citation"]["block"] = "another-photo"
                if problem=="swapped-image":
                    plates[9]["original"]["original"] = "0"*64
                if problem=="different-row":
                    entries[0]["table"][1]["publisherRecord"]["sourceRowId"] = "other-publisher-row"
                if problem=="blocked-trace":
                    view["trace"] = "blocked"
                if problem=="different-scope":
                    docs[1]["blocks"][1]["galleryItem"]["caption"] = "99\t?\t?"
                if problem=="duplicate-row":
                    entries.append(deepcopy(entries[0]))
                record_single_number_rock_holds(*fixture)
                self.assertNotIn("physicalRockObservation",view)

    def test_verified_face_or_resolved_assembly_replaces_a_stale_single_number_hold(self):
        for positive in ("existing-source-rock","owner-resolved"):
            with self.subTest(positive=positive):
                fixture = original()
                row = fixture[0][0]
                record_single_number_rock_holds(*fixture)
                if positive=="existing-source-rock":
                    row["rock"] = {"name":"Warm-up boulder","kind":"boulder","sourceSubjectId":"known-rock"}
                else:
                    row["assemblyErrors"] = []
                record_single_number_rock_holds(*fixture)
                self.assertNotIn("physicalRockObservation",row["appearances"][0])

    def test_paired_face_and_unverified_map_scope_keep_their_own_status(self):
        fixture = original()
        rows,_,_,plates,_,rosters,_ = fixture
        rosters[0]["mapSha256"] = "0"*64
        view, = rows[0]["appearances"]
        view.pop("cleanPhoto")
        record_single_number_rock_holds(*fixture)
        self.assertEqual(view["physicalRockObservation"]["lastVerified"],"numbered_trace")
        self.assertNotIn("mapScope",view["physicalRockObservation"])
        paired = {"hold":"photographed_together_existing_rock_identity_unresolved","samePhotographedFace":True,
                  "routes":[NUMBER,"48"],"slot":9,"originalSha256":PHOTO,"comparisons":[]}
        rows[0]["sharedRockObservation"] = paired
        plates[9]["reading"]["lines"].append({"label":"48","points":[[.6,.6],[.6,.4]]})
        record_single_number_rock_holds(*fixture)
        self.assertEqual(rows[0]["sharedRockObservation"],paired)
        self.assertNotIn("physicalRockObservation",view)

    def test_name_reader_collects_roster_from_the_existing_sealed_map_read(self):
        xml = (
            '<kml><Document><Placemark><name>Group</name><description><![CDATA[47 ? ?<br>48 ? ?]]>'
            '</description><Point><coordinates>1,2</coordinates></Point></Placemark>'
            '<Placemark><name>Trail</name><description>33 ? ?</description>'
            '<LineString><coordinates>0,0 1,1</coordinates></LineString></Placemark></Document></kml>'
        ).encode()
        checksum = sha256(xml).hexdigest()
        archive = BytesIO()
        with ZipFile(archive,"w") as bundle:
            bundle.writestr("manifest.json",json.dumps({"sha256":checksum}))
            bundle.writestr("sha256/"+checksum,xml)
        _,docs,*_ = original()
        rosters = []
        with patch("website_unnamed.raw_rows",return_value={}):
            self.assertEqual(name_evidence(None,list(enumerate(docs,1)),[],{}, {},archive,point_rosters=rosters),{})
        self.assertEqual(rosters,[{"markerName":"Group","ordinal":1,"mapSha256":checksum,"description":"47 ? ?\n48 ? ?"}])

    def test_existing_progress_report_preserves_the_appearance_observation(self):
        fixture = original()
        record_single_number_rock_holds(*fixture)
        observation = fixture[0][0]["appearances"][0]["physicalRockObservation"]

        class Result:
            def __init__(self,result): self.result=result
            def __iter__(self): return iter(self.result)
            def fetchone(self): return self.result
            def fetchall(self): return self.result

        class ReadonlyDb:
            def execute(self,sql,_):
                if "FROM versions" in sql:
                    return Result({"id":"edition"})
                if "FROM source_import_sections" in sql:
                    return Result([{"updated_at":"same","input":{"section":"ledges","entries":fixture[0],"unresolved":[]}}])
                if "FROM climb_reconciliation" in sql:
                    return Result(None)
                return Result([])

        report=source_appearances.report(ReadonlyDb(),"guide")
        self.assertEqual(report["entries"][0]["appearances"][0]["physicalRockObservation"],observation)
        self.assertEqual((report["identified"],report["received"],report["allViewsChecked"]),(1,0,0))


if __name__=="__main__":
    unittest.main()
