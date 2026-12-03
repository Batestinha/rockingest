import unittest
from unittest.mock import patch

import numpy as np

from website_embedded_legend import bind_keys, photo_footer, printed_grade, split_print
from website_pitch_variants import sequence
from website_scan_traces import pigment_path


class EmbeddedPhotoKeyTests(unittest.TestCase):
    def test_paper_without_a_textured_photograph_is_not_a_photo_key(self):
        im=np.full((640,480,3),255,np.uint8)
        im[540:600:12,60:180]=0
        self.assertIsNone(photo_footer(im))

    def test_printed_unknown_ends_before_handwriting(self):
        self.assertEqual(split_print("9 - Cuba Livre - ? pencil"),("9","Cuba Livre","? pencil"))
        self.assertEqual(printed_grade("? pencil"),"?")
        self.assertIsNone(printed_grade("1º 6a / 3º A2"))
        self.assertIsNone(printed_grade("1º IV+ / 2º illegible"))
        self.assertEqual(printed_grade("1° V / 2º 6b / 3º 7b/A1"),"1º V / 2º 6b / 3º 7b/A1")
        self.assertEqual(split_print("8 - Imaginária anormal 6c/7a"),("8","Imaginária anormal","6c/7a"))

    def test_only_unique_names_at_the_same_place_bind_the_local_number(self):
        photo={"index":6,"slug":"old-scan","title":"Croqui antigo Espinhaço","assetUrl":"https://guide/scan"}
        docs=[{"language":lang,"url":"https://guide/"+lang,"blocks":[dict(key="photo",galleryItem=photo,sourceUrl="https://guide/"+lang)]}
              for lang in ("pt","en")]
        table=[{"citation":{"sourceUrl":doc["url"]}} for doc in docs]
        def entry(n,name):
            return dict(place="Espinhaço",label=n,name=name,table=table,legends=[])
        es=[entry("15","Cuba livre"),entry("15.a","Cuba livre (variante)"),entry("3","Kamikaze")]
        plate=dict(gallery=photo,reading=dict(reading="no_numbered_text_legend",originalSha256="a"*64))
        rows=[dict(label=k,name=v,grade="?",box=[.1,.8,.3,.9],transcriptions=[v],sourceOriginalSha256="a"*64)
              for k,v in (("9","Cuba Livre"),("10","Kamikase"))]
        with patch("website_embedded_legend.read_key",return_value={"rows":rows}),patch(
                  "website_scan_traces.read_scan",return_value={"embeddedKey":{"rows":rows}}):
            holds=bind_keys(docs,es,{7:plate},lambda slot: np.empty((1,1,3)))
        self.assertEqual([r["label"] for r in es[0]["legends"]],["9","9"])
        self.assertEqual({r["citation"]["sourceOriginalSha256"] for r in es[0]["legends"]},{"a"*64})
        self.assertFalse(es[1]["legends"] or es[2]["legends"])
        self.assertEqual([v["label"] for v in holds],["10"])

    def test_another_original_in_the_second_language_cannot_bind(self):
        g=dict(index=0,slug="s",assetUrl="one",title="Croqui Wall")
        docs=[dict(language=lang,url=lang,blocks=[dict(key="a",sourceUrl=lang,galleryItem={**g,"assetUrl":url})])
              for lang,url in (("pt","one"),("en","two"))]
        with patch("website_embedded_legend.read_key") as read:
            self.assertEqual(bind_keys(docs,[dict(place="Wall")],{1:dict(gallery=g,
                reading={"reading":"no_numbered_text_legend"})},lambda slot:None),[])
            read.assert_not_called()

    def test_sparse_path_cannot_bridge_missing_pigment(self):
        ok=np.zeros((14,12),bool)
        ok[2:12,4]=True
        costs=np.ones(ok.shape)
        path=pigment_path(costs,ok,(11,4),(2,4))
        np.testing.assert_array_equal(path,[[4,y] for y in range(11,1,-1)])
        ok[7,:]=False
        self.assertIsNone(pigment_path(costs,ok,(11,4),(2,4)))

    def test_optional_pitch_wording_and_variant_sequence_remain_separate(self):
        src="V+; 6b (option a) or 6a A1 (6b+)(option b); III"
        main,options,alternate=sequence(src)
        self.assertEqual(main[1],"6b (option a) or 6a A1 (6b+)(option b)")
        self.assertEqual(options[1],[dict(label="a",grade="6b"),dict(label="b",grade="6a A1 (6b+)")])
        self.assertFalse(alternate)
        main,options,alternate=sequence("6a+, 6b/A1(7a), V+, V, varintr L3 e L4: 6a/A1 (6c), III")
        self.assertEqual((len(main),options,alternate),(4,{},["6a/A1 (6c), III"]))
        self.assertIsNone(sequence("V+, wing it, III"))

    def test_native_crops_retain_exact_pixels_and_clip_at_the_image_edge(self):
        import hashlib,io
        from PIL import Image
        from website_scan_traces import native_crops
        im=np.arange(360,dtype=np.uint8).reshape((10,12,3))
        blobs={}
        def save(data):
            sha=hashlib.sha256(data).hexdigest();blobs[sha]=data;return sha
        cropped,=native_crops(im,"a"*64,[("key",[-.2,.3,.5,1.2])],save)
        self.assertEqual(cropped["sourcePixelBox"],[0,3,6,10])
        self.assertEqual(cropped["sourceOriginalSha256"],"a"*64)
        np.testing.assert_array_equal(np.array(Image.open(io.BytesIO(blobs[cropped["sha256"]]))),im[3:10,0:6])

    def test_itinerary_requires_separated_repeated_numerals_and_all_documented_stations(self):
        from website_arrow_stations import local_itinerary
        nodes=[(5,14,2),(5,13,2),(5,4,2)]
        for labels in ([0,2],[0,1,2]):
            with patch("website_arrow_stations.segment_options") as search:
                self.assertIsNone(local_itinerary((nodes,{"1":labels}),{},"1","green",[],3,np.array([20,20])))
                search.assert_not_called()

    def test_pigment_reference_changes_only_the_three_modern_mancha_branca_views(self):
        from verify_website_receipt_recovery import controls
        from verify_website_embedded_legend import PIGMENT
        _,old=controls("embedded-legend");_,current=controls("embedded-pigment")
        by_key=lambda rows:{(v["number"],v["slot"]):v for v in rows if v["place"]=="Espinhaço"}
        preserved=[v for v in current if v["place"]=="Moedinhas"]
        self.assertEqual({(v["number"],v["slot"]) for v in preserved},{("9",10),("9",11)})
        a,b=by_key(old),by_key(current)
        self.assertEqual(a.keys(),b.keys())
        self.assertEqual({k for k in a if a[k]!=b[k]},{("8",6),("8",7),("8",8)})
        for k in a:
            if a[k]!=b[k]:
                self.assertEqual(b[k]["comparisonReference"],PIGMENT)
                self.assertEqual(b[k]["originalSha256"],a[k]["originalSha256"])
                self.assertEqual(b[k]["extent"],"full")
