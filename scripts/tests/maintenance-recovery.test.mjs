import assert from 'node:assert/strict';
import {mkdtemp,rm,readFile,writeFile} from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import test from 'node:test';
import {withMaintenance} from '../../ops/local-release/maintenance.mjs';

test('maintenance restores intended scheduling after success, failure and interruption',async()=>{
  const directory=await mkdtemp(path.join(os.tmpdir(),'release-maintenance-'));
  try {
    let starts=0,recovered=0;
    const options={directory,intent:{action:'build'},scheduler:{enabled:async()=>true,start:async()=>{starts++;}},recover:async()=>{recovered++;}};
    assert.equal(await withMaintenance(options,async()=>42),42);
    assert.equal(starts,2);
    await assert.rejects(withMaintenance(options,async()=>{throw new Error('cancelled');}),/cancelled/);
    assert.equal(starts,4);
    const failed=JSON.parse(await readFile(path.join(directory,'current.json'),'utf8'));
    assert.equal(failed.state,'failed');
    await writeFile(path.join(directory,'current.json'),JSON.stringify({...failed,state:'running'}));
    await withMaintenance(options,async()=>{});
    assert.equal(recovered,1);
    assert.equal(JSON.parse(await readFile(path.join(directory,`${failed.id}.json`),'utf8')).state,'interrupted');
    await withMaintenance({...options,scheduler:{enabled:async()=>false,start:async()=>assert.fail('disabled scheduling must stay disabled')}},async()=>{});
  } finally {await rm(directory,{recursive:true,force:true});}
});

test('maintenance catches process interruption long enough to restore scheduling',async()=>{
  const directory=await mkdtemp(path.join(os.tmpdir(),'rockingest-maintenance-signal-'));
  let starts=0;
  await assert.rejects(withMaintenance({directory,intent:{action:'release'},
    scheduler:{enabled:async()=>true,start:async()=>{starts++;}},recover:async()=>{}},async()=>{
      process.emit('SIGINT');
    }),/maintenance_interrupted:SIGINT/u);
  assert.equal(starts,2);
  const current=JSON.parse(await readFile(path.join(directory,'current.json'),'utf8'));
  assert.equal(current.state,'interrupted');
});
