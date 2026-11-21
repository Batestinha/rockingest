import type {SourceProgress} from '@topomare/rockingest-core';
import {t} from './i18n.js';

// Sources is organised around climbs; facts are the evidence behind them (user, 2026-11-21).
export type SourceClimbs=NonNullable<SourceProgress['climbs']>;

// What a climb waits for, in words people use; the first matching rule wins. Shared by a source's climb imports and
// its Sources row, which reads the same reasons by their code (the first blocker before its ':').
export const waits:[(reason:string)=>boolean,string][]=[
  [r=>r.startsWith('awaiting_human_review'),'Waiting for your review of its import proposal'],
  [r=>r.startsWith('awaiting_unverified_marking'),'An unverified reading waits until RockDB and Rockdev can show it as unverified'],
  [r=>r.startsWith('source_review_held'),'A reading Rockingest could not finish waits until RockDB and Rockdev can show it as unverified'],
  [r=>r.startsWith('identity_unresolved'),'Which place or rock it belongs to could not be settled'],
  [r=>r.startsWith('awaiting_correction'),'Waiting for the corrected reading a person asked for'],
  [r=>r.startsWith('automatic_approval_pending'),'Its readings are being approved automatically'],
  [r=>r==='climb_review_source_busy','Waiting a moment while its source is approved automatically'],
  [r=>r.startsWith('human_relationship_conflict')||r.startsWith('source_parent'),'Source relationships need reconciliation'],
  [r=>r.startsWith('sector_parking_untied'),"Waiting for its sector's parking: the guide's map pins several parkings and ties none to its sector"],
  [r=>r.startsWith('sector_access_incomplete'),"Waiting until its sector's parking and approach are established"],
  [r=>r.startsWith('owning_route_not_imported'),'Waiting for its route to be imported first'],
  [r=>r==='physical_rock_unresolved','Establishing which rock it is on'],
  [r=>r==='climb_location_not_established','Establishing where it is'],
  [r=>r.startsWith('guide_outline_unverified'),"Held: the guide's places could not be verified in any review round"],
  [r=>r==='guide_outline_pending',"Waiting for the guide's places to be checked"],
  [r=>r==='source_definition_pending','Waiting for the source to define this climb'],
  [r=>r.startsWith('unfinished_media'),'A source photograph or line is still being prepared'],
  [r=>r==='omission_assessment_pending','Checking whether missing information is genuinely absent'],
];

// Held: the climb waits for a person's decision or for something RockDB, Rockdev or Rockingest cannot do yet. Every
// other open climb is still being prepared and moves on by itself. Short words for a row; the source's climb imports
// say it in full.
const heldWords={awaiting_human_review:'your review',
  awaiting_unverified_marking:'RockDB and Rockdev showing unverified readings',source_review_held:'RockDB and Rockdev showing unverified readings',
  guide_outline_unverified:"the guide's places, which could not be verified",
  identity_unresolved:'which place it belongs to',context_identity_unresolved:'which place it belongs to',source_identity_split:'which place it belongs to',
  human_relationship_conflict:'its place in the guide',source_parent_unresolved:'its place in the guide',source_parent_conflict:'its place in the guide',
  sector_parking_untied:"its sector's parking and approach",sector_access_incomplete:"its sector's parking and approach",
  approach_route_disagrees:'an approach that disagrees with the map',
  climb_inventory_duplicate:"the guide's climb list",climb_inventory_mismatch:"the guide's climb list",climb_inventory_rock_conflict:"the guide's climb list",
  climb_inventory_identity_doubt:"the guide's climb list",climb_inventory_unprinted_value:"the guide's climb list",
  original_location_signal_parked:'a position the guide does not give',awaiting_correction:'a correction a person asked for'} as const;
export const isHeld=(code:string)=>code in heldWords;
export const heldText=(code:string)=>t(heldWords[code as keyof typeof heldWords]??'something not yet described');

/** A source's climbs for its row: in RockSuite, on the way (being prepared or delivered), held and for what. */
export function climbCounts(climbs:SourceClimbs){
  const held=climbs.reasons.filter(reason=>isHeld(reason.code));
  const heldCount=held.reduce((sum,reason)=>sum+reason.count,0);
  return {inRockSuite:climbs.imported,incomplete:climbs.imported===null||climbs.complete===null?0:climbs.imported-climbs.complete,
    onTheWay:Math.max(0,climbs.open-heldCount)+climbs.delivering,held:heldCount,
    // The largest hold first; each hold once, with its count.
    holds:[...new Map(held.map(reason=>[heldText(reason.code),0])).keys()].map(text=>({text,
      count:held.filter(reason=>heldText(reason.code)===text).reduce((sum,reason)=>sum+reason.count,0)}))
      .sort((a,b)=>b.count-a.count),
    failed:climbs.failed,toReview:climbs.awaitingReview};
}
/** True when the source has climb work or climbs at all; a gym or a source still being read has none yet. */
export const hasClimbs=(climbs:SourceClimbs|undefined):climbs is SourceClimbs=>Boolean(climbs&&(climbs.imported||climbs.open||climbs.delivering||climbs.listed||climbs.failed));
