"""Physical custody controls; mocked Docker inspection never means a real replay."""
from copy import deepcopy
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, mock

import engineering_replay_physical as p


class Physical(TestCase):
    def setUp(self):
        self.tmp=TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.stage=self.root/'rk-engineering-replay-source'
        self.stage.mkdir(mode=0o700)
        for x in ('pgdata','data','config','src'):
            (self.stage/x).mkdir(mode=0o700)
        (self.stage/'pgdata'/'PG_VERSION').write_text('17\n')
        (self.stage/'data'/'source').write_bytes(b'original')
        (self.stage/'config'/'token').write_bytes(b'private fixture')
        self.ids={r:f'{i:064x}' for i,r in enumerate(p.ROLES,1)}
        self.spec={'stage':str(self.stage),'roles':{r:{'id':i,'image':'sha256:'+'a'*64}
            for r,i in self.ids.items()},'networkId':'b'*64,'roots':{'database':['pgdata'],
              'storage':['data'],'configuration':['config']},
            'pgData':'pgdata','candidateCodeRoot':'src','originalBlob':'data/source'}
        self.network={'Id':'b'*64,'Internal':True,'Driver':'bridge','Labels':{'de.topomare.task':self.stage.name},
                     'Containers':dict.fromkeys(self.ids.values(),{})}
        self.peers={}
        for r,i in self.ids.items():
            mounts=[('config','/private',False)]
            if r=='pg': mounts=[('pgdata','/pg',True)]
            if r=='engine': mounts += [('data','/out',True),('src','/candidate',False)]
            m=[{'Source':str(self.stage/k),'Destination':d,'Type':'bind','RW':rw,'Mode':'','Propagation':'rprivate'}
               for k,d,rw in mounts]
            self.peers[i]={'Id':i,'Image':'sha256:'+'a'*64,'Name':'/'+self.stage.name+'-'+r,
                'State':{'Running':True,'Paused':False,'OOMKilled':False},'Config':{'Labels':{'de.topomare.task':self.stage.name},
                  'Hostname':i[:12],'Cmd':['stock','--run'],'Image':'sha256:'+'a'*64},'HostConfig':{'Mounts':[{'Type':'bind','Source':str(self.stage/k),'Target':d,'ReadOnly':not rw} for k,d,rw in mounts]},
                'NetworkSettings':{'Networks':{'private':{'NetworkID':'b'*64,'Aliases':[r]}}},'Mounts':m}
        self.scope=mock.patch.object(p,'private_stage',side_effect=lambda q:q)
        self.scope.start(); self.addCleanup(self.scope.stop)

    def inspect(self):
        return p.inspect_roster(self.spec,self.peers.__getitem__,lambda _:self.network)

    def test_clean_roster_and_mount_order(self):
        first=self.inspect()
        self.peers[self.ids['engine']]['Mounts'].reverse()
        self.assertEqual(first,self.inspect())

    def test_exact_stock_relaunch_remaps_only_bound_state(self):
        before=self.inspect(); role='engine'
        config=self.peers[self.ids[role]]
        new=self.root/'rk-engineering-replay-fork';new.mkdir()
        for x in ('config','data','src'):(new/x).mkdir()
        body=p.stock_create_body(role,config,before[role],self.stage,new,new.name+'-net')
        self.assertEqual(body['Cmd'],['stock','--run'])
        self.assertEqual(body['Image'],config['Image'])
        self.assertTrue(all(Path(m['Source']).is_relative_to(new) for m in body['HostConfig']['Mounts']))
        self.assertEqual(body['NetworkingConfig']['EndpointsConfig'][new.name+'-net']['Aliases'],['engine'])
        changed=deepcopy(config);changed['HostConfig']['Privileged']=True
        with self.assertRaisesRegex(p.PhysicalError,'config_pin_changed'):
            p.stock_create_body(role,changed,before[role],self.stage,new,new.name+'-net')
        bad=deepcopy(before[role]);bad['mounts'].remove(next(m for m in bad['mounts'] if m['destination']=='/candidate'))
        with self.assertRaisesRegex(p.PhysicalError,'bind_not_in_inspected_roster'):
            p.stock_create_body(role,config,bad,self.stage,new,new.name+'-net')

    def test_external_directory_cannot_be_frozen_by_path_alone(self):
        engine=self.peers[self.ids['engine']]; outer=self.root/'external';outer.mkdir()
        engine['Mounts'].append({'Source':str(outer),'Destination':'/ext','Type':'bind','RW':False})
        self.spec['externalReadonly']={str(outer):{'sha256':'a'*64,'bytes':0}}
        with self.assertRaisesRegex(p.PhysicalError,'external_mount_not_verified'):
            self.inspect()
        engine['Mounts'][-1]['Source']=str(outer/'file')
        (outer/'file').write_bytes(b'versioned')
        self.spec['externalReadonly']={str(outer/'file'):{'sha256':p.hashfile(outer/'file'),'bytes':9}}
        self.assertTrue(any(m['component']=='external-readonly' for m in self.inspect()['engine']['mounts']))
        (outer/'file').write_bytes(b'tampered!')
        with self.assertRaisesRegex(p.PhysicalError,'external_mount_not_verified'):
            self.inspect()

    def test_extra_network_peer_refused(self):
        self.network['Containers']['c'*64]={}
        with self.assertRaisesRegex(p.PhysicalError,'extra_or_missing_peer'): self.inspect()

    def test_writable_candidate_refused(self):
        self.peers[self.ids['engine']]['Mounts'][-1]['RW']=True
        with self.assertRaisesRegex(p.PhysicalError,'candidate_mount'): self.inspect()

    def test_external_write_and_database_shared_refused(self):
        engine=self.peers[self.ids['engine']]
        bad={'Source':str(self.root),'Destination':'/bad','Type':'bind','RW':True}
        engine['Mounts'].append(bad)
        with self.assertRaisesRegex(p.PhysicalError,'external_mount'): self.inspect()
        engine['Mounts'][-1]['Source']=str(self.stage/'pgdata')
        with self.assertRaisesRegex(p.PhysicalError,'database_mount_not_exclusive'): self.inspect()

    def test_physical_copy_and_independent_fork(self):
        roots=[Path(x) for x in ('pgdata','data','config')]
        m=p.manifest(self.stage,roots)
        target=self.root/'checkpoint'
        p.copy_checked(self.stage,target,roots,m)
        fork=self.root/'fork'
        p.copy_checked(target,fork,roots,m)
        (fork/'data'/'source').write_bytes(b'changed!')
        self.assertEqual(p.manifest(target,roots),m)
        self.assertEqual(p.manifest(self.stage,roots),m)
        self.assertNotEqual(p.manifest(fork,roots),m)
        with self.assertRaisesRegex(p.PhysicalError,'target_already_exists'):
            p.copy_checked(target,fork,roots,m)

    def test_corrupt_and_symlink_refusal(self):
        roots=[Path('data')]
        m=p.manifest(self.stage,roots)
        (self.stage/'data'/'source').write_bytes(b'changed')
        with self.assertRaisesRegex(p.PhysicalError,'source_changed'):
            p.copy_checked(self.stage,self.root/'corrupt',roots,m)
        (self.stage/'data'/'alias').symlink_to(self.stage/'config'/'token')
        with self.assertRaises(p.PhysicalError): p.manifest(self.stage,roots)

    def test_immutable_marker_and_lock(self):
        lock=self.root/'marker.json'
        p.write_once(lock,{'safe':True})
        with self.assertRaises(FileExistsError): p.write_once(lock,{'safe':False})
        with p.serial(self.root):
            with self.assertRaisesRegex(p.PhysicalError,'already_active'):
                with p.serial(self.root): pass

    def test_state_roots_cannot_nest(self):
        self.spec['roots']['configuration'].append('data/source')
        with self.assertRaisesRegex(p.PhysicalError,'overlapping'): self.inspect()

    def test_ordinary_real_zero_queries_are_strict(self):
        bind={'sourceId':'00000000-0000-4000-8000-000000000001',
              'editionId':'00000000-0000-4000-8000-000000000002',
              'originalSha256':next(iter(p.gate.FULL_ORIGINALS))}
        good={'qualification':'foreground','paused':True,'sources':1,'versions':1,'current':1,
              'facts':0,'inventories':0,'outbox':0,'sections':0,'assemblies':0,'pages':0,'jobs':1,'ready':1}
        for producer,receiver,accept in [
            (good,{'records':0,'receipts':0},True),
            ({**good,'paused':False},{'records':0,'receipts':0},False),
            ({**good,'facts':1},{'records':0,'receipts':0},False),
            (good,{'records':1,'receipts':1},False)]:
            with mock.patch.object(p,'run',side_effect=[p.canonical(producer),p.canonical(receiver)]) as run:
                if accept: self.assertEqual(p.database_zero(self.ids['pg'],bind)['producer'],good)
                else:
                    with self.assertRaisesRegex(p.PhysicalError,'no_longer_pre_reader'):
                        p.database_zero(self.ids['pg'],bind)
                self.assertIn('BEGIN READ ONLY',run.call_args_list[0].args[-1])
