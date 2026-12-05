"""Normal signed-item ingestion retains the same optical observation and age."""
from copy import deepcopy
from contextlib import closing
from hashlib import sha256
from tempfile import TemporaryDirectory
from pathlib import Path
import json
from unittest import TestCase
from rockingest_guide_observer import __main__ as observer,engineering
from test_observer import SOURCE,EDITION,A,catalog,sectors,page,uid,ORIGINAL

def receipt(item,complete):
    view=item['appearances'][0]
    for h in view['holds']:
        if h['code']!='disconnected_numbered_markers':continue
        if complete:
            h['resolvedBy']={'contract':'rockingest.source-optical-hold-resolution.v1','code':h['code'],'issueSha256':sha256(observer.packed(h['detail']).encode()).hexdigest(),
                'traceRequirementId':view['traceRequirementId'],'geometrySha256':'f'*64,'sourceFactRevisionId':uid(60),'sourceFactRevisionSha256':'e'*64,
                'originalSha256':view['originalSha256'],'subjectId':item['sourceSubjectId'],'slot':view['slot'],'number':view['number'],'groupSize':3,
                'nativePixels':[1000,1000],'distanceNativePixels':6.0,'limitNativePixels':9.75,'mark':{'label':'8','colour':'green','x':.5,'y':.4,'radiusPixels':15.0}}
        else:h.pop('resolvedBy',None)
    return item

def item():
    return {'key':'d'*64,'kind':'entry','place':'Face','number':'8','name':'Unknown','sourceSubjectId':uid(50),'allViewsChecked':False,'holds':[],
        'evidence':[{'id':'b'*64,'kind':'source-image','appearanceKey':'c'*64,'originalSha256':'a'*64,'sourceSha256':'a'*64,'capability':'read-only-test'}],
        'appearances':[{'key':'c'*64,'slot':7,'number':'8','trace':'verified','visibility':'visible','traceRequirementId':uid(21),'originalSha256':'a'*64,
             'holds':[{'key':str(i)*64,'code':'disconnected_numbered_markers','kind':'appearance','locator':{},'detail':{'code':'disconnected_numbered_markers','point':[.5,i*.1]}} for i in range(1,4)]},
            {'key':'9'*64,'slot':42,'number':'8','trace':'blocked','visibility':'unresolved','traceRequirementId':uid(22),'originalSha256':'9'*64,
             'holds':[{'key':'8'*64,'code':'overlaid_photo_key_glyph_unlocated','kind':'appearance','detail':{'code':'overlaid_photo_key_glyph_unlocated'},'locator':{}}]}]}

class Test(TestCase):
    def test_resolve_replay_and_reopen_same_age_and_no_missing_glyph_clearance(self):
        with TemporaryDirectory() as root,closing(observer.database(Path(root)/'observer.sqlite')) as db,closing(engineering.writable(Path(root)/'work.sqlite')) as work:
            with db:
                source=catalog();source['items'][0].update(mediaType='application/zip',originalSha256=ORIGINAL)
                observer.discover_editions(db,source,0);r=db.execute('SELECT * FROM discovery WHERE source=?',(SOURCE,)).fetchone();observer.discover_sections(db,r,sectors(('Face',A)))
            section=lambda:db.execute("SELECT * FROM sections WHERE section='Face'").fetchone()
            def run(i,at,snap):
                with db:observer.section_updates(db,section(),page('Face',A,[i],snapshot=snap),at)
                with db:db.execute("UPDATE sections SET status='active' WHERE section='Face'")
            original=item();run(original,100,'a'*64)
            engineering.intake(work,db,100,64);self.assertEqual(work.execute('SELECT count(*) FROM work WHERE available=1').fetchone()[0],4)
            confirmed=receipt(deepcopy(original),True);run(confirmed,200,'b'*64)
            self.assertEqual([(r['key'][0],r['state'],r['first_seen']) for r in db.execute('SELECT key,state,first_seen FROM holds ORDER BY key')],[('1','resolved',100),('2','resolved',100),('3','resolved',100),('8','open',100)])
            engineering.intake(work,db,200,64);self.assertEqual(work.execute('SELECT count(*) FROM work WHERE available=1').fetchone()[0],1)
            self.assertEqual(work.execute("SELECT count(*) FROM events WHERE kind='resolved_by_verified_source_trace'").fetchone()[0],3)
            self.assertTrue(all(json.loads(r[0])['issue']['resolvedBy']['geometrySha256']=='f'*64 for r in work.execute("SELECT observation FROM work WHERE available=0")))
            count=db.execute('SELECT count(*) FROM history').fetchone()[0];run(confirmed,201,'b'*64);self.assertEqual(db.execute('SELECT count(*) FROM history').fetchone()[0],count)
            self.assertTrue(all(json.loads(r[0])['resolutionState']=='verified_source_trace' for r in db.execute("SELECT observation FROM holds WHERE state='resolved'")))
            crossed=deepcopy(confirmed);crossed['appearances'][0]['holds'][1]['resolvedBy']['originalSha256']='f'*64
            run(crossed,300,'c'*64);self.assertEqual(db.execute("SELECT count(*) FROM holds WHERE state='open'").fetchone()[0],4)
            self.assertEqual({r[0] for r in db.execute('SELECT first_seen FROM holds')},{100})
            self.assertEqual(db.execute("SELECT count(*) FROM history WHERE disposition='resolved_by_verified_source_trace'").fetchone()[0],3)
