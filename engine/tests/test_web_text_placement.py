"""Rendered evidence remains reviewable after table layout and page breaks."""
import copy
import unittest

from rockingest_engine import locations
from rockingest_engine.interpretation_publish import projected_citations


class WebTextPlacementTests(unittest.TestCase):
    def fixture(self, text='#: 1 | Name: LSD | Grade: V', rendered='# 1 Name LSD Grade V'):
        block=dict(id='row',captureId='capture',sourceSha256='capture-sha',text=text)
        original=dict(pageId='capture',pageNumber=1,sourceText=text,
            locator=dict(sourceBlock='row',sourcePart=f'span:0:{len(text)}',sourceSha256='capture-sha'))
        anchor=dict(kind='text',sourceBlock='row')
        spans=[dict(start=0,end=len(rendered),blockId='row',rotation=0,textHeight=12,
                    box=dict(x=.1,y=.2,width=.5,height=.02)),
               dict(start=len(rendered)+1,end=len(rendered)+7,blockId='other',rotation=0,textHeight=12,
                    box=dict(x=.1,y=.7,width=.5,height=.02))]
        page=dict(id='page',number=1001,image_blob='image-sha',sha256='page-sha',width=1000,height=1000,
            text=rendered+' Other!',web_evidence=dict(sourceBlocks=[block],manifestSha256='manifest'),
            geometry=locations.geometry([dict(text=rendered+' Other!',spans=spans)],'image-sha'))
        return original,anchor,page

    def projections(self, original, anchor, pages):
        class Rows:
            def fetchall(self):return pages
        class Database:
            def execute(self,*_):return Rows()
        return projected_citations(Database(),'version',anchor,original)

    def test_table_separators_do_not_hide_the_fact_or_highlight_another_row(self):
        original,anchor,page=self.fixture();before=copy.deepcopy((original,anchor,page))
        citations=self.projections(original,anchor,[page])
        self.assertEqual([c['pageId'] for c in citations],['page'])
        self.assertEqual(citations[0]['locator']['originalCitation'],original)
        self.assertEqual(citations[0]['sourceText'],original['sourceText'])
        boxes=locations.locate(citations[0],page)['boxes']
        self.assertEqual(len(boxes),1);self.assertLess(boxes[0]['y'],.2)
        self.assertLess(boxes[0]['y']+boxes[0]['height'],.3)
        self.assertEqual((original,anchor,page),before)

    def test_one_source_paragraph_remains_visible_on_both_continuation_pages(self):
        original,anchor,first=self.fixture('First sentence. Second sentence.','First sentence.')
        _,_,second=self.fixture('First sentence. Second sentence.','Second sentence.')
        second['id']='continuation';second['number']=1002
        citations=self.projections(original,anchor,[first,second])
        self.assertEqual([c['pageId'] for c in citations],['page','continuation'])
        self.assertTrue(all(locations.locate(c,p)['boxes'] for c,p in zip(citations,[first,second])))

    def test_binding_requires_the_exact_capture_block_and_rendered_image(self):
        original,anchor,page=self.fixture()
        for change in ('capture','source-hash','image','block','empty-spans'):
            with self.subTest(change=change):
                changed=copy.deepcopy(page)
                if change=='capture':changed['web_evidence']['sourceBlocks'][0]['captureId']='elsewhere'
                if change=='source-hash':changed['web_evidence']['sourceBlocks'][0]['sourceSha256']='different'
                if change=='image':changed['geometry']['imageSha256']='different'
                if change=='block':changed['web_evidence']['sourceBlocks'][0]['id']='different'
                if change=='empty-spans':changed['geometry']['layers'][0]['spans']=[]
                self.assertEqual(self.projections(original,anchor,[changed]),[])
                self.assertEqual(locations.locate(original,changed)['boxes'],[])

    def test_shorter_quotes_and_partial_anchors_cannot_widen_to_the_whole_block(self):
        original,anchor,page=self.fixture()
        for change in ('shorter','partial','changed-text'):
            with self.subTest(change=change):
                citation=copy.deepcopy(original)
                if change=='shorter':citation['sourceText']='Name: LSD'
                if change=='partial':citation['locator']['sourcePart']='span:4:20'
                if change=='changed-text':citation['sourceText']+=' invented'
                self.assertEqual(self.projections(citation,anchor,[page]),[])
                self.assertEqual(locations.locate(citation,page)['boxes'],[])

    def test_literal_grade_keeps_its_existing_token_boundary_and_scoping(self):
        original,anchor,page=self.fixture()
        original['sourceText']='V'
        self.assertEqual(len(self.projections(original,anchor,[page])),1)
        self.assertTrue(locations.locate(original,page)['boxes'])
        page['geometry']['layers'][0]['text']=page['geometry']['layers'][0]['text'].replace('Grade V','Grade V+')
        self.assertEqual(locations.locate(original,page)['boxes'],[])

    def test_source_capitalization_does_not_hide_the_exact_published_name(self):
        original,anchor,page=self.fixture('LOBO MAU is a sector','LOBO MAU is a sector')
        original['sourceText']='Lobo Mau'
        self.assertEqual(len(self.projections(original,anchor,[page])),1)
        self.assertTrue(locations.locate(original,page)['boxes'])
        self.assertEqual(original['sourceText'],'Lobo Mau')

    def test_full_captured_table_context_scopes_literal_grade_to_its_rendered_row(self):
        from rockingest_engine.interpretation_locations import focus_citation
        original,anchor,page=self.fixture()
        original['sourceText']='V'
        citation=self.projections(original,anchor,[page])[0]
        context={'anchors':{'text':dict(id='text',kind='text',pageId='capture',
            sourceSha256='capture-sha',text=page['web_evidence']['sourceBlocks'][0]['text'])},'feature':None}
        citation['locator']['anchorId']='text'
        # A neighbouring row prints the same grade. The capture's pipe/colon
        # notation is absent, but the source block still scopes the exact ink.
        layer=page['geometry']['layers'][0]
        layer['text']=layer['text'].replace('Other!','Grade V')
        layer['spans'][1]['end']=len(layer['text'])
        boxes=locations.locate(focus_citation(citation,context),page)['boxes']
        self.assertEqual(len(boxes),1);self.assertLess(boxes[0]['y'],.3)

    def test_captured_image_metadata_links_only_its_actual_rendered_image(self):
        original,anchor,page=self.fixture('Historical photograph','Other text')
        block=page['web_evidence']['sourceBlocks'][0]
        block.update(kind='image',assets=['https://example.org/photo.jpg'])
        page['geometry']['layers'][0]['spans']=[]
        image=dict(blockId='row',url='https://example.org/photo.jpg',
                   boundingBox=dict(x=.1,y=.3,width=.7,height=.4))
        page['web_evidence']['imageRegions']=[image]
        citations=self.projections(original,anchor,[page])
        self.assertEqual(len(citations),1)
        self.assertEqual(locations.locate(citations[0],page)['boxes'],[image['boundingBox']])
        for key in ('blockId','url'):
            with self.subTest(key=key):
                changed=copy.deepcopy(page);changed['web_evidence']['imageRegions'][0][key]='unrelated'
                self.assertEqual(self.projections(original,anchor,[changed]),[])
                self.assertEqual(locations.locate(original,changed)['boxes'],[])

    def test_access_quote_survives_a_line_break_inside_its_hyphenated_word(self):
        original,anchor,page=self.fixture('Context. Pode fazer-se rapel com cordas duplas. End.',
                                         'Pode fazer- se rapel com cordas duplas.')
        original['sourceText']='Pode fazer-se rapel com cordas duplas.'
        before=copy.deepcopy(original)
        citations=self.projections(original,anchor,[page])
        self.assertEqual(len(citations),1)
        self.assertTrue(locations.locate(citations[0],page)['boxes'])
        self.assertEqual(original,before)

    def test_hyphen_wrap_matching_does_not_drop_hyphens_or_join_ordinary_words(self):
        from rockingest_engine.locations import quote_pattern
        import re
        pattern=r'(?<!\w)'+quote_pattern('fazer-se')+r'(?!\w)'
        self.assertIsNotNone(re.search(pattern,'fazer- se'))
        self.assertIsNotNone(re.search(pattern,'fazer-\nse'))
        for text in ('fazerse','fazer se','fazer-see'):
            self.assertIsNone(re.search(pattern,text),text)
        self.assertIsNone(re.search(quote_pattern('abc'),'ab c'))

    def test_a_quote_cannot_be_completed_using_text_from_a_neighbouring_block(self):
        original,anchor,page=self.fixture('Context. Fazer-se rapel. End.','Fazer- se')
        original['sourceText']='Fazer-se rapel.'
        layer=page['geometry']['layers'][0];layer['text']=layer['text'].replace('Other!','rapel.')
        layer['spans'][1]['end']=len(layer['text'])
        self.assertEqual(self.projections(original,anchor,[page]),[])
        self.assertEqual(locations.locate(original,page)['boxes'],[])


if __name__=='__main__':unittest.main()
