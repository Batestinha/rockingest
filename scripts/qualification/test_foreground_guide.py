import unittest
import math
from unittest.mock import patch

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from compare_foreground_guide import in_order, published_anchor_errors, published_route
from foreground_verified_text import explicit_unnamed_header
from numbered_boulder_pdf import entries, placeholder_description, shared_sections
from numbered_photo_lines import ink_parts, trace
from numbered_guide_map import positions
from shared_route_sections import POLICY, bound_proof, join, line_digest


class PrintedGuideTests(unittest.TestCase):
    def test_inventory_links_a_variant_and_its_main_climb_to_the_verified_boulder(self):
        from foreground_pdf_inventory import verified_rocks
        boulder=dict(rock='A',page=3,number=None,field='name',value='Boulder A',subjectId='rock-a')
        variant={**boulder,'mainNumber':'2','value':'Low start','subjectId':'variant'}
        def relation(subject,parent):
            return dict(subjectId=subject,number='2',field='subject_relation',
                        value={'relation':'parent','targetSourceSubjectId':parent})
        fields=[boulder,variant,relation('main','rock-a'),relation('variant','rock-a'),
                relation('unknown','unread-heading'),relation('ambiguous','rock-a'),relation('ambiguous','rock-b')]
        rocks=verified_rocks(fields)
        self.assertEqual(set(rocks),{'main','variant'})
        self.assertEqual(rocks['main'],rocks['variant'])
        self.assertEqual(rocks['main']['citation'],{'page':3,'printedLabel':'A'})
        self.assertEqual(rocks['main']['sourceSubjectId'],'rock-a')

    def test_new_registration_must_archive_the_exact_independently_annotated_pdf(self):
        import hashlib
        import json
        from pathlib import Path
        import tempfile
        from uuid import uuid4
        from compare_foreground_guide import registered_reference
        with tempfile.TemporaryDirectory() as work:
            root=Path(work)
            pdf=root/'guide.pdf'
            pdf.write_bytes(b'original edition')
            original=hashlib.sha256(pdf.read_bytes()).hexdigest()
            old,new=str(uuid4()),str(uuid4())
            gold=root/'gold.json'
            gold.write_text(json.dumps({'originalSha256':original,'sourceVersionId':old}))
            receipt=dict(sourceDocumentId=new,sha256=original,sizeBytes=pdf.stat().st_size,objectKey='source-copies/objects/'+original)
            signature=hashlib.sha256(json.dumps(receipt,sort_keys=True,separators=(',',':')).encode()).hexdigest()
            copy=root/'copy.json'
            copy.write_text(json.dumps({**receipt,'receiptSha256':signature}))
            registered=registered_reference(gold,pdf,copy)
            self.assertEqual((registered['annotationVersionId'],registered['sourceVersionId']),(old,new))
            pdf.write_bytes(b'different bytes')
            with self.assertRaises(ValueError):
                registered_reference(gold,pdf,copy)

    def test_named_and_numbered_shared_sections_are_scoped_to_the_printed_rock(self):
        data=[dict(rock="A",number=n,name=name,description=text) for n,name,text in [
            ("9","Traverse","Same start as 7 and exit the same as “Corner”"),
            ("7","Low",""),("8'","Corner",""),("6","Unknown","Same start as 12")]]
        data.append(dict(rock="B",number="12",name="Corner",description=""))
        shared_sections(data)
        self.assertEqual([(r["part"],r["target"]) for r in data[0]["sharedSections"]],[("start","7"),("finish","8'")])
        self.assertIsNone(data[3]["sharedSections"][0]["target"])

    def test_optional_top_out_preserves_the_single_numbered_entry(self):
        text="Boulder Q\n4. Test - 6a\nTraverse the rail. Drop-off or exit to the top right."
        panel,=entries(text)
        problems=[dict(**entry,rock=panel["rock"]) for entry in panel["entries"]]
        shared_sections(problems)
        entry,=problems
        self.assertEqual(entry["optionalFinish"],{"quote":"Drop-off or exit to the top right","side":"right"})
        self.assertIn("Drop-off or exit to the top right.",entry["description"])
        self.assertFalse(entry["variants"])
        line=dict(number="4",label=[.2,.7],points=[[.19,.72],[.21,.56],[.42,.33]])
        original="source-photo"
        proof=dict(policy=POLICY,photograph=original,lineSha256=line_digest(original,line))
        self.assertTrue(bound_proof(original,line,proof))
        self.assertFalse(bound_proof(original,{**line,"points":line["points"][:-1]},proof))

    def test_full_route_follows_shared_stem_and_retains_distinct_branch(self):
        ink=np.full((120,120),255,np.uint8)
        first=np.array([[25,100],[50,60],[60,50]],float)
        partner=np.array([[90,100],[60,50],[60,10]],float)
        for points in [first,partner]:
            cv2.polylines(ink,[points.astype(np.int32)],False,0,3)
        gaps=cv2.distanceTransform(ink,cv2.DIST_L2,5)
        full,evidence=join(first,partner,"finish",gaps,12)
        self.assertGreater(evidence["commonArcPixels"],38)
        self.assertTrue(in_order(full.tolist(),[[25,100],[50,60],[60,50],[60,10]],3))
        self.assertFalse(in_order(full[::-1].tolist(),full.tolist(),3))
        self.assertIsNone(join(partner,partner,"finish",gaps,12))
        self.assertIsNone(join(first,partner+np.array([33.,0.]),"finish",gaps,12))

    def test_diagonal_dashes_can_set_the_print_size(self):
        image=np.full((260,300,3),58,np.uint8)
        start=np.array([238.,214.])
        direction=np.array([-1.,-1.])/np.sqrt(2)
        for i in range(8):
            a=start+i*30*direction
            b=a+18*direction
            cv2.line(image,tuple(np.rint(a).astype(int)),tuple(np.rint(b).astype(int)),(255,255,0),4)
        picture=Image.fromarray(image)
        font=ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",27)
        ImageDraw.Draw(picture).text((245,191),"9",font=font,fill=(255,255,0))
        rgb=np.array(picture)
        self.assertEqual([g["number"] for g in ink_parts(rgb)[0]],["9"])
        line,=trace(rgb)
        self.assertEqual(line["number"],"9")
        self.assertLess(np.linalg.norm(np.array(line["points"][0])-start),7)
        self.assertLess(np.linalg.norm(np.array(line["points"][-1])-(start+228*direction)),7)

    def test_placeholder_descriptions_and_named_variants_keep_their_evidence(self):
        panel,=entries("Boulder A\n1. ? - V\nddfdfsdfsd\n2. Main - 7c\nStand start from pinch is 7b+ and is called High Start.")
        blank,main=panel["entries"]
        self.assertTrue(explicit_unnamed_header(blank["header"]))
        self.assertIsNone(blank["name"])
        self.assertIsNone(blank["description"])
        self.assertEqual(blank["placeholderDescription"],"ddfdfsdfsd")
        self.assertFalse(placeholder_description("Start on the shelf"))
        self.assertEqual(main["grade"],"7c")
        self.assertEqual(main["variants"],[dict(start="Stand start from pinch",grade="7b+",name="High Start",
                                               quote="Stand start from pinch is 7b+ and is called High Start")])

    def test_native_display_number_identifies_a_single_climb_on_its_photo(self):
        route=dict(climbId="climb-C3",number=1,labelDrawn=True)
        item=dict(id="render",publication=dict(photoSha256="clean",expectedClimbIds=["climb-C3"],routes=[route]))
        self.assertEqual(published_route([item],"clean","climb-C3"),(item,route))
        with self.assertRaisesRegex(ValueError,"unavailable"):
            published_route([item],"another-photo","climb-C3")
        item["publication"]["routes"].append({**route,"climbId":"climb-C4"})
        with self.assertRaisesRegex(ValueError,"displayed number"):
            published_route([item],"clean","climb-C3")


    def test_named_map_captions_use_the_boulder_glyphs_and_printed_scale(self):
        metres_per_degree=111320*math.cos(math.radians(40))
        anchors=[dict(pixel=[110,130],lat=40,lon=-9,rock="A"),
                 dict(pixel=[140,130],lat=40,lon=-9+10/metres_per_degree,rock="B")]
        marks=[("A",.9,[100,100]),("B",.9,[150,100]),("C",.9,[200,100])]
        legend=dict(barFromTo=[[0,0],[50,0]],metres=10,northAngleDegrees=270)
        result=positions(anchors,marks,{"A","B","C"},legend)
        self.assertAlmostEqual((result["C"]["longitude"]+9)*metres_per_degree,20,places=2)
        self.assertAlmostEqual(result["C"]["latitude"],40,places=6)

    def test_shared_context_refusals_recompile_together_and_one_collision_retries_alone(self):
        import foreground_boulder_guide as guide
        import foreground_delivery
        ids={"one","two","held"}
        def refusal(climb,previous):
            return dict(climbId=climb,id=previous,code="climb_owner_changed")
        first=dict(pending=3,posts=3,receipts=[],refusals=[refusal(i,"old-"+i) for i in ids],reassemble=list(ids))
        batch=dict(pending=2,posts=2,receipts=[dict(id="ok-one",climbId="one")],
                   refusals=[refusal("two","second-two")],reassemble=["two"])
        last=dict(pending=1,posts=1,receipts=[dict(id="ok-two",climbId="two")],refusals=[],reassemble=[])
        def assemble(*args,only_climbs,reader_basis=None):
            return {},[dict(climbId=i,assemblyId="assembly-"+i,errors=["unverified"] if i=="held" else []) for i in only_climbs]
        with patch.object(guide.climb_assembly,"snapshot",return_value={"imports":[]}), \
                patch.object(guide,"assemble",side_effect=assemble) as compiled, \
                patch.object(guide,"deliver",side_effect=[first,batch,last]) as sent, \
                patch.object(foreground_delivery,"deliver",sent):
            result=guide.deliver_ready("source","version",[],{"sharedRouteChecks":{"policy":POLICY}},[],{},assemblies=[])
        self.assertEqual([c.kwargs["only_climbs"] for c in compiled.call_args_list],[ids,{"two"}])
        self.assertEqual([set(c.kwargs["climb_ids"]) for c in sent.call_args_list[1:]], [{"one","two"},{"two"}])
        self.assertEqual(result["refusals"],[{"climbId":"held","code":"unverified"}])
        self.assertEqual([v["climbId"] for v in result["receipts"]],["one","two"])

    def test_number_uses_the_lower_section_of_a_traverse(self):
        annotation={"width":100,"height":100}
        hand=[(70,72),(30,86),(10,40)]
        start,bottom=published_anchor_errors({"start":[30,86]},(0,0,1,1),(100,100),hand,annotation)
        self.assertGreater(start,35)
        self.assertLess(bottom,1)
        _,truncated=published_anchor_errors({"start":[41,65]},(0,0,1,1),(100,100),hand,annotation)
        self.assertGreater(truncated,20)

    def test_new_owner_acceptance_runs_follow_up_checks_and_rebuilds_stale_siblings(self):
        import foreground_boulder_guide as guide
        from unittest.mock import Mock
        def hold(climb, *errors):
            return dict(climbId=climb,errors=list(errors))
        def received(*climbs,refusals=()):
            return dict(pending=len(climbs)+len(refusals),posts=len(climbs),rebuilt=[],refusals=list(refusals),
                        receipts=[dict(climbId=climb,id="receipt-"+climb) for climb in climbs])

        owner={"imports":[dict(id="parent")]}
        holds=[hold("parent"),hold("stale"),hold("child","variant_identity_pending")]
        prepare=Mock(return_value=({},[hold("child"),hold("stale")]))
        first=received("parent",refusals=[dict(climbId="stale",code="climb_owner_changed")])
        with patch.object(guide.climb_assembly,"snapshot",return_value=owner), \
                patch.object(guide,"deliver_ready",side_effect=[first,received("child","stale")]) as sent:
            result=guide.deliver_source("source","version",[],{},[],{},holds,None,prepare)
        prepare.assert_called_once_with(owner,only_climbs={"child","stale"})
        self.assertEqual(sent.call_args_list[-1].kwargs["selection"],{"child","stale"})
        self.assertEqual([r["climbId"] for r in result["receipts"]],["parent","child","stale"])
        self.assertFalse(result["refusals"])
        self.assertTrue(all(not h["errors"] for h in holds))


if __name__=="__main__":
    unittest.main()
