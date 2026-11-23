import {randomUUID} from 'node:crypto';
import {describe,it,expect} from 'vitest';
import {sourceRecordContribution,keepStatement,mapDirectionLabel,mapParaphrase,placeDistanceLabel,type CurrentSourceFact} from '../src/source-record.js';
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
const description=(rows:CurrentSourceFact[],isPlaceName?:(name:string)=>boolean)=>sourceRecordContribution({key:'synthetic',sourceId,
  subjectId,kind:'SECTOR',parentId:null,rows:[row('name','Esquina do Vento'),...rows],established:true,...(isPlaceName?{isPlaceName}:{})}).fields.description;

const TOP='Do topo da parede, descer pelas lajes do lado sul. Em alternativa, fazer rapel usando uma corda fixa para evitar molhar as cordas.';
const ROUTES='Para as vias 1 (Via de Escape) e 2 (Diedro Finisterra), acesso em rappel desde o top da via 1 ("Escape"). '+
  'Para as restantes vias desta imagem (3 a 6), acesso a pé pelo acesso normal dos pescadores.';

describe('statements under one label',()=>{
  it('keeps an explicitly unresolved optional rock-stability reading off the record without losing stated safety text',()=>{
    const noReading=row('rock_stability',{type:'source_alternatives',value:null,alternatives:[],
      explanation:'The heading alone does not establish rock stability.'});
    noReading.fact.uncertain=true;
    const build=(rows:CurrentSourceFact[])=>sourceRecordContribution({key:'synthetic',sourceId,subjectId,
      kind:'SECTOR',parentId:null,rows:[row('name','Esquina do Vento'),...rows],established:true}).fields;
    expect(build([noReading]).characteristics).toEqual([]);
    const stated=row('rock_stability','The guide warns of loose rock beside the upper ledge.');
    const [stability]=build([noReading,stated,row('hazard','Avoid the loose block.')]).characteristics;
    expect(stability).toMatchObject({key:'ROCK_STABILITY',value:{observations:[{
      text:stated.fact.value,evidenceIds:[stated.fact.revisionId]}]}});
    expect(build([noReading,row('hazard','Avoid the loose block.')]).description).toContain('Avoid the loose block.');
    const alternatives=row('rock_stability',{type:'source_alternatives',value:null,
      alternatives:[{value:'The ledge may contain loose blocks.'}],explanation:'The annotation is partly damaged.'});
    alternatives.fact.uncertain=true;
    expect(build([alternatives]).characteristics[0]).toMatchObject({key:'ROCK_STABILITY',value:{observations:[{
      text:'Possible source reading: The ledge may contain loose blocks.\n\nThe annotation is partly damaged.',
      evidenceIds:[alternatives.fact.revisionId]}]}});
    expect(()=>build([row('rock_stability',' ')])).toThrow(/requires a source statement/u);
    expect(()=>build([row('rock_stability',noReading.fact.value)])).toThrow(/requires a source statement/u);
  });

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

  it("the reader's own description of a map is no description paragraph; a guide sentence that mentions its map is",()=>{
    // Live statements read on 2026-11-22, one per marker.
    for(const paraphrase of [
      'From parking P beside N9-1, the mapped dashed approach heads northwest towards Boulder P.',
      'The dashed trail drawn below boulder A (Twilight) continues toward Altos Picos.',
      'Track labelled ALBARRASINTRA leads south from the gate/parking between Merlin and Vietcong.',
      'Road network shown: Estrada da Serra (N9-1) along the north towards Malveira.',
      'Sector map: from the road by the gate near parking P1, follow the dashed trail.',
      "Map shows road N9-1 ('< Lagoa Azul' / 'Malveira >') with the Small Bridge and P2 parking.",
      'A dashed path on the map comes from the west past boulders A/B.',
      "The road Calçada da Pena runs along the north of the S. Pedro sector map; its western end is marked '< Blackwoods'.",
      'O mapa de situação mostra a E.N. 247 a ligar Cascais a Malveira da Serra.',
      'O mapa assinala o «Trilho da Pedra Branca» e a sua continuação em direção a Vietcong.',
      'Covilhã - 7Km, no sentido da seta para a direita/abaixo no mapa.'])
      expect(mapParaphrase(paraphrase),paraphrase).toBe(true);
    for(const guide of ['Ver mapa na página 12.','See the approach map.','Recomenda-se estacionar no largo junto à estrada, tal como sinalizado no mapa.',
      'The parking is marked on the map with a P.','Follow the marked trail to the boulders.','Siga o trilho marcado a vermelho.',TOP,ROUTES])
      expect(mapParaphrase(guide),guide).toBe(false);
    expect(description([row('access','O mapa assinala o «Trilho da Pedra Branca».'),row('access',TOP)])).toBe('Access: '+TOP);
  });

  it("a place this source holds with a distance is a map's label; the same shape naming no place is text",()=>{
    const places=new Set(['éden','grande chefe','purgatório']),isPlaceName=(name:string)=>places.has(name.toLowerCase());
    for(const label of ['Éden (350m)','Grande Chefe (40m)','Purgatório 200m'])expect(placeDistanceLabel(label,isPlaceName),label).toBe(true);
    for(const text of ['Rappel (30 mts)','Acesso 15mts','Rappel de acesso à Casa Norte (50 mts)','20 minutes from parking P1.'])
      expect(placeDistanceLabel(text,isPlaceName),text).toBe(false);
    expect(placeDistanceLabel('Éden (350m)'),'without the source\'s places nothing is judged a label').toBe(false);
    expect(description([row('access','Éden (350m)'),row('access','Rappel (30 mts)')],isPlaceName)).toBe('Access: Rappel (30 mts)');
  });

  it('one statement per label reads as before',()=>{
    expect(description([row('access',TOP),row('history','Aberto em 1998.')])).toBe('Access: '+TOP+'\n\nHistory: Aberto em 1998.');
  });

  it('every hazard stays its own "Hazards: " paragraph, as climb_retraction reads them',()=>{
    const text=description([row('hazard','Pedras soltas.'),row('source_hazard','Maré cheia cobre a base.')]);
    expect(text.split('\n\n').filter(p=>p.startsWith('Hazards: '))).toEqual(['Hazards: Pedras soltas.','Hazards: Maré cheia cobre a base.']);
  });
});
