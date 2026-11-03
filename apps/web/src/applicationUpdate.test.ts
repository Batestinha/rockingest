import {describe,expect,it} from 'vitest';
import {scriptAsset,updateIsAvailable} from './applicationUpdate.js';

const page=(asset:string)=>async()=>({ok:true,text:async()=>`<script type="module" src="/assets/index-${asset}.js"></script>`});
describe('application update check',()=>{
  it('finds the script a page names',()=>{
    expect(scriptAsset('<script src="/assets/index-Dy02zkdD.js">')).toBe('/assets/index-Dy02zkdD.js');
    expect(scriptAsset('<html>sign in</html>')).toBeNull();
  });
  it('reports an update only when the served script differs',async()=>{
    expect(await updateIsAvailable('/assets/index-a.js',page('b'))).toBe(true);
    expect(await updateIsAvailable('/assets/index-a.js',page('a'))).toBe(false);
  });
  it('stays quiet on a sign-in page, an error or no connection',async()=>{
    expect(await updateIsAvailable('/assets/index-a.js',async()=>({ok:true,text:async()=>'<html>sign in</html>'}))).toBe(false);
    expect(await updateIsAvailable('/assets/index-a.js',async()=>({ok:false,text:async()=>''}))).toBe(false);
    expect(await updateIsAvailable('/assets/index-a.js',async()=>{throw new Error('offline');})).toBe(false);
    expect(await updateIsAvailable(null,page('b'))).toBe(false);
  });
});
