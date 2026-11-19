import {validateFacilityContribution,FacilityRulesRefusal} from '@batestinha/rockexplorer/climbing/facility-contribution';

/** The owner's own facility rules v1 (shared package 2.2.0), applied before a facility contribution is queued or sent.
 * A refusal names its stable rule, as the owner's 422 would: facility_rules_refused:<reason>. */
export function validateFacility(raw:unknown){
  try{return validateFacilityContribution(raw);}
  catch(error){
    if(error instanceof FacilityRulesRefusal)throw new Error('facility_rules_refused:'+error.reason);
    throw error;
  }
}
