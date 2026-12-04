"""Audit typed source questions without using owner or model credentials."""
from unittest import TestCase

from rockingest_engine import guide_proposal_semantics as semantics
from rockingest_guide_observer import proposal_protocol as protocol

OWN = 'a'*64
PEER = 'b'*64
EVIDENCE = 'c'*64
ROW_EVIDENCE = 'd'*64


def subject(field,**values):
    return {'field':field,'slot':2,'number':'7','name':'Untrusted reader value',
            'sourceLocation':{'captureItemKey':OWN,'line':2,'entryLine':2},**values}


def record(kind,parts,eid=EVIDENCE,item=OWN,**attrs):
    return {'evidenceId':eid,'itemKey':item,'readSha256':'e'*64,'sourceSha256':'f'*64,
            'representation':'capture-block','kind':kind,'parts':parts,'attributes':attrs}


def quote(part,name):
    return {'key':part,'label':'Route Name' if part.startswith('column:') else part,'text':name}


def answer(value,*citations):
    return {'decision':'propose','value':value,'reason':'Read the source.','citations':list(citations)}


def cite(text,eid=EVIDENCE):
    return {'evidenceId':eid,'quote':text,'box':None}


class SemanticCases(TestCase):
    def test_number_caption_uses_exact_row_and_cannot_certify_visible_from_words(self):
        cases=[
            ('captionName','Printed name','literal_supported'),
            ('photoMembership','listed_only','literal_supported'),
            ('photoMembership','visible','failed_deterministic_check'),
        ]
        for field,value,status in cases:
            case=subject(field)
            caption='6 Alias 6a\n7 Printed name 6b\n8 Nearby 7a'
            parts,selection=semantics.selected_evidence(case,b'','gallery',[quote('caption',caption)])
            actual=record('gallery',parts,slot=2,selectedSemantic=selection)
            prompt=protocol.prompt_context(case,[actual])
            self.assertNotIn('Untrusted reader value',str(prompt))
            self.assertEqual(protocol.check(case,answer(value,cite('7 Printed name 6b')),[actual])['status'],status)
            wrong=protocol.check(case,answer(value,cite('8 Nearby 7a')),[actual])
            self.assertEqual(wrong['status'],'failed_deterministic_check')
        self.assertEqual(semantics.located_caption_rows('7 One 6a\n7 Other 6a'),[])

    def test_native_pdf_exact_named_grade_description_and_omission_with_context(self):
        raw='Boulder A\n7. Night Light - ?\r\nOne move left.\n8. xxx - 6A\n9. Last - 6B\n'.encode()
        at=0
        lines=[]
        for i,line in enumerate(raw.decode().splitlines(keepends=True),1):
            stop=at+len(line.rstrip('\r\n').encode())
            lines.append((i,line.strip(),[at,stop]))
            at+=len(line.encode())
        readings=list(semantics.pdf_fields(lines))
        expected=[('pdfName','Night Light'),('pdfGrade','?'),('pdfDescription','One move left.'),
                  ('pdfSourceOmission','name_not_stated_in_entry'),('pdfSourceOmission','description_not_stated_in_entry')]
        for field,value in expected:
            kind=next(r for r in readings if r['field']==field and r['value']==value)
            loc={k:kind[k] for k in ('line','byteSpan','entryLine','omission')}|{'captureItemKey':OWN}
            case=subject(field,sourceLocation=loc,**kind['subject'])
            parts,bound=semantics.selected_evidence(case,raw,'pdfText',[])
            example=record('pdfText',parts,selectedSemantic=bound)
            self.assertEqual(protocol.check(case,answer(value,cite(kind['quote'])),[example])['status'],'literal_supported')
            self.assertEqual(semantics.selected_evidence({**case,'number':'999'},raw,'pdfText',[]),([],None))

    def test_documentary_attribution_needs_the_action_caption_and_exact_table(self):
        case=subject('documentaryAttribution',sourceLocation={'captureItemKey':OWN,'companionItemKeys':[PEER]})
        text='Ana Silva climbing Far Ridge. Photo by Other Route.'
        source=record('gallery',[quote('caption',text)],slot=2,slug='one',binding=['publisher'],language='pt')
        row=record('tableRow',[quote('column:2','Far Ridge')],eid=ROW_EVIDENCE,item=PEER,
                   place='Crag',name='Far Ridge',number='2',language='pt')
        semantics.documentary_evidence(case,[source,row])
        self.assertEqual(protocol.check(case,answer('Far Ridge',cite(text),cite('Far Ridge',ROW_EVIDENCE)),
                                        [source,row])['status'],'literal_supported')
        self.assertEqual(protocol.check(case,answer('Far Ridge',cite('Far Ridge',ROW_EVIDENCE)),
                                        [source,row])['status'],'partial_requires_independent_review')
        for other in ('Ana Silva at Large Valley. Photo by Far Ridge.','Ana Silva climbing Far Ridges.'):
            source['parts']=[quote('caption',other)]
            for r in (source,row):
                r['attributes'].pop('documentaryWitness',None)
            semantics.documentary_evidence(case,[source,row])
            self.assertNotIn('documentaryWitness',row['attributes'])

    def test_wrapped_project_paragraph_exact_bytes_and_distinct_prime_rocks(self):
        raw=('Boulder A’\r\n4. Proj.\r\n  Árvore alta, use a small edge\r\n'
             '    and move left.\r\n\r\n  Stay below the rounded lip.\r\n'
             'Boulder B′\r\n4. Other - 6A\r\n  Finish on the right.\r\n'
             '5. Proj.\r\nDRAFT / source page\r\n').encode()
        lines,truncated=semantics.native_pdf_lines(raw)
        self.assertFalse(truncated)
        results=list(semantics.pdf_fields(lines))
        scoped=[r for r in results if r['subject']=={'place':'A’','number':'4'}]
        self.assertEqual(next(r['value'] for r in scoped if r['field']=='pdfGrade'),'Proj.')
        self.assertTrue(next(r['projectMarker'] for r in scoped if r['field']=='pdfGrade'))
        self.assertFalse(any(r['field']=='pdfName' for r in scoped))
        self.assertEqual([r['omission'] for r in scoped if r['omission']],['name'])
        self.assertFalse(any(r['field']=='pdfSourceOmission' and r['omission']=='description'
                             and r['subject']['number']=='5' for r in results))
        paragraph=next(r for r in scoped if r['field']=='pdfDescription')
        self.assertEqual((paragraph['line'],paragraph['endLine']),(3,4))
        exact=raw[slice(*paragraph['byteSpan'])].decode()
        self.assertEqual(exact,'Árvore alta, use a small edge\r\n    and move left.')
        self.assertEqual(len([r for r in scoped if r['field']=='pdfDescription']),2)
        selectors={k:paragraph[k] for k in ('line','endLine','entryLine','byteSpan')}
        case=subject('pdfDescription',place="A'",number='4',sourceLocation={**selectors,'captureItemKey':OWN})
        parts,bound=semantics.selected_evidence(case,raw,'pdfText',[])
        item=record('pdfText',parts,selectedSemantic=bound)
        quote_lf=exact.replace('\r\n','\n')
        check=protocol.check(case,answer(quote_lf,cite(quote_lf)),[item])
        self.assertEqual(check['status'],'literal_supported')
        self.assertEqual(check['citations'][0]['byteSpan'],paragraph['byteSpan'])
        self.assertEqual(check['citations'][0]['printedPlace'],'A’')
        self.assertEqual(check['citations'][0]['quote'],exact)
        self.assertEqual(protocol.check(case,answer(exact.splitlines()[0],cite(exact.splitlines()[0])),[item])['status'],
                         'failed_deterministic_check')
        self.assertEqual(semantics.selected_evidence({**case,'place':"B'"},raw,'pdfText',[]),([],None))
        wrong={**case,'sourceLocation':{**case['sourceLocation'],'byteSpan':[0,9]}}
        self.assertEqual(semantics.selected_evidence(wrong,raw,'pdfText',[]),([],None))

    def test_unrecognized_row_and_unbounded_long_paragraph_keep_failure_explicit(self):
        raw=('Boulder A\n3. Short - V2\n4. Unknown prose label\n5. Proj.\n'+('alpha words '*145)+'\n').encode()
        lines,_=semantics.native_pdf_lines(raw)
        rows=list(semantics.pdf_fields(lines))
        self.assertFalse(any(r['omission']=='description' for r in rows))
        long=next(r for r in rows if r['field']=='pdfDescription')
        self.assertTrue(long['limited'])
        self.assertIsNone(long['quote'])
