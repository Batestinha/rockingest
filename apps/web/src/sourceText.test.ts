import {describe,it,expect} from 'vitest';
import {sourceTextRanges} from './sourceText.js';

describe('source passage highlights',()=>{
  it('preserves source offsets across line breaks, Unicode and long pages',()=>{
    const text='x'.repeat(9000)+'\nMoedinhas\n  7A+/7A(drop-off) 🧗';
    const ranges=sourceTextRanges(text,['Moedinhas 7A+/7A(drop-off)']);
    expect(ranges).toHaveLength(1);
    expect(text.slice(ranges[0]!.start,ranges[0]!.end)).toBe('Moedinhas\n  7A+/7A(drop-off)');
    expect(sourceTextRanges(text,['🧗'])).toEqual([{start:text.length-2,end:text.length}]);
  });
  it('highlights repeated passages and merges overlapping citations without guessing',()=>{
    expect(sourceTextRanges('A 6b\nA 6b',['A 6b','6b'])).toEqual([{start:0,end:4},{start:5,end:9}]);
    expect(sourceTextRanges('A 6b',['A 7a'])).toEqual([]);
  });
});
