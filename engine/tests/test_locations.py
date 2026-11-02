import io
import re
import unittest
import tempfile
from pathlib import Path

from PIL import Image

from rockingest_engine import blobs, capture, locations
from rockingest_engine.locations import locate


def pdf_fixture(rotation=0, photo=False):
    content = b'BT /F1 18 Tf 1 0 0 1 45 120 Tm (Moedinhas 7A+) Tj ET'
    if photo:
        content+=b' q 80 0 0 50 70 40 cm /Im1 Do Q'
    image_resource=' /XObject << /Im1 6 0 R >>' if photo else ''
    objects = [b'<< /Type /Catalog /Pages 2 0 R >>', b'<< /Type /Pages /Kids [3 0 R] /Count 1 >>',
               f'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 340 250] /CropBox [10 20 310 220] /Rotate {rotation} /Resources << /Font << /F1 4 0 R >>{image_resource} >> /Contents 5 0 R >>'.encode(),
               b'<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>',
               b'<< /Length '+str(len(content)).encode()+b' >>\nstream\n'+content+b'\nendstream']
    if photo:
        image=io.BytesIO();Image.new('RGB',(80,50),'red').save(image,format='JPEG');data=image.getvalue()
        objects.append(f'<< /Type /XObject /Subtype /Image /Width 80 /Height 50 /ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /DCTDecode /Length {len(data)} >>\nstream\n'.encode()+data+b'\nendstream')
    result = b'%PDF-1.7\n'; offsets = [0]
    for number, obj in enumerate(objects, 1):
        offsets.append(len(result)); result += f'{number} 0 obj\n'.encode()+obj+b'\nendobj\n'
    xref = len(result)
    result += f'xref\n0 {len(objects)+1}\n0000000000 65535 f \n'.encode()+b''.join(f'{n:010d} 00000 n \n'.encode() for n in offsets[1:])
    return result+f'trailer\n<< /Root 1 0 R /Size {len(objects)+1} >>\nstartxref\n{xref}\n%%EOF'.encode()


