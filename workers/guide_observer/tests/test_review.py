import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from rockingest_guide_observer import __main__ as observer, proposals, review

from test_observer import A, B, EDITION, NEXT_A, ORIGINAL, SOURCE, FeedQueue, catalog, entry, page, sectors
from test_proposals import capture_row, coverage, signed


def published_row(number='7', *, style='Adventure', grade='2 pitches: P1 6a; P2 6b', name='Moon'):
    row = capture_row(f'publisher-{number}',number,name=name)
    row.update(locator={'language':'en','sourceUrl':'https://example.test/sector',
                        'block':f'row-{number}','sourceSha256':'5'*64},
               publisherRecord={'collection':'routes','sourceSectorId':'A','sourceRowId':number})
    row['cells'] = [{'column':i,'label':label,'status':'captured','text':text} for i,(label,text) in enumerate(
        (('#',number),('Route Name',name),('Type','Multipitch'),('Style',style),('Grade',grade)),1)]
    return row


def located_publisher_row(row):
    return {'locator':{**row['locator'],'language':'pt','block':'53','domPath':
                        'body:nth-of-type(1) > table:nth-of-type(1) > tbody:nth-of-type(1) > tr:nth-of-type(13)',
                        'stateSha256':'4'*64,'stateRow':2},
            'publisherRecord':{**row['publisherRecord'],'datasetShas':['6'*64]}}


def published_output(row, **projection):
    observed = entry(row['key'])
    observed.update(source=row['locator'],number=row['number'],name=row['name'],holds=[],sourceSubjectId='known-subject')
    observed['reviewOutput'] = {'recordId':'known-climb','revisionId':'revision','revision':1,'payloadSha256':'9'*64,
        'name':row['name'],'classifications':[{'kind':'STYLE','text':'Adventure'},{'kind':'TYPE','text':'Multipitch'}],
        'printedGradeReadings':[],'grade':None,'pitchCount':2,
        'pitches':[{'recordId':'known-pitch-1','grade':'6a','printedGradeReadings':[]},
                   {'recordId':'known-pitch-2','grade':'6b','printedGradeReadings':[]}],
        **projection}
    return observed


def publisher_information_fixture():
    primary = published_row('2',grade='6a')
    primary.update(located_publisher_row(primary))
    values = {'Opened by':'Paulo Ramos, Maria Lopes','Date':'6/24/05',
              'Bolt Conditions':'No bolts','Rebolted':'No'}
    primary['cells'].extend({'column':i,'label':label,'status':'captured','text':value}
                            for i,(label,value) in enumerate(values.items(),6))
    ordinary = {**primary['locator'],'block':'71'}
    primary['reviewPublisherInformation'] = {'status':'bound','ordinaryLocator':ordinary,
        'sourceSubjectId':'known-subject','publisherRecord':primary['publisherRecord'],
        'columns':[{'column':c['column'],'label':c['label'],'quote':c['text']} for c in primary['cells'][5:]]}
    alternate = {**primary,'key':'5'*64,'locator':{**primary['locator'],'language':'en','sourceUrl':'https://example.test/en/sector',
                                                 'sourceSha256':'3'*64,'stateSha256':'2'*64},
                 'evidence':[signed('independent-en-row','capture-block')]}
    alternate['reviewPublisherInformation'] = {**primary['reviewPublisherInformation'],'status':'native_output_row_unavailable'}
    scope = {'publisherRecord':{**primary['publisherRecord'],'datasetSha256':'6'*64},'locator':alternate['locator']}
    observed_info = {label:{'complete':True,'claims':[
        {'value':value,'citations':[{**scope,'factRevisionId':label+'-fact','quote':value}]}]} for label,value in values.items()}
    observed = published_output(primary,publisherInformation=observed_info)
    observed.update(source=ordinary,climbId='known-climb',ownerReceipt={'payloadSha256':'9'*64,'revision':1})
    return primary,alternate,observed


