import {createHash} from 'node:crypto';

/** Same canonical JSON as the shared reducer, without allocating a second copy
 * of an entire migration export merely to hash it. */
export function canonicalHash(value:unknown):string{
  const digest=createHash('sha256');
  const visit=(value:unknown):void=>{
    if(value===null||typeof value!=='object'){digest.update(JSON.stringify(value)??'null');return;}
    if(Array.isArray(value)){
      digest.update('[');for(let i=0;i<value.length;i++){if(i)digest.update(',');visit(value[i]);}digest.update(']');return;
    }
    digest.update('{');const keys=Object.keys(value).sort();
    for(let i=0;i<keys.length;i++){if(i)digest.update(',');const key=keys[i]!;digest.update(JSON.stringify(key)+':');visit((value as Record<string,unknown>)[key]);}
    digest.update('}');
  };
  visit(value);return digest.digest('hex');
}