class LocationTests(unittest.TestCase):
    def test_repeated_grades_and_stars_are_scoped_to_their_printed_entry(self):
        import copy
        import re
        from rockingest_engine.interpretation_locations import focus_citation
        text='Alpha 7b **\nBeta V+ *\nGamma V *\nViva 7b ***'
        spans=[]
        for match in re.finditer(r'\S+',text):
            row=text[:match.start()].count('\n')
            spans.append(dict(start=match.start(),end=match.end(),rotation=0,textHeight=12,
                box=dict(x=.1+(match.start()-text.rfind('\n',0,match.start())-1)*.01,
                         y=.1+row*.15,width=len(match.group())*.01,height=.02)))
        page=dict(id='page',number=7,image_blob='a'*64,width=1000,height=1000,
                  geometry=locations.geometry([{'text':text,'spans':spans}],'a'*64))
        cite=dict(pageId='page',sourceText='7b',locator=dict(anchorId='text',sourceSha256='b'*64))
        context={'anchors':{'text':dict(id='text',kind='text',pageId='page',sourceSha256='b'*64,text=text),
            'image':dict(id='image',kind='image',pageId='page',imageSha256='a'*64)},
            'feature':dict(anchorId='image',geometry=dict(type='box',points=[dict(x=.09,y=.08),dict(x=.3,y=.13)]))}
        before=copy.deepcopy((cite,context))
        focused=locations.locate(focus_citation(cite,context),page)
        self.assertEqual(len(focused['boxes']),1)
        self.assertLess(focused['boxes'][0]['y']+focused['boxes'][0]['height'],.15)
        self.assertEqual((cite,context),before,'Display locations cannot rewrite approved source evidence')
        for token,ys in [('V',[.4]),('*',[.25,.4]),('7b',[.1,.55])]:
            actual=locations.locate({**cite,'sourceText':token},page)
            self.assertEqual(len(actual['boxes']),len(ys),(token,actual))
            for bound,y in zip(actual['boxes'],ys):
                self.assertLess(bound['y'],y)
                self.assertGreater(bound['y']+bound['height'],y+.02)
        # A paragraph anchor disambiguates the same grade without image boxes.
        paragraph=copy.deepcopy(context);paragraph['feature']=None
        paragraph['anchors']['text']['text']='Viva 7b ***'
        actual=locations.locate(focus_citation(cite,paragraph),page)
        self.assertEqual(len(actual['boxes']),1)
        self.assertGreater(actual['boxes'][0]['y'],.5)
        paragraph['anchors']['text']['text']='Absent 7b paragraph'
        self.assertEqual(locations.locate(focus_citation(cite,paragraph),page)['boxes'],[])
        mismatched={**page,'image_blob':'c'*64}
        self.assertEqual(locations.locate(focus_citation(cite,context),mismatched)['boxes'],[])
        # Original-image coordinates cannot be applied to a repaginated page.
        projected={**cite,'pageId':'other','locator':{**cite['locator'],'originalCitation':cite}}
        self.assertNotIn('region',focus_citation(projected,context)['locator'])

    def test_photo_regions_follow_actual_pdf_pixels_through_crops_and_rotations(self):
        for rotation in (0,90,180,270):
            with self.subTest(rotation=rotation):
                page=capture.render_page(blobs.put(pdf_fixture(rotation,photo=True)),'application/pdf',1)
                self.assertEqual(len(page['geometry']['imageRegions']),1)
                region=page['geometry']['imageRegions'][0]
                with Image.open(blobs.path(page['image_blob'])) as image:
                    x=(region['x']+region['width']/2)*image.width;y=(region['y']+region['height']/2)*image.height
                    red,green,blue=image.convert('RGB').getpixel((int(x),int(y)))
                    self.assertGreater(red,200);self.assertLess(green,30);self.assertLess(blue,30)

    def test_provider_detail_uses_only_the_requested_source_region(self):
        from rockingest_engine.provider import evidence_images
        original=Image.new('RGB',(800,600),'white')
        original.paste('red',(0,0,400,300)); original.paste('blue',(400,300,800,600))
        data=io.BytesIO();original.save(data,format='PNG');sha=blobs.put(data.getvalue())
        with tempfile.TemporaryDirectory() as root:
            full,detail=evidence_images(Path(root),sha,dict(x=.5,y=.5,width=.5,height=.5))
            self.assertEqual(full.read_bytes(),data.getvalue())
            with Image.open(detail) as image:
                self.assertEqual(image.size,(1600,1200))
                self.assertEqual(image.getpixel((800,600)),(0,0,255))
            self.assertEqual(evidence_images(Path(root),sha),(full,))

    def test_website_detail_reads_original_pixels_and_preserves_review_coordinates(self):
        from rockingest_engine.provider import evidence_images
        from rockingest_engine.web_images import detail_reference, detail_context_region
        from rockingest_engine.semantics import visual_arguments
        original=Image.new('RGB',(4800,2400),'red')
        original.paste('blue',(2400,1200,4800,2400))
        data=io.BytesIO();original.save(data,format='PNG');source=blobs.put(data.getvalue())
        # Detail lost from a downscaled page cannot be recovered by enlargement.
        preview=io.BytesIO();Image.new('RGB',(1200,1700),'gray').save(preview,format='PNG')
        sha=blobs.put(preview.getvalue())
        placement=dict(x=.1,y=.2,width=.8,height=.4)
        page={'image_blob':sha,'web_evidence':{'assets':[{'url':'https://example.org/map.png','blob':source}],
            'imageRegions':[{'url':'https://example.org/map.png','boundingBox':placement}]}}
        region=dict(x=.5,y=.4,width=.4,height=.2)
        reference=detail_reference(page,region)
        self.assertEqual(reference['blob'],source)
        self.assertEqual(reference['pageRegion'],region)
        args=visual_arguments({'input':{'visualDetail':True,'visualBounds':region}},page)
        padded=detail_context_region(page,region)
        self.assertEqual(detail_reference(page,padded),args['image_detail'])
        self.assertEqual(args['image_region'],padded)
        self.assertAlmostEqual(padded['x']+padded['width'],placement['x']+placement['width'])
        self.assertAlmostEqual(padded['y']+padded['height'],placement['y']+placement['height'])
        for key,expected in dict(x=.5,y=.5,width=.5,height=.5).items():
            self.assertAlmostEqual(reference['sourceRegion'][key],expected)
        with tempfile.TemporaryDirectory() as root:
            full,detail=evidence_images(Path(root),sha,region,reference)
            self.assertEqual(full.read_bytes(),preview.getvalue())
            with Image.open(detail) as image:
                self.assertEqual(image.size,(2400,1200))
                self.assertEqual(image.getpixel((1200,600)),(0,0,255))
        self.assertIsNone(detail_reference(page,dict(x=.05,y=.2,width=.9,height=.5)))
        self.assertIsNone(detail_reference({'web_evidence':{'assets':[],'imageRegions':page['web_evidence']['imageRegions']}},region))

    def test_detail_margin_retains_pixels_across_work_boundary_without_moving_scope(self):
        from rockingest_engine.provider import evidence_images
        from rockingest_engine.semantics import visual_arguments, scope_visual_candidate
        original=Image.new('RGB',(1000,1000),'white')
        # A label centred inside the left tile crosses its right boundary.
        original.paste('red',(480,400,510,430))
        raw=io.BytesIO();original.save(raw,format='PNG');sha=blobs.put(raw.getvalue())
        bounds=dict(x=0,y=0,width=.5,height=1)
        page={'image_blob':sha}
        args=visual_arguments({'input':{'visualDetail':True,'visualBounds':bounds}},page)
        self.assertEqual(bounds,dict(x=0,y=0,width=.5,height=1))
        self.assertGreater(args['image_region']['width'],.51)
        self.assertEqual(args['image_region']['x'],0)
        self.assertEqual(args['image_region']['height'],1)
        with tempfile.TemporaryDirectory() as root:
            _,detail=evidence_images(Path(root),sha,args['image_region'])
            with Image.open(detail) as image:
                scale=image.width/(args['image_region']['width']*1000)
                self.assertEqual(image.getpixel((round(507*scale),round(415*scale))),(255,0,0))
        attribute=dict(field='topo_line',sourceField='',value='1',pageNumber=1,
                       quote='1',uncertain=False,note='')
        candidate={'entities':[{'ref':'route','kind':'route','name':'Climb','label':'1',
            'parentRef':None,'citation':{'pageNumber':1,'quote':'Climb 1'},'facts':[
            {**attribute,'region':dict(x=.48,y=.4,width=.03,height=.03)},
            {**attribute,'region':dict(x=.55,y=.4,width=.03,height=.03)}]}]}
        scoped,removed=scope_visual_candidate(candidate,1,bounds)
        self.assertEqual(removed,1,'Margin features remain owned by sibling work')
        self.assertEqual(scoped['entities'][0]['facts'],candidate['entities'][0]['facts'][:1])

    def test_original_image_detail_obeys_the_orientation_used_by_the_browser(self):
        from rockingest_engine.provider import evidence_images
        original=Image.new('RGB',(200,100),'red');original.paste('blue',(100,0,200,100))
        exif=Image.Exif();exif[274]=6
        data=io.BytesIO();original.save(data,format='JPEG',exif=exif);source=blobs.put(data.getvalue())
        page=io.BytesIO();Image.new('RGB',(600,800),'white').save(page,format='PNG');sha=blobs.put(page.getvalue())
        region=dict(x=0,y=.5,width=1,height=.5)
        with tempfile.TemporaryDirectory() as root:
            _,detail=evidence_images(Path(root),sha,region,{'blob':source,'sourceRegion':region})
            with Image.open(detail) as image:
                self.assertEqual(image.size,(400,400))
                red,green,blue=image.getpixel((200,200))
                self.assertLess(red,10);self.assertLess(green,10);self.assertGreater(blue,245)

    def test_verified_map_region_is_not_replaced_by_an_unrelated_matching_letter(self):
        page={'id':'map','number':2,'image_blob':'a'*64,'width':840,'height':1191,'geometry':None}
        cite={'sourceText':'P','locator':{'evidenceKind':'visual','imageSha256':'a'*64,
                                        'region':dict(x=.46,y=.20,width=.06,height=.055)}}
        actual=locations.locate(cite,page)
        self.assertEqual(len(actual['boxes']),1)
        self.assertLess(actual['boxes'][0]['x'],.46)
        self.assertGreater(actual['boxes'][0]['width'],.06)
        self.assertEqual(locations.locate(cite,{**page,'image_blob':'b'*64})['boxes'],[])

    def assert_ink_under_boxes(self, page, located):
        self.assertEqual(len(located['boxes']), 1)
        with Image.open(blobs.path(page['image_blob'])) as image:
            for bounds in located['boxes']:
                x, y, w, h = [bounds[k] for k in ('x','y','width','height')]
                self.assertTrue(0 <= x < x+w <= 1 and 0 <= y < y+h <= 1)
                crop = image.crop((int(x*image.width), int(y*image.height), int((x+w)*image.width)+1, int((y+h)*image.height)+1)).convert('L')
                self.assertGreater(sum(value < 100 for value in crop.getdata())/(crop.width*crop.height), .08)

    def locate(self, page, quote='Moedinhas 7A+'):
        return locations.locate({'sourceText': quote}, dict(id='page',number=1,**page))

    def test_native_crop_and_all_page_rotations_align_with_actual_pixels(self):
        for rotation in (0,90,180,270):
            with self.subTest(rotation=rotation):
                blob = blobs.put(pdf_fixture(rotation))
                page = capture.render_page(blob, 'application/pdf', 1)
                self.assert_ink_under_boxes(page, self.locate(page))
                self.assertEqual(page['geometry']['presentation']['rotation'], (-rotation)%360)

    def test_scanned_image_ocr_has_real_word_coordinates(self):
        pdf = capture.render_page(blobs.put(pdf_fixture()), 'application/pdf', 1)
        page = capture.render_page(pdf['image_blob'], 'image/png', 1)
        self.assert_ink_under_boxes(page, self.locate(page))

    def test_mismatched_image_and_unmatched_quotes_never_invent_locations(self):
        page = capture.render_page(blobs.put(pdf_fixture()), 'application/pdf', 1)
        self.assertEqual(self.locate(page, 'Moedinhas 9C')['boxes'], [])
        self.assertEqual(self.locate({**page, 'image_blob': '0'*64})['boxes'], [])

    def test_whitespace_matches_across_lines_and_reports_repeated_occurrences(self):
        layer = {'text': 'Moedinhas\r\n7A+\nMoedinhas 7A+', 'spans': [
            {'start': 0, 'end': 9, 'box': {'x': .1, 'y': .1, 'width': .1, 'height': .02}, 'rotation': 0, 'textHeight': 12},
            {'start': 11, 'end': 14, 'box': {'x': .1, 'y': .2, 'width': .1, 'height': .02}, 'rotation': 0, 'textHeight': 12},
            {'start': 15, 'end': 28, 'box': {'x': .1, 'y': .4, 'width': .1, 'height': .02}, 'rotation': 0, 'textHeight': 12}]}
        self.assertEqual(len(self.locate({'image_blob':'a'*64,'geometry':locations.geometry([layer],'a'*64)})['boxes']), 3)

    def test_line_outline_has_clearance_around_every_glyph_at_all_rotations(self):
        for rotation in (0, 90, 180, 270):
            page = capture.render_page(blobs.put(pdf_fixture(rotation)), 'application/pdf', 1)
            located = self.locate(page)['boxes']
            self.assertEqual(len(located), 1)
            outline = located[0]
            for span in page['geometry']['layers'][0]['spans']:
                ink = span['box']
                self.assertLess(outline['x'], ink['x'])
                self.assertLess(outline['y'], ink['y'])
                self.assertGreater(outline['x']+outline['width'], ink['x']+ink['width'])
                self.assertGreater(outline['y']+outline['height'], ink['y']+ink['height'])

    def test_columns_and_separate_lines_do_not_merge(self):
        spans = [dict(box=dict(x=x,y=y,width=.1,height=.02),rotation=0,textHeight=20)
                 for x,y in ((.1,.1),(.5,.1),(.1,.15))]
        boxes = locations.line_boxes(spans, 1000, 1000)
        self.assertEqual(len(boxes), 3)

    def test_adjacent_padded_lines_share_one_outline_instead_of_crossing_neighbouring_text(self):
        spans = [dict(box=dict(x=.5,y=y,width=w,height=.012),rotation=0,textHeight=16)
                 for y,w in ((.2,.3),(.216,.28),(.232,.1))]
        boxes = locations.line_boxes(spans,1000,1000)
        self.assertEqual(len(boxes),1)
        self.assertLess(boxes[0]['y'],.2)
        self.assertGreater(boxes[0]['y']+boxes[0]['height'],.244)

    def test_repeated_grade_is_located_inside_its_own_entry(self):
        text = 'Other 7A+\nMoedinhas 7A+'
        spans = [dict(start=6,end=9,box=dict(x=.2,y=.1,width=.1,height=.02),rotation=0,textHeight=12),
                 dict(start=19,end=22,box=dict(x=.2,y=.3,width=.1,height=.02),rotation=0,textHeight=12)]
        page = dict(id='page',number=1,image_blob='a'*64,geometry=locations.geometry([dict(text=text,spans=spans)],'a'*64))
        citation = dict(sourceText='7A+',locator={'contextCitations':[dict(pageId='page',sourceText='Moedinhas 7A+')]})
        boxes = locations.locate(citation,page)['boxes']
        self.assertEqual(len(boxes),1)
        self.assertGreater(boxes[0]['y'],.2)

    def test_classic_link_focuses_its_printed_entry_without_rewriting_the_citation(self):
        import copy
        text = 'ACCESS: road\nCLASSICS: Moedinhas 7A+, Other 6b\nHAZARD: tides'
        start = text.index('Moedinhas')
        spans = [dict(start=0,end=start,box=dict(x=.1,y=.1,width=.5,height=.02),rotation=0,textHeight=12),
                 dict(start=start,end=start+13,box=dict(x=.2,y=.3,width=.2,height=.02),rotation=0,textHeight=12),
                 dict(start=start+13,end=len(text),box=dict(x=.1,y=.5,width=.5,height=.02),rotation=0,textHeight=12)]
        page = dict(id='page',number=1,image_blob='a'*64,geometry=locations.geometry([dict(text=text,spans=spans)],'a'*64))
        citation = dict(pageId='page',sourceText=text,evidenceSha256='immutable',locator={})
        original = copy.deepcopy(citation)
        value = dict(subjectKey='climb',name='Moedinhas',summary='Moedinhas\n7A+')
        focused = locations.review_citation(citation,'climb_reference',value)
        boxes = locations.locate(focused,page)['boxes']
        self.assertEqual(len(boxes),1)
        self.assertGreater(boxes[0]['y'],.2)
        self.assertLess(boxes[0]['y']+boxes[0]['height'],.4)
        self.assertEqual(citation,original)
        self.assertEqual(focused['locator']['contextCitations'],[citation])
        for field,unmatched in [('description',value),('climb_reference',{'summary':'Moedinhas 8A'}),
                                ('climb_reference',{'summary':''}),('climb_reference',None)]:
            self.assertIs(locations.review_citation(citation,field,unmatched),citation)
        visual = {**citation,'locator':{'evidenceKind':'visual','region':dict(x=.1,y=.2,width=.3,height=.4)}}
        self.assertIs(locations.review_citation(visual,'climb_reference',value),visual)


