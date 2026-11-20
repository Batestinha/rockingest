import {Button,Space,Tag,Typography} from 'antd';
import type {FactWorkspace} from '@topomare/rockingest-core';
import {t} from './i18n.js';

const {Text}=Typography;
type Imports=NonNullable<FactWorkspace['climbs']>;
const stages={pending:'Waiting to start',running:'Assembling climb',waiting:'Waiting for required work',
  blocked:'Required work is unfinished',failed:'Processing needs recovery'};
const requirements={'native':'Source interpretation checks','source-evidence':'Source evidence',
  'source-discovery':'Source reading','owner-record':'Accepted record reconciliation',
  'photo-preparation':'Photo cleanup and line verification','media-staging':'Media transfer',
  'approach-classification':'Approach classification','omission':'Missing information checks'};

// What a climb waits for, in words people use; the first matching rule wins.
const waits:[(reason:string)=>boolean,string][]=[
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

function waitText(issue:{state:string;reasons:string[]}){
  const rule=waits.find(([matches])=>issue.reasons.some(matches));
  return rule?rule[1]:issue.state==='failed'?'Assembly failed validation':'Required evidence is still being processed or reviewed';
}

function remaining(reasons:string[]){
  const counts=new Map<string,number>();
  for(const reason of reasons){
    const match=/^([^:]+)(?::[^:]+)?:(\d+)$/u.exec(reason);
    if(!match||!(match[1]! in requirements))continue;
    counts.set(match[1]!, (counts.get(match[1]!)??0)+Number(match[2]));
  }
  return [...counts].map(([kind,count])=>t('{0}: {1}',t(requirements[kind as keyof typeof requirements]),count)).join(' · ');
}

export function ClimbImports({climbs,onReview}:{climbs:Imports;onReview?:()=>void}){
  return <Space direction="vertical" aria-label={t('RockSuite climb imports')}>
    {climbs.awaitingReview?<Space wrap><Text strong>{t(climbs.awaitingReview===1?'1 climb awaits your review':'{0} climbs await your review',climbs.awaitingReview)}</Text>
      {onReview?<Button size="small" type="primary" onClick={onReview}>{t('Review climb proposals')}</Button>:null}</Space>:null}
    <Text>{climbs.imported===null?t('Waiting for owner reconciliation'):t('{0} visible climbs · {1} complete · {2} incomplete',climbs.imported,climbs.complete??0,climbs.incomplete??0)}</Text>
    {climbs.inventoryEntries!==undefined?<Text>{t('{0} entries in verified source inventories',climbs.inventoryEntries)}</Text>:null}
    <Text>{t('{0} awaiting assembly · {1} awaiting delivery',climbs.pendingAssembly,climbs.pendingDelivery)}</Text>
    {climbs.failedAssembly+climbs.failedDelivery>0?<Text type="warning">{t('{0} climbs need processing recovery',climbs.failedAssembly+climbs.failedDelivery)}</Text>:null}
    <Text type="secondary">{t('One imported climb counts once. Its parents, media, retries and later revisions do not add imports.')}</Text>
    <Text type="secondary">{t('Only accepted climbs count as imported. Unfinished checks do not count as missing information.')}</Text>
    {climbs.issues.map(issue=>{
      const stage=issue.reasons.find(r=>r.startsWith('workflow_stage:'))?.slice('workflow_stage:'.length);
      const needed=remaining(issue.reasons);
      const name=issue.name==='Source climb awaiting evidence'?t('Source climb awaiting evidence'):
        issue.name.startsWith('Unnamed climb')?t('Unnamed climb')+issue.name.slice('Unnamed climb'.length):issue.name;
      return <div key={issue.climbId}>
        <Text strong>{name}</Text>{' '}{stage&&stage in stages?<Tag>{t(stages[stage as keyof typeof stages])}</Tag>:null}
        <div><Text type={issue.state==='failed'?'warning':'secondary'}>{t(waitText(issue))}</Text></div>
        {needed?<div><Text type="secondary">{needed}</Text></div>:null}
      </div>;
    })}
  </Space>;
}