class ReviewState(unittest.TestCase):
    def setUp(self):
        scratch = Path(self.enterContext(TemporaryDirectory(prefix='rockingest-sector-review-')))
        self.path = scratch/'state.sqlite'
        self.db = proposals.proposal_db(self.path)
        self.addCleanup(lambda:self.db.close())
        with self.db:
            observer.discover_editions(self.db,catalog(),0)
            self.discover(A)

    def discover(self,inventory):
        observer.discover_sections(self.db,self.db.execute("SELECT * FROM discovery WHERE source IS NOT NULL").fetchone(),
                                   sectors(('A',inventory),('B',B)))
        proposals.install_pending_scans(self.db)

    def output(self,items, *, inventory=A, snapshot='b'*64, now=100):
        state = self.db.execute("SELECT * FROM sections WHERE section='A'").fetchone()
        observed = {**page('A',inventory,items,snapshot=snapshot),'stage':3}
        observer.section_step(self.db,FeedQueue(observed),state,now,10)

    def capture(self,items, *, inventory=A, snapshot='f'*64, now=100, **extra):
        capture = self.db.execute("SELECT * FROM capture_scans WHERE section='A'").fetchone()
        contents = {**coverage(items,inventory=inventory),'snapshot':snapshot,**extra}
        with self.db:
            proposals.store_capture_page(self.db,capture,contents,now,10)

    def reconcile(self,now=100):
        with self.db:
            review.step(self.db,now)
        rows = self.db.execute('SELECT * FROM holds WHERE key IN (SELECT key FROM review_findings)').fetchall()
        return {json.loads(row['observation'])['hold']['detail']['field']:row for row in rows}

    def retain_old_grade_allegation(self,item,receipt,field,expected,now=80):
        state = self.db.execute("SELECT * FROM sections WHERE section='A'").fetchone()
        observed_scope = {**dict(state),'original_sha':ORIGINAL,'capture_snapshot':'f'*64,'output_snapshot':'b'*64}
        source = {**item,'editionSha256':ORIGINAL}
        target = {**receipt,'editionSha256':ORIGINAL}
        evidence = {k:v for k,v in item['evidence'][0].items() if k!='capability'}
        found = review.assessment(observed_scope,source,evidence,field=field,placement=5,source_value=expected,
                                  target=target,checks=('legacy_grade_inference',))
        found[1]['hold']['detail']['policy'] = 'sector-output-comparison-v3'
        with self.db:
            review.persist(self.db,observed_scope,found,now)
        return found[0]

    def test_exact_missing_style_and_pitch_values_independently_open_and_alarm(self):
        row = published_row()
        self.capture([row])
        self.output([published_output(row,classifications=[{'kind':'TYPE','text':'Multipitch'}],pitchCount=None,
                                     pitches=[{'grade':'6a','printedGradeReadings':[]},
                                              {'grade':'6c','printedGradeReadings':[]}])])
        findings = self.reconcile()
        self.assertEqual(set(findings),{'style','pitchCount','pitchGrade:2'})
        style = findings['style']
        data = json.loads(style['observation'])
        self.assertEqual(data['hold']['detail']['sourceAssertion']['value'],'Adventure')
        self.assertEqual(data['hold']['detail']['currentAssertion']['value'],[])
        self.assertEqual(data['hold']['detail']['currentAssertion']['payloadSha256'],'9'*64)
        self.assertTrue(review.current_evidence(self.db,style,data))
        self.assertEqual(observer.report(self.db,200,90)['independentReviewAlarm'],
                         {'unresolved':3,'overdue':3,'disputed':0})
        exported = proposals.export(self.db,0,2)['independentReview']
        self.assertEqual(len(exported['events']),2)
        self.assertNotIn('capability',json.dumps(exported))
        self.assertEqual(len(review.export(self.db,exported['nextAfter'],2)['events']),1)

    def test_pending_field_and_ambiguous_publisher_rows_cannot_make_a_clean_result(self):
        row = published_row()
        possible_skip = published_row('8')
        ambiguous = {**possible_skip,'key':'2'*64,
                     'publisherRecord':{**possible_skip['publisherRecord'],'sourceRowId':'competing'}}
        self.capture([row,possible_skip,ambiguous])
        unknown = published_output(row)
        unknown['reviewOutput'].pop('classifications')
        self.output([unknown])
        self.assertEqual(self.reconcile(),{})
        summary = json.loads(self.db.execute("SELECT summary FROM review_plans WHERE section='A'").fetchone()[0])
        self.assertEqual(summary['confirmedMatches'],5)
        self.assertEqual(summary['confirmedMismatches'],0)
        self.assertEqual({value['field'] for value in summary['unverified']
                          if value['reason']=='current_output_field_unverified'},{'style','type'})
        self.assertGreater(summary['unverifiedComparisons'],3)

    def test_unique_skipped_row_reappears_with_positive_current_record(self):
        present,skipped = published_row(),published_row('8')
        self.capture([present,skipped])
        self.output([published_output(present)])
        findings = self.reconcile()
        self.assertEqual(set(findings),{'rowPresence'})
        key = findings['rowPresence']['key']
        self.assertEqual(json.loads(findings['rowPresence']['observation'])['number'],'8')
        self.output([published_output(present),published_output(skipped)],snapshot='2'*64,now=130)
        resolved = self.reconcile(130)['rowPresence']
        self.assertEqual((resolved['key'],resolved['state'],resolved['first_seen']),(key,'resolved',100))

    def test_review_ages_survive_replay_sibling_changes_and_inventory_rollover(self):
        row = published_row()
        self.capture([row])
        bad = published_output(row,classifications=[{'kind':'TYPE','text':'Multipitch'}])
        self.output([bad])
        held = self.reconcile()['style']
        key = held['key']
        changes = self.db.total_changes
        self.reconcile(110)
        self.assertEqual(self.db.total_changes,changes)
        self.output([bad],snapshot='2'*64,now=120)
        self.assertEqual(self.db.execute('SELECT state FROM holds WHERE key=?',(key,)).fetchone()[0],'open')
        self.assertFalse(review.current_evidence(self.db,held,json.loads(held['observation'])))
        reobserved = self.reconcile(120)['style']
        self.assertEqual((reobserved['first_seen'],reobserved['last_progress']),(100,100))
        with self.db:
            self.discover(NEXT_A)
        self.assertFalse(review.current_evidence(self.db,reobserved,json.loads(reobserved['observation'])))
        self.output([bad],inventory=NEXT_A,snapshot='3'*64,now=130)
        self.capture([row],inventory=NEXT_A,snapshot='4'*64,now=130)
        self.assertEqual(self.reconcile(130)['style']['key'],key)
        unknown = published_output(row)
        unknown['reviewOutput'].pop('classifications')
        self.output([unknown],inventory=NEXT_A,snapshot='6'*64,now=140)
        disputed = self.reconcile(140)['style']
        self.assertEqual((disputed['state'],disputed['first_seen']),('review_pending',100))
        self.output([published_output(row)],inventory=NEXT_A,snapshot='7'*64,now=150)
        resolved = self.reconcile(150)['style']
        self.assertEqual((resolved['state'],resolved['first_seen']),('resolved',100))
        self.assertEqual([x['event'] for x in review.export(self.db,0,20)['events']],
                         ['observed','reobserved','reobserved','disputed','resolved'])

    def test_incomplete_sibling_capture_does_not_stop_ready_section(self):
        row = published_row()
        self.capture([row])
        self.output([published_output(row,pitchCount=1)])
        other = self.db.execute("SELECT * FROM capture_scans WHERE section='B'").fetchone()
        pending = {**coverage([published_row('8')],section='B',inventory=B),'nextOffset':1,'total':2}
        with self.db:
            proposals.store_capture_page(self.db,other,pending,100,10)
        self.assertEqual(set(self.reconcile()),{'pitchCount'})
        self.assertIsNone(self.db.execute("SELECT summary FROM review_plans WHERE section='B'").fetchone())

    def test_retained_printed_grade_resolves_old_effective_rating_allegation(self):
        row = published_row('4',grade='7a+')
        row['cells'][2]['text'] = 'Single'
        common = [{'kind':'STYLE','text':'Adventure'},{'kind':'TYPE','text':'Single'}]
        old = published_output(row,classifications=common)
        self.capture([row])
        self.output([old])
        key = self.retain_old_grade_allegation(row,old,'grade','7a+')
        printed = [{'kind':kind,'text':'7a+','sourceId':SOURCE,'evidenceIds':[ev]} for kind,ev in
                   (('TABLE','table-fact'),('PHOTO_CAPTION','caption-fact'))]
        current = published_output(row,classifications=common,printedGradeReadings=printed,effectiveGrade=None)
        self.output([current],snapshot='2'*64,now=130)
        grade = self.reconcile(130)['grade']
        self.assertEqual((grade['key'],grade['first_seen'],grade['state']),(key,80,'resolved'))
        proof = json.loads(grade['observation'])['hold']['detail']
        self.assertEqual(proof['currentAssertion']['printedGradeReadings'],printed)
        self.assertEqual(proof['currentAssertion']['printedGradeCheck'],'matches_archived_literal')
        self.assertEqual(proof['currentAssertion']['effectiveGradeCheck'],'effective_rating_unstated')
        self.assertEqual([x['event'] for x in review.export(self.db,0,20)['events']],['observed','resolved'])

    def test_unordered_grade_list_and_joint_pitch_conflict_dispute_old_assumptions(self):
        printed = '7a+, 6c'
        row = published_row('5',grade=printed)
        old = published_output(row,pitchCount=3)
        self.capture([row])
        self.output([old])
        count_key = self.retain_old_grade_allegation(row,old,'pitchCount',2)
        grade_key = self.retain_old_grade_allegation(row,old,'pitchGrade:2','6c')
        conflict = '6b, 7a+, 6c'
        linked = [{'originalSha256':'6'*64,'printedOrdinals':[1,2,3],'jointlyDescribedOrdinals':[[1,2]],
                   'quotedGradeSummaries':[{'page':5,'quote':conflict}]}]
        revised = published_output(row,pitchCount=3,printedGradeReadings=[
            {'kind':'TABLE','text':printed,'sourceId':SOURCE,'evidenceIds':['table-fact']}],
            linkedPitchContext=linked,gradeFindings=[
                {'kind':'unclear','printed':conflict,'page':5,'entryGrade':printed},
                {'kind':'unclear','printed':printed,'page':5,'entryGrade':conflict}])
        self.output([revised],snapshot='2'*64,now=130)
        held = self.reconcile(130)
        self.assertEqual(set(held),{'pitchCount','pitchGrade:2'})
        for field,key in (('pitchCount',count_key),('pitchGrade:2',grade_key)):
            self.assertEqual((held[field]['key'],held[field]['first_seen'],held[field]['state']),(key,80,'review_pending'))
            dispute = json.loads(held[field]['observation'])['currentReview']
            self.assertEqual(dispute['reason'],'conflicting_source_pitch_readings')
            self.assertEqual(dispute['evidence']['source']['quote'],printed)
            self.assertEqual(dispute['evidence']['current']['linkedPitchContext'],linked)
        self.assertEqual(self.db.execute("SELECT count(*) FROM holds WHERE state='open'").fetchone()[0],0)
        changes = self.db.total_changes
        self.reconcile(140)
        self.assertEqual(self.db.total_changes,changes)

    def test_ordinal_pitch_grades_do_not_imply_a_stated_total(self):
        row = published_row('5',grade='L1: 6a; L2: 6c')
        self.capture([row])
        self.output([published_output(row,pitchCount=3)])
        findings = self.reconcile()
        self.assertEqual(set(findings),{'pitchGrade:2'})
        summary = json.loads(self.db.execute("SELECT summary FROM review_plans WHERE section='A'").fetchone()[0])
        self.assertIn({'field':'pitchCount','reason':'exact_total_pitch_count_unstated','count':1},summary['unverified'])

    def test_exact_native_publisher_binding_survives_reader_block_regeneration(self):
        row = published_row('2')
        row.update(located_publisher_row(row))
        ordinary = {**row['locator'],'block':'71'}
        witness = {'status':'bound','sourceSubjectId':'known-subject','publisherRecord':row['publisherRecord'],
                   'ordinaryLocator':ordinary,'factRevisionId':'historic-row-proof','datasetSha256':'6'*64}
        row['reviewRow'] = witness
        english = {**row,'key':'3'*64,
                   'locator':{**row['locator'],'sourceUrl':'https://example.test/en/sector','sourceSha256':'7'*64,'language':'en'},
                   'reviewRow':{'status':'native_output_row_unavailable'}}
        self.capture([row,english])
        receipt = published_output(row,classifications=[{'kind':'TYPE','text':'Multipitch'}])
        # A presentation name can differ. The exact subject binding still
        # comes from the same raw page, dataset state, and publisher row.
        receipt.update(place='Display name',source=ordinary)
        self.output([receipt])
        style = self.reconcile()['style']
        self.assertEqual(self.db.execute("SELECT count(*) FROM review_findings").fetchone()[0],1)
        data = json.loads(style['observation'])['hold']['detail']
        self.assertEqual((data['sourceAssertion']['locator']['block'],data['sourceAssertion']['value']),('53','Adventure'))
        self.assertEqual(data['currentAssertion']['value'],[])
        verified = next(c for c in data['checks'] if isinstance(c,dict) and c.get('check'))
        self.assertEqual(verified['ordinaryLocator']['block'],'71')
        self.assertEqual(verified['datasetSha256'],'6'*64)
        self.assertEqual(verified['publisherRecord']['sourceRowId'],'2')
        fixed = published_output(row)
        fixed.update(place='Display name',source=ordinary)
        self.output([fixed],snapshot='2'*64,now=130)
        resolved = self.reconcile(130)['style']
        self.assertEqual((resolved['key'],resolved['state'],resolved['first_seen']),(style['key'],'resolved',100))

        row['reviewRow'] = {**witness,'parkedFields':['style']}
        self.capture([row,english],snapshot='4'*64)
        self.output([receipt],snapshot='5'*64,now=140)
        self.assertEqual(self.reconcile(140)['style']['state'],'resolved')
        summary = json.loads(self.db.execute("SELECT summary FROM review_plans WHERE section='A'").fetchone()[0])
        self.assertIn({'field':'style','reason':'reported_current_field_hold','count':1},summary['unverified'])

    def test_same_printed_row_cannot_substitute_for_ambiguous_or_different_native_identity(self):
        row = published_row('2')
        row.update(located_publisher_row(row))
        ordinary = {**row['locator'],'block':'71','stateRow':3}
        row['reviewRow'] = {'status':'ambiguous_native_subject'}
        row['cells'].append({'column':12,'label':'Opened by','status':'captured','text':'A. Climber'})
        self.capture([row])
        receipt = published_output(row,classifications=[])
        receipt['source'] = ordinary
        self.output([receipt])
        self.assertEqual(self.reconcile(),{})
        summary = json.loads(self.db.execute("SELECT summary FROM review_plans WHERE section='A'").fetchone()[0])
        self.assertEqual(summary['confirmedMatches'],0)
        self.assertIn({'field':'style','reason':'ambiguous_native_subject','count':1},summary['unverified'])
        self.assertIn({'field':'Opened by','reason':'archived_publisher_information_unverified','count':1},summary['unverified'])

        row['reviewRow'] = {'status':'bound','sourceSubjectId':'known-subject','publisherRecord':row['publisherRecord'],
                            'ordinaryLocator':{**row['locator'],'block':'71'}}
        self.capture([row],snapshot='4'*64)
        self.assertEqual(self.reconcile(),{})
        summary = json.loads(self.db.execute("SELECT summary FROM review_plans WHERE section='A'").fetchone()[0])
        self.assertIn({'field':'style','reason':'current_native_output_unverified','count':1},summary['unverified'])

    def test_publisher_information_faults_have_one_hold_per_column_and_resolve_on_current_read(self):
        primary,alternate,correct = publisher_information_fixture()
        current = correct['reviewOutput']['publisherInformation']
        wrong = {**current, 'Opened by':{'complete':True,'claims':[
            {**current['Opened by']['claims'][0],'value':'Paulo Ramos'}]},'Rebolted':{'complete':True,'claims':[]}}
        fault = {**correct,'reviewOutput':{**correct['reviewOutput'],'publisherInformation':wrong}}
        self.capture([primary,alternate])
        self.output([fault])
        findings = self.reconcile()
        self.assertEqual(set(findings),{'Opened by','Rebolted'})
        history = json.loads(findings['Opened by']['observation'])['hold']['detail']
        self.assertEqual(history['sourceAssertion']['value'],'Paulo Ramos, Maria Lopes')
        self.assertEqual(history['currentAssertion']['value'],['Paulo Ramos'])
        self.assertEqual(history['currentAssertion']['sourceOwnedClaims'][0]['citations'][0]['factRevisionId'],'Opened by-fact')
        self.assertEqual(sum(isinstance(c,dict) and 'evidenceId' in c for c in history['checks']),2)
        changes = self.db.total_changes
        self.reconcile(110)
        self.assertEqual(self.db.total_changes,changes)
        self.output([correct],snapshot='7'*64,now=130)
        resolved = self.reconcile(130)
        self.assertEqual({field:(h['state'],h['first_seen']) for field,h in resolved.items()},
                         {'Opened by':('resolved',100),'Rebolted':('resolved',100)})

    def test_publisher_information_keeps_foreign_citations_conflicting_mirrors_and_stale_receipts_unverified(self):
        primary,alternate,correct = publisher_information_fixture()
        current = correct['reviewOutput']['publisherInformation']
        date = current['Date']['claims'][0]
        cite = date['citations'][0]
        current['Date']['claims'][0] = {**date,'citations':[{**cite,'locator':{**cite['locator'],'stateRow':88}}]}
        current['Bolt Conditions'] = {'complete':False,'claims':[]}
        no = alternate['cells'][-1]
        alternate['cells'] = [*alternate['cells'][:-1],{**no,'text':'Yes'}]
        proof = alternate['reviewPublisherInformation']
        proof['columns'] = [*proof['columns'][:-1],{**proof['columns'][-1],'quote':'Yes'}]
        self.capture([primary,alternate])
        self.output([correct])
        self.assertEqual(self.reconcile(),{})
        summary = json.loads(self.db.execute('SELECT summary FROM review_plans WHERE section=?',('A',)).fetchone()[0])
        self.assertTrue({'Date':'accepted_information_citation_outside_publisher_cell',
                         'Bolt Conditions':'accepted_information_evidence_unverified','Rebolted':'publisher_language_cells_disagree'}.items()
                        <= {(d['field'],d['reason']) for d in summary['unverified']})
        self.output([{**correct,'ownerReceipt':{**correct['ownerReceipt'],'revision':2}}],snapshot='6'*64,now=140)
        self.assertEqual(self.reconcile(140),{})
        summary = json.loads(self.db.execute('SELECT summary FROM review_plans WHERE section=?',('A',)).fetchone()[0])
        self.assertIn({'field':'Opened by','reason':'current_publisher_output_unverified','count':1},summary['unverified'])

    def test_publisher_information_keeps_uncertain_blank_and_long_source_cells_unverified(self):
        item,_,current = publisher_information_fixture()
        cells = {'Opened by':'Complete printed actor note '*24,'Date':'c. 2005','Bolt Conditions':''}
        for cell,proof in zip(item['cells'][5:],item['reviewPublisherInformation']['columns'],strict=True):
            if cell['label'] in cells:
                cell['text'] = proof['quote'] = cells[cell['label']]
        self.capture([item])
        self.output([current])
        self.assertEqual(self.reconcile(),{})
        summary = json.loads(self.db.execute('SELECT summary FROM review_plans WHERE section=?',('A',)).fetchone()[0])
        self.assertTrue({'Opened by':'source_cell_exceeds_comparison_limit','Date':'source_cell_blank_or_uncertain',
                         'Bolt Conditions':'source_cell_blank_or_uncertain'}.items()
                        <= {(d['field'],d['reason']) for d in summary['unverified']})

    def test_publisher_equipment_equivalence_is_exact_and_cannot_override_a_pending_field(self):
        primary,alternate,observed = publisher_information_fixture()
        proof = primary['reviewPublisherInformation']
        literal = next(v for v in proof['columns'] if v['label']=='Rebolted')
        current = observed['reviewOutput']['publisherInformation']
        current['Rebolted'] = {'complete':True,'claims':[]}
        primary['accounting'] = [{'key':'4'*64,'column':literal['column'],'field':'equipment',
                                  'reason':'conflicting_current_cell_reading','status':'coverage_hold'}]
        agreement = {**literal,'sourceSubjectId':'known-subject',
                     'readingIds':['11111111-0000-0000-0000-111111111111','22222222-0000-0000-0000-222222222222']}
        proof['equivalentCurrentReadings'] = [{**agreement,'sourceSubjectId':'adjacent-problem'}]
        self.capture([primary,alternate])
        self.output([observed])
        self.assertEqual(self.reconcile(),{})
        summary = json.loads(self.db.execute('SELECT summary FROM review_plans WHERE section=?',('A',)).fetchone()[0])
        self.assertIn({'field':'Rebolted','reason':'conflicting_current_publisher_cell_reading','count':1},summary['unverified'])
        proof['equivalentCurrentReadings'] = [agreement]
        self.capture([primary,alternate],snapshot='4'*64,now=110)
        found = self.reconcile(110)['Rebolted']
        self.assertEqual(found['state'],'open')
        proof['parkedFields'] = ['equipment']
        self.capture([primary,alternate],snapshot='3'*64,now=120)
        disputed = self.reconcile(120)['Rebolted']
        self.assertEqual((disputed['state'],disputed['first_seen']),('review_pending',110))

    def test_acknowledged_classification_witness_detects_historic_omission_and_tracks_correction(self):
        row = published_row('2',grade='6a')
        row.update(located_publisher_row(row))
        publisher = row.pop('publisherRecord')
        ordinary = {**row['locator'],'block':'71'}
        proof = {'status':'bound','sourceSubjectId':'known-subject','publisherRecord':publisher,
                 'ordinaryLocator':ordinary,'columns':[{'column':4,'label':'Style','quote':'Adventure'}]}
        row['reviewClassifications'] = proof
        before = published_output(row,classifications=[],grade='6b')
        before.update(source=ordinary,climbId='known-climb',ownerReceipt={'payloadSha256':'9'*64,'revision':1})
        self.capture([row])
        self.output([before])
        findings = self.reconcile()
        self.assertEqual(set(findings),{'style'})
        report = json.loads(findings['style']['observation'])['hold']['detail']
        self.assertEqual(report['currentAssertion']['value'],[])
        self.assertIn('same_native_climb_and_archived_publisher_classification',
                      [check['check'] for check in report['checks'] if isinstance(check,dict) and 'check' in check])
        resolved = published_output(row,payloadSha256='7'*64,revision=2,grade='6b')
        resolved.update(source=ordinary,climbId='known-climb',ownerReceipt={'payloadSha256':'7'*64,'revision':2})
        self.output([resolved],snapshot='2'*64,now=130)
        fixed = self.reconcile(130)['style']
        self.assertEqual((fixed['key'],fixed['state'],fixed['first_seen']),(findings['style']['key'],'resolved',100))

    def test_classification_witness_rejects_foreign_missing_and_changed_evidence(self):
        row = published_row('2')
        row.update(located_publisher_row(row))
        ordinary = {**row['locator'],'block':'71'}
        proof = {'status':'bound','sourceSubjectId':'known-subject','publisherRecord':row.pop('publisherRecord'),
                 'ordinaryLocator':ordinary,'columns':[{'column':4,'label':'Style','quote':'Adventure'}]}
        row['reviewClassifications'] = proof
        target = published_output(row,classifications=[])
        target.update(source=ordinary,climbId='known-climb',ownerReceipt={'payloadSha256':'9'*64,'revision':1})
        key = review.native_locator(ordinary)
        self.assertEqual(review.classification_binding(row,True,{key:[target]})[0],target)
        for candidates in ([],[target,target],[{**target,'sourceSubjectId':'same-name-elsewhere'}],
                           [{**target,'ownerReceipt':None}],[{**target,'climbId':'pitch-child'}],
                           [{**target,'source':{**ordinary,'block':'unrelated'}}]):
            self.assertIsNone(review.classification_binding(row,True,{key:candidates})[0])
        self.assertIsNone(review.classification_binding(row,None,{key:[target]})[0])
        self.assertIsNone(review.classification_binding(row,True,{('wrong-sector',*key[1:]):[target]})[0])

    def test_exact_sample_needed_before_a_proposal_becomes_a_finding(self):
        source = {'key':'a'*64,'kind':'pdfPage','locator':{'page':5,'pageId':'native-page','expectedTextSha256':'5'*64},
                  'evidence':[signed('native-page-text','page-text')],
                  'accounting':[{'key':'1'*64,'field':'pdfGrade','status':'read','subject':{'place':'Spur','number':'7'}}]}
        row = published_row()
        observed = published_output(row,grade='6c')
        observed['source'] = {'pageId':'native-page'}
        self.capture([source])
        self.output([observed])
        case = {'targetKey':'2'*64,'sourceId':SOURCE,'editionId':EDITION,'editionSha256':ORIGINAL,'section':'A',
                'inventoryId':A,'kind':'sample','field':'pdfGrade','place':'Spur','number':'7',
                'sourceLocation':{'captureItemKey':source['key'],'accountingKey':'1'*64,'byteSpan':[0,11]}}
        claim = {'case':case,'output':{'decision':'propose','value':'6a'},'status':'failed_deterministic_check',
                 'checks':{'status':'failed_deterministic_check'},'provider':{'confidence':'high'}}
        with self.db:
            proposals.target(self.db,case,100)
            self.db.execute('INSERT INTO proposal_results VALUES(?,?,?,?)',
                            ('3'*64,case['targetKey'],100,observer.packed(claim)))
        self.assertEqual(self.reconcile(),{})
        claim.update(status='literal_supported',checks={'status':'literal_supported','citations':[
            {'itemKey':source['key'],'evidenceId':source['evidence'][0]['id'],'sourceSha256':'5'*64,
             'readSha256':'5'*64,'check':'semantic_literal_bound','subject':'matched','quote':'7. Moon - 6a','byteSpan':[0,11]}]})
        with self.db:
            self.db.execute('INSERT INTO proposal_results VALUES(?,?,?,?)',
                            ('4'*64,case['targetKey'],111,observer.packed(claim)))
        grade = self.reconcile(111)['grade']
        self.assertEqual((grade['state'],grade['first_seen']),('open',111))
        self.assertEqual(json.loads(grade['observation'])['hold']['detail']['currentAssertion']['value'],['6c'])

    def test_archived_documentary_placement_is_independent_of_native_calls(self):
        row = published_row(name='Far Ridge')
        original = '6'*64
        matching = {'key':'3'*64,'kind':'gallery','originalSha256':original,'slot':3,'caption':'Ana climbing Far Ridge.',
                    'locator':{'sourceUrl':'https://example.test/sector','sourceSha256':'5'*64},
                    'evidence':[signed('action-caption','capture-block'),
                                signed('action-original','source-preview',originalSha256=original)],
                    'reviewSource':{'field':'documentaryPlacement',
                       'subject':{key:row[key] for key in ('place','number','name')},
                       'checks':[{'itemKey':row['key'],'role':'catalogue','value':'Far Ridge'},
                                 {'itemKey':'3'*64,'role':'caption','quote':'Ana climbing Far Ridge.'},
                                 {'itemKey':'8'*64,'role':'caption','quote':'Ana Nunes escala Far Ridge.'}]}}
        translated = {**matching,'key':'8'*64,'caption':'Ana Nunes escala Far Ridge.',
                      'locator':{'sourceUrl':'https://example.test/alt/sector','sourceSha256':'8'*64},
                      'evidence':[signed('translated-action-caption','capture-block'),
                                  signed('translated-action-original','source-preview',originalSha256=original)]}
        self.capture([row,matching,translated])
        unbound = published_output(row,documentaryOriginals=[])
        unbound['source'] = {**row['locator'],'block':'unrelated'}
        self.output([unbound])
        self.assertNotIn('documentaryPlacement',self.reconcile())
        self.output([published_output(row,documentaryOriginals=[])],snapshot='3'*64,now=110)
        hold = self.reconcile(110)['documentaryPlacement']
        seen = json.loads(hold['observation'])
        self.assertEqual(seen['appearance']['originalSha256'],original)
        self.assertEqual({cite['kind'] for cite in seen['evidence']},{'capture-block','source-preview'})
        self.assertEqual(len(review.export(self.db,0,20)['events']),1)
        self.output([published_output(row,documentaryOriginals=['7'*64])],snapshot='5'*64,now=120)
        substituted = self.reconcile(120)['documentaryPlacement']
        self.assertEqual((substituted['key'],substituted['state'],substituted['first_seen']),(hold['key'],'open',110))
        self.assertEqual(json.loads(substituted['observation'])['hold']['detail']['currentAssertion']['value'],['7'*64])
        self.output([published_output(row,documentaryOriginals=[original])],snapshot='2'*64,now=130)
        self.assertEqual(self.reconcile(130)['documentaryPlacement']['state'],'resolved')
