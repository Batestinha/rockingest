import assert from 'node:assert/strict';
import {mkdir,writeFile,stat} from 'node:fs/promises';
import {runCodexExec} from '/app/apps/api/dist/candidateAgent.js';

// Exercise the packaged caller under production capabilities: a successful
// provider result must survive cleanup of nested, child-owned evidence.
for(const failure of [false,true]){
  let workspace;
  const config={timeoutSeconds:60};
  const operation=runCodexExec(config,async directory=>{
    workspace=directory;
    await mkdir(directory+'/rendered-page-images');
    await writeFile(directory+'/feedback.png','fixture');
    await writeFile(directory+'/rendered-page-images/page-0001.png','fixture');
    await writeFile(directory+'/rendered-page-images/context.txt','not an image');
    return failure?'provider-unavailable':'success';
  },{jobId:'00000000-0000-4000-8000-000000000003',task:'candidate_review'});
  if(failure)await assert.rejects(operation,/^Error: agent_provider_unavailable$/u);
  else{
    assert.equal(await operation,'{"result":"provider-response"}');
    assert.equal(config.lastAttempt.callId,'00000000-0000-4000-8000-000000000002');
  }
  await assert.rejects(stat(workspace),{code:'ENOENT'});
}
console.log('Packaged candidate bridge preserved responses, provider errors and both image locations; workspaces removed.');
