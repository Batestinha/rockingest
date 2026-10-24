/** Isolated activity fixture; never contacts providers or production. */
import {App,ConfigProvider} from 'antd';
import {createRoot} from 'react-dom/client';
import {WorkingNow} from '../src/WorkingNow.js';
import {ingestApi} from '../src/api.js';
import {publishPreferences} from '../src/workspace-preferences.js';
import '../src/unattended.css';

const query=new URLSearchParams(location.search);
publishPreferences({language:query.get('language')==='pt'?'pt':'en'});
const state={mode:'running',requests:[] as Array<string|undefined>};Object.assign(window,{activityFixture:state});
const source='11111111-1111-4111-8111-111111111111';
ingestApi.processingActivity=async sourceId=>{
  state.requests.push(sourceId);
  if(state.mode==='failed')throw new Error('Fixture feed unavailable');
  const calls=[{id:source,provider:'openai',model:'fixture-openai',task:'topo_verification',workKind:'review_interpretation',sourceId:source,sourceName:'Cabo da Roca',startedAt:'2026-10-24T10:00:00Z',elapsedSeconds:63},
    {id:'22222222-2222-4222-8222-222222222222',provider:'xai',model:'fixture-grok',task:'parser_repair',workKind:'parser_repair',sourceId:'33333333-3333-4333-8333-333333333333',sourceName:'Baía',startedAt:'2026-10-24T10:00:00Z',elapsedSeconds:12}];
  return {schemaVersion:1,observedAt:new Date().toISOString(),paused:state.mode==='paused',calls:state.mode==='idle'?[]:calls.filter(c=>!sourceId||c.sourceId===sourceId)};
};
createRoot(document.getElementById('root')!).render(<ConfigProvider><App><div style={{padding:16}}><WorkingNow sourceId={query.has('source')?source:undefined}/></div></App></ConfigProvider>);
