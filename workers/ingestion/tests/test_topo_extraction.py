import json
import math
import unittest
from PIL import Image, ImageDraw
from climbing_ingest_worker.topo_extraction import detect_topo, match_topo_labels, simplify_path
from climbing_ingest_worker.evidence import validate_paths


class TopoExtractionTest(unittest.TestCase):
    def image(self, colour):
        image = Image.new("RGB", (400, 400), "white")
        ImageDraw.Draw(image).line([(100, 350), (130, 220), (120, 100), (170, 50)], fill=colour, width=4)
        return image

    def test_color_and_monochrome_strokes_remain_unresolved(self):
        for colour in ("red", "black", "blue"):
            with self.subTest(colour=colour):
                result = detect_topo(self.image(colour), asset_sha256="a" * 64)
                self.assertGreaterEqual(len(result["features"]), 1)
                self.assertTrue(all(f["disposition"] == "unresolved" for f in result["features"]))
                self.assertTrue(all(not f.get("target") for f in result["features"]))

    def test_map_role_and_excluded_table_do_not_become_topo_routes(self):
        self.assertEqual(detect_topo(self.image("black"), asset_sha256="a" * 64, source_role="access_map")["features"], [])
        result = detect_topo(self.image("red"), asset_sha256="a" * 64, excluded_boxes=[{"x": 0, "y": 0, "width": 1, "height": 1}])
        self.assertEqual(result["features"], [])

    def test_geometry_serialization_round_trips_within_two_pixels(self):
        source = [[x, 30 + math.sin(x / 8) * 3] for x in range(10, 200)]
        simplified = simplify_path(source)
        encoded = json.loads(json.dumps([[x / 400, y / 400] for x, y in simplified]))
        restored = [[x * 400, y * 400] for x, y in encoded]
        self.assertLess(max(math.dist(a, b) for a, b in zip(simplified, restored)), 1e-4)
        def distance(point, a, b):
            dx, dy = b[0] - a[0], b[1] - a[1]
            t = max(0, min(1, ((point[0] - a[0]) * dx + (point[1] - a[1]) * dy) / (dx * dx + dy * dy)))
            return math.dist(point, [a[0] + t * dx, a[1] + t * dy])
        self.assertLessEqual(max(min(distance(p, a, b) for a, b in zip(restored, restored[1:])) for p in source), 2)

    def test_geometry_bounds_fail_explicitly(self):
        for paths in ([[[0, 0], [1.1, 0]]], [[ [0, 0], [1, 1] ]] * 9, [[[0, 0]] * 513]):
            with self.assertRaises(ValueError):
                validate_paths(paths)

    def test_label_match_ignores_grade_and_rejects_competitors(self):
        features = [{"id": "f1", "displayLabel": "10"}]
        candidate = {"id": "c1", "sourceDocumentId": "doc", "entityType": "boulder_problem", "name": "New route", "grade": "V7", "sourceLocalIdentity": {"sourceLabel": "10", "hierarchy": ["Urso"], "hierarchyCertain": True}}
        result = match_topo_labels(features, [candidate], source_document_id="doc", hierarchy=["Urso"])
        self.assertEqual(result[0]["sourceCandidateId"], "c1")
        other = {**candidate, "id": "c2", "grade": "V8"}
        result = match_topo_labels(features, [candidate, other], source_document_id="doc", hierarchy=["Urso"])
        self.assertEqual(result[0]["status"], "needs_match_review")
        result = match_topo_labels(features, [candidate], source_document_id="doc", hierarchy=["Other"])
        self.assertEqual(result[0]["candidateIds"], [])

    def test_intersection_never_invents_catalog_target(self):
        image = self.image("red")
        ImageDraw.Draw(image).line([(30, 150), (300, 280)], fill="red", width=4)
        result = detect_topo(image, asset_sha256="a" * 64)
        self.assertTrue(result["features"])
        self.assertTrue(all(f["disposition"] == "unresolved" for f in result["features"]))

    def test_dashed_topo_keeps_one_source_line_without_route_identity(self):
        image=Image.new("RGB",(500,400),"white")
        draw=ImageDraw.Draw(image)
        for y in range(40,340,24):
            draw.line([(200,y),(200,y+12)],fill="red",width=3)
        result=detect_topo(image,asset_sha256="a"*64)
        self.assertEqual(len(result["features"]),1,result)
        feature=result["features"][0]
        self.assertEqual(result["strokeStyles"][feature["id"]]["style"],"dashed")
        self.assertEqual(feature["displayLabel"],"")
        self.assertEqual(feature["disposition"],"unresolved")
        self.assertEqual(len(feature["polylines"]),1)
        endpoints=[point[1]*400 for point in (feature["polylines"][0][0],feature["polylines"][0][-1])]
        self.assertAlmostEqual(min(endpoints),40,delta=2)
        self.assertAlmostEqual(max(endpoints),340,delta=2)

    def test_photo_texture_does_not_become_dark_topo_paths_and_colour_overlay_survives(self):
        import numpy as np
        from climbing_ingest_worker.topo_extraction import photographic_texture
        rng=np.random.default_rng(2906)
        texture=np.clip(rng.normal(135,47,(400,400)),0,255).astype(np.uint8)
        image=Image.fromarray(texture).convert("RGB")
        # Larger dark crack-like marks deliberately tempt connected-component
        # tracing; this synthetic development source contains no route overlay.
        draw=ImageDraw.Draw(image)
        for x in range(30,380,35):
            draw.line([(x,380),(x+10,210),(x-15,25)],fill="#222222",width=3)
        self.assertTrue(photographic_texture(image))
        negative=detect_topo(image,asset_sha256="a"*64)
        self.assertEqual(negative["features"],[])
        self.assertTrue(any(issue["code"]=="monochrome_photo_texture_requires_explicit_trace" for issue in negative["issues"]))
        draw.line([(200,370),(220,250),(180,130),(230,20)],fill="red",width=4)
        positive=detect_topo(image,asset_sha256="b"*64)
        self.assertEqual(len(positive["features"]),1)
        self.assertEqual(positive["features"][0]["disposition"],"unresolved")

    def test_monochrome_overlay_on_smooth_tonal_background_remains_supported(self):
        import numpy as np
        from climbing_ingest_worker.topo_extraction import photographic_texture
        background=np.tile(np.linspace(60,210,400,dtype=np.uint8),(400,1))
        image=Image.fromarray(background).convert("RGB")
        ImageDraw.Draw(image).line([(120,360),(180,40)],fill="black",width=4)
        self.assertFalse(photographic_texture(image))
        self.assertTrue(detect_topo(image,asset_sha256="a"*64)["features"])

    def test_narrow_photograph_rejects_short_texture_and_edge_strips_keeps_full_anchored_path(self):
        import numpy as np
        from climbing_ingest_worker.topo_extraction import photographic_texture
        rng=np.random.default_rng(91820)
        texture=np.clip(rng.normal(130,40,(60,12)),0,255).astype(np.uint8)
        image=Image.fromarray(texture).resize((120,600),Image.Resampling.BICUBIC).convert("RGB")
        draw=ImageDraw.Draw(image)
        for y in (120,230,350):
            draw.line([(75,y),(90,y+12),(80,y+25)],fill="#1673aa",width=2)
        draw.line([(5,594),(115,594)],fill="#1673aa",width=2)
        self.assertTrue(photographic_texture(image))
        negative=detect_topo(image,asset_sha256="5"*64)
        self.assertEqual(negative["features"],[])
        self.assertTrue(any(issue["code"]=="edge_parallel_photo_stroke_requires_explicit_trace" for issue in negative["issues"]))
        draw.ellipse((41,17,55,31),outline="yellow",width=2)
        draw.line([(48,31),(45,180),(60,300),(53,580)],fill="yellow",width=2)
        positive=detect_topo(image,asset_sha256="4"*64)
        self.assertEqual(len(positive["features"]),1,positive)
        self.assertEqual(positive["features"][0]["disposition"],"unresolved")
        points=[point for path in positive["features"][0]["polylines"] for point in path]
        self.assertLess(min(point[1] for point in points)*600,25)
        self.assertGreater(max(point[1] for point in points)*600,575)
        self.assertGreaterEqual(len(positive["features"][0]["polylines"]),2)
        self.assertTrue(any(issue["code"]=="branched_stroke_requires_explicit_review" for issue in positive["issues"]))

    def test_low_frequency_gray_photo_texture_requires_explicit_dark_trace(self):
        import numpy as np
        from climbing_ingest_worker.topo_extraction import photographic_texture
        rng=np.random.default_rng(81819)
        low=np.clip(rng.normal(125,30,(28,28)),35,210).astype(np.uint8)
        image=Image.fromarray(low).resize((440,440),Image.Resampling.BICUBIC).convert("RGB")
        ImageDraw.Draw(image).line([(70,410),(135,260),(110,40)],fill="#242424",width=3)
        self.assertTrue(photographic_texture(image))
        self.assertEqual(detect_topo(image,asset_sha256="9"*64)["features"],[])

    def test_continuous_hue_gradient_does_not_split_a_source_stroke(self):
        import cv2
        import numpy as np
        # Paint gradients straddle every old hard colour boundary. Nearby hue
        # samples belong to one continuous printed stroke, including red wrap.
        for hue in (0,12,27,38,85,130,170):
            with self.subTest(hue=hue):
                rgb=np.full((500,400,3),235,dtype=np.uint8)
                hsv=np.array([[(hue+offset)%180,210,200] for offset in range(-4,5)],dtype=np.uint8).reshape(1,9,3)
                palette=cv2.cvtColor(hsv,cv2.COLOR_HSV2RGB)[0]
                for y in range(35,465):
                    x=175+int(20*math.sin(y/90))
                    rgb[y,x-3:x+4]=palette[min(8,(y-35)*9//430)]
                result=detect_topo(Image.fromarray(rgb),asset_sha256="8"*64)
                self.assertEqual(len(result["features"]),1,result)
                paths=result["features"][0]["polylines"]
                self.assertEqual(len(paths),1,result)
                endpoints=[point[1]*500 for point in (paths[0][0],paths[0][-1])]
                self.assertAlmostEqual(min(endpoints),35,delta=5)
                self.assertAlmostEqual(max(endpoints),464,delta=5)

    def test_source_supported_spurs_and_tiny_holes_do_not_discard_main_path(self):
        image=Image.new("RGB",(700,800),"#b0b0b0")
        draw=ImageDraw.Draw(image)
        draw.line([(250,45),(250,750)],fill="#2277dd",width=16)
        # Raster antialiasing can leave a pinhole or one short lateral tooth.
        # Neither removes the printed vertical path through that row.
        for y in range(100,701,75):
            draw.rectangle((248,y-2,251,y+1),fill="#b0b0b0")
            draw.line([(250,y+20),(260,y+20)],fill="#2277dd",width=2)
        result=detect_topo(image,asset_sha256="7"*64)
        self.assertEqual(len(result["features"]),1,result)
        paths=result["features"][0]["polylines"]
        self.assertEqual(len(paths),1,result)
        endpoints=[point[1]*800 for point in (paths[0][0],paths[0][-1])]
        self.assertAlmostEqual(min(endpoints),45,delta=10)
        self.assertAlmostEqual(max(endpoints),750,delta=10)

    def test_real_source_loop_keeps_its_alternate_branches(self):
        image=Image.new("RGB",(400,400),"white")
        draw=ImageDraw.Draw(image)
        draw.line([(200,30),(200,140)],fill="red",width=4)
        draw.ellipse((145,140,255,250),outline="red",width=4)
        draw.line([(200,250),(200,370)],fill="red",width=4)
        result=detect_topo(image,asset_sha256="6"*64)
        self.assertEqual(len(result["features"]),1,result)
        self.assertGreaterEqual(len(result["features"][0]["polylines"]),3)
        self.assertTrue(any(isinstance(issue,dict) and issue["code"]=="branched_stroke_requires_explicit_review" for issue in result["issues"]))

    def test_curved_dashes_group_on_colour_texture_and_small_flecks_stay_out(self):
        import numpy as np
        rng=np.random.default_rng(4321)
        background=np.clip(rng.normal((125,135,145),35,(440,500,3)),0,255).astype(np.uint8)
        image=Image.fromarray(background)
        draw=ImageDraw.Draw(image)
        for x in range(30,450,45):
            for y in range(40,400,43):
                draw.line([(x,y),(x+8,y+5),(x+4,y+10)],fill="#9aaa15",width=2)
        for y in range(30,390,25):
            x=220+int(35*math.sin(y/180))
            draw.line([(x,y),(x+1,y+13)],fill="#ffc000",width=4)
        result=detect_topo(image,asset_sha256="d"*64)
        self.assertEqual(len(result["features"]),1,result)
        feature=result["features"][0]
        self.assertEqual(result["strokeStyles"][feature["id"]]["style"],"dashed")
        self.assertGreater(sum(math.dist(a,b) for a,b in zip(feature["polylines"][0],feature["polylines"][0][1:])),.6)

    def test_coloured_source_text_and_symbols_are_excluded_using_layout_evidence(self):
        from PIL import ImageFont
        image=self.image("red")
        draw=ImageDraw.Draw(image)
        draw.text((220,40),"P 11",fill="blue",font=ImageFont.truetype("DejaVuSans.ttf",48))
        draw.polygon([(250,170),(320,170),(285,220)],fill="orange")
        exclusions=[{"x":.53,"y":.07,"width":.43,"height":.19},{"x":.60,"y":.40,"width":.25,"height":.20}]
        result=detect_topo(image,asset_sha256="e"*64,excluded_boxes=exclusions)
        self.assertEqual(len(result["features"]),1,result)
        self.assertEqual(result["features"][0]["displayLabel"],"")

    def test_uniform_paint_separates_from_same_hue_textured_background_without_changing_stroke_gates(self):
        import cv2
        import numpy as np
        from climbing_ingest_worker.topo_extraction import photographic_texture
        rng=np.random.default_rng(982134)
        for hue in (10,30,70,115):
            with self.subTest(hue=hue):
                hsv=np.zeros((480,640,3),dtype=np.uint8)
                hsv[:,:,0]=hue
                hsv[:,:,1]=np.clip(rng.normal(128,5,(480,640)),112,145).astype(np.uint8)
                tonal=np.clip(rng.normal(135,55,(80,100)),55,230).astype(np.uint8)
                hsv[:,:,2]=cv2.resize(tonal,(640,480),interpolation=cv2.INTER_CUBIC)
                hsv[:,:170,1]=0;hsv[:,340:,1]=0
                image=Image.fromarray(cv2.cvtColor(hsv,cv2.COLOR_HSV2RGB))
                self.assertTrue(photographic_texture(image))
                self.assertEqual(detect_topo(image,asset_sha256="a"*64)["features"],[])
                colour=tuple(map(int,cv2.cvtColor(np.array([[[hue,210,180]]],np.uint8),cv2.COLOR_HSV2RGB)[0,0]))
                draw=ImageDraw.Draw(image)
                draw.line([(230,40),(260,150),(210,290),(265,440)],fill=colour,width=5)
                result=detect_topo(image,asset_sha256="b"*64)
                self.assertEqual(len(result["features"]),1,result)
                self.assertEqual(len(result["features"][0]["polylines"]),1,result)
                self.assertTrue(any(issue["code"]=="separated_paint_requires_visual_review" for issue in result["issues"]))
                self.assertEqual(result["features"][0]["disposition"],"unresolved")
                points=result["features"][0]["polylines"][0]
                self.assertLess(min(point[1] for point in points)*480,45)
                self.assertGreater(max(point[1] for point in points)*480,435)

    def test_uniform_photo_paint_retains_real_forks_and_excludes_source_text(self):
        import cv2
        import numpy as np
        from PIL import ImageFont
        rng=np.random.default_rng(8395)
        hsv=np.zeros((480,640,3),dtype=np.uint8);hsv[:,:,0]=12;hsv[:,:,1]=125
        hsv[:,:,2]=np.clip(rng.normal(120,30,(480,640)),70,210).astype(np.uint8)
        image=Image.fromarray(cv2.cvtColor(hsv,cv2.COLOR_HSV2RGB));draw=ImageDraw.Draw(image)
        colour=tuple(map(int,cv2.cvtColor(np.array([[[12,210,180]]],np.uint8),cv2.COLOR_HSV2RGB)[0,0]))
        draw.text((430,30),"P 11",fill=colour,font=ImageFont.truetype("DejaVuSans.ttf",60))
        draw.ellipse((440,200,560,320),fill=colour)
        exclusions=[{"x":.65,"y":.03,"width":.32,"height":.17},{"x":.68,"y":.4,"width":.21,"height":.29}]
        self.assertEqual(detect_topo(image,asset_sha256="c"*64,excluded_boxes=exclusions)["features"],[])
        draw.line([(150,40),(250,250),(250,440)],fill=colour,width=5)
        draw.line([(350,40),(250,250)],fill=colour,width=5)
        result=detect_topo(image,asset_sha256="d"*64,excluded_boxes=exclusions)
        self.assertEqual(len(result["features"]),1,result)
        self.assertGreaterEqual(len(result["features"][0]["polylines"]),3,result)
        self.assertTrue(any(issue["code"]=="branched_stroke_requires_explicit_review" for issue in result["issues"]))

    def test_smooth_saturation_ripples_do_not_create_threshold_contour_paths(self):
        import cv2
        import numpy as np
        from climbing_ingest_worker.topo_extraction import photographic_texture
        ys,xs=np.indices((240,420))
        hsv=np.zeros((240,420,3),dtype=np.uint8);hsv[:,:,0]=88
        hsv[:,:,1]=(110+(xs+ys*3)%140).astype(np.uint8)
        hsv[:,:,2]=(150+55*np.sin(ys*.21)).astype(np.uint8)
        image=Image.fromarray(cv2.cvtColor(hsv,cv2.COLOR_HSV2RGB))
        self.assertTrue(photographic_texture(image))
        self.assertEqual(detect_topo(image,asset_sha256="f"*64)["features"],[])

    def test_distinct_nearby_paint_hue_keeps_continuous_stroke_with_changing_saturation(self):
        import cv2
        import numpy as np
        rng=np.random.default_rng(764832)
        for paint_hue,rock_hue in ((0,16),(45,61),(95,111),(176,12)):
            with self.subTest(paint_hue=paint_hue):
                hsv=np.zeros((480,640,3),np.uint8)
                hsv[:,:,0]=np.rint(rng.normal(rock_hue,3,(480,640))).astype(np.int16)%180
                hsv[:,:,1]=rng.integers(115,190,(480,640),dtype=np.uint8)
                hsv[:,:,2]=rng.integers(70,220,(480,640),dtype=np.uint8)
                background=Image.fromarray(cv2.cvtColor(hsv,cv2.COLOR_HSV2RGB))
                self.assertEqual(detect_topo(background,asset_sha256="a"*64)["features"],[])
                for y in range(30,451):
                    x=220+round(25*math.sin(y/75))
                    hsv[y,x-2:x+3]=[paint_hue,130+(y%100),230]
                result=detect_topo(Image.fromarray(cv2.cvtColor(hsv,cv2.COLOR_HSV2RGB)),asset_sha256="b"*64)
                self.assertEqual(len(result["features"]),1,result)
                self.assertEqual(len(result["features"][0]["polylines"]),1,result)
                points=result["features"][0]["polylines"][0]
                self.assertLessEqual(min(p[1]*480 for p in points),33)
                self.assertGreaterEqual(max(p[1]*480 for p in points),447)

    def test_narrow_paint_mode_excludes_adjacent_hue_halo_without_relaxing_thickness(self):
        import cv2
        import numpy as np
        rng=np.random.default_rng(58931)
        hsv=np.zeros((480,640,3),np.uint8)
        hsv[:,:,0]=16;hsv[:,:,1]=150
        hsv[:,:,2]=rng.integers(70,220,(480,640),dtype=np.uint8)
        cv2.line(hsv,(220,440),(250,50),(0,170,230),5)
        cv2.circle(hsv,(250,50),7,(8,170,230),-1)
        cv2.circle(hsv,(250,50),5,(0,170,230),-1)
        # Keep source-colour ink connected through the neighbouring-colour
        # halo; the detector must never invent a connection across a gap.
        cv2.line(hsv,(220,440),(250,50),(0,170,230),5)
        result=detect_topo(Image.fromarray(cv2.cvtColor(hsv,cv2.COLOR_HSV2RGB)),asset_sha256="d"*64)
        self.assertEqual(len(result["features"]),1,result)
        points=result["features"][0]["polylines"][0]
        self.assertLessEqual(min(p[1]*480 for p in points),54)
        self.assertGreaterEqual(max(p[1]*480 for p in points),437)


if __name__ == "__main__":
    unittest.main()