def catalogue_row():
    """One rendered website catalogue row: headings left, values right."""
    block_text = '#: 2 | Name: Sakana | Quality: 2'
    cells = [('#', '2'), ('Name', 'Sakana'), ('Quality', '2')]
    text, spans = '', []
    for line, (heading, value) in enumerate(cells):
        for word, x in ((heading, .03), (value, .27)):
            start = len(text); text += word + ' '
            spans.append({'start': start, 'end': start + len(word), 'blockId': 'row',
                          'box': {'x': x, 'y': .1 + line * .02, 'width': .01 * len(word), 'height': .01}})
    page = {'id': 'page', 'number': 1, 'image_blob': 'a' * 64, 'width': 1000, 'height': 1000,
            'geometry': {'imageSha256': 'a' * 64, 'layers': [{'text': text, 'spans': spans}]},
            'web_evidence': {'sourceBlocks': [{'id': 'row', 'captureId': 'capture', 'sourceSha256': 'b' * 64,
                                               'text': block_text}]}}
    def citation(quote):
        return {'pageId': 'capture', 'sourceText': quote,
                'locator': {'sourceBlock': 'row', 'sourceSha256': 'b' * 64, 'sourcePart': f'span:0:{len(block_text)}'}}
    return page, citation, block_text


def entry_page(text):
    """One word per span, one printed line per row."""
    spans = []
    for match in re.finditer(r'\S+', text):
        row = text[:match.start()].count('\n')
        column = match.start() - text.rfind('\n', 0, match.start()) - 1
        spans.append({'start': match.start(), 'end': match.end(), 'rotation': 0, 'textHeight': 12,
                      'box': {'x': .05 + column * .01, 'y': .1 + row * .1, 'width': len(match.group()) * .01, 'height': .02}})
    return {'id': 'page', 'number': 17, 'image_blob': 'a' * 64, 'width': 1000, 'height': 1000,
            'geometry': locations.geometry([{'text': text, 'spans': spans}], 'a' * 64)}


