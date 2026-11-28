"""Climb progress survives unrelated work; isolated PostgreSQL only."""
import copy
import json
from unittest.mock import patch


def old_batch(work):
    """These tests pin ranking and fairness at the first batch shape (3 known + 1 discovery + 2 aged); the shape itself
    is tested at its own size (test_a_batch_keeps_its_ratios_and_the_oldest_their_aged_share)."""
    from unittest.mock import patch as _patch
    return _patch.multiple(work, KNOWN_SLOTS=3, DISCOVERY_SLOTS=1, AGED_SLOTS=2)

from rockingest_engine import climb_assessment as assessment
from rockingest_engine.db import connect, uid
from psycopg.types.json import Jsonb
from test_climb_delivery import ClimbDeliveryTests


class ClimbWorkflowTests(ClimbDeliveryTests):
    def test_overdue_technical_retry_with_new_receipts_gets_one_known_seat(self):
        from rockingest_engine import climb_requirements, climb_work
        from rockingest_engine.db import audit
        from test_engine import save_settings

        save_settings(self, {'configuration': {}, 'revision': 1})
        f = self.fixture()
        version, source, assembly = f['version'], f['source'], uid()
        with connect() as db, db.transaction(force_rollback=True):
            db.execute("UPDATE sources SET climb_workflow='legacy' WHERE climb_workflow<>'legacy'")
            db.execute('UPDATE sources SET climb_workflow=%s WHERE id=%s', (climb_work.POLICY, source))
            db.execute('UPDATE settings SET paused=false WHERE id=1')
            db.execute("""INSERT INTO climb_assemblies(id,version_id,climb_id,subject_id,dependency_sha256,candidate,state)
                VALUES(%s,%s,%s,%s,%s,'{}','pending')""", (assembly, version, uid(), f['subject'], 'a' * 64))

            def job(label, *, reason=None, hours=0, evidence='new', held=False):
                work_id = uid()
                state = 'failed' if reason == 'QueryCanceled' else 'pending'
                db.execute("""INSERT INTO climb_work(id,source_id,version_id,subject_id,assembly_id,state,blocker,
                    generation,queued_generation,completed_generation,retry_at) VALUES(%s,%s,%s,%s,%s,%s,%s,3,2,1,
                    CASE WHEN %s<>0 THEN now()-make_interval(hours=>%s) END)""",
                    (work_id, source, version, uid(), None if label == 'discovery' else assembly, state,
                     Jsonb([reason] if reason else []), hours, hours))
                if reason:
                    req = climb_requirements.require(db, version, label, 'source-evidence', {})
                    if evidence != 'open':
                        climb_requirements.finish(db, req['id'], 'verified', receipt={'fixture': label})
                    climb_requirements.attach(db, work_id, 2, [req])
                    checked = db.execute("SELECT now()-make_interval(hours=>%s) t",
                                         (0 if evidence == 'unchanged' else 4,)).fetchone()['t']
                    audit(db, None, 'rocksuite.climb_work.completed', work_id, {
                        'errors': ['source_review_held:fixture'] if held else ['awaiting_unverified_marking', 'pending_work:line'],
                        'receiptCheckStartedAt': checked.isoformat()})
                return work_id

            first = job('timeout', reason='QueryCanceled', hours=3)
            second = job('busy', reason=climb_work.SOURCE_BUSY, hours=2)
            job('owner', reason=climb_work.OWNER_UNAVAILABLE, hours=-1)
            job('held', reason=climb_work.SOURCE_BUSY, hours=6, held=True)
            job('unchecked', reason=climb_work.SOURCE_BUSY, hours=6, evidence='open')
            job('unchanged', reason=climb_work.SOURCE_BUSY, hours=6, evidence='unchanged')
            discovery = job('discovery')
            regular = {job(str(i)) for i in range(7)}

            def tickets():
                return {str(r['id']): r['priority'] for r in db.execute("""SELECT w.id,q.priority FROM climb_work w
                    JOIN dbos.workflow_status q ON q.workflow_uuid='complete-climb:'||w.id||':'||w.generation
                    WHERE w.version_id=%s AND q.status='ENQUEUED'""", (version,))}

            with patch('rockingest_engine.climb_discovery.maintain'), patch.object(climb_work, 'resume_details'):
                climb_work.maintain(db)
                issued = tickets()
                self.assertIn(discovery, issued)
                self.assertEqual({w for w,p in issued.items() if p == climb_work.PREEMPT_PRIORITY}, {first},
                                 'The overdue evidenced retry must receive a runnable ticket')
                self.assertEqual(len(regular & issued.keys()), 2)
                climb_work.maintain(db)
                self.assertNotEqual(tickets().get(second), climb_work.PREEMPT_PRIORITY)
                db.execute("UPDATE dbos.workflow_status SET status='SUCCESS' WHERE workflow_uuid=%s",
                           (f'complete-climb:{first}:3',))
                climb_work.maintain(db)
                self.assertEqual(tickets().get(second), climb_work.PREEMPT_PRIORITY)
            self.assertEqual(db.execute('SELECT count(*) n FROM climb_outbox WHERE version_id=%s',
                                        (version,)).fetchone()['n'], 0)

    def test_aged_pick_walks_past_nonblocking_questions_in_eligibility_order(self):
        from rockingest_engine import climb_aged, climb_requirements
        from rockingest_engine.db import add_unit

        f = self.fixture()
        version, work = f['version'], uid()
        with connect() as db, db.transaction(force_rollback=True):
            db.execute('''INSERT INTO climb_work(id,source_id,version_id,subject_id,state,
                generation,completed_generation,queued_generation) VALUES(%s,%s,%s,%s,'blocked',2,1,2)''',
                (work, f['source'], version, uid()))
            units = {}
            for key in ('unlinked', 'stale', 'optional', 'answered', 'first', 'second'):
                units[key] = add_unit(db, version, 'climb_assess', key, {})
                if key == 'unlinked':
                    continue
                requirement = climb_requirements.require(db, version, key, 'source-evidence', {}, work_ids=[units[key]])
                if key == 'answered':
                    climb_requirements.finish(db, requirement['id'], 'verified', receipt={'fixture': True})
                climb_requirements.attach(db, work, 1 if key == 'stale' else 2, [requirement], blocking=key != 'optional')
            db.execute("UPDATE units SET eligible_at=now()-interval '2 days' WHERE id=ANY(%s::uuid[])",
                       (list(units.values()),))
            picked = climb_aged.pick(db, version, ['climb_assess'])
            self.assertEqual(str(picked['id']), units['first'])
            db.execute("UPDATE units SET retry_at=now()+interval '1 hour' WHERE id=%s", (units['first'],))
            self.assertEqual(str(climb_aged.pick(db, version, ['climb_assess'])['id']), units['second'])

    def test_unchecked_original_gets_the_media_turn_for_its_current_climb(self):
        from rockingest_engine import climb_requirements, climb_work, climb_work_order, inference_lanes, media_seats
        from rockingest_engine.db import add_unit

        f = self.fixture()
        version, source, subject = f['version'], f['source'], f['subject']
        asset, other, climb, assembly = uid(), uid(), uid(), uid()
        fields = {'kind': 'PROBLEM', 'sources': [{'sourceId': source, 'subjectId': subject}],
                  'media': [{'assetId': asset, 'kind': 'TOPO', 'imageView': {'role': 'ORIGINAL', 'processing': 'PENDING'}}]}
        with connect() as db, db.transaction(force_rollback=True):
            db.execute("UPDATE sources SET climb_workflow='requirements-v1' WHERE id=%s", (source,))
            climb_work.discover(db, version)
            work = db.execute('SELECT id FROM climb_work WHERE version_id=%s AND subject_id=%s', (version, subject)).fetchone()['id']
            gates = ['unfinished_media:' + subject, 'pending_work:line']
            candidate = {'records': [{'id': climb, 'fields': fields}], 'errors': gates, 'dependencies': [subject]}
            db.execute("""INSERT INTO climb_assemblies(id,version_id,climb_id,subject_id,dependency_sha256,candidate,state)
                VALUES(%s,%s,%s,%s,%s,%s,'pending')""", (assembly, version, climb, subject, f['sha'], Jsonb(candidate)))
            db.execute("""UPDATE climb_work SET climb_id=%s,assembly_id=%s,state='blocked',blocker=%s,
                generation=2,queued_generation=2,completed_generation=1 WHERE id=%s""", (climb, assembly, Jsonb(gates), work))
            for key in (asset, other):
                req = climb_requirements.require(db, version, 'photo:'+key, 'photo-preparation', {'assetId': key})
                climb_requirements.attach(db, work, 1, [req], blocking=False)
            # The older check shares the neighbourhood and the verification shares the exact image.
            unrelated = add_unit(db, version, 'climb_photo_check', other, {'assetId': other})
            verification = add_unit(db, version, 'climb_topo_verify', uid(), {'assetId': asset})
            check = add_unit(db, version, 'climb_photo_check', asset, {'assetId': asset})
            self.assertEqual(inference_lanes.media_climbs(db, {'id': check}), 1, 'the pending original still needs identification')
            self.assertEqual(inference_lanes.media_climbs(db, {'id': unrelated}), 0)
            self.assertEqual(inference_lanes.media_climbs(db, {'id': verification}), 0)
            first = db.execute('SELECT * FROM units WHERE id=%s', (unrelated,)).fetchone()
            selected = climb_work_order.preparation(db, first, inference_lanes.MEDIA_KINDS, held={})
            self.assertEqual(str(selected['id']), check)
            self.assertEqual(inference_lanes.media_priority(db, selected), inference_lanes.waking_priority(1))

            def fresh():
                with patch.object(media_seats, '_check_consumers', {}):
                    return media_seats.photo_check_consumers(db, version)

            db.execute('UPDATE climb_work SET blocker=%s WHERE id=%s', (Jsonb(['unfinished_media:'+uid()]), work))
            self.assertEqual(fresh(), {}, 'a hold on another subject does not credit this image')
            db.execute('UPDATE climb_work SET blocker=%s WHERE id=%s', (Jsonb(gates), work))
            db.execute("UPDATE units SET error_code='operator_held:review' WHERE id=%s", (check,))
            self.assertEqual(fresh(), {})
            db.execute('UPDATE units SET error_code=NULL WHERE id=%s', (check,))
            db.execute('UPDATE sources SET climb_rollout_subjects=%s::uuid[] WHERE id=%s', ([uid()], source))
            self.assertEqual(fresh(), {})
            db.execute('UPDATE sources SET climb_rollout_subjects=NULL WHERE id=%s', (source,))
            self.assertEqual(fresh(), {check: [work]})
            db.execute('UPDATE climb_work SET completed_generation=2 WHERE id=%s', (work,))
            self.assertEqual(fresh(), {}, 'a new judgement drops the historical consumer')

    def test_fresh_parking_connection_preempts_only_its_sectors_last_blocker(self):
        from rockingest_engine import climb_work, sector_access
        from rockingest_engine.db import enqueue
        f = self.fixture()
        climb, sector_id, assembly = uid(), uid(), uid()
        route = self.add_fact({**f, 'subject': f['sector'], 'subject_kind': 'sector'}, 'approach_route',
                              {'schemaVersion': 1, 'name': None, 'directions': 'From parking P1 to the sector.',
                               'parking': {'name': 'Place P1', 'point': [-9.38, 38.78], 'where': 'Tapada'},
                               'metres': 950, 'minutes': None, 'line': None, 'lineOrigin': None,
                               'safetyStars': None, 'steepnessStars': None})
        blocker = ['sector_access_incomplete:parking_connection:' + sector_id]
        origin = {'subjectId': f['sector'], 'sourceId': f['source']}
        sector = {'id': sector_id, 'fields': {'kind': 'SECTOR', 'sources': [origin]}}
        with connect() as db, db.transaction(force_rollback=True):
            db.execute('UPDATE sources SET climb_workflow=%s WHERE id=%s', (climb_work.POLICY, f['source']))
            climb_work.discover(db, f['version'])
            work = db.execute('SELECT id FROM climb_work WHERE subject_id=%s', (f['subject'],)).fetchone()['id']
            db.execute('''INSERT INTO climb_assemblies(id,version_id,climb_id,subject_id,dependency_sha256,candidate,state)
                VALUES(%s,%s,%s,%s,%s,%s,'pending')''',
                (assembly, f['version'], climb, f['subject'], f['sha'], Jsonb({'records': [sector]})))
            db.execute('''UPDATE climb_work SET climb_id=%s,generation=3,queued_generation=2,completed_generation=1,
                assembly_id=%s,neighbourhood=%s,state='blocked',blocker=%s WHERE id=%s''',
                (climb, assembly, Jsonb({'sectorId': sector_id}), Jsonb(blocker), work))
            ticket = f'complete-climb:{work}:2'
            enqueue(db, 'complete_climb', ticket, [str(work), 2], queue='climbs')

            def priority():
                db.execute('UPDATE dbos.workflow_status SET priority=100 WHERE workflow_uuid=%s', (ticket,))
                climb_work.prioritize_pending(db)
                return db.execute('SELECT priority FROM dbos.workflow_status WHERE workflow_uuid=%s', (ticket,)).fetchone()['priority']

            def judged(when):
                db.execute('''INSERT INTO audit(action,resource_id,details) VALUES('rocksuite.climb_work.completed',%s,
                    jsonb_build_object('errors',%s::jsonb,'receiptCheckStartedAt',%s::timestamptz))''', (work, Jsonb(blocker), when))

            judged(db.execute("SELECT now()-interval '1 hour' AS at").fetchone()['at'])
            self.assertNotEqual(priority(), climb_work.PREEMPT_PRIORITY, 'a different reading produced this fact')
            db.execute('UPDATE facts SET recipe=%s WHERE id=%s', (sector_access.RECIPE, route['id']))
            self.assertEqual(priority(), climb_work.PREEMPT_PRIORITY)
            origin['subjectId'] = f['rock']
            db.execute('UPDATE climb_assemblies SET candidate=%s WHERE id=%s', (Jsonb({'records': [sector]}), assembly))
            self.assertNotEqual(priority(), climb_work.PREEMPT_PRIORITY, 'another subject owns the route')
            origin['subjectId'] = f['sector']
            db.execute('UPDATE climb_assemblies SET candidate=%s WHERE id=%s', (Jsonb({'records': [sector]}), assembly))
            db.execute('UPDATE climb_work SET blocker=%s WHERE id=%s', (Jsonb(blocker + ['pending_work:line']), work))
            self.assertNotEqual(priority(), climb_work.PREEMPT_PRIORITY, 'the climb still owes a line')
            db.execute('UPDATE climb_work SET blocker=%s WHERE id=%s', (Jsonb(blocker), work))
            db.execute('UPDATE facts SET removed=true WHERE id=%s', (route['id'],))
            self.assertNotEqual(priority(), climb_work.PREEMPT_PRIORITY, 'this route was withdrawn')
            db.execute('UPDATE facts SET removed=false WHERE id=%s', (route['id'],))
            judged(db.execute('SELECT clock_timestamp() AS at').fetchone()['at'])
            self.assertNotEqual(priority(), climb_work.PREEMPT_PRIORITY, 'the new connection has already been judged')
            self.assertEqual(db.execute('SELECT state,blocker FROM climb_work WHERE id=%s', (work,)).fetchone(),
                             {'state': 'blocked', 'blocker': blocker})

    def test_location_reassembly_waits_for_the_reviewed_revision_to_close(self):
        from rockingest_engine import climb_requirements, climb_work
        from rockingest_engine.db import add_unit, enqueue
        fixture = self.fixture()
        version = fixture['version']
        root, revision, climb = uid(), uid(), uid()
        blocker = ['recovery_stalled:location']
        with connect() as db, db.transaction(force_rollback=True):
            db.execute('UPDATE sources SET climb_workflow=%s WHERE id=%s', (climb_work.POLICY, fixture['source']))
            climb_work.discover(db, version)
            work = db.execute('SELECT id FROM climb_work WHERE subject_id=%s', (fixture['subject'],)).fetchone()['id']
            db.execute("""UPDATE climb_work SET climb_id=%s,generation=3,queued_generation=2,completed_generation=1,
                state='blocked',blocker=%s WHERE id=%s""", (climb, Jsonb(blocker), work))
            ticket = f'complete-climb:{work}:2'
            enqueue(db, 'complete_climb', ticket, [str(work), 2], queue='climbs')
            db.execute("INSERT INTO interpretation_runs(version_id,recipe,state) VALUES(%s,'fixture','active') ON CONFLICT DO NOTHING",
                       (version,))
            db.execute("""INSERT INTO interpretation_units(id,version_id,source_key,evidence_blob,page_ids,ordinal,state,revision_id)
                VALUES(%s,%s,%s,%s,'[]',1,'verifying',%s)""", (root, version, root, fixture['sha'], revision))
            review = add_unit(db, version, 'review_interpretation', uid(), {'rootId': root, 'revisionId': revision})
            db.execute("UPDATE units SET receipt='{}',completed_at=now() WHERE id=%s", (review,))
            req = climb_requirements.require(db, version, climb, 'omission:location', {}, work_ids=[review])
            climb_requirements.attach(db, work, 1, [req])

            def judged():
                db.execute("""INSERT INTO audit(action,resource_id,details) VALUES('rocksuite.climb_work.completed',%s,
                    jsonb_build_object('errors',%s::jsonb,'receiptCheckStartedAt',clock_timestamp()))""", (work, Jsonb(blocker)))

            def priority():
                db.execute("UPDATE dbos.workflow_status SET priority=100 WHERE workflow_uuid=%s", (ticket,))
                climb_work.prioritize_pending(db)
                return db.execute('SELECT priority FROM dbos.workflow_status WHERE workflow_uuid=%s', (ticket,)).fetchone()['priority']

            judged()
            self.assertNotEqual(priority(), climb_work.PREEMPT_PRIORITY)
            db.execute("UPDATE interpretation_units SET state='complete',completed_at=clock_timestamp(),revision_id=%s WHERE id=%s",
                       (uid(), root))
            self.assertNotEqual(priority(), climb_work.PREEMPT_PRIORITY, 'a different revision closed')
            db.execute("UPDATE interpretation_units SET revision_id=%s WHERE id=%s", (revision, root))
            busy = add_unit(db, version, 'repair_interpretation', uid(), {'rootId': root})
            self.assertNotEqual(priority(), climb_work.PREEMPT_PRIORITY, 'an open repair still owns the page')
            db.execute("UPDATE units SET receipt='{}',completed_at=clock_timestamp() WHERE id=%s", (busy,))
            self.assertEqual(priority(), climb_work.PREEMPT_PRIORITY)
            judged()
            self.assertNotEqual(priority(), climb_work.PREEMPT_PRIORITY, 'the closure has already been judged')
            self.assertEqual(db.execute('SELECT state,receipt FROM climb_requirements WHERE id=%s', (req['id'],)).fetchone(),
                             {'state': 'pending', 'receipt': None})

    def test_satisfied_photo_requirements_stop_old_reviews_without_hiding_unfinished_work(self):
        from rockingest_engine import climb_work as work,climb_requirements as requirements,climb_work_order as ordering
        from rockingest_engine.db import add_unit
        f=self.fixture()
        with connect() as db:
            db.execute('UPDATE sources SET climb_workflow=%s WHERE id=%s',(work.POLICY,f['source']))
            work.discover(db,f['version'])
            job=db.execute('SELECT * FROM climb_work WHERE subject_id=%s',(f['subject'],)).fetchone()
            photo=requirements.require(db,f['version'],'photo:shared','photo-preparation',{'assetId':'shared-photo'})
            staged=requirements.require(db,f['version'],'asset:shared','media-staging',{'assetId':'shared-photo'})
            needed=requirements.require(db,f['version'],'photo:unfinished','photo-preparation',{'assetId':'unfinished-photo'})
            requirements.attach(db,job['id'],job['generation'],[photo,staged,needed])
            db.execute('UPDATE climb_work SET queued_generation=generation WHERE id=%s',(job['id'],))
            # More obsolete subset reviews than the scheduler window must not
            # hide the next genuinely unfinished photograph.
            old=[add_unit(db,f['version'],'climb_topo_verify','old-photo:'+str(n),
                {'assetId':'shared-photo'}) for n in range(260)]
            fresh=add_unit(db,f['version'],'climb_topo_verify','unfinished-photo',{'assetId':'unfinished-photo'})
            original=db.execute('SELECT * FROM units WHERE id=%s',(old[0],)).fetchone()
            def admitted():
                sql=db.execute(f'SELECT {work.preparation_sql()} ok FROM units u WHERE u.id=%s',(old[0],)).fetchone()['ok']
                return sql,bool(work.eligible_units(db,[original]))
            self.assertEqual(admitted(),(True,True))
            proof={'independentVerificationId':uid()}
            requirements.finish(db,photo['id'],'verified',receipt=proof)
            self.assertEqual(admitted(),(True,True),'A current unstaged consumer still needs asset work')
            requirements.finish(db,staged['id'],'verified',receipt={'assetReceiptId':uid()})
            self.assertEqual(admitted(),(False,False),'A retained satisfied asset must not keep obsolete reviews runnable')
            selected=ordering.preparation(db,original,['climb_topo_verify'])
            self.assertEqual(str(selected['id']),fresh,'Apply readiness before the bounded scheduler window')
            self.assertEqual(db.execute('SELECT * FROM units WHERE id=%s',(old[0],)).fetchone(),original,
                             'No input, receipt, attempt or retry is rewritten')
            current=db.execute('SELECT * FROM climb_requirements WHERE id=%s',(photo['id'],)).fetchone()
            requirements.native_status(db,current,False,None)
            self.assertEqual(admitted(),(True,True),'Revoked native proof must reopen the ordinary work')
            requirements.native_status(db,current,True,proof)
            self.assertEqual(admitted(),(False,False))
            explicit=requirements.require(db,f['version'],'explicit:recheck','source-evidence',{},work_ids=[old[0]])
            requirements.attach(db,job['id'],job['generation'],[explicit])
            self.assertEqual(admitted(),(True,True),'A current explicit work binding keeps its authority')

    def test_queued_generation_keeps_requirements_actionable_until_their_replacement(self):
        from rockingest_engine import climb_work as work,climb_requirements as requirements,climb_reporting
        from rockingest_engine.db import add_unit
        f=self.fixture()
        with connect() as db:
            db.execute('UPDATE sources SET climb_workflow=%s WHERE id=%s',(work.POLICY,f['source']))
            work.discover(db,f['version'])
            job=db.execute('SELECT * FROM climb_work WHERE subject_id=%s',(f['subject'],)).fetchone()
            unit=add_unit(db,f['version'],'climb_assess','queued-gap:'+uid(),{})
            old=requirements.require(db,f['version'],'native:queued-gap','native',
                {'rootId':uid(),'target':'entity:rock'},work_ids=[unit])
            late=requirements.require(db,f['version'],'late:queued-gap','source-evidence',{})
            requirements.attach(db,job['id'],1,[old,late])
            db.execute("UPDATE climb_work SET state='blocked',generation=2,completed_generation=1,queued_generation=2 WHERE id=%s",(job['id'],))
            row=db.execute('SELECT * FROM units WHERE id=%s',(unit,)).fetchone()

            def admitted():
                sql=db.execute(f'SELECT {work.preparation_sql()} ok FROM units u WHERE u.id=%s',(unit,)).fetchone()['ok']
                return sql,bool(work.eligible_units(db,[row]))
            self.assertEqual(admitted(),(True,True),'enqueue must not hide pending provider work')
            schedule=work.scheduling_rows(db,[f['version']])
            self.assertIn(old['input']['rootId'],schedule[0]['required_work'])
            status=climb_reporting.summary(db,f['source'],f['version'])
            self.assertIn('native:1',status['issues'][0]['reasons'])
            work.changed(db,f['version'],unit_id=unit)
            self.assertEqual(db.execute('SELECT generation FROM climb_work WHERE id=%s',(job['id'],)).fetchone()['generation'],3)
            requirements.finish(db,old['id'],'verified',receipt={'independentVerificationId':uid()})
            self.assertEqual(db.execute('SELECT generation FROM climb_work WHERE id=%s',(job['id'],)).fetchone()['generation'],4)

            replacement=requirements.require(db,f['version'],'replacement:queued-gap','source-evidence',{})
            requirements.attach(db,job['id'],2,[replacement])
            self.assertEqual(admitted(),(False,False),'superseded requirements must stop admitting old work')
            requirements.finish(db,late['id'],'verified',receipt={'independentVerificationId':uid()})
            self.assertEqual(db.execute('SELECT generation FROM climb_work WHERE id=%s',(job['id'],)).fetchone()['generation'],4,
                             'a late result for a superseded requirement must not wake this climb')
            with self.assertRaisesRegex(ValueError,'climb_requirements_pending'):
                requirements.manifest(db,job['id'],2)
            # A generation can finish with no requirements. Never fall back to
            # older dependencies after that completion boundary has advanced.
            db.execute('UPDATE climb_work SET completed_generation=3,queued_generation=4 WHERE id=%s',(job['id'],))
            requirements.finish(db,replacement['id'],'verified',receipt={'independentVerificationId':uid()})
            self.assertEqual(db.execute('SELECT generation FROM climb_work WHERE id=%s',(job['id'],)).fetchone()['generation'],4)

    def test_unchanged_discovery_does_not_lock_a_climb_being_completed(self):
        from rockingest_engine import climb_work as work
        f=self.fixture()
        with connect() as db:
            work.discover(db,f['version'])
            job=db.execute('SELECT * FROM climb_work WHERE subject_id=%s',(f['subject'],)).fetchone()
        with connect() as completing:
            completing.execute('SELECT id FROM climb_work WHERE id=%s FOR UPDATE',(job['id'],))
            with connect() as discovering:
                discovering.execute("SET LOCAL lock_timeout='100ms'")
                work.discover(discovering,f['version'])
                self.assertEqual(discovering.execute('SELECT generation FROM climb_work WHERE id=%s',(job['id'],)).fetchone()['generation'],1)

    def test_pending_completion_coalesces_events_and_keeps_an_admission_for_unseen_climbs(self):
        from rockingest_engine import climb_work as work
        from rockingest_engine.db import enqueue
        from test_engine import save_settings
        save_settings(self,{'configuration':{},'revision':1})
        f=self.fixture();others=[self.fixture(f) for _ in range(5)]
        with connect() as db:
            db.execute("UPDATE sources SET climb_workflow='legacy' WHERE climb_workflow<>'legacy'")
            db.execute('UPDATE settings SET paused=false WHERE id=1')
            db.execute('UPDATE sources SET climb_workflow=%s WHERE id=%s',(work.POLICY,f['source']))
            work.discover(db,f['version'])
            jobs={str(r['subject_id']):r for r in db.execute('SELECT * FROM climb_work WHERE version_id=%s',(f['version'],))}
            busy=jobs[f['subject']];key=f"complete-climb:{busy['id']}:1"
            enqueue(db,'complete_climb',key,[str(busy['id']),1],queue='climbs')
            db.execute('UPDATE climb_work SET generation=9,queued_generation=1 WHERE id=%s',(busy['id'],))
            # Existing blocked assemblies compete against one undiscovered climb.
            assembly=uid()
            db.execute("INSERT INTO climb_assemblies(id,version_id,climb_id,subject_id,dependency_sha256,candidate,state) VALUES(%s,%s,%s,%s,%s,'{}','pending')",
                       (assembly,f['version'],uid(),f['subject'],'a'*64))
            for other in others[:4]:
                db.execute('UPDATE climb_work SET assembly_id=%s WHERE id=%s',(assembly,jobs[other['subject']]['id']))
            with patch('rockingest_engine.climb_discovery.maintain'),patch.object(work,'resume_details'):
                work.maintain(db)
            current=list(db.execute('SELECT * FROM climb_work WHERE version_id=%s',(f['version'],)))
            self.assertEqual(next(r for r in current if r['id']==busy['id'])['queued_generation'],1)
            queued=[r for r in current if r['id']!=busy['id'] and r['queued_generation']==1]
            self.assertEqual(len(queued),4)
            self.assertIn(jobs[others[-1]['subject']]['id'],[r['id'] for r in queued])
            self.assertEqual(db.execute("SELECT count(*) n FROM dbos.workflow_status WHERE workflow_uuid LIKE %s",(f"complete-climb:{busy['id']}:%",)).fetchone()['n'],1)
            db.rollback()

    def test_a_climb_woken_every_pass_still_gets_the_aged_turn_by_its_last_judgement(self):
        # Cabo da Roca, 2026-11-21: 417 woken climbs with many blockers, ~18 wakes each since their last judgement. The aged
        # admission ordered by updated_at, which every wake sets, so they never looked untouched and none was admitted.
        from rockingest_engine import climb_work as work
        from rockingest_engine.db import audit
        from test_engine import save_settings
        save_settings(self,{'configuration':{},'revision':1})
        f=self.fixture();others=[self.fixture(f) for _ in range(5)]
        with connect() as db:
            db.execute("UPDATE sources SET climb_workflow='legacy' WHERE climb_workflow<>'legacy'")
            db.execute('UPDATE settings SET paused=false WHERE id=1')
            db.execute('UPDATE sources SET climb_workflow=%s WHERE id=%s',(work.POLICY,f['source']))
            work.discover(db,f['version'])
            jobs={str(r['subject_id']):r for r in db.execute('SELECT * FROM climb_work WHERE version_id=%s',(f['version'],))}
            assembly=uid()
            db.execute("INSERT INTO climb_assemblies(id,version_id,climb_id,subject_id,dependency_sha256,candidate,state) VALUES(%s,%s,%s,%s,%s,'{}','pending')",
                       (assembly,f['version'],uid(),f['subject'],'a'*64))
            woken=jobs[f['subject']]['id'];fresh=[jobs[o['subject']]['id'] for o in others[:4]];found=jobs[others[4]['subject']]['id']
            # Four climbs judged just now, untouched since an hour ago, with one blocker: the known lane takes three.
            for job in fresh:
                db.execute("""UPDATE climb_work SET generation=3,queued_generation=2,completed_generation=2,assembly_id=%s,
                    blocker='["a"]',updated_at=now()-interval '1 hour',created_at=now()-interval '1 day' WHERE id=%s""",(assembly,job))
                audit(db,None,'rocksuite.climb_work.completed',job,{'generation':2,'state':'blocked'})
            # Judged two hours ago, woken on every pass since (updated_at now), four blockers.
            db.execute("""UPDATE climb_work SET generation=21,queued_generation=2,completed_generation=2,assembly_id=%s,
                blocker='["a","b","c","d"]',updated_at=now(),created_at=now()-interval '1 day' WHERE id=%s""",(assembly,woken))
            audit(db,None,'rocksuite.climb_work.completed',woken,{'generation':2,'state':'blocked'})
            db.execute("UPDATE audit SET created_at=now()-interval '2 hours' WHERE resource_id=%s AND action='rocksuite.climb_work.completed'",(woken,))
            db.execute('UPDATE climb_work SET generation=1,queued_generation=0 WHERE id=%s',(found,))  # the discovery lane's
            with patch('rockingest_engine.climb_discovery.maintain'),patch.object(work,'resume_details'):
                work.maintain(db)
            queued={r['id'] for r in db.execute('SELECT id FROM climb_work WHERE version_id=%s AND queued_generation=generation',(f['version'],))}
            self.assertIn(woken,queued,'judged longest ago: the aged turn, however often it was woken since')
            self.assertEqual(len(queued&set(fresh)),3,'the known lane still takes three; the fourth, judged now, is not aged')
            self.assertIn(found,queued)
            db.rollback()

    def test_a_reading_with_no_current_fact_waits_without_being_completed_again(self):
        from rockingest_engine import climb_work as work
        f=self.fixture();other=self.fixture(f);outside=self.fixture()
        with connect() as db:
            db.execute("UPDATE sources SET climb_workflow='legacy' WHERE climb_workflow<>'legacy'")
            db.execute('UPDATE settings SET paused=false WHERE id=1')
            db.execute('UPDATE sources SET climb_workflow=%s WHERE id=%s',(work.POLICY,f['source']))
            work.discover(db,f['version'])
            jobs={str(r['subject_id']):r for r in db.execute('SELECT * FROM climb_work WHERE version_id=%s',(f['version'],))}
            for climb in (f,other):
                db.execute("""UPDATE climb_work SET state='waiting',blocker='["source_definition_pending"]',
                    generation=5,queued_generation=4,completed_generation=4 WHERE id=%s""",(jobs[climb['subject']]['id'],))
            # The other reading's facts were all superseded: nothing can define it any more.
            db.execute("""UPDATE facts SET superseded=true WHERE subject_key IN (SELECT entity_key FROM source_entity_bindings
                WHERE source_subject_id=%s)""",(other['subject'],))
            # This row matches the same binding key but belongs to a different version.
            db.execute('UPDATE facts SET subject_key=%s WHERE id=%s AND version_id=%s',
                       (other['subject'],outside['fact']['id'],outside['version']))
            with patch('rockingest_engine.climb_discovery.maintain'),patch.object(work,'resume_details'):
                work.maintain(db)
            queued={str(r['subject_id']):r['queued_generation'] for r in db.execute('SELECT * FROM climb_work WHERE version_id=%s',(f['version'],))}
            self.assertEqual(queued[f['subject']],5,'a reading with current facts is completed again')
            self.assertEqual(queued[other['subject']],4,'a same-subject fact from another version does not revive it')
            db.execute("""UPDATE facts SET superseded=false,removed=true WHERE version_id=%s AND subject_key IN (
                SELECT entity_key FROM source_entity_bindings WHERE source_subject_id=%s)""",(f['version'],other['subject']))
            with patch('rockingest_engine.climb_discovery.maintain'),patch.object(work,'resume_details'):
                work.maintain(db)
            self.assertEqual(db.execute('SELECT queued_generation FROM climb_work WHERE id=%s',
                (jobs[other['subject']]['id'],)).fetchone()['queued_generation'],4,'removed facts do not revive it')
            db.execute("""UPDATE facts SET removed=false WHERE version_id=%s AND subject_key IN (
                SELECT entity_key FROM source_entity_bindings WHERE source_subject_id=%s)""",(f['version'],other['subject']))
            with patch('rockingest_engine.climb_discovery.maintain'),patch.object(work,'resume_details'):
                work.maintain(db)
            self.assertEqual(db.execute('SELECT queued_generation FROM climb_work WHERE id=%s',(jobs[other['subject']]['id'],)).fetchone()['queued_generation'],5,
                             'once a fact of it is current again it is due at once')
            db.rollback()

    def test_a_held_source_tickets_no_climb_until_its_release(self):
        # Cabo da Roca, held for a correction on 2026-11-20 and read on: its woken climbs took ~60% of the serial lane
        # only to return at the hold.
        from rockingest_engine import climb_work as work
        from rockingest_engine.source_rebuild import change
        held=self.fixture();free=self.fixture()
        with connect() as db:
            db.execute("UPDATE sources SET climb_workflow='legacy' WHERE climb_workflow<>'legacy'")
            db.execute('UPDATE settings SET paused=false WHERE id=1')
            db.execute('UPDATE sources SET climb_workflow=%s WHERE id=ANY(%s::uuid[])',(work.POLICY,[held['source'],free['source']]))
            for climb in (held,free):
                work.discover(db,climb['version'])
                db.execute("""UPDATE climb_work SET state='waiting',blocker='[]',generation=5,queued_generation=4,
                    completed_generation=4 WHERE version_id=%s""",(climb['version'],))
            request_id=uid()
            change(db,'hold',held['source'],request_id,None,'Explicit operator source rebuild')
            queued=lambda climb:[r['queued_generation'] for r in db.execute(
                'SELECT queued_generation FROM climb_work WHERE version_id=%s',(climb['version'],))]
            with patch('rockingest_engine.climb_discovery.maintain'),patch.object(work,'resume_details'):
                work.maintain(db)
            self.assertTrue(queued(free) and set(queued(free))=={5},'a source not held is admitted')
            self.assertEqual(set(queued(held)),{4},'a held source gets no ticket')
            self.assertEqual(db.execute("""SELECT count(*) n FROM dbos.workflow_status q JOIN climb_work w
                ON q.workflow_uuid LIKE 'complete-climb:'||w.id||':%%' WHERE w.version_id=%s""",(held['version'],)).fetchone()['n'],0)
            change(db,'release',held['source'],request_id,None,'Explicit operator source rebuild')
            with patch('rockingest_engine.climb_discovery.maintain'),patch.object(work,'resume_details'):
                work.maintain(db)
            self.assertTrue(all(q>=5 for q in queued(held)),'released, its woken climbs are admitted')
            db.rollback()

    def test_a_held_completion_returns_without_waiting_for_its_climbs_row(self):
        # A wake of a held source can hold its climbs' rows for seconds; a ticket admitted before the hold returns at once.
        import threading
        from rockingest_engine import climb_work as work
        from rockingest_engine.source_rebuild import change
        f=self.fixture()
        with connect() as db:
            db.execute('UPDATE sources SET climb_workflow=%s WHERE id=%s',(work.POLICY,f['source']))
            work.discover(db,f['version'])
            job=db.execute('SELECT * FROM climb_work WHERE version_id=%s ORDER BY id LIMIT 1',(f['version'],)).fetchone()
            db.execute("UPDATE climb_work SET state='queued',generation=5,queued_generation=5 WHERE id=%s",(job['id'],))
            change(db,'hold',f['source'],uid(),None,'Explicit operator source rebuild')
        done=threading.Event()
        with connect() as waking:
            waking.execute('SELECT id FROM climb_work WHERE id=%s FOR UPDATE',(job['id'],))
            thread=threading.Thread(target=lambda:(work._complete(job['id'],5),done.set()))
            thread.start();thread.join(10)
            self.assertTrue(done.is_set(),'a held completion does not wait for the row a wake holds')
        thread.join(30)
        with connect() as db:
            row=db.execute('SELECT completed_generation FROM climb_work WHERE id=%s',(job['id'],)).fetchone()
            self.assertLess(row['completed_generation'],5,'nothing completed while held')

    def test_queued_completion_consumes_latest_generation_and_old_invocations_do_no_work(self):
        from rockingest_engine import climb_work as work,climb_assembly as assembly
        f=self.fixture();_,_,owner,_=self.candidate(f)
        with connect() as db:
            db.execute('UPDATE sources SET climb_workflow=%s WHERE id=%s',(work.POLICY,f['source']))
            work.discover(db,f['version'])
            job=db.execute('SELECT * FROM climb_work WHERE subject_id=%s',(f['subject'],)).fetchone()
            db.execute('UPDATE climb_work SET generation=9,queued_generation=6 WHERE id=%s',(job['id'],))
        with patch.object(assembly,'_snapshot_text',return_value=json.dumps(owner)):
            work.complete(str(job['id']),1)
        with connect() as db:
            row=db.execute('SELECT * FROM climb_work WHERE id=%s',(job['id'],)).fetchone()
            self.assertEqual(row['completed_generation'],9)
            self.assertEqual(row['queued_generation'],9)
            edges=db.execute('SELECT DISTINCT generation FROM climb_dependencies WHERE work_id=%s',(job['id'],)).fetchall()
            self.assertEqual([e['generation'] for e in edges],[9])
        with patch.object(assembly,'_snapshot_text',side_effect=AssertionError('Obsolete invocation must do no work')):
            work.complete(str(job['id']),2)
            work.complete(str(job['id']),6)

    def test_a_source_busy_with_its_automatic_review_is_a_wait_not_a_failure(self):
        # sidecar-e7, 2026-11-20: review_context's SKIP LOCKED showed the climb failed for ~30 s and b9's alarm fired.
        from rockingest_engine import climb_work as work,climb_assembly as assembly,auto_publish
        f=self.fixture();_,_,owner,_=self.candidate(f)
        with connect() as db:
            db.execute('UPDATE sources SET climb_workflow=%s WHERE id=%s',(work.POLICY,f['source']))
            work.discover(db,f['version'])
            job=db.execute('SELECT * FROM climb_work WHERE subject_id=%s',(f['subject'],)).fetchone()
        with patch.object(assembly,'_snapshot_text',return_value=json.dumps(owner)),\
             patch.object(auto_publish,'review_context',side_effect=ValueError(work.SOURCE_BUSY)) as first:
            work.complete(str(job['id']),job['generation'])
            self.assertFalse(first.call_args.kwargs.get('retry_busy'))
        with connect() as db:
            row=db.execute('SELECT *,retry_at>now() later FROM climb_work WHERE id=%s',(job['id'],)).fetchone()
            self.assertEqual((row['state'],row['blocker']),('pending',[work.SOURCE_BUSY]))
            self.assertTrue(row['later'],'tried again shortly')
            self.assertGreater(row['generation'],row['completed_generation'],'and due again then')
            self.assertEqual(row['attempts'],job['attempts'],'a wait is not an attempt')
            self.assertFalse(db.execute("SELECT 1 FROM audit WHERE resource_id=%s AND action='rocksuite.climb_work.failed'",(job['id'],)).fetchone())
        with patch.object(assembly,'_snapshot_text',return_value=json.dumps(owner)),\
             patch.object(auto_publish,'review_context',side_effect=ValueError('another_error')) as retry:
            with self.assertRaisesRegex(ValueError,'another_error'):
                work.complete(str(job['id']),row['generation'])
            self.assertTrue(retry.call_args.kwargs.get('retry_busy'), 'A deferred review must get a bounded source-lock turn')

    def test_a_busy_photo_proof_lock_defers_an_old_ticket_past_its_claimed_generation(self):
        from rockingest_engine import climb_assets, climb_work
        f = self.fixture()
        job = {'id': uid(), 'generation': 11}
        photo = {'kind': 'PHOTO', 'assetId': uid(), 'subjectId': f['subject'], 'sourcePages': [1]}
        with connect() as db:
            db.execute('''INSERT INTO climb_work(id,source_id,version_id,subject_id,state,generation,
                queued_generation,completed_generation) VALUES(%s,%s,%s,%s,'running',11,11,1)''',
                (job['id'], f['source'], f['version'], f['subject']))
        with connect() as holder:
            holder.execute('SELECT id FROM versions WHERE id=%s FOR NO KEY UPDATE', (f['version'],))
            with self.assertRaises(Exception) as raised, connect() as follower:
                follower.execute("SET LOCAL statement_timeout='2400ms'")
                climb_assets.bind_requirements(follower, f['version'], job, [photo])
            with connect() as db:
                self.assertFalse(climb_work.record_failure(db, job['id'], 3, raised.exception))
                row = db.execute('SELECT *,retry_at>now() AS later FROM climb_work WHERE id=%s',
                                 (job['id'],)).fetchone()
                self.assertEqual((row['state'], row['blocker'], row['attempts'], row['later']),
                                 ('pending', [climb_work.SOURCE_BUSY], 0, True))
                self.assertEqual((row['queued_generation'], row['generation']), (11, 12))
                self.assertFalse(db.execute('SELECT 1 FROM climb_dependencies WHERE work_id=%s', (job['id'],)).fetchone())
                self.assertFalse(db.execute("SELECT 1 FROM audit WHERE resource_id=%s AND action='rocksuite.climb_work.failed'",
                                            (job['id'],)).fetchone())

    def test_an_owner_wait_on_an_old_ticket_leaves_an_admissible_generation(self):
        from rockingest_engine import climb_assembly, climb_work
        f = self.fixture()
        with connect() as db, db.transaction(force_rollback=True):
            job = uid()
            db.execute('''INSERT INTO climb_work(id,source_id,version_id,subject_id,state,generation,
                queued_generation,completed_generation) VALUES(%s,%s,%s,%s,'running',11,11,1)''',
                (job, f['source'], f['version'], f['subject']))
            error = climb_assembly.OwnerUnavailable(climb_work.OWNER_UNAVAILABLE)
            self.assertFalse(climb_work.record_failure(db, job, 3, error))
            row = db.execute('SELECT * FROM climb_work WHERE id=%s', (job,)).fetchone()
            self.assertEqual((row['state'], row['attempts'], row['blocker']), ('pending', 0, [climb_work.OWNER_UNAVAILABLE]))
            self.assertGreater(row['generation'], row['queued_generation'])

    def test_completion_batch_finishes_known_work_without_starving_discovery(self):
        from rockingest_engine import climb_work as work
        from rockingest_engine.db import enqueue
        from test_engine import save_settings
        save_settings(self,{'configuration':{},'revision':1})
        f=self.fixture(); fixtures=[f,*[self.fixture(f) for _ in range(9)]]
        with connect() as db:
            db.execute("UPDATE sources SET climb_workflow='legacy' WHERE climb_workflow<>'legacy'")
            db.execute('UPDATE sources SET climb_workflow=%s WHERE id=%s',(work.POLICY,f['source']))
            work.discover(db,f['version'])
            jobs={str(r['subject_id']):r for r in db.execute('SELECT * FROM climb_work WHERE version_id=%s',(f['version'],))}
            assembly=uid()
            db.execute("INSERT INTO climb_assemblies(id,version_id,climb_id,subject_id,dependency_sha256,candidate,state) VALUES(%s,%s,%s,%s,%s,'{}','pending')",
                       (assembly,f['version'],uid(),f['subject'],'a'*64))
            ready_assembly=uid()
            db.execute("INSERT INTO climb_assemblies(id,version_id,climb_id,subject_id,dependency_sha256,candidate,state) VALUES(%s,%s,%s,%s,%s,'{}','ready')",
                       (ready_assembly,f['version'],uid(),fixtures[6]['subject'],'b'*64))
            tickets=[]
            for index,fixture in enumerate(fixtures):
                job=jobs[fixture['subject']]; key=f"complete-climb:{job['id']}:1"; tickets.append(key)
                enqueue(db,'complete_climb',key,[str(job['id']),1],queue='climbs')
                blockers=['waiting'] * (0 if index==7 else index+1)
                db.execute("UPDATE climb_work SET queued_generation=1,assembly_id=%s,state=%s,blocker=%s WHERE id=%s",
                    (assembly if index>=2 else None,'ready' if index==7 else 'blocked',Jsonb(blockers),job['id']))
                if index==6:
                    # A technical failure after assembly is ready must not
                    # rotate behind unchanged semantic blockers indefinitely.
                    db.execute("UPDATE climb_work SET state='failed',assembly_id=%s,attempts=3 WHERE id=%s",
                               (ready_assembly,job['id']))
                db.execute('UPDATE dbos.workflow_status SET created_at=created_at+%s WHERE workflow_uuid=%s',(index,key))
            # A running invocation and a delayed retry keep their exact metadata.
            db.execute("UPDATE dbos.workflow_status SET status='PENDING',priority=7 WHERE workflow_uuid=%s",(tickets[8],))
            db.execute("UPDATE dbos.workflow_status SET status='DELAYED',priority=8,delay_until_epoch_ms=9999999999999 WHERE workflow_uuid=%s",(tickets[9],))
            def saved():
                return {r['workflow_uuid']:dict(r) for r in db.execute('SELECT * FROM dbos.workflow_status WHERE workflow_uuid=ANY(%s)',(tickets,))}
            def prioritize():
                with patch('rockingest_engine.climb_discovery.maintain'),patch.object(work,'resume_details'),old_batch(work):
                    work.maintain(db)
            before=saved()
            prioritize()
            after=saved()
            chosen={key for key,row in after.items() if row['priority']==1}
            self.assertEqual(chosen,{tickets[0],tickets[2],tickets[6],tickets[7]},
                'A ready climb, its due technical retry and cheap known work share the batch with discovery')
            self.assertEqual(db.execute('SELECT state,attempts FROM climb_work WHERE id=%s',
                (jobs[fixtures[6]['subject']]['id'],)).fetchone(),{'state':'failed','attempts':3})
            for key,row in after.items():
                self.assertEqual({k:v for k,v in row.items() if k!='priority'},
                                 {k:v for k,v in before[key].items() if k!='priority'})
            self.assertEqual(after[tickets[8]],before[tickets[8]])
            self.assertEqual(after[tickets[9]],before[tickets[9]])
            prioritize()
            self.assertEqual(saved(),after,'An unconsumed batch is not refilled or rewritten')
            # Even after its known jobs finish, the reserved discovery ticket
            # must start before another batch can jump ahead of it.
            db.execute("UPDATE dbos.workflow_status SET status='SUCCESS' WHERE workflow_uuid=ANY(%s)",
                       (list(chosen-{tickets[0]}),))
            prioritize()
            self.assertEqual({key for key,row in saved().items() if row['priority']==1 and row['status']=='ENQUEUED'}, {tickets[0]})
            db.execute("UPDATE dbos.workflow_status SET status='SUCCESS' WHERE workflow_uuid=%s",(tickets[0],))
            prioritize()
            next_batch={key for key,row in saved().items() if row['priority']==1 and row['status']=='ENQUEUED'}
            self.assertEqual(next_batch,{tickets[1],tickets[3],tickets[4],tickets[5]})
            self.assertEqual(db.execute('SELECT count(*) n FROM climb_outbox WHERE version_id=%s',(f['version'],)).fetchone()['n'],0)
            db.rollback()

    def test_due_discovery_retry_uses_its_reserved_slot_before_unseen_empty_blockers(self):
        from rockingest_engine import climb_work as work
        from rockingest_engine.db import enqueue
        f=self.fixture();fixtures=[f,*[self.fixture(f) for _ in range(8)]]
        with connect() as db,db.transaction(force_rollback=True):
            db.execute("UPDATE sources SET climb_workflow='legacy' WHERE climb_workflow<>'legacy'")
            db.execute('UPDATE sources SET climb_workflow=%s WHERE id=%s',(work.POLICY,f['source']))
            work.discover(db,f['version'])
            jobs={str(r['subject_id']):r for r in db.execute('SELECT * FROM climb_work WHERE version_id=%s',(f['version'],))}
            assembly=uid()
            db.execute("INSERT INTO climb_assemblies(id,version_id,climb_id,subject_id,dependency_sha256,candidate,state) VALUES(%s,%s,%s,%s,%s,'{}','pending')",
                       (assembly,f['version'],uid(),f['subject'],'a'*64))
            tickets=[]
            for n,fixture in enumerate(fixtures):
                job=jobs[fixture['subject']];key=f"complete-climb:{job['id']}:1";tickets.append(key)
                enqueue(db,'complete_climb',key,[str(job['id']),1],queue='climbs')
                state='pending' if n==0 else 'failed' if n in (1,2,7,8) else 'blocked'
                db.execute('UPDATE climb_work SET queued_generation=1,state=%s,assembly_id=%s,blocker=%s,attempts=%s WHERE id=%s',
                           (state,assembly if n in (3,4,5,6) else None,
                            Jsonb([] if n==0 else ['ReadTimeout'] if state=='failed' else ['waiting']*n),
                            3 if state=='failed' else 0,job['id']))
                db.execute('UPDATE dbos.workflow_status SET created_at=created_at+%s WHERE workflow_uuid=%s',(n,key))
            db.execute("UPDATE climb_work SET retry_at=now()+interval '1 hour' WHERE id=%s",(jobs[fixtures[2]['subject']]['id'],))
            db.execute("UPDATE dbos.workflow_status SET status='PENDING',priority=7 WHERE workflow_uuid=%s",(tickets[7],))
            db.execute("UPDATE dbos.workflow_status SET status='DELAYED',priority=8,delay_until_epoch_ms=9999999999999 WHERE workflow_uuid=%s",(tickets[8],))
            def saved():
                return {r['workflow_uuid']:dict(r) for r in db.execute('SELECT * FROM dbos.workflow_status WHERE workflow_uuid=ANY(%s)',(tickets,))}
            before=saved()
            retained=list(db.execute('SELECT * FROM climb_work WHERE version_id=%s ORDER BY id',(f['version'],)))
            with old_batch(work):
                work.prioritize_pending(db)
            after=saved();chosen={key for key,row in after.items() if row['priority']==1}
            self.assertEqual(chosen,{tickets[1],tickets[3],tickets[4],tickets[5]},
                             'The due retry keeps the one discovery slot; three known climbs still proceed')
            self.assertEqual(list(db.execute('SELECT * FROM climb_work WHERE version_id=%s ORDER BY id',(f['version'],))),retained)
            for key,row in after.items():
                self.assertEqual({k:v for k,v in row.items() if k!='priority'},
                                 {k:v for k,v in before[key].items() if k!='priority'})
            self.assertEqual(after[tickets[7]],before[tickets[7]])
            self.assertEqual(after[tickets[8]],before[tickets[8]])
            db.execute("UPDATE dbos.workflow_status SET status='SUCCESS' WHERE workflow_uuid=ANY(%s)",(list(chosen),))
            with old_batch(work):
                work.prioritize_pending(db)
            next_batch={key for key,row in saved().items() if row['priority']==1 and row['status']=='ENQUEUED'}
            self.assertEqual(next_batch,{tickets[0],tickets[6]},'Unseen discovery resumes after the retry takes its turn')
            self.assertEqual(db.execute('SELECT count(*) n FROM climb_outbox WHERE version_id=%s',(f['version'],)).fetchone()['n'],0)

    def test_a_batch_keeps_its_ratios_and_the_oldest_their_aged_share(self):
        # 2026-11-20: batches of 3+1+2 ran out between passes and left the serial executor idle; 9+3+4 keeps the ratios.
        from rockingest_engine import climb_work as work
        from rockingest_engine.db import enqueue
        f=self.fixture();fixtures=[f,*[self.fixture(f) for _ in range(22)]]
        with connect() as db,db.transaction(force_rollback=True):
            db.execute("UPDATE sources SET climb_workflow='legacy' WHERE climb_workflow<>'legacy'")
            db.execute('UPDATE sources SET climb_workflow=%s WHERE id=%s',(work.POLICY,f['source']))
            work.discover(db,f['version'])
            jobs={str(r['subject_id']):r for r in db.execute('SELECT * FROM climb_work WHERE version_id=%s',(f['version'],))}
            assembly=uid()
            db.execute("INSERT INTO climb_assemblies(id,version_id,climb_id,subject_id,dependency_sha256,candidate,state) VALUES(%s,%s,%s,%s,%s,'{}','pending')",
                       (assembly,f['version'],uid(),f['subject'],'a'*64))
            known,aged,discovery=[],[],[]
            for n,fixture in enumerate(fixtures):
                job=jobs[fixture['subject']];key=f"complete-climb:{job['id']}:1"
                enqueue(db,'complete_climb',key,[str(job['id']),1],queue='climbs')
                kind='known' if n<12 else 'aged' if n<18 else 'discovery'
                {'known':known,'aged':aged,'discovery':discovery}[kind].append(key)
                db.execute('UPDATE climb_work SET queued_generation=1,state=%s,assembly_id=%s,blocker=%s WHERE id=%s',
                           ('blocked' if kind!='discovery' else 'pending',assembly if kind!='discovery' else None,
                            Jsonb(['a'] if kind=='known' else ['a','b','c'] if kind=='aged' else []),job['id']))
                # Aged tickets are older than AGED_SECONDS (oldest first); they rank last among known climbs.
                db.execute("UPDATE dbos.workflow_status SET created_at=(extract(epoch FROM now())*1000)::bigint-%s WHERE workflow_uuid=%s",
                           ((work.AGED_SECONDS+3600-n)*1000 if kind=='aged' else 60000-n,key))
            work.prioritize_pending(db)  # the real batch shape
            chosen={r['workflow_uuid'] for r in db.execute("SELECT workflow_uuid FROM dbos.workflow_status WHERE workflow_uuid=ANY(%s) AND priority=1",
                                                          (known+aged+discovery,))}
            self.assertEqual(len(chosen&set(known)),work.KNOWN_SLOTS)
            self.assertEqual(len(chosen&set(discovery)),work.DISCOVERY_SLOTS)
            self.assertEqual(chosen&set(aged),set(aged[:work.AGED_SLOTS]),'the oldest tickets still get their aged share')
            self.assertEqual((work.KNOWN_SLOTS,work.DISCOVERY_SLOTS,work.AGED_SLOTS),(9,3,4))

    def test_a_climb_whose_owed_work_is_all_satisfied_jumps_the_retained_backlog(self):
        from rockingest_engine import climb_work as work,climb_requirements as requirements
        from rockingest_engine.db import enqueue
        f=self.fixture();fixtures=[f,*[self.fixture(f) for _ in range(6)]]
        with connect() as db,db.transaction(force_rollback=True):
            db.execute("UPDATE sources SET climb_workflow='legacy' WHERE climb_workflow<>'legacy'")
            db.execute('UPDATE sources SET climb_workflow=%s WHERE id=%s',(work.POLICY,f['source']))
            work.discover(db,f['version'])
            jobs={str(r['subject_id']):r for r in db.execute('SELECT * FROM climb_work WHERE version_id=%s',(f['version'],))}
            assembly=uid()
            db.execute("INSERT INTO climb_assemblies(id,version_id,climb_id,subject_id,dependency_sha256,candidate,state) VALUES(%s,%s,%s,%s,%s,'{}','pending')",
                       (assembly,f['version'],uid(),f['subject'],'a'*64))
            tickets=[]
            for index,fixture in enumerate(fixtures):
                job=jobs[fixture['subject']];key=f"complete-climb:{job['id']}:1";tickets.append(key)
                enqueue(db,'complete_climb',key,[str(job['id']),1],queue='climbs')
                blocker=['physical_rock_unresolved','pending_work:line'] if index==5 else ['pending_work:line']
                db.execute("UPDATE climb_work SET queued_generation=1,completed_generation=1,assembly_id=%s,state='blocked',blocker=%s,last_progress_at=now()+%s*interval '1 second' WHERE id=%s",
                           (assembly,Jsonb(blocker),index,job['id']))
                db.execute("UPDATE dbos.workflow_status SET created_at=(extract(epoch FROM now())*1000)::bigint-3600000+%s WHERE workflow_uuid=%s",(index,key))
            for index in (4,5,6):
                requirement=requirements.require(db,f['version'],'climb:'+str(index),'omission:line',{'n':index})
                requirements.attach(db,jobs[fixtures[index]['subject']]['id'],1,[requirement])
                if index!=6:
                    requirements.finish(db,requirement['id'],'absent',receipt={'verificationId':uid()})
            db.execute("UPDATE climb_work SET generation=1 WHERE version_id=%s",(f['version'],))
            with old_batch(work): work.prioritize_pending(db)
            chosen={r['workflow_uuid'] for r in db.execute("SELECT workflow_uuid FROM dbos.workflow_status WHERE workflow_uuid=ANY(%s) AND priority=1",(tickets,))}
            ahead=db.execute("SELECT priority FROM dbos.workflow_status WHERE workflow_uuid=%s",(tickets[4],)).fetchone()['priority']
            self.assertEqual(ahead, work.PREEMPT_PRIORITY, 'its last owed work is done: it preempts the batch')
            self.assertNotIn(tickets[4], chosen)
            self.assertEqual(len(chosen),4)
            ordered=db.execute("SELECT details FROM audit WHERE action='rocksuite.climb_completion_batch' ORDER BY id DESC LIMIT 1").fetchone()
            self.assertIsNotNone(ordered)

    def media_source(self,db,climbs):
        """A requirements source whose climbs all wait on one photo's preparation; its extract slot holds a queued read."""
        from rockingest_engine import climb_work as work,climb_requirements as requirements
        from rockingest_engine.db import enqueue,add_unit
        f=self.fixture();fixtures=[f,*[self.fixture(f) for _ in range(climbs-1)]]
        db.execute("UPDATE sources SET climb_workflow='legacy' WHERE climb_workflow<>'legacy'")
        db.execute('UPDATE sources SET climb_workflow=%s WHERE id=%s',(work.POLICY,f['source']))
        work.discover(db,f['version'])
        asset=uid()
        photo=requirements.require(db,f['version'],'photo:'+asset,'photo-preparation',{'assetId':asset})
        for job in db.execute('SELECT id FROM climb_work WHERE version_id=%s',(f['version'],)).fetchall():
            requirements.attach(db,job['id'],1,[photo])
        db.execute("UPDATE climb_work SET generation=1,queued_generation=1,completed_generation=1,state='blocked' WHERE version_id=%s",(f['version'],))
        busy=add_unit(db,f['version'],'facility_read','busy-'+uid(),{})
        key=f'unit:{busy}:0';db.execute('UPDATE units SET workflow_id=%s WHERE id=%s',(key,busy))
        enqueue(db,'unit',key,[str(busy),0],queue='inference',priority=9)
        return f,asset,busy

    def queued(self,db,unit):
        return db.execute("""SELECT w.priority,w.status FROM units u JOIN dbos.workflow_status w ON w.workflow_uuid=u.workflow_id
            WHERE u.id=%s""",(unit,)).fetchone()

    def test_a_photo_check_or_topo_verification_runs_beside_a_busy_extract_lane_at_the_tier_of_its_climbs(self):
        # 2026-11-20: every source's one extract slot was held by a queued inventory read in the saturated inference lane,
        # so 1,302 topo verifications (0.8 min each) waited from 11-19 22:20. Media takes its own slot, tiered by its climbs.
        from rockingest_engine import db as engine_db,inference_lanes as lanes
        from rockingest_engine.db import add_unit
        with connect() as db,db.transaction(force_rollback=True), \
                patch('rockingest_engine.source_inference_order.blocked',return_value=False), \
                patch('rockingest_engine.inference_admission.dispatch_paused',return_value=False):
            f,asset,busy=self.media_source(db,12)
            verify=add_unit(db,f['version'],'climb_topo_verify','verify-'+uid(),{'assetId':asset})
            idle=add_unit(db,f['version'],'climb_topo_verify','idle-'+uid(),{'assetId':asset})  # admissible: same photo
            engine_db.dispatch_units(db,f['version'],v2=True,ordering=False)
            queued=self.queued(db,verify)
            self.assertEqual(queued['status'],'ENQUEUED','it goes beside the queued read')
            self.assertEqual(queued['priority'],lanes.DIRECT_PRIORITY,
                             'ordinary topo verification keeps the idle tier beside the extract lane')
            self.assertEqual(lanes.live_priority(db,{'id':verify,'kind':'climb_topo_verify','version_id':f['version'],'input':{}}),
                             queued['priority'],'re-tiering keeps the media tier')
            engine_db.dispatch_units(db,f['version'],v2=True,ordering=False)
            self.assertIsNone(self.queued(db,idle),'one media unit of a source in flight')
            # The extract lane is not held by media: once its read is done, its next unit goes beside the verification.
            db.execute("UPDATE units SET receipt='{}',completed_at=now() WHERE id=%s",(busy,))
            db.execute("UPDATE dbos.workflow_status SET status='SUCCESS' WHERE workflow_uuid=%s",(f'unit:{busy}:0',))
            following=add_unit(db,f['version'],'facility_read','following-'+uid(),{})
            engine_db.dispatch_units(db,f['version'],v2=True,ordering=False)
            self.assertEqual(self.queued(db,following)['status'],'ENQUEUED')
            self.assertEqual(self.queued(db,verify)['status'],'ENQUEUED')

    def test_media_that_releases_no_climb_queues_only_within_the_tier_free_allowance(self):
        from rockingest_engine import db as engine_db,inference_lanes as lanes
        from rockingest_engine.db import add_unit
        with connect() as db,db.transaction(force_rollback=True), \
                patch('rockingest_engine.source_inference_order.blocked',return_value=False), \
                patch('rockingest_engine.inference_admission.dispatch_paused',return_value=False):
            already=db.execute("""SELECT count(*) n FROM units u JOIN dbos.workflow_status w ON w.workflow_uuid=u.workflow_id
                WHERE u.kind=ANY(%s) AND u.receipt IS NULL AND w.status='ENQUEUED' AND w.priority>%s""",
                (list(lanes.MEDIA_KINDS),lanes.LAST_WAKING_TIER)).fetchone()['n']
            with patch.object(lanes,'MEDIA_TIER_FREE',already+1):
                first,_,_=self.media_source(db,2);second,_,_=self.media_source(db,2)
                # Legacy sources: the requirement boundary admits their photos, and no climb waits on these.
                db.execute("UPDATE sources SET climb_workflow='legacy' WHERE id=ANY(%s::uuid[])",([first['source'],second['source']],))
                one=add_unit(db,first['version'],'climb_photo_check',uid(),{'assetId':uid()})
                two=add_unit(db,second['version'],'climb_photo_check',uid(),{'assetId':uid()})
                self.assertIsNotNone(engine_db._dispatch_media(db,first['version'],list(lanes.MEDIA_KINDS)))
                self.assertEqual(self.queued(db,one)['priority'],lanes.DIRECT_PRIORITY,'tier-free')
                self.assertIsNone(engine_db._dispatch_media(db,second['version'],list(lanes.MEDIA_KINDS)),
                                  'the allowance is full: a photo no climb waits on does not queue')
                self.assertIsNone(self.queued(db,two))
    def test_a_climb_whose_only_open_requirement_is_a_held_reading_jumps_the_retained_backlog(self):
        # 2026-11-20: woken by the hold (generation 112 against 98 completed), these waited behind the backlog, so none
        # said source_review_held. A held reading gets no more work; judging the climb again only relabels it.
        from rockingest_engine import climb_work as work,climb_requirements as requirements
        from rockingest_engine.db import enqueue
        f=self.fixture();fixtures=[f,*[self.fixture(f) for _ in range(6)]]
        with connect() as db,db.transaction(force_rollback=True):
            db.execute("UPDATE sources SET climb_workflow='legacy' WHERE climb_workflow<>'legacy'")
            db.execute('UPDATE sources SET climb_workflow=%s WHERE id=%s',(work.POLICY,f['source']))
            work.discover(db,f['version'])
            jobs={str(r['subject_id']):r for r in db.execute('SELECT * FROM climb_work WHERE version_id=%s',(f['version'],))}
            assembly=uid()
            db.execute("INSERT INTO climb_assemblies(id,version_id,climb_id,subject_id,dependency_sha256,candidate,state) VALUES(%s,%s,%s,%s,%s,'{}','pending')",
                       (assembly,f['version'],uid(),f['subject'],'a'*64))
            tickets=[]
            for index,fixture in enumerate(fixtures):
                job=jobs[fixture['subject']];key=f"complete-climb:{job['id']}:1";tickets.append(key)
                enqueue(db,'complete_climb',key,[str(job['id']),1],queue='climbs')
                db.execute("UPDATE climb_work SET queued_generation=1,completed_generation=1,assembly_id=%s,state='blocked',blocker=%s,last_progress_at=now()+%s*interval '1 second' WHERE id=%s",
                           (assembly,Jsonb(['required_processing_pending']),index,job['id']))
                db.execute("UPDATE dbos.workflow_status SET created_at=(extract(epoch FROM now())*1000)::bigint-3600000+%s WHERE workflow_uuid=%s",(index,key))
            db.execute("INSERT INTO interpretation_runs(version_id,recipe,state) VALUES(%s,'fixture','active') ON CONFLICT DO NOTHING",(f['version'],))
            roots={}
            for ordinal,(name,state,reason) in enumerate((('held','complete','held:interpretation_review_loop'),
                                                          ('open','repairing',None)),start=1):
                root=uid();roots[name]=root
                db.execute("""INSERT INTO interpretation_units(id,version_id,source_key,evidence_blob,page_ids,ordinal,state,settled_reason)
                    VALUES(%s,%s,%s,%s,'[]',%s,%s,%s)""",(root,f['version'],'fixture:held-'+name,'a'*64,ordinal,state,reason))
            def native(index,root):
                return requirements.require(db,f['version'],f'climb:{index}:{root}','native',{'rootId':root})
            # 4: only its held reading is open. 5: its reading is still being worked. 6: held reading plus owed work.
            requirements.attach(db,jobs[fixtures[4]['subject']]['id'],1,[native(4,roots['held'])])
            requirements.attach(db,jobs[fixtures[5]['subject']]['id'],1,[native(5,roots['open'])])
            owed=requirements.require(db,f['version'],'climb:6:line','omission:line',{'n':6})
            requirements.attach(db,jobs[fixtures[6]['subject']]['id'],1,[native(6,roots['held']),owed])
            db.execute("UPDATE climb_work SET generation=1 WHERE version_id=%s",(f['version'],))
            with old_batch(work): work.prioritize_pending(db)
            chosen={r['workflow_uuid'] for r in db.execute("SELECT workflow_uuid FROM dbos.workflow_status WHERE workflow_uuid=ANY(%s) AND priority=1",(tickets,))}
            ahead=db.execute("SELECT priority FROM dbos.workflow_status WHERE workflow_uuid=%s",(tickets[4],)).fetchone()['priority']
            self.assertEqual(ahead, work.PREEMPT_PRIORITY, 'nothing but a held reading is open: it preempts the batch')
            self.assertNotIn(tickets[4],chosen)
            self.assertNotIn(tickets[5],chosen,'a reading still being worked is owed work')
            self.assertNotIn(tickets[6],chosen,'other owed work still blocks it')
            self.assertEqual(len(chosen),4)

    def test_a_fresh_climb_never_assembled_takes_a_known_slot(self):
        # 2026-11-20: 430 climbs waiting only on their guide's verified outline had no assembly, so they ranked among
        # first-time climbs: with the known slots full of assembled climbs they got the discovery slots alone, 3 a pass.
        from rockingest_engine import climb_work as work,climb_requirements as requirements
        from rockingest_engine.db import enqueue
        f=self.fixture();fixtures=[f,*[self.fixture(f) for _ in range(10)]]
        with connect() as db,db.transaction(force_rollback=True):
            db.execute("UPDATE sources SET climb_workflow='legacy' WHERE climb_workflow<>'legacy'")
            db.execute('UPDATE sources SET climb_workflow=%s WHERE id=%s',(work.POLICY,f['source']))
            work.discover(db,f['version'])
            jobs={str(r['subject_id']):r for r in db.execute('SELECT * FROM climb_work WHERE version_id=%s',(f['version'],))}
            outline=requirements.require(db,f['version'],'guide','guide-outline',{'n':1})
            requirements.finish(db,outline['id'],'verified',receipt={'verificationId':uid()})
            assembly=uid()
            db.execute("INSERT INTO climb_assemblies(id,version_id,climb_id,subject_id,dependency_sha256,candidate,state) VALUES(%s,%s,%s,%s,%s,'{}','pending')",
                       (assembly,f['version'],uid(),f['subject'],'a'*64))
            tickets=[]
            for index,fixture in enumerate(fixtures):
                job=jobs[fixture['subject']];key=f"complete-climb:{job['id']}:1";tickets.append(key)
                enqueue(db,'complete_climb',key,[str(job['id']),1],queue='climbs')
                kind='fresh' if index<4 else 'assembled' if index<7 else 'first'
                # fresh: waited only on the verified outline (owed work, all satisfied), never assembled;
                # assembled: known climbs waiting on owed work no requirement lists; first: first-time climbs.
                db.execute("""UPDATE climb_work SET queued_generation=1,completed_generation=1,generation=1,assembly_id=%s,
                    state=%s,blocker=%s WHERE id=%s""",(assembly if kind=='assembled' else None,
                    {'fresh':'waiting','assembled':'blocked','first':'pending'}[kind],
                    Jsonb({'fresh':['guide_outline_pending'],'assembled':['pending_work:line'],'first':[]}[kind]),job['id']))
                if kind=='fresh':
                    requirements.attach(db,job['id'],1,[outline])
                # The others are older: by age alone they would go first.
                db.execute("UPDATE dbos.workflow_status SET created_at=(extract(epoch FROM now())*1000)::bigint-%s WHERE workflow_uuid=%s",
                           ((60+index)*1000 if kind=='fresh' else (600+index)*1000,key))
            with old_batch(work): work.prioritize_pending(db)
            chosen={r['workflow_uuid'] for r in db.execute("SELECT workflow_uuid FROM dbos.workflow_status WHERE workflow_uuid=ANY(%s) AND priority=1",(tickets,))}
            preempted={r['workflow_uuid'] for r in db.execute("SELECT workflow_uuid FROM dbos.workflow_status WHERE workflow_uuid=ANY(%s) AND priority=%s",(tickets,work.PREEMPT_PRIORITY))}
            self.assertEqual(preempted,set(tickets[:4]),'a verified outline leaves nothing owed: those climbs preempt')
            self.assertEqual(len(chosen&set(tickets[7:])),1,'first-time climbs keep their discovery slot')

    def test_a_climb_whose_owed_work_is_all_answered_jumps_the_retained_backlog(self):
        # 2026-11-22 10:10-10:20: climbs whose blocking units had all closed waited in the priority-100 FIFO (245 -> 312)
        # because their requirements finish only at their own next judgement.
        from rockingest_engine import climb_work as work,climb_requirements as requirements
        from rockingest_engine.db import enqueue,add_unit
        f=self.fixture();fixtures=[f,*[self.fixture(f) for _ in range(6)]]
        with connect() as db,db.transaction(force_rollback=True):
            db.execute("UPDATE sources SET climb_workflow='legacy' WHERE climb_workflow<>'legacy'")
            db.execute('UPDATE sources SET climb_workflow=%s WHERE id=%s',(work.POLICY,f['source']))
            work.discover(db,f['version'])
            jobs={str(r['subject_id']):r for r in db.execute('SELECT * FROM climb_work WHERE version_id=%s',(f['version'],))}
            assembly=uid()
            db.execute("INSERT INTO climb_assemblies(id,version_id,climb_id,subject_id,dependency_sha256,candidate,state) VALUES(%s,%s,%s,%s,%s,'{}','pending')",
                       (assembly,f['version'],uid(),f['subject'],'a'*64))
            # 0-2 wait on their rock (rank by age); 3: its line unit answered; 4: its line unit still open;
            # 5: an unfinished requirement that lists no unit; 6: answered, but also held by its rock.
            tickets=[]
            for index,fixture in enumerate(fixtures):
                job=jobs[fixture['subject']];key=f"complete-climb:{job['id']}:1";tickets.append(key)
                enqueue(db,'complete_climb',key,[str(job['id']),1],queue='climbs')
                blocker=['pending_work:line'] if index in (3,4,5) else ['pending_work:line','physical_rock_unresolved'] if index==6 else ['physical_rock_unresolved']
                # The closing unit woke the climb (generation 5) while its retained ticket stays at the judged generation 1, the
                # shape of b2314daf (generation 105, ticket 103): the ticket is found by queued_generation, the requirements
                # by the current generation (between completed and queued).
                db.execute("""UPDATE climb_work SET queued_generation=1,completed_generation=1,generation=5,assembly_id=%s,state='blocked',blocker=%s,
                    last_progress_at=now()+%s*interval '1 second' WHERE id=%s""",(assembly,Jsonb(blocker),index,job['id']))
                db.execute("UPDATE dbos.workflow_status SET created_at=(extract(epoch FROM now())*1000)::bigint-3600000+%s WHERE workflow_uuid=%s",(index,key))
                if index in (3,4,5,6):
                    units=[] if index==5 else [add_unit(db,f['version'],'climb_assess','line-'+str(index),{'n':index})]
                    if index in (3,6):
                        db.execute("UPDATE units SET receipt='{}'::jsonb,completed_at=now() WHERE id=%s",(units[0],))
                    requirement=requirements.require(db,f['version'],'line-'+str(index),'line',{'n':index},work_ids=units)
                    requirements.attach(db,job['id'],1,[requirement])
            # One known slot and nothing else: only the admission hint can put the answered climb ahead of the older ones.
            from unittest.mock import patch as _patch
            with _patch.multiple(work, KNOWN_SLOTS=1, DISCOVERY_SLOTS=0, AGED_SLOTS=0): work.prioritize_pending(db)
            chosen={r['workflow_uuid'] for r in db.execute("SELECT workflow_uuid FROM dbos.workflow_status WHERE workflow_uuid=ANY(%s) AND priority=1",(tickets,))}
            ahead=db.execute("SELECT priority FROM dbos.workflow_status WHERE workflow_uuid=%s",(tickets[3],)).fetchone()['priority']
            self.assertEqual(ahead, work.PREEMPT_PRIORITY, 'all its owed work answered: it preempts older tickets')
            self.assertNotIn(tickets[3], chosen)
            self.assertNotIn(tickets[4],chosen,'its unit is still open')
            self.assertNotIn(tickets[5],chosen,'a requirement listing no unit is a question not asked yet')
            self.assertNotIn(tickets[6],chosen,'also held by something other than owed work')

    def test_a_climb_approved_after_its_last_judgement_jumps_the_retained_backlog(self):
        from rockingest_engine import climb_work as work
        from rockingest_engine.db import enqueue
        f=self.fixture();fixtures=[f,*[self.fixture(f) for _ in range(6)]]
        with connect() as db,db.transaction(force_rollback=True):
            db.execute("UPDATE sources SET climb_workflow='legacy' WHERE climb_workflow<>'legacy'")
            db.execute('UPDATE sources SET climb_workflow=%s WHERE id=%s',(work.POLICY,f['source']))
            work.discover(db,f['version'])
            jobs={str(r['subject_id']):r for r in db.execute('SELECT * FROM climb_work WHERE version_id=%s',(f['version'],))}
            assembly=uid()
            db.execute("INSERT INTO climb_assemblies(id,version_id,climb_id,subject_id,dependency_sha256,candidate,state) VALUES(%s,%s,%s,%s,%s,'{}','pending')",
                       (assembly,f['version'],uid(),f['subject'],'a'*64))
            # 0-2 wait on their rock (neither owed work nor context, so they rank by age alone).
            # 3: approved before its last judgement; 4: approved, but also held by its rock;
            # 5: still awaiting the person; 6: approved since it was last judged.
            blockers={3:['awaiting_human_review:facts'],4:['awaiting_human_review:facts','physical_rock_unresolved'],
                      5:['awaiting_human_review:records'],6:['awaiting_human_review:facts']}
            proposals={3:('approved','-20 minutes'),4:('approved','0 minutes'),5:('awaiting_review','0 minutes'),6:('approved','0 minutes')}
            tickets=[]
            for index,fixture in enumerate(fixtures):
                job=jobs[fixture['subject']];key=f"complete-climb:{job['id']}:1";tickets.append(key)
                enqueue(db,'complete_climb',key,[str(job['id']),1],queue='climbs')
                db.execute("""UPDATE climb_work SET queued_generation=1,completed_generation=1,assembly_id=%s,state='blocked',blocker=%s,
                    last_progress_at=now()+%s*interval '1 second',updated_at=now()-interval '10 minutes' WHERE id=%s""",
                           (assembly,Jsonb(blockers.get(index,['physical_rock_unresolved'])),index,job['id']))
                db.execute("UPDATE dbos.workflow_status SET created_at=(extract(epoch FROM now())*1000)::bigint-3600000+%s WHERE workflow_uuid=%s",(index,key))
                if index in proposals:
                    state,age=proposals[index]
                    db.execute("""INSERT INTO climb_proposals(id,source_id,version_id,work_id,climb_id,assembly_id,review_sha256,summary,state,updated_at)
                        VALUES(%s,%s,%s,%s,%s,%s,%s,'{}',%s,now()+%s::interval)""",
                               (uid(),f['source'],f['version'],job['id'],'climb-'+str(index),assembly,'d'*64,state,age))
            with old_batch(work): work.prioritize_pending(db)
            chosen={r['workflow_uuid'] for r in db.execute("SELECT workflow_uuid FROM dbos.workflow_status WHERE workflow_uuid=ANY(%s) AND priority=1",(tickets,))}
            self.assertEqual(chosen,{tickets[6],tickets[0],tickets[1],tickets[2]},
                             'only the climb approved since it was last judged, and held by nothing else, goes first')
            self.assertEqual(db.execute('SELECT count(*) n FROM climb_outbox WHERE version_id=%s',(f['version'],)).fetchone()['n'],0)

    def test_an_old_retained_ticket_joins_the_next_batch_however_it_ranks(self):
        from rockingest_engine import climb_work as work
        from rockingest_engine.db import enqueue
        f=self.fixture();fixtures=[f,*[self.fixture(f) for _ in range(6)]]
        with connect() as db,db.transaction(force_rollback=True):
            db.execute("UPDATE sources SET climb_workflow='legacy' WHERE climb_workflow<>'legacy'")
            db.execute('UPDATE sources SET climb_workflow=%s WHERE id=%s',(work.POLICY,f['source']))
            work.discover(db,f['version'])
            jobs={str(r['subject_id']):r for r in db.execute('SELECT * FROM climb_work WHERE version_id=%s',(f['version'],))}
            assembly=uid()
            db.execute("INSERT INTO climb_assemblies(id,version_id,climb_id,subject_id,dependency_sha256,candidate,state) VALUES(%s,%s,%s,%s,%s,'{}','pending')",
                       (assembly,f['version'],uid(),f['subject'],'a'*64))
            tickets=[]
            for index,fixture in enumerate(fixtures):
                job=jobs[fixture['subject']];key=f"complete-climb:{job['id']}:1";tickets.append(key)
                enqueue(db,'complete_climb',key,[str(job['id']),1],queue='climbs')
                db.execute("UPDATE climb_work SET queued_generation=1,assembly_id=%s,state='blocked',blocker=%s,last_progress_at=now()+%s*interval '1 second' WHERE id=%s",
                           (assembly,Jsonb(['waiting']*(9 if index==6 else 1)),index,job['id']))
                age=3*3600000 if index==6 else 60000
                db.execute("UPDATE dbos.workflow_status SET created_at=(extract(epoch FROM now())*1000)::bigint-%s WHERE workflow_uuid=%s",(age,key))
            with old_batch(work): work.prioritize_pending(db)
            chosen={r['workflow_uuid'] for r in db.execute("SELECT workflow_uuid FROM dbos.workflow_status WHERE workflow_uuid=ANY(%s) AND priority=1",(tickets,))}
            self.assertIn(tickets[6],chosen,'a ticket waiting for hours is re-read however many blockers it names')
            self.assertEqual(len(chosen),5)
            batch=db.execute("SELECT details FROM audit WHERE action='rocksuite.climb_completion_batch' ORDER BY id DESC LIMIT 1").fetchone()['details']
            self.assertEqual(batch['agedSlots'],1)

    def test_fresh_accepted_media_wakes_retained_ticket_without_claiming_acceptance(self):
        from rockingest_engine import climb_work as work,climb_requirements as requirements
        from rockingest_engine.db import enqueue
        from test_engine import save_settings
        save_settings(self,{'configuration':{},'revision':1})
        f=self.fixture();fixtures=[f,*[self.fixture(f) for _ in range(6)]];foreign=self.fixture()
        with connect() as db:
            db.execute("UPDATE sources SET climb_workflow='legacy' WHERE climb_workflow<>'legacy'")
            db.execute('UPDATE sources SET climb_workflow=%s WHERE id=%s',(work.POLICY,f['source']))
            work.discover(db,f['version'])
            jobs={str(r['subject_id']):r for r in db.execute('SELECT * FROM climb_work WHERE version_id=%s',(f['version'],))}
            assembly=uid();asset=uid();other_asset=uid();proof=uid();sha='b'*64
            db.execute("INSERT INTO climb_assemblies(id,version_id,climb_id,subject_id,dependency_sha256,candidate,state) VALUES(%s,%s,%s,%s,%s,'{}','pending')",
                       (assembly,f['version'],uid(),f['subject'],'a'*64))
            tickets=[]
            for index,fixture in enumerate(fixtures):
                job=jobs[fixture['subject']];key=f"complete-climb:{job['id']}:1";tickets.append(key)
                enqueue(db,'complete_climb',key,[str(job['id']),1],queue='climbs')
                db.execute("UPDATE climb_work SET queued_generation=1,assembly_id=%s,state='blocked',blocker='[\"unfinished_media\"]',last_progress_at=now()+%s*interval '1 second' WHERE id=%s",
                           (assembly if index<6 else None,index,job['id']))
                db.execute("UPDATE dbos.workflow_status SET created_at=(extract(epoch FROM now())*1000)::bigint-3600000+%s WHERE workflow_uuid=%s",(index,key))
            target=jobs[fixtures[5]['subject']]
            requirement=requirements.require(db,f['version'],'photo:'+asset,'photo-preparation',{'assetId':asset})
            requirements.attach(db,target['id'],1,[requirement])
            anchor=requirements.require(db,f['version'],'source:anchor','source-evidence',{})
            requirements.attach(db,target['id'],1,[anchor])
            for identifier in (asset,other_asset):
                db.execute("INSERT INTO climb_media_assets(asset_id,version_id,sha256,mime_type,width,height,image_blob) VALUES(%s,%s,%s,'image/jpeg',10,10,%s)",
                           (identifier,f['version'],sha if identifier==asset else 'c'*64,'immutable-original'))
            receipt={'outcome':'CLEANED','preparation':{'outcome':'CLEANED','originalSha256':sha}}
            db.execute("INSERT INTO units(id,version_id,kind,input_key,ordinal,input,receipt,completed_at) VALUES(%s,%s,'climb_topo_verify',%s,1,%s,%s,now())",
                       (proof,f['version'],proof,Jsonb({'assetId':asset}),Jsonb(receipt)))
            def chosen():
                db.execute("UPDATE dbos.workflow_status SET priority=100 WHERE workflow_uuid=ANY(%s)",(tickets,))
                with old_batch(work): work.prioritize_pending(db)
                return {r['workflow_uuid'] for r in db.execute("SELECT workflow_uuid FROM dbos.workflow_status WHERE workflow_uuid=ANY(%s) AND priority=1",(tickets,))}
            ordinary={tickets[i] for i in (0,1,2,6)}
            for case in ('unresolved','preserved','missing_preparation','wrong_hash','foreign_version','other_asset','old_verdict','optional','satisfied','obsolete_edge'):
                with self.subTest(case=case):
                    db.execute('SAVEPOINT rejected_hint')
                    changed={**receipt,'preparation':dict(receipt['preparation'])}
                    if case=='unresolved':changed['outcome']='UNRESOLVED'
                    if case=='preserved':changed['outcome']=changed['preparation']['outcome']='ORIGINAL_PRESERVED'
                    if case=='missing_preparation':changed.pop('preparation')
                    if case=='wrong_hash':changed['preparation']['originalSha256']='d'*64
                    db.execute('UPDATE units SET receipt=%s WHERE id=%s',(Jsonb(changed),proof))
                    if case=='foreign_version':db.execute('UPDATE units SET version_id=%s WHERE id=%s',(foreign['version'],proof))
                    if case=='other_asset':db.execute('UPDATE units SET input=%s WHERE id=%s',(Jsonb({'assetId':other_asset}),proof))
                    if case=='old_verdict':db.execute("UPDATE units SET completed_at=now()-interval '2 hours' WHERE id=%s",(proof,))
                    if case=='optional':db.execute('UPDATE climb_dependencies SET blocking=false WHERE requirement_id=%s',(requirement['id'],))
                    if case=='satisfied':db.execute("UPDATE climb_requirements SET state='verified',receipt='{}' WHERE id=%s",(requirement['id'],))
                    if case=='obsolete_edge':db.execute('UPDATE climb_dependencies SET generation=0 WHERE requirement_id=%s',(requirement['id'],))
                    self.assertEqual(chosen(),ordinary,'Only new native proof for current pending photo work may boost a ticket')
                    db.execute('ROLLBACK TO SAVEPOINT rejected_hint')
                    db.execute('RELEASE SAVEPOINT rejected_hint')
            before=db.execute('SELECT input,receipt FROM units WHERE id=%s',(proof,)).fetchone()
            self.assertEqual(chosen(),{tickets[i] for i in (0,1,5,6)},
                             'Fresh accepted media competes ahead of stale blockers while discovery retains a slot')
            self.assertEqual(db.execute('SELECT input,receipt FROM units WHERE id=%s',(proof,)).fetchone(),before)
            retained=db.execute('SELECT state,receipt FROM climb_requirements WHERE id=%s',(requirement['id'],)).fetchone()
            self.assertEqual(retained,{'state':'pending','receipt':None},'Priority cannot approve the photo requirement')
            self.assertEqual(db.execute('SELECT count(*) n FROM climb_outbox WHERE version_id=%s',(f['version'],)).fetchone()['n'],0)
            # An invocation queued after that proof has no stale-ticket excuse
            # to claim this priority again; normal assembly owns its next step.
            db.execute("UPDATE dbos.workflow_status SET created_at=(extract(epoch FROM now())*1000)::bigint+60000 WHERE workflow_uuid=%s",(tickets[5],))
            self.assertEqual(chosen(),ordinary)
            db.rollback()

    def test_pending_manifest_commits_planned_requirements_and_keeps_the_climb_pending(self):
        from rockingest_engine import climb_work as work,climb_assembly as assembly,climb_requirements as requirements
        f=self.fixture();version,rows,owner,candidate=self.candidate(f)
        # All other work done (maps, access, absences), so only the native manifest is still owed.
        omissions=[{'element':element,'reason':'Synthetic verified absence','sourceDocumentId':f['version'],
            'sourceSha256':f['sha'],'assessmentId':uid(),'evidenceSha256':f['sha']} for element in candidate['missing']]
        with connect() as db,patch('rockingest_engine.climb_preparation.prepare'),\
                patch.object(assessment,'omissions',return_value=omissions):
            work.discover(db,f['version'])
            job=db.execute('SELECT * FROM climb_work WHERE subject_id=%s',(f['subject'],)).fetchone()
            candidate.update(_workId=str(job['id']),_generation=1)
            requirement=requirements.require(db,f['version'],'synthetic-pending','native',{'target':'entity:rock'})
            requirements.attach(db,job['id'],1,[requirement])
            assembly.persist_candidate(db,version,candidate,rows,owner)
        with connect() as db:
            saved=db.execute('SELECT * FROM climb_assemblies WHERE version_id=%s',(f['version'],)).fetchone()
            # Rules 5: a pending native requirement keeps the climb pending, with nothing delivered.
            self.assertEqual(saved['state'],'pending')
            self.assertIn('climb_requirements_pending',saved['candidate']['errors'])
            self.assertNotIn('processing',saved['candidate']['records'][0]['fields']['climb'])
            self.assertIsNotNone(db.execute('SELECT 1 FROM climb_requirements WHERE id=%s',(requirement['id'],)).fetchone())
            self.assertIsNone(self.receive_pending_partial(db,f['version'],owner))

    def test_scheduling_counts_current_blocking_requirements_beyond_the_error_summary(self):
        from rockingest_engine import climb_work as work,climb_requirements as requirements,climb_work_order as order
        f=self.fixture(); broad=self.fixture(f)
        with connect() as db:
            db.execute('UPDATE sources SET climb_workflow=%s WHERE id=%s',(work.POLICY,f['source']))
            work.discover(db,f['version'])
            jobs={str(r['subject_id']):r for r in db.execute('SELECT * FROM climb_work WHERE version_id=%s',(f['version'],))}
            near_id,broad_id=uid(),uid()
            for fixture,climb in ((f,near_id),(broad,broad_id)):
                db.execute("UPDATE climb_work SET climb_id=%s,state='blocked',blocker='[\"omission_assessment_pending\"]',generation=2,queued_generation=2,completed_generation=1 WHERE id=%s",
                           (climb,jobs[fixture['subject']]['id']))
            def attach(fixture,resource,*,generation=1,blocking=True,state=None):
                r=requirements.require(db,f['version'],resource,'synthetic-preparation',{})
                if state:requirements.finish(db,r['id'],state,receipt={'verificationId':uid()})
                requirements.attach(db,jobs[fixture['subject']]['id'],generation,[r],blocking=blocking)
                return r
            attach(f,'one-photo')
            for n in range(5):attach(broad,'omission-slice-'+str(n))
            attach(broad,'already-verified',state='verified')
            attach(broad,'verified-absence',state='absent')
            attach(broad,'optional-owner-reference',blocking=False)
            attach(broad,'obsolete-slice',generation=0)
            rows={r['climb_id']:r for r in work.scheduling_rows(db,[f['version']])}
            photo={'id':uid(),'version_id':f['version'],'kind':'climb_topo_verify','ordinal':100,
                   'input':{'subjectIds':[f['subject']]}}
            question={'id':uid(),'version_id':f['version'],'kind':'climb_assess','ordinal':1,
                      'input':{'subjectIds':[broad['subject']],'climb':{'id':broad_id,'kind':'ROUTE'}}}
            order.annotate(db,[question,photo])
            self.assertEqual(question['climb_work'][broad_id]['blockers'],5)
            self.assertIs(order.choose([question,photo]),photo,
                          'Five unfinished checks cannot look as cheap as one photo review')
            self.assertEqual(rows[near_id]['pending_requirements'],1)
            self.assertEqual(rows[broad_id]['pending_requirements'],5,
                'Current required slices count separately; optional, superseded and proven work do not')
            question={k:v for k,v in question.items() if not k.startswith('climb_')}
            question['input']['subjectIds'].append(f['subject'])
            order.annotate(db,[question])
            self.assertEqual(set(question['climb_work']),{broad_id})
            # A revoked native proof remains history and counts as pending work.
            revoked=attach(f,'revoked-proof',state='verified')
            db.execute("UPDATE climb_requirements SET state='blocked',reason='native_proof_revoked' WHERE id=%s",(revoked['id'],))
            rows={r['climb_id']:r for r in work.scheduling_rows(db,[f['version']])}
            self.assertEqual(rows[near_id]['pending_requirements'],2)
            db.execute("UPDATE climb_work SET state='imported' WHERE id=%s",(jobs[broad['subject']]['id'],))
            optional={k:v for k,v in question.items() if not k.startswith('climb_')}
            order.annotate(db,[optional])
            self.assertNotIn('climb_work',optional,
                             'A completed climb cannot borrow its unfinished neighbours priority')
            db.rollback()

    def test_positioning_releases_completed_source_before_reading_another_guide(self):
        from rockingest_engine import place_positions as positions,climb_work as work
        sources=[self.fixture(),self.fixture()]
        versions=sorted(f['version'] for f in sources);visited=[];released=[]
        with connect() as db:
            for f in sources:
                db.execute("INSERT INTO interpretation_runs(version_id,recipe,state) VALUES(%s,'synthetic','active')",(f['version'],))
                work.discover(db,f['version'])
        def process(db,version,paused):
            key=str(version['id']);visited.append(key)
            if key==versions[1]:
                with connect() as reader:
                    reader.execute("SET LOCAL lock_timeout='100ms'")
                    reader.execute('SELECT id FROM versions WHERE id=%s FOR NO KEY UPDATE NOWAIT',(versions[0],))
                    ready=reader.execute('SELECT generation FROM climb_work WHERE version_id=%s FOR UPDATE NOWAIT',(versions[0],)).fetchone()
                    self.assertEqual(ready['generation'],2,'The earlier source must already be committed')
                released.append(key)
            db.execute('SELECT id FROM versions WHERE id=%s FOR NO KEY UPDATE',(key,))
            db.execute('UPDATE climb_work SET generation=generation+1 WHERE version_id=%s',(key,))
            if key==versions[1]:raise ValueError('Synthetic second-source failure')
        with connect() as db:
            class SelectedSources:
                def execute(self,sql,args=None):
                    if 'SELECT v.*,r.state AS interpretation_state' in sql:
                        sql+=' AND v.id=ANY(%s::uuid[]) ORDER BY v.id';args=(versions,)
                    return db.execute(sql,args)
                def transaction(self):return db.transaction()
                def commit(self):return db.commit()
                def rollback(self):return db.rollback()
            with patch.dict(positions._positions_checked,{},clear=True),patch.object(positions,'version_tokens',return_value={}),\
                    patch.object(positions,'_human_digest',return_value='unchanged'),\
                    patch.object(positions,'_schedule_version',side_effect=process),\
                    patch.object(positions,'_schedule_settled_version',side_effect=process),\
                    self.assertLogs(positions.__name__,'ERROR'):
                positions.schedule(SelectedSources())
            self.assertEqual(visited,versions)
            self.assertEqual(released,[versions[1]],'The other connection must acquire both locks before the second source runs')
            self.assertEqual([db.execute('SELECT generation FROM climb_work WHERE version_id=%s',(v,)).fetchone()['generation'] for v in versions],[2,1])

    def test_progress_names_admitted_climbs_without_claiming_work_as_imports(self):
        from rockingest_engine import climb_work as work,climb_requirements as requirements,climb_reporting
        f=self.fixture();other=self.fixture(f)
        with connect() as db:
            db.execute('UPDATE sources SET climb_workflow=%s,climb_rollout_subjects=%s WHERE id=%s',
                (work.POLICY,[f['subject']],f['source']))
            db.execute("UPDATE entities SET name='',source_label='11' WHERE key=%s",(f['subject'],))
            work.discover(db,f['version'])
            job=db.execute('SELECT * FROM climb_work WHERE subject_id=%s',(f['subject'],)).fetchone()
            requirement=requirements.require(db,f['version'],'native:test','native',{'rootId':uid(),'target':'entity:test'})
            requirements.attach(db,job['id'],job['generation'],[requirement])
            db.execute("UPDATE climb_work SET state='blocked',queued_generation=generation,last_progress_at=now()-interval '1 hour' WHERE id=%s",(job['id'],))
            status=climb_reporting.summary(db,f['source'],f['version'])
            self.assertIsNone(status['imported'])
            self.assertEqual(status['pendingAssembly'],2)
            self.assertEqual(status['issues'][0]['name'],'Unnamed climb · 11')
            self.assertIn('workflow_stage:blocked',status['issues'][0]['reasons'])
            self.assertIn('native:1',status['issues'][0]['reasons'])
            self.assertEqual(status['issues'][1]['name'],'Synthetic climb')

    def test_dispatch_eligibility_reads_current_requirements_once_per_statement(self):
        # Cabo da Roca, 2026-11-16: joining every current requirement once per
        # queued unit kept the climb dispatcher past its statement timeout (~500
        # units, ~1,800 requirements), so no climb work was admitted for hours.
        from rockingest_engine import climb_work as work,climb_requirements as requirements
        from rockingest_engine.db import add_unit
        f=self.fixture();outside=self.fixture(f);legacy=self.fixture();other=self.fixture()
        with connect() as db:
            db.execute('UPDATE sources SET climb_workflow=%s,climb_rollout_subjects=%s WHERE id=%s',
                (work.POLICY,[f['subject']],f['source']))
            work.discover(db,f['version'])
            jobs={str(r['subject_id']):r for r in db.execute('SELECT * FROM climb_work WHERE version_id=%s',(f['version'],)).fetchall()}
            unit=lambda kind,data:add_unit(db,f['version'],kind,kind+':'+uid(),data)
            listed=unit('climb_assess',{});photo=unit('climb_topo_verify',{'assetId':'needed-photo'})
            unneeded=[unit('climb_topo_verify',{'assetId':f'other-photo-{n}'}) for n in range(4)]+[unit('climb_assess',{})]
            beyond=unit('climb_topo_verify',{'assetId':'outside-cohort-photo'})
            elsewhere=add_unit(db,legacy['version'],'climb_assess','legacy:'+uid(),{})
            for subject,needs in ((f['subject'],[requirements.require(db,f['version'],'unit:'+uid(),'source-evidence',{},work_ids=[listed]),
                                                 requirements.require(db,f['version'],'photo:'+uid(),'source-evidence',{'assetId':'needed-photo'})]),
                                  (outside['subject'],[requirements.require(db,f['version'],'photo:'+uid(),'source-evidence',
                                                                             {'assetId':'outside-cohort-photo'})])):
                job=jobs[subject]
                requirements.attach(db,job['id'],job['generation'],needs)
                db.execute('UPDATE climb_work SET queued_generation=generation WHERE id=%s',(job['id'],))
            # The other version happens to use the same asset string. It must
            # neither admit an unneeded photo here nor disappear from its own lane.
            db.execute('UPDATE sources SET climb_workflow=%s WHERE id=%s', (work.POLICY,other['source']))
            work.discover(db,other['version'])
            other_job=db.execute('SELECT id,generation FROM climb_work WHERE version_id=%s AND subject_id=%s',
                                 (other['version'],other['subject'])).fetchone()
            other_req=requirements.require(db, other['version'], 'other:'+uid(), 'source-evidence',
                                           {'assetId':'other-photo-0'})
            requirements.attach(db,other_job['id'],other_job['generation'],[other_req])
            db.execute('UPDATE climb_work SET queued_generation=generation WHERE id=%s',(other_job['id'],))
            eligible={str(r['id']):r['ok'] for r in db.execute(f'''SELECT u.id,{work.preparation_sql('u')} ok
                FROM units u WHERE u.id=ANY(%s::uuid[])''',([listed,photo,*unneeded,beyond,elsewhere],)).fetchall()}
            self.assertIs(eligible[str(listed)],True,'listed by a current cohort requirement')
            self.assertIs(eligible[str(photo)],True,"the photo a cohort climb's requirement reads")
            self.assertIs(eligible[str(elsewhere)],True,'sources outside requirements-v1 keep the ordinary queue')
            for identifier in [*unneeded,beyond]:
                self.assertIs(eligible[str(identifier)],False,'not needed by the cohort: false, never NULL')
            scope_sql='(SELECT version_id FROM preparation_scope)'
            for source in (f,legacy):
                scoped={str(r['id']):r['ok'] for r in db.execute(f'''
                    WITH preparation_scope AS (SELECT %s::uuid version_id)
                    SELECT u.id,{work.preparation_sql('u',version_sql=scope_sql)} ok FROM units u
                    WHERE u.version_id={scope_sql} AND u.id=ANY(%s::uuid[])''',
                    (source['version'],[listed,photo,*unneeded,beyond,elsewhere])).fetchall()}
                expected_ids=[listed,photo,*unneeded,beyond] if source is f else [elsewhere]
                self.assertEqual(scoped,{identifier:eligible[identifier] for identifier in expected_ids})
            plan=db.execute(f'''EXPLAIN (ANALYZE,FORMAT JSON)
                WITH preparation_scope AS (SELECT %s::uuid version_id) SELECT u.id FROM units u
                WHERE u.version_id={scope_sql} AND {work.preparation_sql('u',version_sql=scope_sql)}''',
                (f['version'],)).fetchone()['QUERY PLAN'][0]['Plan']
            def nodes(node):
                yield node
                for child in node.get('Plans',[]):yield from nodes(child)
            reads=[n for n in nodes(plan) if n.get('Parent Relationship')=='SubPlan'
                   and any(m.get('Relation Name')=='climb_requirements' for m in nodes(n))]
            self.assertTrue(reads,'requirements are read by the eligibility probes')
            loops={n['Actual Loops'] for n in reads}
            self.assertIn(1,loops,'the fixture exercises a current requirement set')
            self.assertTrue(loops <= {0,1},
                            'each used requirement set is built once; an unneeded subplan may stay unused')

    def test_climb_execution_starts_despite_pending_source_maintenance_and_legacy_backlog(self):
        from rockingest_engine import climb_execution as execution,climb_work as work
        from rockingest_engine.db import enqueue
        from test_engine import save_settings
        save_settings(self,{'configuration':{},'revision':1})
        f=self.fixture()
        with connect() as db:
            # Other test fixtures share this disposable database. Only this
            # transaction's source participates, and the change is rolled back.
            db.execute("UPDATE sources SET climb_workflow='legacy' WHERE climb_workflow<>'legacy'")
            db.execute('UPDATE settings SET paused=false WHERE id=1')
            db.execute('UPDATE sources SET climb_workflow=%s WHERE id=%s',(work.POLICY,f['source']))
            enqueue(db,'maintain','blocked-maintenance-'+uid(),[])
            legacy='legacy-assembly-'+uid()
            enqueue(db,'assemble_climbs',legacy,[f['version'],1],queue='delivery')
            retained='retained-complete-'+uid()
            enqueue(db,'complete_climb',retained,[uid(),2],queue='delivery',delay=300)
            waiting='waiting-delivery-'+uid()
            enqueue(db,'deliver_climb',waiting,[uid(),0],queue=execution.QUEUE)
            before=db.execute('SELECT * FROM dbos.workflow_status WHERE workflow_uuid=%s',(retained,)).fetchone()
            execution.start(db);execution.start(db)
            after=db.execute('SELECT * FROM dbos.workflow_status WHERE workflow_uuid=%s',(retained,)).fetchone()
            self.assertEqual(after,{**before,'queue_name':execution.QUEUE})
            # A delivery waiting behind climb completions moves to its own lane.
            self.assertEqual(db.execute('SELECT queue_name FROM dbos.workflow_status WHERE workflow_uuid=%s',(waiting,)).fetchone()['queue_name'],
                             execution.DELIVERY)
            self.assertEqual(db.execute('SELECT queue_name FROM dbos.workflow_status WHERE workflow_uuid=%s',(legacy,)).fetchone()['queue_name'],'delivery')
            control=db.execute("SELECT * FROM dbos.workflow_status WHERE name='maintain_climbs' AND status='ENQUEUED'").fetchall()
            self.assertEqual(len(control),1)
            self.assertEqual(control[0]['queue_name'],execution.CONTROL)
            work.discover(db,f['version']);work.maintain(db)
            job=db.execute('SELECT * FROM climb_work WHERE subject_id=%s',(f['subject'],)).fetchone()
            queued=db.execute('SELECT queue_name FROM dbos.workflow_status WHERE workflow_uuid=%s',
                (f"complete-climb:{job['id']}:{job['generation']}",)).fetchone()
            self.assertEqual(queued['queue_name'],execution.QUEUE)
            self.assertEqual(job['queued_generation'],job['generation'])
            self.assertNotEqual(queued['queue_name'],'delivery')
            db.rollback()
        self.assertNotIn('catalogue_upkeep',[name for name,_ in execution.stages()])

    def test_prepared_climb_requirements_dispatch_without_source_reinterpretation(self):
        from rockingest_engine import climb_work as work,climb_requirements as requirements
        from rockingest_engine.db import add_unit,dispatch_units
        f=self.fixture()
        with connect() as db:
            db.execute('UPDATE settings SET paused=false WHERE id=1')
            db.execute('UPDATE sources SET climb_workflow=%s WHERE id=%s',(work.POLICY,f['source']))
            work.discover(db,f['version'])
            job=db.execute('SELECT * FROM climb_work WHERE subject_id=%s',(f['subject'],)).fetchone()
            unit=add_unit(db,f['version'],'climb_assess','independent-preparation',{'subjectIds':[f['subject']]})
            requirement=requirements.require(db,f['version'],'test:missing-name','absence',{'subjectId':f['subject']})
            db.execute('UPDATE climb_requirements SET work_ids=%s WHERE id=%s',([unit],requirement['id']))
            requirements.attach(db,job['id'],job['generation'],[requirement])
            db.execute('UPDATE climb_work SET queued_generation=generation WHERE id=%s',(job['id'],))
            with patch('rockingest_engine.interpretation.prepare',side_effect=AssertionError('Source-wide work must not run')):
                with patch('rockingest_engine.source_inference_order.blocked',return_value=False):
                    dispatch_units(db,f['version'],v2=True,ordering=False,climbs_only=True)
            row=db.execute('''SELECT w.queue_name FROM units u JOIN dbos.workflow_status w ON w.workflow_uuid=u.workflow_id
                WHERE u.id=%s''',(unit,)).fetchone()
            self.assertEqual(row['queue_name'],'inference')

    def test_superseded_snapshots_are_retired_but_referenced_ones_stay(self):
        # 2026-11-18: unreferenced snapshot history reached 62,349 rows (1.7 GB).
        import uuid
        from rockingest_engine import climb_work as work
        from rockingest_engine.climb_assembly import retire_superseded
        f=self.fixture()
        with connect() as db:
            db.execute('UPDATE sources SET climb_workflow=%s WHERE id=%s',(work.POLICY,f['source']))
            work.discover(db,f['version'])
            job=db.execute('SELECT * FROM climb_work WHERE subject_id=%s',(f['subject'],)).fetchone()
            ids=[str(uuid.uuid4()) for _ in range(3)]
            for n,identifier in enumerate(ids):
                db.execute('''INSERT INTO climb_assemblies(id,version_id,climb_id,subject_id,dependency_sha256,candidate,state,created_at)
                    VALUES(%s,%s,'climb-a',%s,%s,'{}','pending',now()-make_interval(mins=>%s))''',
                    (identifier,f['version'],f['subject'],'d%d'%n,10-n))
            other=str(uuid.uuid4())
            db.execute('''INSERT INTO climb_assemblies(id,version_id,climb_id,subject_id,dependency_sha256,candidate,state)
                VALUES(%s,%s,'climb-b',%s,'x','{}','pending')''',(other,f['version'],f['subject']))
            db.execute('UPDATE climb_work SET assembly_id=%s WHERE id=%s',(ids[0],job['id']))
            self.assertEqual(retire_superseded(db,f['version'],'climb-a',ids[2]),1)
            left={r['id'] for r in db.execute('SELECT id::text FROM climb_assemblies WHERE version_id=%s',(f['version'],))}
            self.assertEqual(left,{ids[0],ids[2],other})
            db.rollback()

    def test_approach_routing_runs_on_the_resident_engine_queue(self):
        # Cabo da Roca 2026-11-18: routing on the capture queue ran in the heavy capture
        # worker, which has no RockDB approach-evidence origin; all 27 routings failed.
        from rockingest_engine import climb_work as work,climb_requirements as requirements
        from rockingest_engine.db import add_unit,dispatch_units
        f=self.fixture()
        with connect() as db:
            db.execute('UPDATE settings SET paused=false WHERE id=1')
            db.execute('UPDATE sources SET climb_workflow=%s WHERE id=%s',(work.POLICY,f['source']))
            work.discover(db,f['version'])
            job=db.execute('SELECT * FROM climb_work WHERE subject_id=%s',(f['subject'],)).fetchone()
            unit=add_unit(db,f['version'],'climb_approach_route','resident-routing',
                          {'operation':'parking','sourceId':str(f['source']),'point':[-9.49,38.79],'parkingId':'p','evidenceIds':[]})
            requirement=requirements.require(db,f['version'],'parking:p','approach-routing',{'subjectId':f['subject']})
            db.execute('UPDATE climb_requirements SET work_ids=%s WHERE id=%s',([unit],requirement['id']))
            requirements.attach(db,job['id'],job['generation'],[requirement])
            db.execute('UPDATE climb_work SET queued_generation=generation WHERE id=%s',(job['id'],))
            with patch('rockingest_engine.interpretation.prepare',side_effect=AssertionError('Source-wide work must not run')):
                dispatch_units(db,f['version'],v2=True,ordering=False,climbs_only=True)
            row=db.execute('''SELECT w.queue_name FROM units u JOIN dbos.workflow_status w ON w.workflow_uuid=u.workflow_id
                WHERE u.id=%s''',(unit,)).fetchone()
            self.assertEqual(row['queue_name'],'climb-routing')

    def test_routing_left_on_other_queues_moves_or_is_cancelled(self):
        # 2026-11-18: a routing unit claimed by the capture worker stayed PENDING from 17:57
        # and held the capture queue; unclaimed ones must not wait behind delivery assembly.
        from rockingest_engine import climb_execution as execution
        from rockingest_engine.db import add_unit,enqueue
        f=self.fixture()
        with connect() as db:
            ids={}
            for name,queue in (('waiting','capture'),('claimed','capture'),('shared','delivery'),('engine','delivery')):
                unit=add_unit(db,f['version'],'climb_approach_route','migrate-'+name,
                              {'operation':'parking','sourceId':str(f['source']),'point':[-9.49,38.79],'parkingId':name,'evidenceIds':[]})
                workflow='unit:'+unit+':0'
                enqueue(db,'unit',workflow,[unit,0],queue=queue)
                db.execute('UPDATE units SET workflow_id=%s WHERE id=%s',(workflow,unit))
                ids[name]=workflow
            db.execute("UPDATE dbos.workflow_status SET status='PENDING',executor_id='capture-worker' WHERE workflow_uuid=%s",(ids['claimed'],))
            db.execute("UPDATE dbos.workflow_status SET status='PENDING',executor_id='engine-control' WHERE workflow_uuid=%s",(ids['engine'],))
            cancelled=[]
            moved,stranded=execution.migrate_routing(db,cancel=cancelled.append)
            self.assertEqual(sorted(moved),sorted([ids['waiting'],ids['shared']]))
            self.assertEqual(stranded,[ids['claimed']])
            self.assertEqual(cancelled,[ids['claimed']])
            queues={r['workflow_uuid']:r['queue_name'] for r in db.execute(
                'SELECT workflow_uuid,queue_name FROM dbos.workflow_status WHERE workflow_uuid=ANY(%s)',(list(ids.values()),))}
            self.assertEqual(queues[ids['waiting']],'climb-routing')
            self.assertEqual(queues[ids['shared']],'climb-routing')
            # A claimed run keeps its queue; only its cancellation sends it back through retry.
            self.assertEqual(queues[ids['claimed']],'capture')
            self.assertEqual(queues[ids['engine']],'delivery')
            self.assertEqual(execution.migrate_routing(db,cancel=cancelled.append)[0],[])
            db.rollback()

    def test_a_committed_climb_call_starts_the_sources_next_one_at_once(self):
        # Cabo da Roca 2026-11-15: the next call waited 15-60 s for a maintenance pass.
        from rockingest_engine import climb_execution as execution,climb_work as work,climb_requirements as requirements
        from rockingest_engine.db import add_unit
        f=self.fixture()
        with connect() as db:
            db.execute('UPDATE settings SET paused=false WHERE id=1')
            db.execute('UPDATE sources SET climb_workflow=%s WHERE id=%s',(work.POLICY,f['source']))
            work.discover(db,f['version'])
            job=db.execute('SELECT * FROM climb_work WHERE subject_id=%s',(f['subject'],)).fetchone()
            unit=add_unit(db,f['version'],'climb_assess','hand-off-next',{'subjectIds':[f['subject']]})
            requirement=requirements.require(db,f['version'],'test:hand-off','absence',{'subjectId':f['subject']})
            db.execute('UPDATE climb_requirements SET work_ids=%s WHERE id=%s',([unit],requirement['id']))
            requirements.attach(db,job['id'],job['generation'],[requirement])
            db.execute('UPDATE climb_work SET queued_generation=generation WHERE id=%s',(job['id'],))
        workflow=lambda db:db.execute('SELECT workflow_id FROM units WHERE id=%s',(unit,)).fetchone()['workflow_id']
        with patch('rockingest_engine.source_inference_order.blocked',return_value=False):
            with connect() as holder:
                holder.execute('SELECT id FROM versions WHERE id=%s FOR NO KEY UPDATE',(f['version'],))
                execution.hand_off(f['version'])
                self.assertIsNone(workflow(holder),'a source locked elsewhere waits for the next pass')
            execution.hand_off(f['version'])
        with connect() as db:
            row=db.execute('''SELECT w.queue_name FROM units u JOIN dbos.workflow_status w ON w.workflow_uuid=u.workflow_id
                WHERE u.id=%s''',(unit,)).fetchone()
            self.assertEqual(row['queue_name'],'inference')

    def test_rollout_is_readonly_until_applied_and_cannot_manufacture_acceptance(self):
        from rockingest_engine.climb_workflow_rollout import change
        f=self.fixture();request='isolated-workflow-rollout'
        with connect() as db:
            before=db.execute('SELECT count(*) n FROM decisions').fetchone()['n']
            db.commit();db.execute('SET TRANSACTION READ ONLY')
            proposal=change(db,f['source'],f['version'],[f['subject']],request)
            self.assertTrue(proposal['changed']);self.assertFalse(proposal['applied'])
            db.rollback()
            applied=change(db,f['source'],f['version'],[f['subject']],request,apply=True)
            self.assertTrue(applied['applied'])
            self.assertFalse(change(db,f['source'],f['version'],[f['subject']],request,apply=True)['changed'])
            self.assertEqual(db.execute('SELECT count(*) n FROM decisions').fetchone()['n'],before)
            self.assertEqual(db.execute("SELECT count(*) n FROM audit WHERE action='rocksuite.climb_workflow_changed' AND resource_id=%s",(f['source'],)).fetchone()['n'],1)
            self.assertFalse(db.execute('SELECT 1 FROM climb_outbox WHERE version_id=%s',(f['version'],)).fetchone())

    def test_input_change_before_new_edges_commit_retries_only_that_climb(self):
        from rockingest_engine import climb_work as work,climb_assembly as assembly
        f=self.fixture();_,_,owner,_=self.candidate(f)
        with connect() as db:
            db.execute('UPDATE sources SET climb_workflow=%s WHERE id=%s',(work.POLICY,f['source']))
            work.discover(db,f['version'])
            job=db.execute('SELECT * FROM climb_work WHERE subject_id=%s',(f['subject'],)).fetchone()
            db.execute('UPDATE climb_work SET queued_generation=generation WHERE id=%s',(job['id'],))
        compiler=assembly.compiler
        def concurrent_input(operation,value,raw=None):
            result=compiler(operation,value,raw)
            if operation=='assembleClimb':self.add_fact(f,'description','Additional independently approved synthetic description')
            return result
        with patch.object(assembly,'_snapshot_text',return_value=json.dumps(owner)),patch.object(assembly,'compiler',side_effect=concurrent_input):
            work.complete(str(job['id']),1)
        with connect() as db:
            current=db.execute('SELECT * FROM climb_work WHERE id=%s',(job['id'],)).fetchone()
            self.assertEqual(current['blocker'],['inputs_changed_during_completion'])
            self.assertGreater(current['generation'],current['completed_generation'])
            self.assertFalse(db.execute('SELECT 1 FROM climb_outbox WHERE version_id=%s',(f['version'],)).fetchone())

    def test_accepted_main_problem_wakes_its_variant_but_not_an_unrelated_climb(self):
        from rockingest_engine import climb_work as work
        f=self.fixture();main=self.fixture(f);unrelated=self.fixture(f)
        self.add_fact(f,'source_variant_of',{'schemaVersion':1,'mainSourceSubjectId':main['subject'],
            'qualifier':'Sit start','printed':'Synthetic source relationship'})
        version,rows,owner,candidate=self.candidate(f)
        with connect() as db:
            db.execute('UPDATE sources SET climb_workflow=%s WHERE id=%s',(work.POLICY,f['source']))
            work.discover(db,f['version'])
            job=db.execute('SELECT * FROM climb_work WHERE subject_id=%s',(f['subject'],)).fetchone()
            work.owner_references(db,job,rows,owner)
            db.execute('UPDATE climb_work SET completed_generation=generation,queued_generation=generation WHERE version_id=%s',(f['version'],))
            work.changed(db,f['version'],subjects=[main['subject']])
            generations={str(r['subject_id']):r['generation'] for r in db.execute('SELECT * FROM climb_work WHERE version_id=%s',(f['version'],))}
            self.assertEqual(generations[f['subject']],2)
            self.assertEqual(generations[unrelated['subject']],1)

    def test_verified_shared_photo_is_reused_for_one_climb_and_new_lines_keep_its_cleaned_bytes(self):
        from rockingest_engine import climb_topos as topos,climb_assets as assets
        from rockingest_engine.db import add_unit
        f=self.fixture();neighbour=self.fixture(f)
        lines=[{'subjectId':subject,'points':[{'x':.1,'y':.2},{'x':.3,'y':.4}],'label':str(i)}
            for i,subject in enumerate((f['subject'],neighbour['subject']))]
        with connect() as db:
            asset=assets.remember(db,f['version'],{'imageSha256':f['sha'],'width':200,'height':300},f['sha'])
            verification=add_unit(db,f['version'],'climb_topo_verify','checked-shared-photo',{
                'assetId':asset,'originalSha256':f['sha'],'lines':lines})
            receipt={'assetId':asset,'lines':lines,'outcome':'CLEANED',
                     'preparation':{'outcome':'CLEANED','originalSha256':f['sha'],'verificationId':verification}}
            db.execute('UPDATE units SET receipt=%s WHERE id=%s',(Jsonb(receipt),verification))
            value={'assetId':asset,'kind':'PHOTO','photographEstablished':True,'subjectId':f['subject'],
                'sourcePages':[1],'drawings':[{'points':lines[0]['points'],'label':lines[0]['label']}]}
            topos.plan(db,f['version'],[value])
            self.assertEqual(topos.prepared(db,f['version'],[value])[asset],receipt)
            self.assertFalse(db.execute("SELECT 1 FROM units WHERE version_id=%s AND kind='climb_topo_cleanup'",(f['version'],)).fetchone())
            changed=copy.deepcopy(value);changed['drawings'][0]['points'][0]['x']=.2
            topos.plan(db,f['version'],[changed])
            new=db.execute("SELECT input FROM units WHERE version_id=%s AND kind='climb_topo_cleanup'",(f['version'],)).fetchone()
            self.assertEqual(new['input']['reusePreparationId'],verification)
            self.assertNotIn(asset,topos.prepared(db,f['version'],[changed]),'A new line still needs its own independent verification')

    def test_an_assembler_failure_is_retried_with_backoff_not_left_for_an_input_change(self):
        from rockingest_engine import climb_work as work, climb_assembly as assembly
        f=self.fixture();_,_,owner,_=self.candidate(f)
        with connect() as db:
            db.execute('UPDATE sources SET climb_workflow=%s WHERE id=%s',(work.POLICY,f['source']))
            work.discover(db,f['version'])
            job=db.execute('SELECT * FROM climb_work WHERE subject_id=%s',(f['subject'],)).fetchone()
            db.execute('UPDATE climb_work SET queued_generation=generation WHERE id=%s',(job['id'],))
        real=assembly.compiler
        def failing(operation,value,raw=None):
            result=real(operation,value,raw)
            # As when the owner archived a context record the assembly still names (2026-11-19).
            return {**result,'errors':[*result['errors'],'assembly_failed:Missing climbing relationship: synthetic']} if operation=='assembleClimb' else result
        with patch.object(assembly,'_snapshot_text',return_value=json.dumps(owner)),patch.object(assembly,'compiler',side_effect=failing):
            work.complete(str(job['id']),job['generation'])
        with connect() as db:
            row=db.execute("SELECT *,extract(epoch FROM retry_at-now()) wait FROM climb_work WHERE id=%s",(job['id'],)).fetchone()
            self.assertEqual(row['state'],'failed')
            self.assertEqual(row['attempts'],1)
            self.assertGreater(row['generation'],row['completed_generation'],'the scheduler retries it without a new input')
            self.assertTrue(200<row['wait']<=300,row['wait'])

    def test_an_owner_refusal_of_a_finished_climb_is_retried_with_backoff(self):
        from rockingest_engine import climb_work as work, climb_assembly as assembly
        f=self.fixture();_,_,owner,_=self.candidate(f)
        with connect() as db:
            db.execute('UPDATE sources SET climb_workflow=%s WHERE id=%s',(work.POLICY,f['source']))
            work.discover(db,f['version'])
            job=db.execute('SELECT * FROM climb_work WHERE subject_id=%s',(f['subject'],)).fetchone()
            db.execute('UPDATE climb_work SET queued_generation=generation WHERE id=%s',(job['id'],))
        real=assembly.compiler
        def refusing(operation,value,raw=None):
            if operation=='validateGraph':
                raise assembly.CompilerFailure('climb_assembly_failed','Error: Missing or invalid climbing relationship: synthetic')
            return real(operation,value,raw)
        generation=job['generation']
        for _ in range(4):
            with patch.object(assembly,'_snapshot_text',return_value=json.dumps(owner)),patch.object(assembly,'compiler',side_effect=refusing):
                work.complete(str(job['id']),generation)
            with connect() as db:
                units=db.execute("SELECT * FROM units WHERE version_id=%s AND kind='climb_assess' AND receipt IS NULL",(f['version'],)).fetchall()
                for unit in units:
                    proposal={'assessments':[{'element':unit['input']['elements'][0],'status':'ABSENT',
                        'reason':'Isolated synthetic original omits this element','pageIds':[f['page']]}]}
                    assessment.commit(db,unit,proposal)
                    check=db.execute("SELECT * FROM units WHERE version_id=%s AND kind='climb_verify_absence' AND input_key=%s",
                        (f['version'],unit['input_key'])).fetchone()
                    assessment.commit(db,check,proposal)
                row=db.execute("SELECT *,extract(epoch FROM retry_at-now()) wait FROM climb_work WHERE id=%s",(job['id'],)).fetchone()
                if row['blocker']==['climb_assembly_failed']:
                    break
                generation=row['generation']
                db.execute('UPDATE climb_work SET queued_generation=generation WHERE id=%s',(job['id'],))
        self.assertEqual(row['blocker'],['climb_assembly_failed'])
        self.assertEqual(row['state'],'failed','a finished climb the owner refused is retried, not left blocked')
        self.assertEqual(row['attempts'],1)
        self.assertGreater(row['generation'],row['completed_generation'])
        self.assertTrue(200<row['wait']<=300,row['wait'])

    def test_one_complete_climb_queues_while_neighbour_is_unfinished_and_survives_restart(self):
        from rockingest_engine import climb_work as work, climb_assembly as assembly
        f=self.fixture(); neighbour=self.fixture(f,located=False)
        _,_,owner,_=self.candidate(f)
        with connect() as db:
            db.execute('UPDATE sources SET climb_workflow=%s WHERE id=%s',(work.POLICY,f['source']))
            work.discover(db,f['version'])
            job=db.execute('SELECT * FROM climb_work WHERE subject_id=%s',(f['subject'],)).fetchone()
            db.execute('UPDATE climb_work SET queued_generation=generation WHERE id=%s',(job['id'],))
        with patch.object(assembly,'_snapshot_text',return_value=json.dumps(owner)):
            work.complete(str(job['id']),1)
        # Rules 5: nothing is delivered while the climb's own assessments continue;
        # one complete revision follows once all of them are done.
        completed_elements=set()
        for _ in range(3):
            with connect() as db:
                units=db.execute("SELECT * FROM units WHERE version_id=%s AND kind='climb_assess' AND receipt IS NULL",(f['version'],)).fetchall()
                if not units:
                    break
                self.assertIsNone(self.receive_pending_partial(db,f['version'],owner))
                completed_elements.update(u['input']['elements'][0] for u in units)
                for unit in units:
                    proposal={'assessments':[{'element':unit['input']['elements'][0],'status':'ABSENT',
                        'reason':'Isolated synthetic original omits this element','pageIds':[f['page']]}]}
                    assessment.commit(db,unit,proposal)
                    verification=db.execute("SELECT * FROM units WHERE version_id=%s AND kind='climb_verify_absence' AND input_key=%s",
                        (f['version'],unit['input_key'])).fetchone()
                    assessment.commit(db,verification,proposal)
                generation=db.execute('SELECT generation FROM climb_work WHERE id=%s',(job['id'],)).fetchone()['generation']
                db.execute('UPDATE climb_work SET queued_generation=generation WHERE id=%s',(job['id'],))
            with patch.object(assembly,'_snapshot_text',return_value=json.dumps(owner)):
                work.complete(str(job['id']),generation)
        # The line follows from the verified photograph absence; it is never asked on its own.
        self.assertEqual(completed_elements,{'guidebook_map','photograph'})
        with patch.object(assembly,'_snapshot_text',return_value=json.dumps(owner)):
            # Recovered durable invocation cannot create another delivery.
            work.complete(str(job['id']),generation)
        with connect() as db:
            outbox=db.execute("SELECT * FROM climb_outbox WHERE version_id=%s AND state='pending'",(f['version'],)).fetchall()
            self.assertEqual(len(outbox),1)
            row=outbox[0]
            self.assertEqual(row['revision'],1)
            self.assertNotIn('processing',row['payload']['records'][0]['fields']['climb'])
            self.assertEqual(db.execute('SELECT state FROM climb_work WHERE id=%s',(job['id'],)).fetchone()['state'],'queued')
            self.assertEqual(db.execute('SELECT state FROM climb_work WHERE subject_id=%s',(neighbour['subject'],)).fetchone()['state'],'pending')
            before=db.execute('SELECT count(*) n FROM units').fetchone()['n']
            # The complete receiver-facing proof must work in a read-only DB
            # transaction, not merely a patched add_unit call.
            db.commit();db.execute('SET TRANSACTION READ ONLY')
            with patch.object(assembly,'snapshot',return_value=owner):
                proof=assembly.proof(db,{'schemaVersion':1,'contract':'rocksuite.climb-seal.request.v1',
                    'idempotencyKey':str(row['id']),'payloadSha256':row['payload_sha256']})
            self.assertEqual(proof['payloadSha256'],row['payload_sha256'])
            self.assertEqual(db.execute('SELECT count(*) n FROM units').fetchone()['n'],before)
        # A rejected envelope remains history when the same evidence is ready
        # again. Its tied owner revision must not hide the accepted replacement.
        with connect() as db:
            db.execute("UPDATE climb_outbox SET state='superseded',error_code='climb_evidence_changed' WHERE id=%s",(row['id'],))
            work.changed(db,f['version'],climb_id=row['climb_id'])
            generation=db.execute('SELECT generation FROM climb_work WHERE id=%s',(job['id'],)).fetchone()['generation']
        with patch.object(assembly,'_snapshot_text',return_value=json.dumps(owner)):
            work.complete(str(job['id']),generation)
        with connect() as db:
            replacement=db.execute("SELECT * FROM climb_outbox WHERE version_id=%s AND state='pending'",(f['version'],)).fetchone()
            self.assertNotEqual(replacement['id'],row['id'])
            self.assertEqual(replacement['revision'],row['revision'])
            receipt={'schemaVersion':1,'contract':'rocksuite.climb-receipt.v1','id':uid(),
                **{key:replacement['payload'][key] for key in ('idempotencyKey','climbId','revisionId','revision','operation')},
                'payloadSha256':replacement['payload_sha256'],'complete':True,
                'receivedAt':'2026-11-17T00:00:00Z','through':'1'}
            assembly.accepted(db,replacement,receipt)
            work.changed(db,f['version'],climb_id=row['climb_id'])
            generation=db.execute('SELECT generation FROM climb_work WHERE id=%s',(job['id'],)).fetchone()['generation']
        with patch.object(assembly,'_snapshot_text',return_value=json.dumps(owner)):
            work.complete(str(job['id']),generation)
        with connect() as db:
            self.assertEqual(db.execute('SELECT state FROM climb_work WHERE id=%s',(job['id'],)).fetchone()['state'],'imported')
            self.assertEqual(db.execute('SELECT state,payload,payload_sha256 FROM climb_outbox WHERE id=%s',(row['id'],)).fetchone(),
                {'state':'superseded','payload':row['payload'],'payload_sha256':row['payload_sha256']})

    def test_source_ticks_and_duplicate_events_cannot_requeue_all_climbs(self):
        from rockingest_engine import climb_work as work, climb_assembly as assembly
        from rockingest_engine.db import add_unit
        f=self.fixture();other=self.fixture(f)
        with connect() as db:
            db.execute('UPDATE sources SET climb_workflow=%s WHERE id=%s',(work.POLICY,f['source']))
            work.discover(db,f['version'])
            assembly.request(db,f['version'])
            unit=add_unit(db,f['version'],'climb_assess','event-test',{'subjectIds':[f['subject']]})
            assembly.request(db,f['version'],unit_id=unit)
            assembly.request(db,f['version'],unit_id=unit)
            generations={str(r['subject_id']):r['generation'] for r in db.execute('SELECT * FROM climb_work WHERE version_id=%s',(f['version'],))}
            self.assertEqual(generations,{f['subject']:2,other['subject']:1})

    def test_unchanged_absence_question_survives_new_assembly(self):
        f = self.fixture(named=False)
        version, rows, owner, candidate = self.candidate(f)
        candidate['missing'] = ['name']
        with connect() as db:
            assessment.omissions(db, version, candidate, uid())
            first = db.execute("SELECT id,input FROM units WHERE version_id=%s AND kind='climb_assess'",
                               (f['version'],)).fetchall()
            changed = copy.deepcopy(candidate)
            changed['dependencySha256'] = 'f' * 64
            assessment.omissions(db, version, changed, uid())
            after = db.execute("SELECT id,input FROM units WHERE version_id=%s AND kind='climb_assess'",
                               (f['version'],)).fetchall()
        self.assertTrue(first)
        self.assertEqual(first, after, 'A different assembly must not buy another unchanged absence review')

    def test_reading_omission_proofs_cannot_schedule_work(self):
        f = self.fixture(named=False)
        version, rows, owner, candidate = self.candidate(f)
        with connect() as db, patch.object(assessment, 'add_unit', side_effect=AssertionError('A seal is read-only')):
            self.assertIsNone(assessment.omissions(db, version, candidate, uid(), plan=False))

    def test_shared_requirement_has_one_identity_and_wakes_only_its_consumers(self):
        from rockingest_engine import climb_requirements as requirements
        f = self.fixture()
        jobs = [uid(), uid(), uid()]
        with connect() as db:
            for job in jobs:
                db.execute('''INSERT INTO climb_work(id,source_id,version_id,subject_id,completed_generation)
                    VALUES(%s,%s,%s,%s,1)''', (job, f['source'], f['version'], uid()))
            inputs = {'originalSha256': f['sha'], 'target': 'sector-definition'}
            first = requirements.require(db, f['version'], 'shared-sector', 'identity', inputs)
            again = requirements.require(db, f['version'], 'shared-sector', 'identity', inputs)
            self.assertEqual(first['id'], again['id'])
            requirements.attach(db, jobs[0], 1, [first])
            requirements.attach(db, jobs[1], 1, [again])
            proof = {'independentVerificationId': uid(), 'inputSha256': first['input_sha256']}
            requirements.finish(db, first['id'], 'verified', receipt=proof)
            requirements.finish(db, first['id'], 'verified', receipt=proof)
            rows = {str(r['id']): r['generation'] for r in db.execute(
                'SELECT id,generation FROM climb_work WHERE id=ANY(%s::uuid[])', (jobs,))}
            self.assertEqual([rows[j] for j in jobs], [2, 2, 1])
            changed = requirements.require(db, f['version'], 'shared-sector', 'identity',
                {**inputs, 'originalSha256': 'e' * 64})
            self.assertNotEqual(changed['id'], first['id'])
            self.assertEqual(changed['state'], 'pending')
            self.assertEqual(requirements.proofs(db, [first['id']])[0]['state'], 'verified')
            with self.assertRaisesRegex(ValueError, 'requirements_pending'):
                requirements.proofs(db, [changed['id']])

    def test_requirement_cannot_treat_failure_as_verified_absence(self):
        from rockingest_engine import climb_requirements as requirements
        f = self.fixture()
        with connect() as db:
            requirement = requirements.require(db, f['version'], 'photo', 'preparation', {'sha256': f['sha']})
            requirements.finish(db, requirement['id'], 'failed', reason='image_unreadable')
            with self.assertRaisesRegex(ValueError, 'requirement_proof_required'):
                requirements.finish(db, requirement['id'], 'absent')
            with self.assertRaisesRegex(ValueError, 'requirements_pending'):
                requirements.proofs(db, [requirement['id']])

    def test_a_receipt_complete_climb_preempts_an_unchanged_blocked_fast_lane_ticket(self):
        from rockingest_engine import climb_work as work, climb_requirements as requirements
        from rockingest_engine.db import enqueue, add_unit
        f = self.fixture()
        fixtures = [f, *[self.fixture(f) for _ in range(2)]]
        with connect() as db, db.transaction(force_rollback=True):
            db.execute("UPDATE sources SET climb_workflow='legacy' WHERE climb_workflow<>'legacy'")
            db.execute('UPDATE sources SET climb_workflow=%s WHERE id=%s', (work.POLICY, f['source']))
            work.discover(db, f['version'])
            jobs = {str(r['subject_id']): r for r in db.execute(
                'SELECT * FROM climb_work WHERE version_id=%s', (f['version'],))}
            assembly = uid()
            db.execute("INSERT INTO climb_assemblies(id,version_id,climb_id,subject_id,dependency_sha256,candidate,state) VALUES(%s,%s,%s,%s,%s,'{}','pending')",
                       (assembly, f['version'], uid(), f['subject'], 'a' * 64))
            tickets = []
            for fixture in fixtures:
                job = jobs[fixture['subject']]
                key = f"complete-climb:{job['id']}:1"
                tickets.append(key)
                enqueue(db, 'complete_climb', key, [str(job['id']), 1], queue='climbs')
                db.execute('UPDATE climb_work SET queued_generation=1,completed_generation=1,generation=1,assembly_id=%s,state=%s WHERE id=%s',
                           (assembly, 'blocked', job['id']))
            unchanged, ready, opened = (jobs[fixtures[0]['subject']], jobs[fixtures[1]['subject']], jobs[fixtures[2]['subject']])
            db.execute("UPDATE climb_work SET blocker=%s WHERE id=%s", (Jsonb(['physical_rock_unresolved']), unchanged['id']))
            db.execute("UPDATE climb_work SET blocker=%s WHERE id=%s", (Jsonb(['pending_work:line']), ready['id']))
            db.execute("UPDATE climb_work SET blocker=%s WHERE id=%s", (Jsonb(['sector_access_incomplete:gate']), opened['id']))
            db.execute("""INSERT INTO audit(action,resource_id,details) VALUES
                ('rocksuite.climb_work.completed',%s,%s)""",
                (unchanged['id'], Jsonb({'errors': ['physical_rock_unresolved'], 'state': 'blocked'})))
            unit = add_unit(db, f['version'], 'climb_assess', 'answered-' + uid(), {'subjectId': str(fixtures[1]['subject'])})
            db.execute("UPDATE units SET receipt='{}',completed_at=now() WHERE id=%s", (unit,))
            requirement = requirements.require(db, f['version'], 'line:' + str(ready['id']), 'omission:line',
                                               {'subjectId': str(fixtures[1]['subject'])}, work_ids=[unit])
            requirements.attach(db, ready['id'], 1, [requirement])
            work.prioritize_pending(db)
            priority = lambda job: db.execute(
                "SELECT priority FROM dbos.workflow_status WHERE workflow_uuid=%s",
                (f"complete-climb:{job['id']}:1",)).fetchone()['priority']
            self.assertEqual(priority(ready), work.PREEMPT_PRIORITY)
            self.assertEqual(priority(unchanged), 100, 'an unchanged blocker does not take a fast-lane seat')
            self.assertEqual(priority(opened), 1)
            db.execute("UPDATE dbos.workflow_status SET priority=100 WHERE workflow_uuid=%s",
                       (f"complete-climb:{ready['id']}:1",))
            db.execute("UPDATE dbos.workflow_status SET priority=1 WHERE workflow_uuid=%s",
                       (f"complete-climb:{unchanged['id']}:1",))
            work.prioritize_pending(db)
            self.assertEqual(priority(ready), work.PREEMPT_PRIORITY)
            self.assertEqual(priority(unchanged), 1)
            self.assertLess(priority(ready), priority(unchanged))

            # Mito & Meca had both readings back, but both said the drawn line was
            # present. Rejudging the same evidence left exactly the same blocker.
            checked_at = db.execute('SELECT clock_timestamp() AS t').fetchone()['t']
            db.execute("INSERT INTO audit(action,resource_id,details) VALUES('rocksuite.climb_work.completed',%s,%s)",
                       (ready['id'], Jsonb({'errors': ['pending_work:line'], 'state': 'blocked',
                                            'receiptCheckStartedAt': checked_at.isoformat()})))
            db.execute("UPDATE dbos.workflow_status SET priority=100 WHERE workflow_uuid=%s", (tickets[1],))
            work.prioritize_pending(db)
            self.assertEqual(priority(ready), 100, 'the retained answers have already been judged')
            recovery = add_unit(db, f['version'], 'review_interpretation', 'line-recovery-' + uid(), {})
            requirements.require(db, f['version'], requirement['resource_key'], requirement['kind'],
                                 requirement['input'], work_ids=[recovery])
            work.prioritize_pending(db)
            self.assertEqual(priority(ready), 100, 'its linked recovery still owes an answer')
            db.execute("UPDATE units SET receipt='{}',completed_at=clock_timestamp() WHERE id=%s", (recovery,))
            work.prioritize_pending(db)
            self.assertEqual(priority(ready), work.PREEMPT_PRIORITY, 'fresh recovery evidence gets a turn')
