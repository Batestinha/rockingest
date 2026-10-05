import assert from 'node:assert/strict';
import test from 'node:test';
import {randomUUID} from 'node:crypto';
import pg from 'pg';
import {defaultRouting} from '@topomare/rockingest-core';
import {modelSettings,saveTaskRouting,saveSourceDefaults,disconnectAgentConnection} from './processingSettings.js';

const url=process.env.ADAPTIVE_ROUTING_TEST_DATABASE_URL;
(url?test:test.skip)('task policies, identity redaction, revisions and disconnects against isolated PostgreSQL',async()=>{
  assert.equal(new URL(url!).hostname.toLowerCase(),'rockingest-native-db-vnhoul');
  const client=new pg.Client({connectionString:url});await client.connect();
  try{await client.query('BEGIN');
    const id=randomUUID();
    await client.query(`INSERT INTO agent_connections(id,name,provider,access_type,credential_file,capabilities)
      VALUES($1,'Identity fixture','openai','api','/etc/topomare/rockingest/secrets/fixture-only',$2)`,[id,JSON.stringify({
        apiKey:'must-never-leave',tokens:{refresh:'must-never-leave'},accountIdentity:{email:'owner@example.org',source:'user',plan:null}})]);
    await client.query('SET LOCAL ROLE climbing_api');
    const settings=await modelSettings(client);
    assert.equal('assignments' in settings,false);
    assert.ok(!JSON.stringify(settings).includes('must-never-leave'));
    assert.equal(settings.connections.find(account=>account.id===id)?.capabilities.accountIdentity?.email,'owner@example.org');
    const routing=defaultRouting();routing.preferredAccountId=id;
    routing.tasks.topo_extraction.primary={provider:'openai',model:'unclassified-new-model',accessType:'api',endpoint:null,reasoningSettings:{},accountPreferences:[id]};
    const saved=await saveTaskRouting(client,{expectedRevision:settings.revision,routing});
    assert.equal(saved.revision,settings.revision+1);
    await assert.rejects(saveTaskRouting(client,{expectedRevision:settings.revision,routing}),{code:'stale_settings'});
    // A settings conflict is a controller error, not a failed SQL transaction.
    const source=await saveSourceDefaults(client,{expectedRevision:saved.revision,sourceDefaults:{checkIntervalMinutes:60,scope:'page'}});
    let removals=0;await disconnectAgentConnection(client,id,source.revision,async()=>{removals++;});
    assert.equal(removals,1);
    const current=await modelSettings(client);
    assert.equal(current.routing.preferredAccountId,null);
    assert.deepEqual(current.routing.tasks.topo_extraction.primary?.accountPreferences,[]);
    assert.equal(current.connections.find(account=>account.id===id)?.authenticationState,'disconnected');
    assert.deepEqual(current.sourceDefaults,{checkIntervalMinutes:60,scope:'page'});
  }finally{await client.query('ROLLBACK');await client.end();}
});
