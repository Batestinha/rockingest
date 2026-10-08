// A bounded stand-in for continuously ready RockDev detector work. It uses a
// real scheduled container and cannot read Rockingest state or advance a job.
const memory=Buffer.alloc(64*1024*1024,1);
await new Promise(resolve=>setTimeout(resolve,4000));
if(memory[0]!==1)throw new Error('Competing workload allocation failed');
console.log(JSON.stringify({schemaVersion:'topomare.worker-result.v1',outcome:'progressed',reason:'fixture_detector_quantum',retryAt:null}));
