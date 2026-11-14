import {readFileSync} from 'node:fs';
import {assemble,validate,validateReceipt,withdrawalBase,validateGraph,type AssemblyInput} from './assemble.js';
const input=JSON.parse(readFileSync(0,'utf8')) as {operation:string;input:unknown};
if(input.operation==='assemble')process.stdout.write(JSON.stringify(assemble(input.input as AssemblyInput)));
else if(input.operation==='withdraw')process.stdout.write(JSON.stringify(withdrawalBase(input.input as Parameters<typeof withdrawalBase>[0])));
else if(input.operation==='validateGraph')process.stdout.write(JSON.stringify(validateGraph(input.input as Parameters<typeof validateGraph>[0])));
else if(input.operation==='validate')process.stdout.write(JSON.stringify(validate(input.input)));
else if(input.operation==='receipt')process.stdout.write(JSON.stringify(validateReceipt(input.input)));
else throw Error('Unsupported RockSuite assembly operation');