class RepeatedValueHighlightTests(unittest.TestCase):
    def test_a_repeated_value_highlights_the_occurrence_beside_its_subject(self):
        page = entry_page("Boulder A’\n2. Anti-Pasta - V *\nBoulder B’\n1. Pulsar - 6b **\n2. Quasar - 6a+ *")
        citation = {'pageId': 'page', 'sourceText': '2', 'locator': {}}
        # Production 2026-10-31: Quasar's label "2" also lit up "2. Anti-Pasta".
        self.assertEqual(len(locate(citation, page, 'source_label')['boxes']), 2)
        own = locate(citation, page, 'source_label', 'Quasar')['boxes']
        self.assertEqual(len(own), 1)
        self.assertAlmostEqual(own[0]['y'], .5, delta=.02)
        self.assertEqual(len(locate(citation, page, 'source_label', 'Absent')['boxes']), 2,
                         'without the name on the page nothing is guessed')

    def test_a_value_inside_the_subjects_name_is_not_its_cell(self):
        page = entry_page('Projecto tritão (proj.)\nProj. (8?)')
        citation = {'pageId': 'page', 'sourceText': 'Proj.', 'locator': {}}
        boxes = locate(citation, page, 'status', 'Projecto tritão (proj.)')['boxes']
        self.assertEqual(len(boxes), 1)
        self.assertGreater(boxes[0]['y'], .15)
        both = entry_page('Boulder R\n1. ? - III *\nBoulder R\n3. ? - IV *')
        self.assertEqual(len(locate({**citation, 'sourceText': 'R'}, both, 'source_label', 'Boulder R')['boxes']), 2,
                         'a heading printed twice stays highlighted twice')


