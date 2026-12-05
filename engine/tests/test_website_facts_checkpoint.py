"""Ordinary source-stage checkpoint controls without a real owner or replayed approval."""
from collections import Counter
from copy import deepcopy
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from hashlib import sha256
from unittest import TestCase
from unittest.mock import patch
from uuid import UUID
from datetime import datetime,timezone
import json,os,sqlite3

import website_facts_checkpoint as checkpoint
import website_pre_facts_checkpoint as pre
import numpy as np
from rockingest_engine.db import canonical,digest

class Result:
    def __init__(self,cursor):self.cursor=cursor
    def fetchone(self):
        row=self.cursor.fetchone()
        if row is None:return None
        return {k:json.loads(v) if k in ('input','receipt') and v else v for k,v in dict(row).items()}

class Store:
    """Run the actual checkpoint SQL and pointer predicate in SQLite; syntax
    substitutions only for PostgreSQL bind parameters / cast / JSON adapter.
    This is not a real PG or owner acceptance."""
    def __init__(self,source):
        self.db=sqlite3.connect(':memory:');self.db.row_factory=sqlite3.Row;self.db.create_function('now',0,lambda:'settled')
        self.db.executescript('''CREATE TABLE units(id text PRIMARY KEY, version_id text, kind text, input_key text,input text,receipt text,completed_at text,error_code text);
          CREATE TABLE versions(id text,source_id text,sha256 text,original_blob text,current bool);
          CREATE TABLE source_import_sections(version_id text,section text,inventory_id text);''')
        self.db.execute('INSERT INTO versions VALUES(?,?,?,?,1)',(source['versionId'],source['sourceId'],source['archiveSha256'],source['archiveSha256']))
        self.scope=source;self.writes=0;self.sql=[]
    def execute(self,statement,args):
        self.sql.append(statement)
        if statement.startswith('UPDATE'):self.writes+=1
        args=tuple(canonical(a.obj).decode() if hasattr(a,'obj') else a for a in args)
        statement=statement.replace("(head_unit.input->>'stage')::int","CAST(head_unit.input->>'stage' AS INTEGER)").replace('%s','?')
        return Result(self.db.execute(statement,args))
    def stage(self,saved,identifier='source-stage-1'):
        value={'section':self.scope['section'],'entries':saved['inventory'],'unresolved':saved['readings']['unresolvedLegends'],
               'stage':1,'basis':self.scope['readerBasis'],'sourceEvidenceBasis':self.scope['sourceEvidenceBasis']}
        if saved['documentary_holds']:value['documentaryMediaHolds']=saved['documentary_holds']
        self.db.execute('INSERT INTO units VALUES(?,?,?,?,?,?,?,?)',(identifier,self.scope['versionId'],'source_entry_inventory',digest(value),canonical(value).decode(),None,None,None))
        self.db.execute('INSERT INTO source_import_sections VALUES(?,?,?)',(self.scope['versionId'],self.scope['section'],identifier));return identifier
    def retain(self,_,version,kind,key,value):
        self.writes+=1;identifier=digest([version,kind,key]);self.db.execute('INSERT OR IGNORE INTO units VALUES(?,?,?,?,?,?,?,?)',(identifier,version,kind,key,canonical(value).decode(),None,None,None));return identifier


def state():
    value={k:None for k in checkpoint.FIELDS};value.update(inventory=[{'subjectId':'subject','appearances':[{'slot':1,'originalSha256':'f'*64,'trace':'verified'}]}],
        readings={'unresolvedLegends':[]},documentary_holds=[],counts=Counter({'rock_photo':1}),pending_gallery_assets=set(),
        checked_drawings={('subject',7):{'1':[(1,2),(3,4)]}},
        composite_pages={2:({'id':UUID(int=9),'number':7,'updated_at':datetime(2026,12,5,tzinfo=timezone.utc)},'unit')},
        marked_subject=None,plates={1:{'reading':{'lines':[]}}},composite_plates={})
    return value

def scope():return checkpoint.basis({'id':'edition','source_id':'source','sha256':'a'*64},'https://publisher.test/section','b'*64,'c'*64,{'pendingSourceLines'})

