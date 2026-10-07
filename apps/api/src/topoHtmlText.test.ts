import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import test from 'node:test';
import type {TopoPage} from './topoRecords.js';
import {matchesRenderedHtmlNote,renderedHtmlSections} from './topoHtmlText.js';

const captured='There may be error s .\nSee www.example.test .';
function page(html='<p>There may be <b>error</b>s<span>.</span></p>'+
  '<p>See <a href="https://www.example.test">www.example.test</a>.</p>'):TopoPage {
  const bytes=Buffer.from(html);
  return {id:'page',pageNumber:1,rawHtmlBytes:bytes,
    rawSha256:createHash('sha256').update(bytes).digest('hex'),artifact:{source:{kind:'web_snapshot'},
      textBlocks:[{blockKey:'one',tag:'p',text:'There may be error s .'},
        {blockKey:'two',tag:'p',text:'See www.example.test .'}],
      sections:[{sectionKey:'warning',bodyText:captured,bodyBlockKeys:['one','two']}]}};
}

test('complete original inline text may differ from capture-inserted spaces',()=>{
  const source=page();
  assert.equal(renderedHtmlSections(source).get('warning'),
    'There may be errors. See www.example.test.');
  assert.equal(matchesRenderedHtmlNote(source,'warning',
    'There may be errors. See www.example.test.',captured),true);
});

test('real spaces, changed words, and omitted paragraphs are not equivalent',()=>{
  assert.equal(matchesRenderedHtmlNote(page(),'warning','There may be errors.',captured),false);
  assert.equal(matchesRenderedHtmlNote(page(),'warning',
    'There are no errors. See www.example.test.',captured),false);
  const explicitSpace=page('<p>There may be error s .</p><p>See www.example.test .</p>');
  assert.equal(matchesRenderedHtmlNote(explicitSpace,'warning',
    'There may be errors. See www.example.test.',captured),false);
});

test('changed raw bytes, missing blocks and unrelated sections cannot authorize a variant',()=>{
  const source=page();source.rawHtmlBytes=Buffer.from('<p>changed</p>');
  assert.equal(renderedHtmlSections(source).size,0);
  const missing=page();(missing.artifact as any).textBlocks.pop();
  assert.equal(renderedHtmlSections(missing).size,0);
  assert.equal(matchesRenderedHtmlNote(page(),'unknown',
    'There may be errors. See www.example.test.',captured),false);
  assert.equal(matchesRenderedHtmlNote(page(),'warning',
    'There may be errors. See www.example.test.','Unrelated source text'),false);
});

test('ambiguous source blocks and script text fail closed',()=>{
  const ambiguous=page('<p>There may be <b>error</b>s<span>.</span></p>'+
    '<p>There may be error s .</p><p>See <a>www.example.test</a>.</p>');
  assert.equal(renderedHtmlSections(ambiguous).size,0);
  const script=page('<script>There may be error s .</script><p>See <a>www.example.test</a>.</p>');
  assert.equal(renderedHtmlSections(script).size,0);
});
