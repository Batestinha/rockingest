// Run inside the currently deployed API container as its configured user.
// Only the old router's public decisions and account scope leave this process.
import {readFileSync} from 'node:fs';
import pg from 'pg';
import {agentBroker} from '/app/apps/api/dist/agentBroker.js';
const client=new pg.Client({connectionString:readFileSync('/run/secrets/api-database-url','utf8').trim()});
await client.connect();
try{
  const before=(await client.query('SELECT revision,routing FROM processing_settings WHERE singleton')).rows[0];
  if(before.routing.version===3){console.log(JSON.stringify({alreadyMigrated:true}));}
  else{
    const accounts=(await client.query(`SELECT id,provider,access_type AS "accessType",endpoint,enabled,
      configuration_revision AS "configurationRevision" FROM agent_connections ORDER BY id`)).rows;
    const {previews}=await agentBroker('routing_preview',{});
    const after=(await client.query('SELECT revision,routing FROM processing_settings WHERE singleton')).rows[0];
    if(before.revision!==after.revision)throw new Error('Routing changed while capturing migration input. Retry the deployment.');
    console.log(JSON.stringify({expectedRevision:before.revision,routing:before.routing,accounts,previews}));
  }
}finally{await client.end();}