class VisualRegionTextTests(unittest.TestCase):
    def test_a_loose_region_shows_only_the_values_printed_words(self):
        page = entry_page('WALKING TIME 3 minutes from the parking\nCLASSIC PROBLEMS Muro dos Fetiches V,\nMind The Gap 6b+')
        loose = {'x': .1, 'y': .09, 'width': .6, 'height': .25}
        citation = {'pageId': 'page', 'sourceText': '3 minutes from the parking',
                    'locator': {'evidenceKind': 'visual', 'imageSha256': 'a' * 64, 'region': loose}}
        # Production 2026-10-31: the box also covered two lines of classic problems.
        boxes = locate(citation, page, 'access', value='3 minutes from the parking')['boxes']
        self.assertEqual(len(boxes), 1)
        self.assertLess(boxes[0]['y'] + boxes[0]['height'], .15)
        self.assertGreater(boxes[0]['x'], .15, 'the heading outside the value stays unmarked')
        self.assertGreater(locate(citation, page, 'description', value='A paraphrase')['boxes'][0]['height'], .2,
                           'a value not printed in the region keeps the whole region')
        elsewhere = {**citation, 'locator': {**citation['locator'], 'region': {'x': .1, 'y': .25, 'width': .6, 'height': .1}}}
        self.assertLess(locate(elsewhere, page, 'access', value='3 minutes from the parking')['boxes'][0]['y'], .15,
                        'words printed once on the page beat a region drawn in the wrong place')
        self.assertGreater(locate({**elsewhere, 'sourceText': 'Captured image'}, page, 'access', value='V')['boxes'][0]['y'], .2,
                           'one or two letters elsewhere never replace a region')
        label = {**elsewhere, 'sourceText': 'WALKING TIME'}
        self.assertLess(locate(label, page, 'access', value='A paraphrase')['boxes'][0]['y'], .15,
                        'a printed label outside its region shows the region is misplaced')
        inside = {**citation, 'sourceText': 'WALKING TIME',
                  'locator': {**citation['locator'], 'region': {**loose, 'x': .04, 'width': .7}}}
        self.assertGreater(locate(inside, page, 'access', value='A paraphrase')['boxes'][0]['height'], .2,
                           'a label inside its region does not stand in for the value')

    def test_only_a_region_standing_in_for_a_fact_is_marked_approximate(self):
        page = entry_page('WALKING TIME 3 minutes from the parking\nCLASSIC PROBLEMS Muro')
        citation = {'pageId': 'page', 'sourceText': 'Captured image',
                    'locator': {'evidenceKind': 'visual', 'imageSha256': 'a' * 64, 'region': {'x': .04, 'y': .09, 'width': .6, 'height': .25}}}
        self.assertTrue(locate(citation, page, 'hazard', value='A paraphrase')['approximate'])
        self.assertNotIn('approximate', locate(citation, page, 'access', value='3 minutes from the parking'))
        self.assertNotIn('approximate', locate(citation, page, 'topo_feature', value={'type': 'topo_feature'}))
        self.assertNotIn('approximate', locate({'sourceText': 'CLASSIC PROBLEMS'}, page))

    def test_a_printed_quote_is_never_replaced_by_a_feature_region(self):
        from rockingest_engine.interpretation_locations import focus_citation
        page = entry_page('LANDING Mostly good on the flat terraces\nDRYING TIME 2 days')
        context = {'anchors': {'text': {'id': 'text', 'kind': 'text', 'pageId': 'page', 'sourceSha256': 'b' * 64},
                               'image': {'id': 'image', 'kind': 'image', 'pageId': 'page', 'imageSha256': 'a' * 64}},
                   'feature': {'anchorId': 'image', 'geometry': {'type': 'box', 'points': [{'x': .1, 'y': .24}, {'x': .9, 'y': .34}]}}}
        citation = {'pageId': 'page', 'sourceText': 'Mostly good on the flat terraces',
                    'locator': {'anchorId': 'text', 'sourceSha256': 'b' * 64}}
        boxes = locate(focus_citation(citation, context), page, 'hazard', value='A paraphrase')['boxes']
        self.assertEqual(len(boxes), 1)
        self.assertLess(boxes[0]['y'] + boxes[0]['height'], .2)
        scattered = entry_page('Boulder P heading\nphoto\nphoto\nphoto\nphoto\nphoto\nphoto\nDRAFT footer')
        quote = focus_citation({**citation, 'sourceText': 'Boulder P heading\nphoto\nphoto\nphoto\nphoto\nphoto\nphoto\nDRAFT footer'}, context)
        self.assertAlmostEqual(locate(quote, scattered)['boxes'][0]['y'], .24, delta=.01,
                               msg='a quote scattered down the page is not a passage: the region stays')
        repeated = entry_page('Type Boulder\nSub Sector Boulder Cabo\nSpot Other')
        self.assertLess(locate(focus_citation({**citation, 'sourceText': 'Spot Other'}, context), repeated, 'source_type', 'Boulder Cabo', 'Boulder')['boxes'][0]['y'], .4)
        self.assertEqual(locations.sole_printing(repeated, 'Boulder'), [], 'repeated words are never chosen by proximity')
        self.assertEqual(locations.sole_printing(entry_page('1 # Name'), '1 #'), [], 'an entry number identifies nothing')
        heading = {**citation, 'sourceText': 'LANDING'}
        boxes = locate(heading, page, 'hazard', value='Mostly good on the flat terraces')['boxes']
        self.assertGreater(boxes[0]['x'], .1, 'a text fact shows its own printed words, not the heading citing them')