class CheckpointTests(TestCase):
    def test_atomic_checkpoint_resume_and_no_second_write(self):
        source=scope();store=Store(source);value=state();stage=store.stage(value)
        with TemporaryDirectory() as directory,ExitStack() as stack:
            root=Path(directory);puts=[]
            def put(raw):
                s=sha256(raw).hexdigest();(root/s).write_bytes(raw);puts.append(s);return s
            def read(s):
                b=(root/s).read_bytes()
                if sha256(b).hexdigest()!=s:raise RuntimeError('evidence_integrity_failure')
                return b
            stack.enter_context(patch.object(checkpoint.blobs,'put',side_effect=put));stack.enter_context(patch.object(checkpoint.blobs,'path',side_effect=lambda s:root/s));stack.enter_context(patch.object(checkpoint.blobs,'read',side_effect=read));stack.enter_context(patch.object(checkpoint,'foreground_unit',side_effect=store.retain))
            self.assertTrue(checkpoint.save(store,source,stage,value));writes=store.writes
            self.assertEqual(checkpoint.load(store,source),value)
            self.assertFalse(checkpoint.save(store,source,stage,value));self.assertEqual(store.writes,writes);self.assertEqual(len(puts),1)
            # New reader generation/capability/source, wrong section or a new
            # source preview cannot borrow the old checkpoint.
            for changed in ({**source,'readerBasis':'0'*64},{**source,'sourceEvidenceBasis':'1'*64},
                            {**source,'section':'https://publisher.test/other'},{**source,'readerCapabilities':[]}):
                self.assertIsNone(checkpoint.load(store,changed))
            row=store.db.execute('SELECT input FROM units WHERE id=?',(stage,)).fetchone()[0]
            data=json.loads(row);data['stage']=0;store.db.execute('UPDATE units SET input=? WHERE id=?',(canonical(data).decode(),stage));self.assertIsNone(checkpoint.load(store,source))
            store.db.execute('UPDATE units SET input=? WHERE id=?',(row,stage));self.assertEqual(checkpoint.load(store,source),value)
            (root/puts[0]).write_bytes(b'fault');self.assertIsNone(checkpoint.load(store,source))
            self.assertEqual(store.writes,writes)
        store.db.close()
    def test_real_ink_station_shape_both_checkpoints_resume_exact_scalars(self):
        # local_itinerary returns list(np.array(nodes[i][:2])/frame), not
        # list of exact builtin float. In the retained W reproduction the
        # ordinary itinerary produces fourteen such native measurements.
        anchors=[list(np.array([x,y])/np.array([1799,1001])) for x,y in
                 ((123,761),(137,599),(211,403),(282,91))]
        stations=[list(np.array([x,y])/np.array([1799,1001])) for x,y in
                  ((131,755),(215,399),(291,85))]
        line={'sourceAnchors':anchors,'stationEvidence':{'openOrSlashed':stations}}
        value=state();value['plates'][1]['reading']['lines']=[line]
        source=scope();store=Store(source);stage=store.stage(value)
        source_pre=pre.basis(source);optical={k:None for k in pre.FIELDS}
        optical.update(gallery_plates=value['plates'],coreFingerprint='a'*64,catalogueFingerprint='b'*64)
        with TemporaryDirectory() as directory,ExitStack() as stack:
            root=Path(directory);puts=[]
            def put(raw):
                checksum=sha256(raw).hexdigest();(root/checksum).write_bytes(raw);puts.append(checksum);return checksum
            def read(checksum):
                raw=(root/checksum).read_bytes()
                if sha256(raw).hexdigest()!=checksum:raise RuntimeError('evidence_integrity_failure')
                return raw
            stack.enter_context(patch.object(checkpoint.blobs,'put',side_effect=put))
            stack.enter_context(patch.object(checkpoint.blobs,'path',side_effect=lambda s:root/s))
            stack.enter_context(patch.object(checkpoint.blobs,'read',side_effect=read))
            stack.enter_context(patch.object(checkpoint,'foreground_unit',side_effect=store.retain))
            stack.enter_context(patch.object(pre,'foreground_unit',side_effect=store.retain))
            # An interrupted exact request unit may exist but isn't a receipt.
            store.retain(None,source['versionId'],checkpoint.KIND,digest(source),source)
            store.retain(None,source['versionId'],pre.KIND,digest(source_pre),source_pre)
            report={};self.assertTrue(checkpoint.save(store,source,stage,value,report))
            self.assertEqual(report['numpyScalars'],{'float64':14});self.assertEqual(report['reason'],'retained')
            report={};self.assertTrue(pre.save(store,source_pre,optical,put,report))
            self.assertEqual(report['numpyScalars'],{'float64':14});self.assertEqual(report['reason'],'retained')
            restored=checkpoint.load(store,source);refined=pre.load(store,source_pre)
            for readback in (restored['plates'],refined['gallery_plates']):
                got=readback[1]['reading']['lines'][0]
                self.assertEqual(got,line)
                self.assertIs(type(got['sourceAnchors'][0][0]),np.float64)
                self.assertEqual(canonical(got),canonical(line))
            writes=store.writes;report={}
            self.assertFalse(checkpoint.save(store,source,stage,value,report));self.assertEqual(report['reason'],'already_retained')
            self.assertTrue(pre.save(store,source_pre,optical,put,report));self.assertEqual(report['reason'],'already_retained')
            self.assertEqual((store.writes,len(puts)),(writes,2))
            store.db.execute('UPDATE versions SET current=0')
            self.assertIsNone(checkpoint.load(store,source));self.assertIsNone(pre.load(store,source_pre))
            self.assertFalse(pre.save(store,source_pre,optical,put,report));self.assertEqual(report['reason'],'edition_identity_unavailable')
        store.db.close()

    def test_codec_bounded_and_no_nonfinite_arrays_or_unrepresentable_scalars(self):
        values=[np.int16(-17),np.uint64(2**64-1),np.float32(.125),np.float64(-0.),np.bool_(True)]
        got=checkpoint.decode(checkpoint.encode(values))
        self.assertEqual([type(v) for v in got],[type(v) for v in values])
        self.assertEqual(got,values);self.assertTrue(np.signbit(got[3]))
        for raw in (['numpy',['int8',128]],['numpy',['float32',.1]],['numpy',['bool',5]],['numpy',['float64',float('inf')]]):
            with self.assertRaises(ValueError):checkpoint.decode(raw)
        source=scope();store=Store(source);value=state();stage=store.stage(value)
        try:
            for v,reason in [(np.ones((4,4)),'context_unsupported_array'),(np.float64(float('nan')),'context_nonfinite_value'),(b'buffer','context_unsupported_value')]:
                value['plates'][1]['reading']['lines']=[v];report={}
                with patch.object(checkpoint.blobs,'put') as put:
                    self.assertFalse(checkpoint.save(store,source,stage,value,report));put.assert_not_called()
                    self.assertEqual(report['reason'],reason);self.assertEqual(report['field'],'plates')
            value['plates'][1]['reading']['lines']=[1,2,3]
            with patch.object(checkpoint,'MAX_NODES',6):
                report={};self.assertFalse(checkpoint.save(store,source,stage,value,report));self.assertEqual(report['reason'],'context_structure_limit')
        finally:store.db.close()

    def test_checkpoint_requires_the_stage_after_pending_projection_changes(self):
        source=scope();store=Store(source);value=state()
        try:
            before=store.stage(value)
            # Foreground can publish stage one before a marked relationship
            # reopens it, then registers new scoped gallery occurrences.
            value['inventory'][0]['appearances'][0]['galleryFrame']={'pageId':'page'}
            with patch.object(checkpoint.blobs,'put') as put:
                self.assertFalse(checkpoint.save(store,source,before,value))
                put.assert_not_called()
            store.db.execute('DELETE FROM source_import_sections')
            after=store.stage(value,'source-stage-1-with-gallery-frame')
            self.assertTrue(checkpoint.matches(value,checkpoint.stage_one(store,source,after)))
            self.assertFalse(checkpoint.matches(value,checkpoint.stage_one(store,source,before)))
        finally:
            store.db.close()

    def test_no_marked_or_diagnostic_resume_and_scoped_frame_reopen(self):
        v={'id':'edition','source_id':'source','sha256':'a'*64}
        self.assertIsNone(checkpoint.basis(v,'sector','b'*64,'c'*64,[],marked=True));self.assertIsNone(checkpoint.basis(v,'sector','b'*64,'c'*64,[],diagnostics=True))
        value=state();view=value['inventory'][0]['appearances'][0];view['galleryFrame']={'pageId':'page'};value['pending_gallery_assets']={'asset'}
        from rockingest_engine import website_catalog_frames as frames
        with patch.object(frames,'registered_input',return_value={'stagedFrameSha256':'frame'}) as register,patch.object(frames,'projection_unit',return_value={}),patch.object(frames,'projected_asset',return_value=({'assetId':'asset','sha256':'jpeg'},None)) as projection:
            self.assertEqual(checkpoint.reopen_rendered(None,v,'sector',value),{('frame',None,None):{'assetId':'asset','sha256':'jpeg'}})
            # Identical repeated occurrence reuses exact SQL projection; a
            # different source occurrence must be independently bound.
            value['inventory'].append({'appearances':[deepcopy(view)]});register.reset_mock();self.assertIsNotNone(checkpoint.reopen_rendered(None,v,'sector',value));self.assertEqual(register.call_count,1)
            value['inventory'][-1]['appearances'][0]['originalSha256']='x'*64;register.reset_mock();self.assertIsNotNone(checkpoint.reopen_rendered(None,v,'sector',value));self.assertEqual(register.call_count,2)
            projection.return_value=None;self.assertIsNone(checkpoint.reopen_rendered(None,v,'sector',value))
    def test_legacy_raw_current_W_not_misrepresented_as_full_context(self):
        p=os.getenv('WEBSITE_CHECKPOINT_ACTUAL_W')
        if not p:self.skipTest('actual W raw witness not configured')
        raw=Path(p).read_bytes();self.assertEqual(sha256(raw).hexdigest(),'2954487702e49db88e3acaae0003387971ea2e2aaef4722ea1ad31eaa9cb9e95')
        v=json.loads(raw)['currentInput'];self.assertEqual(v['stage'],1);self.assertEqual(len(v['entries']),102)
        self.assertEqual(sum(len(row['appearances']) for row in v['entries']),210);self.assertNotIn('sourceEvidenceBasis',v)
        self.assertFalse(set(checkpoint.FIELDS)<=set(v));self.assertIsNone(checkpoint.basis({'id':'v','source_id':'s','sha256':'a'*64},v['section'],v['basis'],v.get('sourceEvidenceBasis'),[]))
        values=state();values.update(inventory=v['entries'],readings={'unresolvedLegends':v['unresolved']},documentary_holds=v.get('documentaryMediaHolds',[]))
        # Serialize genuine retained records with synthetic minimal other
        # context for a codec size/integrity control, not a resume receipt.
        compressed=checkpoint.pack(values);self.assertEqual(checkpoint.unpack(compressed),values)
        print(json.dumps({'actualStage1InventoryEntries':102,'actualAppearances':210,'testOnlyCheckpointBytes':len(compressed),'legacyResumeAdmitted':False}))

    def test_normal_foreground_resume_enters_current_approval_media_and_assembly_not_optics(self):
        from contextlib import nullcontext
        from types import SimpleNamespace
        from unittest.mock import Mock
        from zipfile import ZipFile
        import foreground_website_rows as reader
        import foreground_delivery as delivery
        import website_inventory_progress as progress
        import website_effective_grades as grades
        import website_linked_pitches as linked
        from rockingest_engine import reader_delivery_capabilities,source_imports
        values=state();values.update(readings={'tableClimbs':[],'legendOnlyReadings':[],'unresolvedLegends':[]},checked=[],
            documentary=[],subjects=['subject'],gallery_subjects=[],cross_listings=[],map_audit=None,printed_maps=[],source_grades=[],
            complete_plates={},supplemental_pages=[],unnamed_by_subject={},map_rosters=[],composite_pages={},entries_by_subject={},
            route_entities={},context=None,pitch_parents={},unlocated={},named_boulders=[],observed=[],shared=[],photographed={},restrictions={},
            sector_subject_id=None)
        values['plates'][1]['reading'].update(originalSha256='f'*64)
        with TemporaryDirectory() as td,ExitStack() as stack:
            root=sub=Path(td);arc=root/'source.zip';receipt=root/'copy.json';receipt.write_text('{"receiptSha256":"copy"}')
            url='https://publisher.test/sector';record={'url':url,'inventory':'e'*64};doc={'url':url,'originalSha256':'d'*64,'language':'pt','blocks':[]}
            with ZipFile(arc,'w') as z:z.writestr('manifest.json',json.dumps({'documents':[record],'originals':[]}))
            args=SimpleNamespace(sector_url=url,source_id='source',version_id='edition',sha256='a'*64,copy_receipt=receipt,
                  source_settings=None,overview_path=[],linked_map=None,gallery_supplement=None,gallery_supplement_sha256=None,
                  gallery_readings=None,photo_audit_dir=None,output=root/'result.json')
            db=Mock();db.execute.return_value.fetchall.return_value=[];db.execute.return_value.fetchone.return_value={'attempts':0,'entries':0,'settledMicroUsd':0,'unsettled':0}
            sink={'pending':0,'posts':0,'receipts':[],'refusals':[],'rebuilt':[]}
            def p(obj,name,value):return stack.enter_context(patch.object(obj,name,return_value=value))
            p(reader,'version_record',{'id':'edition','source_id':'source','sha256':'a'*64,'capture_closed':True})
            p(reader.blobs,'path',arc);p(reader,'connect',nullcontext(db));p(delivery,'connect',nullcontext(db));p(reader,'with_trusted_catalogue',doc)
            stack.enter_context(patch.object(reader,'read_pages',side_effect=lambda archive,records,**kwargs: ([(1,doc)] if records else [],[])))
            p(reader,'read_sector',{'tableClimbs':[],'legendOnlyReadings':[],'unresolvedLegends':[]});p(linked,'read_linked_pitches',[])
            p(reader,'inventory_rows',[]);p(reader,'documentary_captions',([],[]));p(source_imports,'reader_revision','b'*64)
            p(reader_delivery_capabilities,'available',frozenset());p(checkpoint,'load',deepcopy(values));p(checkpoint,'reopen_rendered',{})
            staged=p(progress,'inventory','saved');optics=p(reader,'checked_plates',{});facts=p(reader,'fields_for',None)
            approval=p(reader,'approve',{'hold':False,'committedRequests':0});grade=p(grades,'stage',[])
            media=p(reader.climb_assets,'attachments',[]);prepare=p(reader,'prepare_photos',{'prepared':[],'held':[]});p(reader,'record_preparations',None)
            snap=p(reader.climb_assembly,'snapshot',{'records':[],'heads':[]});p(reader.climb_assembly,'approved_rows',[]);p(reader,'settled_subjects',[])
            p(reader,'delivery_photos',([],[]));assemble=p(reader,'assemble',([],{}));p(reader,'check_approaches',False);p(reader,'check_names',False);p(reader,'check_locations',False)
            send=p(reader,'deliver',sink);stack.enter_context(patch.object(reader,'reconcile_deliveries',side_effect=lambda source,version,delivery,rebuild:delivery))
            p(reader,'record_single_number_rock_holds',None);p(reader.climb_assembly,'reconcile_inventory',None)
            result=reader.run(args)
            self.assertTrue(result['sourceFactsResumed']);self.assertEqual(result['outbox']['posts'],0)
            self.assertIn('climb_outbox', db.execute.call_args_list[0].args[0])
            optics.assert_not_called();facts.assert_not_called();approval.assert_called_once();grade.assert_called_once();media.assert_called_once();prepare.assert_called_once();assemble.assert_called_once();send.assert_called_once();self.assertEqual(snap.call_count,2)
            self.assertEqual([r.kwargs['stage'] for r in staged.call_args_list],[2,3]);self.assertEqual(result['nativeAssemblies'],[])
