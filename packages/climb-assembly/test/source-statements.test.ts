import {randomUUID} from 'node:crypto';
import {describe,it,expect} from 'vitest';
import {sourceRecordContribution,keepStatement,mapDirectionLabel,type CurrentSourceFact} from '../src/source-record.js';
import type {SourceProjectionFact} from '../src/raw-facts.js';

// Every distinct statement a source makes under one label reaches Rockexplorer (sidecar-e7, 2026-11-22: Baía dos
// Náufragos's Esquina do Vento states two access paragraphs and only the last was delivered).
const sourceId=randomUUID(),subjectId=randomUUID(),version=randomUUID();
let sequence=0;
function row(field:string,value:unknown):CurrentSourceFact{return {sequence:++sequence,receivedAt:'2026-11-22T00:00:00Z',fact:{
  sourceSubjectId:subjectId,subjectKind:'sector',observationId:randomUUID(),revisionId:randomUUID(),revision:1,
  previousRevisionId:null,sourceVersionId:version,operation:'upsert',field,value,retractionReason:null,visibility:'PUBLIC',
  uncertain:false,verificationNote:null,derivation:{origin:'SOURCE',recipe:'synthetic',inputs:[],scannerDerived:false},
  citation:{sourceDocumentId:version,pageId:randomUUID(),pageNumber:1702,sourceText:'Synthetic source evidence',
    imageUrl:null,locator:{},evidenceSha256:'a'.repeat(64)},approval:{kind:'fact_decision'},
} as SourceProjectionFact};}
const description=(rows:CurrentSourceFact[])=>sourceRecordContribution({key:'synthetic',sourceId,subjectId,kind:'SECTOR',
  parentId:null,rows:[row('name','Esquina do Vento'),...rows],established:true}).fields.description;

const TOP='Do topo da parede, descer pelas lajes do lado sul. Em alternativa, fazer rapel usando uma corda fixa para evitar molhar as cordas.';
const ROUTES='Para as vias 1 (Via de Escape) e 2 (Diedro Finisterra), acesso em rappel desde o top da via 1 ("Escape"). '+
  'Para as restantes vias desta imagem (3 a 6), acesso a pé pelo acesso normal dos pescadores.';

describe('statements under one label',()=>{
  it('keeps both of Esquina do Vento\'s access paragraphs, in reading order, each its own paragraph',()=>{
    expect(description([row('access',TOP),row('access',ROUTES)])).toBe('Access: '+TOP+'\n\nAccess: '+ROUTES);
  });

  it('keeps source_access and access as one label, and other labels apart',()=>{
    const text=description([row('source_access',TOP),row('hazard','Pedras soltas.'),row('access',ROUTES)]);
    expect(text.split('\n\n')).toEqual(['Access: '+TOP,'Access: '+ROUTES,'Hazards: Pedras soltas.']);
  });

  it('a statement another already contains is that statement, kept once as the longer text',()=>{
    expect(keepStatement([TOP],'Do topo da parede,  descer pelas lajes do lado sul.')).toEqual([TOP]);
    expect(keepStatement(['Do topo da parede, descer pelas lajes do lado sul.'],TOP)).toEqual([TOP]);
    expect(keepStatement(['a b','x'],'A  B c x'),'a longer text replaces every text it contains').toEqual(['A  B c x']);
    expect(description([row('access',TOP),row('access',' '+TOP.toUpperCase()+' ')])).toBe('Access: '+TOP);
  });

  it("a map's direction label is no description paragraph; the guide's directions are",()=>{
    for(const label of ['< P1 (950m)','Cavaleiro Monge >','< Vale das Acácias','P1 (800m) >','Dinossauros ↗','Purgatório 80m > (thick vegetation)','< P 300m',
      'P1 (550m)','P1 (1,1Km)','P 300m','P2 (90 m)'])
      expect(mapDirectionLabel(label),label).toBe(true);
    for(const text of [TOP,'Rappel de acesso à Casa Norte (50 mts)','Rappel (30 mts)','Acesso 15mts','Grande Chefe (40m)','20 minutes from parking P1.','Éden (350m)',
      'P1 (550m) junto à igreja','Parking P1 (550m)',
      'From P1 pass through the gate and walk South on the dirt road for about 300m > then turn left at the big pine tree'])
      expect(mapDirectionLabel(text),text).toBe(false);
    expect(description([row('access','< P1 (950m)'),row('access',TOP),row('access','Cavaleiro Monge >')])).toBe('Access: '+TOP);
  });

  it('one statement per label reads as before',()=>{
    expect(description([row('access',TOP),row('history','Aberto em 1998.')])).toBe('Access: '+TOP+'\n\nHistory: Aberto em 1998.');
  });

  it('every hazard stays its own "Hazards: " paragraph, as climb_retraction reads them',()=>{
    const text=description([row('hazard','Pedras soltas.'),row('source_hazard','Maré cheia cobre a base.')]);
    expect(text.split('\n\n').filter(p=>p.startsWith('Hazards: '))).toEqual(['Hazards: Pedras soltas.','Hazards: Maré cheia cobre a base.']);
  });
});