class CatalogueRowHighlightTests(unittest.TestCase):
    def test_a_value_repeated_in_its_row_highlights_the_fields_own_cell(self):
        page, citation, _ = catalogue_row()
        # Production 2026-10-24: "Quality: 2" also lit up the "#: 2" cell.
        everywhere = locate(citation('2'), page)
        self.assertEqual(len(everywhere['boxes']), 2)
        own = locate(citation('2'), page, 'quality')
        self.assertEqual(len(own['boxes']), 1)
        self.assertAlmostEqual(own['boxes'][0]['y'], .14, delta=.01)
        label = locate(citation('2'), page, 'source_label')
        self.assertAlmostEqual(label['boxes'][0]['y'], .10, delta=.01)

    def test_a_sentence_of_a_continued_block_never_highlights_the_whole_block(self):
        page, citation, row = catalogue_row()
        whole = citation(row)
        # Production 2026-10-31: a sentence printed on the block's previous page
        # lit up the block's entire continuation on this page.
        sentence = {**whole, 'sourceText': 'Absent sentence', 'locator': {**whole['locator'], 'originalCitation': whole}}
        self.assertEqual(locate(sentence, page)['boxes'], [])
        self.assertEqual(len(locate({**whole, 'locator': {**whole['locator'], 'originalCitation': whole}}, page)['boxes']), 6)

    def test_a_whole_row_citation_shows_only_the_cited_fields_cell(self):
        page, citation, row = catalogue_row()
        whole = locate(citation(row), page)
        self.assertEqual(len(whole['boxes']), 6, 'without a field every heading and value stays highlighted')
        cell = locate(citation(row), page, 'quality')
        self.assertEqual(len(cell['boxes']), 2, 'the heading and its value form the cell')
        self.assertTrue(all(abs(b['y'] - .14) < .01 for b in cell['boxes']))
        self.assertEqual(len(locate(citation(row), page, 'climbing_discipline')['boxes']), 6,
                         'a field without a heading in the row keeps the whole row')

    def test_several_verified_regions_are_all_shown(self):
        page, _, _ = catalogue_row()
        regions = [{'x': .1, 'y': .1, 'width': .1, 'height': .05}, {'x': .5, 'y': .6, 'width': .1, 'height': .05}]
        visual = {'pageId': 'page', 'sourceText': '', 'locator': {'evidenceKind': 'visual', 'imageSha256': 'a' * 64,
                                                                    'region': regions[0], 'regions': regions}}
        self.assertEqual(len(locate(visual, page)['boxes']), 2)
        del visual['locator']['regions']
        self.assertEqual(len(locate(visual, page)['boxes']), 1)


