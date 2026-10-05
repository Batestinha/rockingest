import {request} from 'node:http';
import {EvidenceReviewError} from './evidenceReviewStore.js';

/** Private peer-credential protected Unix socket. Only metadata leaves the broker. */
export function agentBroker<T=Record<string,unknown>>(operation:string,input:Record<string,unknown>):Promise<T>{
  return new Promise((resolve,reject)=>{
    const bytes=Buffer.from(JSON.stringify({operation,...input}));
    const call=request({socketPath:process.env.AGENT_BROKER_SOCKET??'/run/agent-broker/broker.sock',
      path:'/',method:'POST',headers:{'content-type':'application/json','content-length':bytes.length},timeout:30_000},response=>{
      let output='';
      response.on('data',(chunk:Buffer)=>{output+=chunk.toString();if(output.length>1024*1024){response.destroy();reject(new EvidenceReviewError(502,'agent_broker_invalid','Connection service returned an invalid response.'));}});
      response.on('end',()=>{try{const result=JSON.parse(output) as T&{errorCode?:string};
        if(response.statusCode!==200)reject(new EvidenceReviewError(result.errorCode==='agent_account_busy'?409:503,
          result.errorCode??'agent_broker_unavailable',result.errorCode==='agent_account_busy'?
            'This account is signing in or has active work. Disconnect after it finishes.':result.errorCode==='agent_reasoning_effort_invalid'?'This account does not support the requested reasoning setting.':result.errorCode==='agent_account_duplicate'?'This provider identity is already connected.':'Connection setup is waiting for the processing service.'));
        else resolve(result);}catch{reject(new EvidenceReviewError(502,'agent_broker_invalid','Connection service returned an invalid response.'));}});
    });
    call.on('timeout',()=>call.destroy());
    call.on('error',()=>reject(new EvidenceReviewError(503,'agent_broker_unavailable','Connection setup is waiting for the processing service.')));
    call.end(bytes);
  });
}
