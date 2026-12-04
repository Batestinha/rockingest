"""Regressions exercised by the first sector trial larger than one approval read."""
import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch
from zipfile import ZipFile

import cv2
import numpy as np
from PIL import Image
import foreground_verified_text as foreground
from read_website_photos import photo_holds
from website_panorama import attributed_grades, complete_specimen, pitch_plate, source_ink, type_boxes, word_owner
from website_photo_sources import reliable_marks, supplement_images, visual_fields
from numbered_web_photo import verified_number
from verify_website_receiver import inventory
from website_photo_reference import score_readings


class ForegroundWebsiteTests(unittest.TestCase):
    def test_tentative_project_and_corrected_automatic_grade(self):
        from foreground_website_rows import corrected_grade_finding, tentative_project
        self.assertTrue(tentative_project("Proj. (8a+?)"))
        for value in ("Proj.", "8a+", "Proj. (8a+)", "?"):
            self.assertFalse(tentative_project(value))
        db = MagicMock()
        finding = {"kind":"unclear","printed":"7C","entryGrade":"7c+","page":4}
        region = {"x":.32,"y":.40,"width":.04,"height":.01}
        db.execute.return_value.fetchone.return_value = {"value":finding,"citation":{"locator":{"region":region}}}
        grade = {"grade":"7c+","fragments":["7C","+"],"box":[.32,.40,.39,.42]}
        args = (db,{"id":"edition"},{"key":"climb"},{"id":"photo"})
        self.assertEqual(corrected_grade_finding(*args,grade),{**finding,"kind":"misread"})
        self.assertIsNone(corrected_grade_finding(*args,{**grade,"box":[.1,.1,.2,.2]}))
        self.assertIsNone(corrected_grade_finding(*args,{**grade,"fragments":["6C","+"]}))

    def test_traversing_pitch_keeps_its_belays_and_holds_an_uncorroborated_exit(self):
        from website_pitch_topo import marked_traverse
        nodes = [(60,90,3),(60,50,3),(18,52,3),(21,15,3),(41,51,3)]
        cache = {a:[(b,np.rint(np.linspace(nodes[a][:2],nodes[b][:2],52)).astype(int))]
                 for a,b in [(0,1),(1,2),(2,3)]}
        net = (nodes,{"1":[0,4]})
        words = [(np.array(p),w) for p,w in [((60,70),"6b"),((42,50),"iii"),((20,30),"v")]]
        args = (net,cache,0,"1",["6b","III","V"])
        frame = np.array([100,100])
        full = marked_traverse(*args,words,frame)
        self.assertTrue(full["sequenceComplete"])
        self.assertEqual(full["traversePitches"],[2])
        partial = marked_traverse(*args,words[:-1],frame)
        self.assertFalse(partial["sequenceComplete"])
        self.assertEqual(len(partial["pitchSegments"]),2)
        self.assertEqual(partial["pitchSegments"][-1][-1],[.18,.52])

    def test_shared_ring_fork_needs_one_assignment_and_no_unexplained_arm(self):
        from website_station_forks import fork_paths
        image = np.zeros((101,91),np.uint8)
        foot, fork, left, right = (45,92),(45,53),(10,15),(79,12)
        for top in (left,right):
            cv2.polylines(image,[np.array([foot,fork,top])],False,1,3)
        rings = [(*foot,4),(*right,4),(*left,4)]
        labels = [(24,30,4),(45,73,4)]
        left_line,right_line = fork_paths(image,rings,labels,4)
        self.assertEqual([tuple(p[0]) for p in (left_line,right_line)],[foot,foot])
        self.assertEqual([tuple(p[-1]) for p in (left_line,right_line)],[left,right])
        self.assertEqual(fork_paths(image,rings,[(45,73,4),(45,61,4)],4),[])
        cv2.line(image,(45,70),(75,72),1,2)
        self.assertEqual(fork_paths(image,rings,labels,4),[])

    def test_grade_fragments_share_a_baseline_and_keep_the_printed_suffix(self):
        from website_panorama import join_grade_fragments
        size = np.array([100,100])
        def fragment(text,x,y,w,h):
            box = (np.array([x,y,x+w,y+h])/100).tolist()
            return ({"text":text,"box":box},(box,np.ones((h,w),np.uint8)))
        parts = [fragment("7",3,6,6,10),fragment("+",18,10,5,6),fragment("C",10,10,6,6),
                 fragment("6a",3,30,12,10),fragment("+",16,42,5,6)]
        words,samples = join_grade_fragments([p[0] for p in parts],[p[1] for p in parts],size)
        self.assertEqual([w["text"] for w in words],["7C+","6a","+"])
        self.assertEqual(words[0]["fragments"],["7","C","+"])
        self.assertEqual(samples[0][1].shape,(10,20))

    def test_failed_pitch_transfer_retains_local_evidence_and_an_already_corroborated_view(self):
        from website_pitch_views import register_pitch_views
        entries=[]
        for i in range(1,4):
            name='Route '+str(i)
            entries.append(dict(place='Wall',label=str(i),name=name,table=[{'citation':{'language':'pt'}}],
                legends=[dict(name=name,slot=slot,label=str(i+offset),citation={'language':'pt'}) for slot,offset in ((6,0),(8,10))]))
        def line(number,**supplement):
            return dict(label=str(number),points=[[.1,.9],[.3,.1]],colour='red',pitchSegments=[{'order':1}],**supplement)
        known=line(2,registration={'supportingOriginalSha256':'another-photo'})
        local=line(1)
        target=dict(originalSha256='wide',marks=[],panorama=True,lines=[local,known])
        plates={6:{'reading':target},8:{'reading':dict(originalSha256='detail',marks=[],lines=[line(i) for i in (11,12,13)])}}
        with patch('website_pitch_views.registration',return_value=None):
            register_pitch_views(entries,plates,lambda slot:np.zeros((20,30,3),np.uint8))
        self.assertIn(known,target['lines'])
        self.assertNotIn(local,target['lines'])
        hold,=target['registrationHolds']
        self.assertEqual((hold['code'],hold['candidate'],hold['supportingOriginalSha256']),('unregistered_pitch_photographs',local,'detail'))

    def test_completed_photo_survives_an_interruption_before_the_next_photo(self):
        import website_photo_sources as pictures
        from rockingest_engine.db import digest
        completed={}
        def remember(version,kind,basis,reading):
            completed[kind,digest(basis)]=reading
        def restore(version,kind,basis):
            return completed.get((kind,digest(basis)))
        with tempfile.TemporaryDirectory() as work:
            path=Path(work)/'source.zip'
            originals,blocks=[],[]
            with ZipFile(path,'w') as archive:
                for index in range(2):
                    raw=bytes([index])
                    sha=hashlib.sha256(raw).hexdigest()
                    slug='photo-'+str(index)+'.jpg'
                    url='https://static.wixstatic.com/media/'+slug
                    archive.writestr('sha256/'+sha,raw)
                    originals.append(dict(url=url,original=sha,image=sha))
                    blocks.append({'galleryItem':dict(index=index,slug=slug,assetUrl=url,title=slug,caption='')})
            observed=[]
            def measure(raw,sha,gallery,**kwargs):
                observed.append(raw)
                if observed==[bytes([0]),bytes([1])]:
                    raise OSError('interrupted second photograph')
                return {'pixels':[10,10],'reading':'no_numbered_text_legend'}
            with ZipFile(path) as archive, patch.object(pictures,'retain_reading',remember), \
                    patch.object(pictures,'stored_reading',restore), patch.object(pictures,'inspect_original',measure):
                def check():
                    return pictures.checked_plates(None,('manifest',{'originals':originals,'documents':[{}]}),
                                {'url':'https://publisher.test','blocks':blocks},archive=archive,version='version')
                with self.assertRaises(OSError):
                    check()
                self.assertEqual(len(check()),2)
                self.assertEqual(observed,[bytes([0]),bytes([1]),bytes([1])])

    def test_explicitly_named_boulder_is_scoped_to_its_gallery_roster(self):
        from website_rock_faces import captioned_boulders
        gallery=dict(title='Upper sector - bloco de aquecimento',slug='photo.jpg',caption='14\t?\t?\n15\t?\t?',index=1)
        docs=[{'url':lang,'blocks':[{'key':'29','galleryItem':dict(gallery)}]} for lang in ('pt','en')]
        plates={2:{'gallery':gallery,'reading':{'originalSha256':'photo-hash'}}}
        def entry(number):
            return dict(place='Upper sector',label=number,name=None,table=[{'fields':{'Type':'Boulder','Grade':'?'}}],
                        legends=[{'citation':{'sourceUrl':doc['url']},'slug':'photo.jpg','slot':2,'label':number} for doc in docs])
        rows=[entry(k) for k in ('1','14','15')]
        def read():
            return captioned_boulders(docs,rows,plates)
        proof,=read()
        self.assertEqual(proof['routes'],['14','15'])
        self.assertEqual(set(proof['editions']),{'pt','en'})
        rows[-1]['legends'][0]['slot']=3
        self.assertEqual(read(),[])
        rows[-1]=entry('15')
        docs[1]['blocks'][0]['galleryItem']['title']='Upper sector - second boulder'
        self.assertEqual(read(),[])

    def test_grade_elimination_requires_one_assignment_for_the_whole_photo(self):
        from website_printed_grades import remaining_labels
        image = np.zeros((100, 100, 3), np.uint8)
        marks = [dict(label=n, ocr=n, glyph=n, ocrConfidence=90, glyphScore=.9,
                      radiusPixels=5) for n in ("1", "2")]
        lines = [dict(label=n, stationProof={"number":n}, points=[[x,.8],[x,.2]])
                 for n,x in (("1",.2),("2",.8))]
        words = [dict(text=grade, box=[x-.04,.48,x+.04,.52], recognized=True)
                 for grade,x in (("6b/c",.2),("6c",.8))]
        reading = dict(pixels=[100,100], caption="1\tLeft\t6b/c\n2\tRight\t6c",
                       marks=marks, lines=lines, printing=words)
        result = remaining_labels(image,reading)
        self.assertEqual({k:v["grade"] for k,v in result.items()},{"1":"6b/c","2":"6c"})
        # Two complete lines and two legible grades still permit both assignments.
        lines[1]["points"] = [[.24,.8],[.24,.2]]
        words[1]["box"] = [.19,.56,.25,.60]
        self.assertEqual(remaining_labels(image,reading),{})
        reading["locatedGrades"] = {"1":{"grade":"6b/c","box":words[0]["box"]}}
        self.assertEqual(remaining_labels(image,reading)["2"]["grade"],"6c")
        words.append(dict(text="?", box=[.5,.4,.6,.5], recognized=False))
        with patch("website_clean_photo.station_interior",return_value=False):
            self.assertEqual(remaining_labels(image,reading),reading["locatedGrades"])

    def test_interior_numeral_binds_the_whole_route_to_its_original(self):
        image=np.zeros((100,100,3),np.uint8)
        cv2.line(image,(40,90),(40,10),(0,190,20),6)
        mark=dict(label="2",colour="green",x=.4,y=.55,radiusPixels=5,
                  ocr="2",glyph="2",ocrConfidence=90,glyphScore=.9)
        points=[[.4,.9],[.4,.55],[.4,.1]]
        proof=dict(recipe="stations",number="2",originalSha256="a"*64,start=points[0],finish=points[-1],
                   startKind="station",numeral=points[1])
        line=dict(label="2",points=points,colour="green",startKind="station",stationProof=proof)
        reading=dict(pixels=[100,100],originalSha256="a"*64,title="Test",lines=[line],
                     singlePitchCheck={"recipe":"stations","labels":["2"]})
        ref=dict(quote="2 Test",slot=1,citation={},label="2")
        def values():
            with patch("website_photo_sources.semantics.citation",return_value={"locator":{}}):
                return visual_fields({"image_blob":"a"*64},{"reading":reading},ref,[mark],image)[1]
        self.assertIn("topo_line",values())
        proof["numeral"]=[.7,.55]
        self.assertNotIn("topo_line",values())
        proof.update(numeral=points[1],originalSha256="b"*64)
        self.assertNotIn("topo_line",values())

    def test_station_cavity_is_not_a_grade_and_open_rock_remains_unexplained(self):
        from website_clean_photo import station_interior
        from website_printed_grades import ANNOTATION
        self.assertTrue(ANNOTATION.fullmatch("6b/c"))
        self.assertFalse(ANNOTATION.fullmatch("6b/"))
        image=np.full((100,100,3),70,np.uint8)
        cv2.circle(image,(40,65),10,(0,170,25),-1)
        cv2.circle(image,(40,65),6,(253,253,253),-1)
        box={"box":[.34,.59,.47,.72]}
        reading={"originalSha256":"a","pixels":[100,100],"marks":[{"colour":"green","radiusPixels":10}],
                 "lines":[{"colour":"green","label":"2","stationProof":{"number":"2","originalSha256":"a",
                           "startKind":"station","start":[.4,.65],"finishKind":"plain stroke tip"}}]}
        self.assertTrue(station_interior(image,reading,box))
        cv2.line(image,(40,65),(40,77),(250,250,250),2)
        self.assertFalse(station_interior(image,reading,box))

    def test_changed_photo_reading_requires_a_new_preparation(self):
        from website_clean_photo import preparation_key
        group={"pages":[1],"lines":[{"label":"2"}]}
        reading={"originalSha256":"a","printing":[{"text":"6b/c","recognized":False}]}
        old=preparation_key("asset",group,reading,{})
        reading["printing"][0]["recognized"]=True
        self.assertNotEqual(old,preparation_key("asset",group,reading,{}))

    def test_panorama_repair_consumes_complete_attributed_interval_instead_of_clipped_ocr(self):
        import base64
        from hashlib import sha256
        from unittest.mock import patch
        from website_clean_photo import preparation_key
        from website_panorama import paint_mask, panorama_mask, verify_clean

        w,h = 600,360
        image = np.full((h,w,3),(100,87,74),np.uint8)
        pigment = {"green":[30,180,51]}
        cv2.line(image,(80,310),(120,72),pigment["green"],4)
        cv2.circle(image,(80,310),12,pigment["green"],-1)
        cv2.putText(image,"7",(142,183),cv2.FONT_HERSHEY_SIMPLEX,.8,(250,250,250),2)
        cv2.putText(image,"b",(169,183),cv2.FONT_HERSHEY_SIMPLEX,.8,(250,250,250),2)
        core = cv2.imencode(".png",paint_mask(image,pigment))[1].tobytes()
        frame = np.array([w,h,w,h])
        box = lambda *values:(np.asarray(values)/frame).tolist()
        mark = {"x":80/w,"y":310/h,"radiusPixels":12,"colour":"green"}
        line = {"label":"19","colour":"green","points":[[80/w,310/h],[120/w,72/h]]}
        reading = {"pixels":[w,h],"originalSha256":"a"*64,"marks":[mark],"lines":[line],
                   "printing":[{"box":box(140,161,160,187),"text":"7","recognized":False}],
                   "panorama":{"pigments":pigment,"inkMask":base64.b64encode(core).decode(),
                               "maskSha256":sha256(core).hexdigest()}}
        group = {"pages":[3],"lines":[line]}
        line["gradeIntervalProof"] = {"number":"19","originalSha256":"a"*64,
            "intervals":[{"photographedGrade":{"grade":"7b","box":box(140,160,187,187)}}]}
        with patch("website_panorama.additional_interval_words",return_value=[]):
            before = panorama_mask(image,reading,["19"])
            old_key = preparation_key("original",group,reading,{})
        after = panorama_mask(image,reading,["19"])
        candidate_key = preparation_key("original",group,reading,{})
        self.assertNotEqual(old_key,candidate_key)
        self.assertEqual(candidate_key,preparation_key("original",group,json.loads(json.dumps(reading)),{}))
        self.assertFalse(before[161:187,165:190].any())
        self.assertTrue(after[161:187,165:190].any())
        self.assertFalse(after[130:200,210:].any())
        with self.assertRaisesRegex(ValueError,"Printed lettering remains"):
            verify_clean(image,cv2.inpaint(image,before,4,cv2.INPAINT_TELEA),before,reading)
        verify_clean(image,cv2.inpaint(image,after,4,cv2.INPAINT_TELEA),after,reading)
        line["gradeIntervalProof"]["originalSha256"] = "b"*64
        self.assertTrue(np.array_equal(before,panorama_mask(image,reading,["19"])))

    def test_station_trims_arrow_and_rejects_an_early_finish(self):
        from website_single_pitch import trim_at_station
        path=np.array([[20.,80.],[20.,30.],[20.,18.]])
        top=(np.array([20.,30.]),6.,"printed station disc")
        self.assertEqual(trim_at_station(path,[top],6)[0][0].tolist(),path[:2].tolist())
        self.assertEqual(trim_at_station(np.array([[20.,80.],[20.,55.]]),[top],6),[])

    def test_untraced_branch_and_ink_beyond_plain_tip_are_held(self):
        from website_single_pitch import branch_check, plain_end
        path=np.array([[40.,85.],[40.,25.]])
        ink=np.zeros((100,100),np.uint8)
        cv2.line(ink,(40,85),(40,25),1,3)
        def supported():
            _,ids,stats,_=cv2.connectedComponentsWithStats(ink)
            return branch_check(path,ids,stats,6)
        self.assertTrue(supported())
        self.assertTrue(plain_end(path,ink,6))
        cv2.line(ink,(40,48),(64,30),1,3)
        self.assertFalse(supported())
        cv2.line(ink,(40,17),(40,10),1,3)
        self.assertFalse(plain_end(path,ink,6))

    def test_repeated_secondary_paint_needs_independent_sites(self):
        from website_station_symbols import specimen_shapes
        image=np.full((160,240,3),100,np.uint8)
        marks=[]
        lines=[]
        for number,x in enumerate((60,175),1):
            green=(20,230,20)
            cv2.line(image,(x,130),(x,45),green,3)
            marks.append(dict(label=str(number),ocr=str(number),glyph=str(number),ocrConfidence=90,
                              glyphScore=.9,colour="green",radiusPixels=14,x=x/240,y=130/160))
            lines.append({"points":[[x/240,130/160],[x/240,45/160]]})
            for center in (x-8,x+8):
                angles=np.arange(12)*np.pi/6
                radii=np.tile([6,2],6)
                vertices=np.column_stack((center+radii*np.cos(angles),45+radii*np.sin(angles)))
                cv2.fillPoly(image,[np.rint(vertices).astype(np.int32)],(235,10,12))
        cv2.rectangle(image,(55,72),(67,85),(235,10,12),-1)
        reading=dict(lines=lines,marks=marks,pixels=[240,160],originalSha256="a"*64)
        signs=specimen_shapes(image,reading)
        self.assertEqual(len(signs),4)
        self.assertTrue(all(s["box"][3]<.34 for s in signs))
        self.assertEqual(specimen_shapes(image,{**reading,"lines":lines[:1]}),[])

    def test_retry_requires_current_clean_asset_and_measured_drawing(self):
        from website_single_pitch import unchecked_subjects
        wanted=[[.2,.8],[.3,.1]]
        expected={("route","original"):{"2":wanted,"6":None}}
        media={"assetId":"clean","imageView":{"id":"original","role":"CLEANED"}}
        item={"subjectId":"route","media":media,"drawing":{"label":"2","points":[dict(x=x,y=y) for x,y in wanted]}}
        prepared={"original":"clean"}
        self.assertFalse(unchecked_subjects([item],expected,prepared))
        self.assertEqual(unchecked_subjects([item],expected,{}),{"route"})
        for drawing in ({"label":"6","points":item["drawing"]["points"]},{"label":"2","points":[{"x":.1,"y":.1}]}):
            self.assertEqual(unchecked_subjects([{**item,"drawing":drawing}],expected,prepared),{"route"})

    def test_held_finish_preserves_a_grade_located_halfway_along_the_stroke(self):
        from website_single_pitch import verify_paths
        from website_printed_grades import registered_grades
        rgb=np.full((160,120,3),100,np.uint8)
        cv2.line(rgb,(60,140),(60,18),(20,230,20),3)
        mark=dict(x=.5,y=.875,radiusPixels=8,colour="green",label="1",ocr="1",glyph="1",ocrConfidence=95,glyphScore=.9)
        cv2.circle(rgb,(60,140),8,(20,230,20),-1)
        word={"text":"6a","recognized":True,"box":[.50,.48,.58,.53],"confidence":90}
        reading={"marks":[mark],"printing":[word],"pixels":[120,160],"originalSha256":"a"*64,"held":[],
                 "lines":[{"label":"1","colour":"green","points":[[.5,.875],[.5,.35]]}]}
        verify_paths(rgb,reading,{"1"})
        self.assertFalse(reading["lines"])
        self.assertEqual(registered_grades(b"",{"reading":reading})["1"]["grade"],"6a")
        self.assertEqual(len(reading["faceSamples"][0]["interior"]),4)
        self.assertTrue(all(.35<y<.875 for _,y in reading["faceSamples"][0]["interior"]))

    def test_roman_grade_requires_source_pigment_near_the_letter(self):
        from website_printed_grades import ANNOTATION, near_printed_colour
        self.assertTrue(all(ANNOTATION.fullmatch(word) for word in ("V","V+","IV","VI-","6b+")))
        self.assertFalse(any(ANNOTATION.fullmatch(word) for word in ("VX","VV","V++","6d")))
        photo=np.full((150,200,3),212,np.uint8)
        cv2.line(photo,(45,34),(45,115),(20,222,40),3)
        cv2.circle(photo,(45,115),9,(20,222,40),-1)
        marks=[{"x":45/200,"y":115/150,"radiusPixels":9,"colour":"green"}]
        self.assertTrue(near_printed_colour(photo,marks,[.25,.38,.29,.45],9))
        self.assertFalse(near_printed_colour(photo,marks,[.78,.12,.84,.2],9))

    def test_photo_face_title_and_caption_agree_only_on_stated_values(self):
        from website_rock_faces import agrees, titled_place
        self.assertTrue(titled_place("Vale Ordes","Vale de Ordes"))
        self.assertTrue(titled_place("Vale de Ordes - Caveira","Vale de Ordes"))
        self.assertTrue(titled_place("Bloco superior ","Bloco Superior"))
        self.assertFalse(titled_place("Espinhaço best off","Espinhaço"))
        self.assertFalse(titled_place("Boulder da Baieta ","Sector Baieta"))
        self.assertTrue(agrees(("1","aresta indigesta","V"),("1","aresta indigesta","?")))
        self.assertTrue(agrees(("1","aresta indigesta v","?"),("1","aresta indigesta","V")))
        self.assertTrue(agrees(("2","","?"),("2","o raspador","6b/c")))
        self.assertFalse(agrees(("2","caveira","V"),("2","caveira","6a")))
        self.assertFalse(agrees(("2","caveira","V"),("3","caveira","V")))

    def test_unpinned_face_position_is_absent_only_without_marker_or_coordinates(self):
        from website_unlocated import location_evidence
        kml=('<kml xmlns="http://www.opengis.net/kml/2.2"><Document>'
             '<Placemark><name>Espinhaço</name><Point><coordinates>-9.49,38.77</coordinates></Point></Placemark>'
             '</Document></kml>').encode()
        sha=hashlib.sha256(kml).hexdigest()
        face={"markerName":None,"routes":["1","2"],"slot":2,"originalSha256":"photo"}
        def docs(text):
            return [(1,{"language":"pt","originalSha256":"pt","blocks":[{"text":text}]}),
                    (2,{"language":"en","originalSha256":"en","blocks":[{"text":"Bloco superior 1 Fendinha V+"}]})]
        with tempfile.TemporaryDirectory() as d:
            bundle=Path(d)/"map.zip"
            with ZipFile(bundle,"w") as z:
                z.writestr("manifest.json",json.dumps({"sha256":sha}))
                z.writestr("sha256/"+sha,kml)
            found=location_evidence(docs("Bloco superior 1 Fendinha V+"),{"Bloco Superior":face},bundle)
            self.assertEqual(found["Bloco Superior"]["routes"],["1","2"])
            self.assertEqual(location_evidence(docs("Bloco Superior 38.7712, -9.4935"),{"Bloco Superior":face},bundle),{})
            self.assertEqual(location_evidence(docs("Espinhaço"),{"Espinhaço":face},bundle),{})
            self.assertEqual(location_evidence(docs("Bloco superior"),{"Bloco Superior":{**face,"markerName":"Bloco"}},bundle),{})

    def test_ordinal_alias_requires_the_named_parent_and_the_exact_terminal_number(self):
        from website_rock_faces import numbered_name, face_description
        self.assertEqual(numbered_name("Falésia Sul 2"),numbered_name("Falesia Sul II"))
        self.assertNotEqual(numbered_name("Sul I"),numbered_name("Sul II"))
        self.assertIsNone(numbered_name("Sul II acesso"))
        doc={"blocks":[{"key":"1","kind":"text","text":"A / SUL Este setor fica junto ao mar."}]}
        self.assertIsNone(face_description(doc,"Sul 1",[1,2],{"Sul I"},False))
        self.assertEqual(face_description(doc,"Sul 1",[1,2],{"Sul I","Sul II"},False)["block"],"1")

    def test_failed_native_trace_preserves_the_measured_publication(self):
        from types import SimpleNamespace
        from verify_website_receiver import publication_check
        image=io.BytesIO()
        Image.new("RGB",(20,20),"green").save(image,"PNG")
        raw=image.getvalue()
        item={"sha256":hashlib.sha256(raw).hexdigest(),"byteSize":len(raw),"versionId":"rev","assetId":"asset"}
        route={"number":1,"color":"#008000"}
        obs={}
        with patch("verify_website_receiver.published_route",return_value=(item,route)), \
             patch("verify_website_receiver.published_anchor_errors",return_value=(0,0)), \
             patch("verify_website_receiver.inspect_tape",side_effect=ValueError("recorded line leaves the route")):
            publication_check(obs,SimpleNamespace(rockdev="receiver",rockdev_token=None),lambda *args:raw,
                              {},{"sha256":"photo"},"climb",(20,20),[(5,15),(10,2)],np.array([20,20]),9,
                              {("climb","rev",item["sha256"],"photo"): {}})
        self.assertEqual(obs["publication"]["sha256"],item["sha256"])
        self.assertFalse(obs["nativeRecording"]["passed"])
        self.assertEqual(obs["nativeRecording"]["issue"],"recorded line leaves the route")

    def test_registered_digits_require_separate_readings_and_reject_a_contradictory_word(self):
        from website_pitch_views import read_registered_number
        bitmap=np.zeros((33,33),np.uint8)
        bitmap[6:26,7:11]=1
        bitmap[6:26,20:24]=1
        with patch("website_pitch_views.read_disc",return_value=("11",.90)), \
             patch("website_pitch_views.ocr_discs",side_effect=[{},{0:("1",81)},{0:("1",76)}]):
            self.assertEqual(read_registered_number(bitmap,"11"),(("11",76),"individualDigits"))
        with patch("website_pitch_views.ocr_discs",return_value={0:("1",88)}):
            self.assertIsNone(read_registered_number(bitmap,"11"))
        with patch("website_pitch_views.read_disc",return_value=("11",.90)), \
             patch("website_pitch_views.ocr_discs",side_effect=[{},{0:("1",81)},{0:("7",90)}]):
            self.assertIsNone(read_registered_number(bitmap,"11"))

    def test_foreground_conflict_retries_only_a_changed_owner_basis(self):
        import foreground_delivery as delivery
        refusal={"climbId":"climb","id":"old","code":"climb_owner_changed","recordIds":["climb","cliff"]}
        def owner(revision):
            return {"heads":[],"imports":[],"records":[{"record":{"id":"cliff","revision":revision}}]}
        def refused(key):
            return {"pending":1,"posts":1,"receipts":[],"refusals":[{**refusal,"id":key}],"reassemble":["climb"]}
        rebuild=MagicMock(return_value=[{"climbId":"climb","assemblyId":"seal","errors":[]}])
        with patch.object(delivery.climb_assembly,"snapshot",side_effect=[owner(1),owner(1)]), \
             patch.object(delivery,"deliver",return_value=refused("second")) as send:
            stopped=delivery.reconcile_deliveries("source","version",refused("old"),rebuild)
        self.assertEqual(send.call_count,1)
        self.assertEqual(stopped["refusals"][0]["id"],"second")
        retry={**refused("second"),"refusals":stopped["refusals"]}
        accepted={"pending":1,"posts":1,"receipts":[{"climbId":"climb","id":"accepted"}],"refusals":[],"reassemble":[]}
        with patch.object(delivery.climb_assembly,"snapshot",return_value=owner(2)), \
             patch.object(delivery,"deliver",return_value=accepted) as send:
            finished=delivery.reconcile_deliveries("source","version",retry,rebuild)
        self.assertEqual(send.call_count,1)
        self.assertEqual(finished["refusals"],[])
        self.assertEqual(finished["receipts"],accepted["receipts"])

    def test_featured_caption_preserves_local_number_and_pitch_qualifiers(self):
        from rockingest_engine.web_sector_reading import caption_rows
        from website_pitch_topo import pitch_grades
        from website_pitch_records import grade_fields
        rows=list(caption_rows("Selected routes\n2\tNorth slab (60 m)\nMay 1987\n6b, A0 (7a), 5c\n3\tEast wall (20 m)\n1989\n6a"))
        self.assertEqual([(r["label"],r["name"],r["grade"]) for r in rows],
                         [("2","North slab","6b, A0 (7a), 5c"),("3","East wall","6a")])
        self.assertEqual(pitch_grades(rows[0]["grade"]),["6b","A0 (7a)","5c"])
        self.assertEqual(grade_fields("A0 (7a)"),{"aid_grade":"A0","grade":"7a","grade_system":"FRENCH"})
        self.assertEqual(pitch_grades("Proj. (8c?)"),[])

    def test_table_sequence_without_station_evidence_stays_incomplete(self):
        from website_pitch_records import stage
        write=MagicMock()
        entity={"citation":{"locator":{}}}
        db=MagicMock()
        children,_=stage(db,{},None,{"parent":(entity,{"table":[{"fields":{"Grade":"6a, 6b"}}]})},{},{},write)
        self.assertFalse(children)
        self.assertEqual(write.call_args.args[6]["pitch_sequence"],{"schemaVersion":1,"pitchSourceSubjectIds":[],
                          "sequenceComplete":False,"statedPitchCount":None})

    def test_pitch_score_requires_the_acknowledged_drawing_between_its_own_belays(self):
        from verify_website_pitches import pitch_drawing_errors
        photo = {"assetId":"plate", "sha256":"clean-image"}
        route = {"localLabel":"4", "points":[[10,90],[20,55],[35,10]], "belays":[[20,55]]}
        def pitch(start,end):
            return {"climb":{"drawings":[{
                "photoId":"plate", "photoSha256":"clean-image", "label":"4",
                "points":[{"x":x/100,"y":y/100} for x,y in (start,end)]}]}}
        start,belay,top = route["points"]
        lower,upper = pitch(start,belay),pitch(belay,top)
        frame = np.array([100,100])
        self.assertEqual(pitch_drawing_errors([lower,upper],photo,route,frame,3), [0,0])
        self.assertEqual(pitch_drawing_errors([upper,lower],photo,route,frame,3), [None,None])
        upper["climb"]["drawings"][0]["label"] = "11"
        self.assertEqual(pitch_drawing_errors([lower,upper],photo,route,frame,3), [0,None])

    def test_rock_highlights_do_not_authorize_a_panorama_grade(self):
        photo = np.full((180,290,3),(171,145,125),np.uint8)
        cv2.line(photo,(55,141),(55,28),(224,30,43),3)
        cv2.putText(photo,"7a+",(153,92),cv2.FONT_HERSHEY_SIMPLEX,.57,(253,253,253),2)
        pigment = {"red":[224,30,43]}
        marks = [{"x":55/290,"y":141/180,"radiusPixels":10}]
        core = source_ink(photo,pigment,10,290)
        self.assertTrue(core[58,55])
        self.assertFalse(core[92,159:].any())
        self.assertEqual(type_boxes(photo,marks,core),[])
        self.assertFalse(pitch_plate([{"grade":"7a+"}],marks))

    def test_panorama_grade_needs_one_word_on_one_route(self):
        box = [0.3,0.4,0.36,0.45]
        own = {"printedLabel":"2","text":"7a+","box":box,"recognized":True}
        neighbour = {"text":"6b","box":box,"recognized":True}
        self.assertEqual(attributed_grades({"printing":[own,neighbour]}),{"2":{"grade":"7a+","box":box}})
        self.assertEqual(attributed_grades({"printing":[own,{**own,"text":"6b"}]}),{})

    def test_wide_grade_can_touch_its_stroke_at_the_first_letter(self):
        size = np.array([500,300])
        box = [.3,.4,.4,.46]
        red = {"label":"2","points":[[.301,.2],[.301,.8]]}
        green = {"label":"8","points":[[.49,.1],[.49,.7]]}
        self.assertEqual(word_owner(box,[red,green],{"2","8"},size,15),"2")
        green["points"] = [[.393,.1],[.393,.7]]
        self.assertIsNone(word_owner(box,[red,green],{"2","8"},size,15))

    def test_printed_shape_requires_the_grade_suffix(self):
        word = np.zeros((32,84),np.uint8)
        cv2.putText(word,"7a+",(1,25),cv2.FONT_HERSHEY_SIMPLEX,.85,1,2)
        self.assertTrue(complete_specimen(word,word))
        shorter = word.copy()
        shorter[:,36:] = 0
        self.assertFalse(complete_specimen(shorter,word))

    def test_ambiguous_source_crop_retains_its_frame_and_pixels(self):
        frame = Image.new("RGB",(160,100),(151,120,99))
        raw = io.BytesIO()
        frame.save(raw,"PNG")
        source = raw.getvalue()
        stored = {}
        def save(data):
            key = hashlib.sha256(data).hexdigest()
            stored[key] = data
            return key
        reading = {"marks":[],"originalSha256":hashlib.sha256(source).hexdigest(),
                   "held":[{"code":"unresolved_route_fork","label":"3","point":[.5,.4]}]}
        issue, = photo_holds(reading,source,save)
        crop = issue["crop"]
        self.assertEqual(crop["sourceOriginalSha256"],reading["originalSha256"])
        self.assertEqual(crop["sourcePixelBox"],[66,26,94,54])
        with Image.open(io.BytesIO(stored[crop["sha256"]])) as result:
            self.assertEqual(result.size,(28,28))
            self.assertEqual(result.getpixel((0,0)),frame.getpixel((66,26)))

    def test_secondary_glyph_read_needs_independent_shape_and_consistent_ocr(self):
        m = {"label":"3","ocr":"3","glyph":"8","ocrConfidence":96,"glyphScore":.7,
             "contourGlyph":"3","contourScore":.78,"singleOcr":"3","singleOcrConfidence":96}
        self.assertTrue(verified_number(m))
        for changed in ({"ocr":"8"},{"singleOcr":"8"},{"contourGlyph":"8"},{"singleOcrConfidence":12},{"contourScore":.5}):
            self.assertFalse(verified_number({**m,**changed}))

    def test_source_photo_accepts_a_numeral_read_only_in_its_own_crop(self):
        mark = {"label": "3", "x": .5, "y": .8, "radiusPixels": 8, "singleOcr": "3",
                "singleOcrConfidence": 96, "contourGlyph": "3", "contourScore": .86}
        plate = {"reading": {"marks": [mark], "lines": [], "pixels": [320,240],
                             "title": "Center", "originalSha256": "photo"}}
        photo = {"id": "page", "version_id": "edition", "number": 7, "image_blob": "image", "sha256": "photo"}
        ref = {"quote": "3 Third", "label": "3", "slot": 2, "citation": {}}
        cite, fields = visual_fields(photo, plate, ref, reliable_marks(plate,"3"), None)
        self.assertEqual(cite["locator"]["numeralEvidence"], [mark])
        self.assertEqual(set(fields), {"rock_photo"})

    def test_receipts_are_unique_per_subsector_and_printed_number(self):
        rows = [{"Sub Sector": place, "#": "4", "Route Name": name, "Grade": "7B"}
                for place, name in [("East", "First"), ("West", "Second")]]
        legends = {"subsector": "West", "extraPrintedClimb": {"inSectorTable": False,
                   "label": "4.1", "name": None, "printedGrade": "6C"}}
        east = {"subsector": "East", "number": "4", "climbId": "owner-east"}
        west = {"subsector": "West", "number": "4", "climbId": "owner-west"}
        actual = inventory(rows, legends, [east, west])
        self.assertEqual([r["matchedOwnerId"] for r in actual], ["owner-east", "owner-west", None])
        for bad in ([east, east], [east, {**west, "climbId": east["climbId"]}],
                    [{**east, "number": "4.1"}]):
            with self.assertRaises(ValueError):
                inventory(rows, legends, bad)

    def test_a_localized_gap_or_a_partial_reference_cannot_pass_a_full_drawing(self):
        plate = {"slot": 1, "frame": [100, 100], "originalSha256": "photo",
                 "routes": {"1": {"extent": "full", "points": [[10,90],[10,10]]},
                            "3": {"extent": "interval", "junction": [50,40]},
                            "4": {"extent": "absent"}}}
        ref = {"plates": [plate], "distanceTolerancePixels": 2}
        gap = {"label": "3", "originalSha256": "photo", "code": "ambiguous_junction", "point": [.5,.4]}
        line = {"label": "1", "points": [[.1,.9],[.1,.1]]}
        reading = {"originalSha256": "photo", "held": [gap], "lines": [line]}
        full, partial, absent = score_readings(ref, {1: reading})
        self.assertTrue(full["passed"] and absent["passed"])
        self.assertIsNone(partial["passed"])
        self.assertTrue(partial["safeAbstention"])
        self.assertEqual(partial["junctionErrorPixels"], 0)
        full, partial, absent = score_readings(ref, {1: {**reading, "marks": [{"label":"4"}],
            "lines": [{**line, "points": list(reversed(line["points"]))}, {**line, "label": "3"}]}})
        self.assertFalse(full["passed"] or absent["passed"] or partial["safeAbstention"])
        self.assertIsNone(partial["passed"])

    def test_approvals_read_the_next_page_until_empty(self):
        batches = [[{"fact_sha256": str(i)} for i in range(1000)], [{"fact_sha256": "last"}], []]
        connection = MagicMock()
        db = connection.return_value.__enter__.return_value
        db.execute.return_value.fetchone.side_effect = [{"attributed": False}, {"n": 3}, {"n": 0}]
        with patch.object(foreground, "connect", connection), patch.object(foreground.operation_modes, "current", return_value="automatic"), \
             patch.object(foreground.auto_publish, "clean_facts", side_effect=batches) as read, \
             patch.object(foreground.auto_publish, "reason", return_value="verified"), \
             patch.object(foreground.place_positions, "deliver", return_value="request") as send:
            audit = foreground.approve({"id":"version", "source_id":"source"}, {})
        self.assertEqual(read.call_count, 3)
        self.assertEqual(audit["autoEligible"], 1001)
        self.assertEqual(sum(len(call.args[2]) for call in send.call_args_list), 1001)
        self.assertNotIn("hold", audit)

    def test_an_unchanged_eligible_revision_stops_the_pass(self):
        connection = MagicMock()
        db = connection.return_value.__enter__.return_value
        db.execute.return_value.fetchone.side_effect = [{"attributed": False}, {"n": 1}, {"n": 0}]
        with patch.object(foreground, "connect", connection), patch.object(foreground.operation_modes, "current", return_value="automatic"), \
             patch.object(foreground.auto_publish, "clean_facts", return_value=[{"fact_sha256": "same"}]), \
             patch.object(foreground.auto_publish, "reason", return_value="verified"), \
             patch.object(foreground.place_positions, "deliver", return_value="request") as send:
            audit = foreground.approve({"id":"version", "source_id":"source"}, {})
        self.assertEqual(send.call_count, 1)
        self.assertIn("previously selected", audit["hold"])

    def test_supplement_is_bound_to_its_source_and_exact_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "photos.zip"
            with ZipFile(p, "w") as z:
                z.writestr("manifest.json", json.dumps({"schema":"rockingest.cabo-gallery-supplement.v1",
                    "sourceArchiveSha256":"parent", "images":[{"slot":3}]}))
            sha = hashlib.sha256(p.read_bytes()).hexdigest()
            with ZipFile(p) as z:
                self.assertEqual(supplement_images(z,"parent",sha), {3:{"slot":3}})
                for source, digest in (("another",sha), ("parent","other")):
                    with self.assertRaises(ValueError):
                        supplement_images(z,source,digest)
