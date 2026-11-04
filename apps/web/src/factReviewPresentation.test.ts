import {describe,it,expect} from 'vitest';
import {printedOrder,subjectTitle,rowFields,rotatedBox,readableScale,mergedEvidenceBoxes,markedGeometry,pageInterpretationMessage,valueText,evidenceQuote} from './factReviewPresentation.js';
import type {FactWorkspace,SourceFactSubject,ReviewFact} from '@topomare/rockingest-core';
describe('review presentation',()=>{
  it('lists a climb the way a guide prints it, wherever its facts came from',()=>{
    const facts=['topo_line','hazard','description','quality','grade','name'].map(field=>({field}) as ReviewFact);
    expect(printedOrder(facts).map(f=>f.field)).toEqual(['name','grade','quality','description','hazard','topo_line']);
    const row={kind:'problem',facts:[...facts].map(f=>({...f,value:'x'}))} as unknown as SourceFactSubject;
    expect(rowFields(row).primary.map(f=>f.field).slice(0,4)).toEqual(['name','grade','description','topo_line']);
  });
  it('does not draw a loose region box around a text fact it already highlights',()=>{
    const box={type:'box',points:[{x:.26,y:.2},{x:.92,y:.24}]},line={type:'polyline',points:[{x:.3,y:.8},{x:.4,y:.2}]};
    const citation=(featureGeometry:unknown,pageId='p1')=>({pageId,locator:{evidenceKind:'visual',featureGeometry}});
    const located=[{pageId:'p1',pageNumber:1,boxes:[{x:.3,y:.2,width:.1,height:.01}],order:[.2,.3]}];
    const fact=(value:unknown,cite:unknown,support:unknown[],sourceLocations:unknown[]=located)=>
      ({value,citation:cite,supportingCitations:support,sourceLocations}) as unknown as ReviewFact;
    expect(markedGeometry([fact('3 minutes from the parking',{pageId:'p1',locator:{}},[citation(box)])],'p1')).toEqual([]);
    expect(markedGeometry([fact('Walk',citation(box),[])],'p1')).toEqual([]);
    expect(markedGeometry([fact('Walk',citation(line),[])],'p1')).toEqual([line]);
    expect(markedGeometry([fact({type:'topo_feature'},citation(box),[])],'p1')).toEqual([box]);
    expect(markedGeometry([fact('Walk',citation(box),[],[])],'p1')).toEqual([box]);
    expect(markedGeometry([fact('Walk',citation(box,'p2'),[])],'p2')).toEqual([box]);
    expect(markedGeometry([fact('Walk',citation(box,'p2'),[])],'p1')).toEqual([]);
  });
  it('keeps a printed summary grade in its climb link',()=>{
    expect(valueText({subjectKey:'climb',name:'Flight Simulator',summary:'Fight Simulator — 6b+'})).toBe('Fight Simulator — 6b+');
    expect(valueText({subjectKey:'climb',name:'Flight Simulator'})).toBe('Flight Simulator');
    const citation={sourceText:'Area access.\nFight Simulator — 6b+\nAnother classic.',locator:{}} as ReviewFact['citation'];
    const fact={field:'climb_reference',value:{subjectKey:'climb',name:'Flight Simulator',summary:'Fight Simulator — 6b+'},citation} as ReviewFact;
    const original=JSON.stringify(fact);
    expect(evidenceQuote(fact,citation)).toBe('Fight Simulator — 6b+');
    expect(evidenceQuote(fact,{...citation,sourceText:'A different source passage.'})).toBe('A different source passage.');
    expect(evidenceQuote(fact,{...citation,locator:{evidenceKind:'visual'}})).toBe(citation.sourceText);
    expect(evidenceQuote({...fact,field:'description'},citation)).toBe(citation.sourceText);
    expect(JSON.stringify(fact)).toBe(original);
  });
  it('shows area information before classic links and never hides access, hazards or history',()=>{
    const row={kind:'area',facts:[{field:'name',value:'Bay'}, {field:'climb_reference',value:'Classic'},
      {field:'access',value:'Use the north stairs'}, {field:'hazard',value:'Unstable cliffs at high tide'},
      {field:'history',value:'The area was developed in 1995'}, {field:'source_drying_time',value:'2 days'},
      {field:'rock_type',value:'Limestone'}, {field:'parent',value:'Coast'}]} as SourceFactSubject;
    const fields=rowFields(row);
    expect(fields.primary.map(f=>f.field)).toEqual(['name','access','hazard','history','source_drying_time','rock_type','climb_reference']);
    expect(fields.secondary).toEqual([]);
    expect(fields.bookkeeping.map(f=>f.field)).toEqual(['parent']);
    expect(rowFields({...row,kind:'problem'}).primary.map(f=>f.field)).toEqual(['name','access','hazard','history','climb_reference']);
  });
  it('keeps a failed or pending map interpretation distinct from a checked empty page',()=>{
    const pages=(state:string)=>[{interpretation:{state,pendingUnits:1,issueCount:0,retryAt:null}}] as FactWorkspace['pages'];
    expect(pageInterpretationMessage(pages('waiting'))).toContain('retry automatically');
    expect(pageInterpretationMessage(pages('repairing'))).toContain('did not match');
    expect(pageInterpretationMessage(pages('processing'))).toContain('maps and images');
    expect(pageInterpretationMessage(pages('complete'))).toBeUndefined();
  });
  it('removes internal outlines when live entry, grade and description citations overlap',()=>{
    const entry={pageId:'12',x:.549254058983707,y:.06298293988519159,width:.34941400908971065,height:.05693310756272102};
    const description={pageId:'12',x:.5496541306351419,y:.07857070308519688,width:.3490139374382758,height:.041345344362715725};
    const grade={...entry,width:.2895090635160966,height:.019093071331171246};
    const result=mergedEvidenceBoxes([description,grade,entry,entry,{...entry,pageId:'11'}]);
    expect(result).toHaveLength(2);
    const current=result.find(box=>box.pageId==='12')!;
    for(const key of ['x','y','width','height'] as const)expect(current[key]).toBeCloseTo(entry[key]);
  });
  it('uses the access heading and text without fabricating fact fields',()=>{
    const row={name:'Unnamed subject',kind:'access_note',rowNumber:1,facts:[{field:'heading',value:'ACESSO:'},{field:'text',value:'Actual directions'},{field:'kind',value:'access_note'}]} as SourceFactSubject;
    expect(subjectTitle(row)).toBe('ACESSO:');expect(rowFields(row).primary.map(f=>f.field)).toEqual(['heading','text']);expect(row.facts).toHaveLength(3);
  });
  it('rotates normalized evidence boxes with the original image at every quarter turn',()=>{
    const box={x:.1,y:.2,width:.3,height:.4};
    for(const rotation of [0,90,180,270]){
      const result=rotatedBox(rotatedBox(box,rotation),(360-rotation)%360);
      for(const key of ['x','y','width','height'] as const)expect(result[key]).toBeCloseTo(box[key]);
    }
    expect(rotatedBox(box,90)).toEqual({x:.4,y:.1,width:.4,height:.3});
  });
  it('sizes for readable text instead of shrinking a wide page to fit a phone',()=>{
    expect(readableScale(8,1191,360)*8).toBe(16);expect(readableScale(null,1191,360)).toBe(1);
  });
});
