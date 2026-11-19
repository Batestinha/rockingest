import {randomUUID} from 'node:crypto';
import {describe,it,expect} from 'vitest';
import {facilityAliases} from '@batestinha/rockexplorer/climbing/facility';
import {validateFacility} from '../src/facility.js';

// A synthetic venue only: the producer's envelope shape, checked by the owner's own rules.
const envelope=()=>{
  const reading=randomUUID(),checked='2026-11-19T04:49:06.584Z';
  const facility={status:'OPEN',access:'PUBLIC',accessNotes:'Anyone may climb with a day pass.',address:'1 Example Street',
    website:'https://synthetic-wall.example/',openingHours:'Mon–Fri 10:00–22:00',bouldering:true,lead:null,topRope:null,autoBelay:null,
    boards:['SPRAY'],verifiedAt:checked,references:[{url:'https://rockclimbingportugal.com/gyms/gym/synthetic-wall',checkedAt:checked,
      note:'Directory listing: name, map position and admission.'}],
    externalIds:[{source:'ROCK_CLIMBING_PORTUGAL',id:'synthetic-wall'},{source:'OPERATOR',id:'synthetic-wall.example'}]};
  return {schemaVersion:1,contract:'rocksuite.facility-contribution.v1',idempotencyKey:randomUUID(),facilityId:randomUUID(),
    revision:1,revisionId:randomUUID(),previousRevisionId:null,operation:'UPSERT',
    assembly:{id:randomUUID(),recipe:'rocksuite-facility-assembly-v1',rulesVersion:1,dependencySha256:'b'.repeat(64),
      completedAt:'2026-11-19T12:00:00.000Z',assessmentIds:[randomUUID()]},
    record:{id:randomUUID(),revision:1,fields:{kind:'CLIMBING_FACILITY',name:'Synthetic Wall',description:'',parentId:null,
      visibility:'PUBLIC',stage:'DEVELOPMENT_STARTED',generated:false,spatial:{point:{type:'Point',coordinates:[-9.1,38.5]},
        footprint:null,horizontalUncertaintyMetres:30,precision:'APPROXIMATE',evidenceIds:[reading]},sources:[],characteristics:[],
      media:[],establishment:[],grade:null,facility,sectorIds:[],sectorId:null,parkingId:null,segmentIds:[],line:null},
      aliases:facilityAliases({facility}).sort(),evidenceIds:[reading],
      factEvidence:{name:[reading],status:[reading],access:[reading],accessNotes:[reading]}},
    sources:[{sourceId:randomUUID(),sourceDocumentId:randomUUID(),sha256:'a'.repeat(64)}],approvals:[]};
};

describe('facility contributions on the shared package rules',()=>{
  it('accepts the producer envelope',()=>{
    const payload=envelope();
    expect(validateFacility(payload).facilityId).toBe(payload.facilityId);
  });
  it('names the facility rule a refused envelope breaks',()=>{
    const unbound=envelope();unbound.record.factEvidence.status=[randomUUID()];
    expect(()=>validateFacility(unbound)).toThrow('facility_rules_refused:facility_evidence_unbound');
    const copied=envelope();copied.record.fields.description='Copied prose';
    expect(()=>validateFacility(copied)).toThrow('facility_rules_refused:facility_copied_content_not_allowed');
    const aliases=envelope();aliases.record.aliases.pop();
    expect(()=>validateFacility(aliases)).toThrow('facility_rules_refused:facility_alias_not_explicit');
  });
});
