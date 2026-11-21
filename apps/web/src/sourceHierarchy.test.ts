import {afterEach,describe,it,expect} from 'vitest';
import {sourceFamilies,sourceOrigin} from './sourceHierarchy.js';
import {publishPreferences} from './workspace-preferences.js';

const source=(sourceId:string,parentSourceId:string|null,status:'processing'|'ready_for_review'|'approved'='processing')=>({
  sourceId,parentSourceId,status,displayName:sourceId,documentId:null,sourceKind:parentSourceId?'file' as const:'web' as const,
  sourceUrl:null,originPageUrl:null,activity:'Processing',pendingFacts:0,processing:status==='processing',
  nextCheckAt:null,lastApprovedAt:null,addedAt:null});

describe('source families',()=>{
  it('keeps children below their website regardless of creation order or status',()=>{
    const child=source('child','website','ready_for_review'),parent=source('website',null,'approved');
    const groups=sourceFamilies([child,source('upload',null),parent]);
    const website=groups.find(group=>group.parent.sourceId==='website')!;
    expect(website.rows.map(row=>row.sourceId)).toEqual(['website','child']);
    expect(website.status).toBe('ready_for_review');
    expect(website.parent.status).toBe('approved');
    expect(groups).toHaveLength(2);
  });
  it('keeps a processing child visible beneath a website with no pending work',()=>{
    const [family]=sourceFamilies([source('website',null,'approved'),source('child','website')]);
    expect(family!.status).toBe('processing');
    expect(family!.children).toHaveLength(1);
  });
  it('does not lose a child if its website has been archived',()=>{
    expect(sourceFamilies([source('child','archived')])[0]!.rows[0]!.sourceId).toBe('child');
  });
});

describe('source origin',()=>{
  afterEach(()=>publishPreferences({language:'pt'}));
  it.each([
    ['en','File from Guias José Carlos Sousa-Ana Marisa Correia.7z','File from an uploaded archive','PDF linked from this website'],
    ['pt','Ficheiro de Guias José Carlos Sousa-Ana Marisa Correia.7z','Ficheiro de um arquivo carregado','PDF ligado por este sítio'],
  ] as const)('names an archive\'s files after the archive, never as a website PDF, in %s',(language,member,orphan,linked)=>{
    publishPreferences({language});
    const archive={...source('zip',null),sourceKind:'file' as const,displayName:'Guias José Carlos Sousa-Ana Marisa Correia.7z'};
    const guide=source('guide','zip'),website={...source('site',null),sourceUrl:'https://example.org/'};
    const pdf={...source('pdf','site'),sourceUrl:'https://example.org/guide.pdf',originPageUrl:'https://example.org/'};
    expect(sourceOrigin(guide,[archive,guide])).toBe(member);
    expect(sourceOrigin(guide,[guide])).toBe(orphan);
    expect(sourceOrigin(pdf,[website,pdf])).toBe(linked);
    expect(sourceOrigin(website,[website])).toBe('https://example.org/');
  });
});
