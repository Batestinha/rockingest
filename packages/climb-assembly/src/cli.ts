import {readFileSync,readSync,writeSync} from 'node:fs';
import {CLIMB_RULES_VERSION} from '@batestinha/rockexplorer/climbing/climb-delivery';
import {assemble,assembleClimb,finishGuideAccess,recomputeAccess,validate,validateReceipt,withdrawalBase,validateGraph,type AssemblyInput} from './assemble.js';
import {alignGuideSection,checkParking,estimateParking,routeConnector} from './approach-routing.js';
import {visualInventory} from './visual-inventory.js';
import {validateFacility} from './facility.js';
import {sourceLocationHint} from './source-location.js';
import {sourceRecordInformation} from './source-information.js';

type Request={operation:string;input:unknown};

/** Pure operations in a session still parse each independent complete request. */
function pure(request:Request):unknown{
    if(request.operation==='assemble')return assemble(request.input as AssemblyInput);
    if(request.operation==='assembleClimb')return assembleClimb(request.input as AssemblyInput&{climbSubjectId:string});
    if(request.operation==='finishGuideAccess')return finishGuideAccess(request.input);
    if(request.operation==='recomputeAccess')return recomputeAccess(request.input);
    if(request.operation==='withdraw')return withdrawalBase(request.input as Parameters<typeof withdrawalBase>[0]);
    if(request.operation==='visualInventory')return visualInventory(request.input);
    if(request.operation==='validateGraph')return validateGraph(request.input as Parameters<typeof validateGraph>[0]);
    if(request.operation==='validate')return validate(request.input);
    if(request.operation==='receipt')return validateReceipt(request.input);
    if(request.operation==='validateFacility')return validateFacility(request.input);
    if(request.operation==='deliveryRulesVersion')return CLIMB_RULES_VERSION;
    if(request.operation==='projectSourceLocationHint')return sourceLocationHint(request.input as Parameters<typeof sourceLocationHint>[0])??null;
    if(request.operation==='projectSourceInformation'){
      const {kind,rows,sourceId}=request.input as {kind:string;rows:Parameters<typeof sourceRecordInformation>[1];sourceId:string};
      return sourceRecordInformation(kind,rows,sourceId)??null;
    }
    throw Error('Unsupported RockSuite assembly operation');
}

async function one(request:Request):Promise<unknown>{
    if(request.operation==='estimateParking')return estimateParking(request.input);
    if(request.operation==='checkParking')return checkParking(request.input);
    if(request.operation==='alignGuideSection')return alignGuideSection(request.input);
    if(request.operation==='routeConnector')return routeConnector(request.input);
    return pure(request);
}

const MAX_FRAME=64*1024*1024, MAX_SESSION_REQUESTS=16, MAX_SESSION_BYTES=128*1024*1024;
function readExact(size:number,allowEof=false):Buffer|null{
    const buffer=Buffer.allocUnsafe(size);
    let at=0;
    while(at<size){
        const got=readSync(0,buffer,at,size-at,null);
        if(!got){
            if(!at&&allowEof)return null;
            throw Error('Truncated RockSuite compiler frame');
        }
        at+=got;
    }
    return buffer;
}
function writeExact(buffer:Buffer){
    for(let at=0;at<buffer.length;){
        const wrote=writeSync(1,buffer,at,buffer.length-at);
        if(!wrote)throw Error('Incomplete RockSuite compiler output');
        at+=wrote;
    }
}
function session(){
    // A handshake permits old bundles to fail before any operation is admitted.
    writeExact(Buffer.from('RKAS1'));
    let total=0;
    for(let count=0;count<MAX_SESSION_REQUESTS;count++){
        const header=readExact(4,true);
        if(header===null)return;
        const size=header.readUInt32BE();
        total+=size;
        if(!size||size>MAX_FRAME||total>MAX_SESSION_BYTES)throw Error('RockSuite compiler session input bound');
        const raw=readExact(size)!;
        const request=JSON.parse(raw.toString('utf8')) as Request;
        // No stored input, owner snapshot, parsed graph, or result. In particular
        // a new source/snapshot is always validated from its own complete bytes.
        const result=Buffer.from(JSON.stringify(pure(request)));
        if(!result.length||result.length>MAX_FRAME)throw Error('RockSuite compiler session output bound');
        const prefix=Buffer.allocUnsafe(4);
        prefix.writeUInt32BE(result.length);
        writeExact(prefix);
        writeExact(result);
    }
}

if(process.argv.length===3&&process.argv[2]==='--session')session();
else{
    const input=JSON.parse(readFileSync(0,'utf8')) as Request;
    process.stdout.write(JSON.stringify(await one(input)));
}
