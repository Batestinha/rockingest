import {readFile} from 'node:fs/promises';
import {pool,closeDb} from './db.js';
import {config} from './config.js';
import {reprocessRetainedSources} from './workflowCutover.js';

const [mode,manifest,...extra]=process.argv.slice(2);
if(!['plan','execute'].includes(mode??'')||!manifest||extra.length)
  throw new Error('Usage: run-workflow-cutover plan|execute /path/to/retained-source-manifest.json');
try{
  console.log(JSON.stringify(await reprocessRetainedSources(pool,config.STORAGE_DIR,
    JSON.parse(await readFile(manifest,'utf8')),mode==='execute')));
}finally{await closeDb();}
