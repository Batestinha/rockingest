import {describe,it,expect} from 'vitest';
import {subjectTitle,rowFields,rotatedBox,readableScale} from './factReviewPresentation.js';
import type {SourceFactSubject} from '@topomare/rockingest-core';
describe('review presentation',()=>{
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