class FocusCitationTests(unittest.TestCase):
    def context(self, *features):
        anchors = {'img': {'id': 'img', 'kind': 'image', 'pageId': 'page', 'imageSha256': 'a' * 64, 'sourceSha256': 'a' * 64}}
        box = lambda x: {'type': 'box', 'points': [{'x': x, 'y': .2}, {'x': x + .1, 'y': .3}]}
        built = [{'id': f'f{i}', 'anchorId': 'img', 'kind': kind, 'geometry': box(.1 + .3 * i), 'subjectIds': ['s']}
                 for i, kind in enumerate(features)]
        return {'anchors': anchors, 'feature': built[0], **({'features': built} if len(built) > 1 else {})}

    def test_region_less_visual_identity_takes_its_own_feature(self):
        from rockingest_engine.interpretation_locations import focus_citation
        citation = {'pageId': 'page', 'sourceText': 'Page 13',
                    'locator': {'evidenceKind': 'visual', 'anchorId': 'img', 'imageSha256': 'a' * 64, 'sourceSha256': 'a' * 64}}
        # Production 2026-10-24: 285 Baía identity facts showed no highlight.
        focused = focus_citation(citation, self.context('map_marker'))
        self.assertAlmostEqual(focused['locator']['region']['x'], .1, delta=.01)
        self.assertNotIn('regions', focused['locator'])
        both = focus_citation(citation, self.context('annotation', 'annotation'))
        self.assertEqual(len(both['locator']['regions']), 2)
        verified = {**citation, 'locator': {**citation['locator'], 'region': {'x': .7, 'y': .7, 'width': .1, 'height': .1}}}
        self.assertEqual(focus_citation(verified, self.context('map_marker')), verified, 'a verified region is never replaced')
        other_image = {**citation, 'locator': {**citation['locator'], 'anchorId': 'elsewhere'}}
        self.assertEqual(focus_citation(other_image, self.context('map_marker')), other_image)
