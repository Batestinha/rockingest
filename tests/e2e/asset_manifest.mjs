// Test images contain compiled core/web output. Verify their build inputs before
// allowing live source mounts to conceal an out-of-date browser or core bundle.
import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {readdir,readFile} from 'node:fs/promises';
import path from 'node:path';

async function inputs(root){
  const values={};
  async function walk(relative){
    for(const entry of (await readdir(path.join(root,relative),{withFileTypes:true})).sort((a,b)=>a.name.localeCompare(b.name))){
      if(['node_modules','dist'].includes(entry.name)||entry.name.endsWith('.tsbuildinfo'))continue;
      const name=path.join(relative,entry.name);
      if(entry.isDirectory())await walk(name);
      else if(entry.isFile())values[name]=createHash('sha256').update(await readFile(path.join(root,name))).digest('hex');
    }
  }
  for(const name of ['package-lock.json','tsconfig.base.json'])values[name]=
    createHash('sha256').update(await readFile(path.join(root,name))).digest('hex');
  for(const name of ['packages/core','apps/web','apps/api'])await walk(name);
  const packageJson=JSON.parse(await readFile(path.join(root,'package.json'),'utf8'));
  delete packageJson.scripts;
  values['package.json (excluding commands)']=JSON.stringify(packageJson);
  return values;
}
assert.deepEqual(await inputs('/app'),await inputs('/qualified-source'),
  'Rebuild the tests image: compiled API/web/core build inputs differ from the qualified source');
console.log('Compiled API/web/core inputs match the qualified source snapshot.');
