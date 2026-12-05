"""Ordinary proposal selection and bounded source accounting regressions."""
from tempfile import TemporaryDirectory
from contextlib import closing
from pathlib import Path
from uuid import UUID
import json, unittest, subprocess, sys, os
from rockingest_guide_observer import proposals
from rockingest_guide_observer import __main__ as observer

def uid(n):return str(UUID(int=n))
def item(n):return format(n,'064x')

class SourceLiveness(unittest.TestCase):
    def setUp(self):
        self.directory=self.enterContext(TemporaryDirectory(prefix='guide-source-liveness-'))
        self.db=self.enterContext(closing(proposals.proposal_db(Path(self.directory)/'holds.sqlite')))

    def section(self,source,edition,section,inventory,status='active'):
        self.db.execute('INSERT INTO discovery(key,source,edition,status) VALUES(?,?,?,?) ON CONFLICT DO NOTHING',(f'{source}/{edition}',source,edition,status))
        self.db.execute('INSERT INTO observed_editions VALUES(?,?,?,?)',(source,edition,item(9),'application/pdf'))
        self.db.execute('INSERT INTO sections(source,edition,section,inventory,status) VALUES(?,?,?,?,?)',(source,edition,section,inventory,status))

    def hold(self,source,edition,section,inventory,key,age,attempt=None,state='open'):
        data={'inventoryId':inventory,'editionSha256':item(9),'hold':{'code':'grade_unresolved'}}
        self.db.execute('INSERT INTO holds VALUES(?,?,?,?,?,?,?,?,?,?,?)',(key,source,edition,section,age,age,attempt,age,state,json.dumps(data),item(1)))

    def test_current_source_not_starved_by_older_replaced_inventory(self):
        a,b,edition,new,old=(uid(n) for n in range(1,6))
        self.section(a,edition,'old changing section',new)
        self.section(b,edition,'ready independently',new)
        for n in range(100): self.hold(a,edition,'old changing section',old,item(n+20),n+1)
        self.hold(b,edition,'ready independently',new,item(300),200)
        proposals.choose_targets(self.db,300,'seed',0)
        keys=[x[0] for x in self.db.execute('SELECT key FROM proposal_targets')]
        self.assertEqual(keys,[item(300)])
        # The inactive historical observations are preserved, without silently
        # classifying them as resolved or resetting age.
        self.assertEqual(self.db.execute('SELECT count(*) FROM holds WHERE source=? AND state=\'open\'',(a,)).fetchone()[0],100)
        self.assertEqual(self.db.execute('SELECT min(first_seen) FROM holds WHERE source=?',(a,)).fetchone()[0],1)

    def test_old_queued_target_does_not_take_current_request(self):
        a,b,edition,new,old=(uid(n) for n in range(1,6))
        self.section(a,edition,'replaced',new);self.section(b,edition,'ready',new)
        for source,section,inventory,key,age in ((a,'replaced',old,item(20),1),(b,'ready',new,item(21),100)):
            self.hold(source,edition,section,inventory,key,age)
            case={'sourceId':source,'editionId':edition,'inventoryId':inventory,'section':section,'targetKey':key,'kind':'held','field':'grade'}
            proposals.target(self.db,case,age)
        self.assertEqual(proposals.fair_target(self.db,200)['key'],item(21))
        self.assertEqual(self.db.execute('SELECT count(*) FROM proposal_targets').fetchone()[0],2)

    def test_three_source_liveness_keeps_stale_and_missing_separate(self):
        a,b,c,edition,new,old=(uid(n) for n in range(1,7))
        self.section(a,edition,'replaced',new);self.section(b,edition,'ready',new)
        self.db.execute('INSERT INTO discovery(key,source,edition,status) VALUES(?,?,?,?)',(f'{c}/{edition}',c,edition,'active'))
        for source,section,inventory,n,attempt,state in ((a,'replaced',old,20,None,'open'),(a,'replaced',new,21,None,'refresh_pending'),
                (b,'ready',new,22,12,'open'),(b,'ready',new,23,None,'open'),(b,'ready',new,24,None,'review_pending')):
            self.hold(source,edition,section,inventory,item(n),1,attempt,state)
        self.hold(c,edition,'',None,item(25),1)
        for source,section,inventory in ((a,'replaced',old),(b,'ready',new)):
            self.db.execute('UPDATE sections SET last_complete=10 WHERE (source,edition,section)=(?,?,?)',(source,edition,section))
            self.db.execute('INSERT INTO review_item_scans VALUES(?,?,?,?,?,?,?,?)',(source,edition,section,inventory,item(11),item(9),3,5))
            self.db.execute('INSERT INTO capture_scans(source,edition,section,inventory,complete_snapshot) VALUES(?,?,?,?,?)',(source,edition,section,inventory,item(12)))
            self.db.execute('INSERT INTO review_plans VALUES(?,?,?,?,?,?,?,?,?)',(source,edition,section,inventory,item(12),item(11),proposals.review.POLICY,0,'{}'))
        status=observer.report(self.db,100,20)
        self.db.commit()
        command=[sys.executable,'-B','-m','rockingest_guide_observer','--state',str(Path(self.directory)/'holds.sqlite'),'--status','--overdue-seconds','60']
        cli=json.loads(subprocess.check_output(command,timeout=8,env=os.environ))
        self.assertEqual(cli['sourceScopes']['knownScopes'],3)
        self.assertEqual([r['sections']['currentOutputComplete'] for r in cli['sourceScopes']['scopes']],[0,1,0])
        self.assertEqual(status['sourceScopes']['knownScopes'],3)
        rows={x['sourceId']:x for x in status['sourceScopes']['scopes']}
        self.assertEqual(rows[a]['sections']['currentOutputComplete'],0)
        self.assertEqual(rows[a]['sections']['currentCaptureComplete'],0)
        self.assertEqual(rows[a]['sections']['currentReviewComplete'],0)
        self.assertEqual(rows[a]['holds']['historicalOrRefreshingUnresolved'],2)
        self.assertEqual(rows[b]['sections']['currentOutputComplete'],1)
        self.assertEqual(rows[b]['sections']['currentCaptureComplete'],1)
        self.assertEqual(rows[b]['sections']['currentReviewComplete'],1)
        self.assertEqual(rows[b]['holds']['currentUnresolved'],3)
        self.assertEqual(rows[b]['holds']['currentNeverAttempted'],1)
        self.assertEqual(rows[b]['holds']['currentDisputed'],1)
        self.assertEqual(rows[b]['holds']['currentOverdue'],3)
        self.assertEqual(rows[c]['sections']['known'],0)
        self.assertEqual(rows[c]['holds']['currentUnresolved'],1)  # terminal layout before any sector
        self.db.execute("UPDATE discovery SET status='scope_unavailable' WHERE source=?",(b,))
        withdrawn={x['sourceId']:x for x in observer.report(self.db,100,20)['sourceScopes']['scopes']}[b]
        self.assertEqual(withdrawn['holds']['currentUnresolved'],0)
        self.assertEqual(withdrawn['holds']['historicalOrRefreshingUnresolved'],3)
        self.assertEqual(withdrawn['sections']['currentOutputComplete'],0)

    def test_capture_target_status_uses_current_captured_snapshot(self):
        s,e,i=(uid(n) for n in range(1,4));section='ready'
        self.section(s,e,section,i)
        now=300;cap=item(10);previous=item(11);key=item(12)
        self.db.execute('INSERT INTO capture_scans(source,edition,section,inventory,complete_snapshot) VALUES(?,?,?,?,?)',(s,e,section,i,cap))
        case={'sourceId':s,'editionId':e,'inventoryId':i,'section':section,'targetKey':key,'kind':'held','field':'grade','sourceLocation':{'captureItemKey':item(13)}}
        proposals.target(self.db,case,now)
        self.db.execute('INSERT INTO proposal_admission VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',(item(14),s,e,section,i,previous,json.dumps(case),now,'eligible','current','sourceReason',key,None))
        get=lambda:observer.report(self.db,now,20)['sourceScopes']['scopes'][0]['proposalTargets']['current']
        self.assertEqual(get(),0)
        self.db.execute('UPDATE proposal_admission SET capture_snapshot=?',(cap,));self.assertEqual(get(),1)
        self.db.execute('UPDATE capture_scans SET complete_snapshot=NULL');self.assertEqual(get(),0)
