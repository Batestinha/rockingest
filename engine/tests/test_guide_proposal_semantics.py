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
