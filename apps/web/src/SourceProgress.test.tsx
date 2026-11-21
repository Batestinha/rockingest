import {renderToStaticMarkup} from 'react-dom/server';
import {afterEach,expect,it} from 'vitest';
import type {SourceProgress} from '@topomare/rockingest-core';
import {SourceActivityProgress,SourceCaptureProgress,SourceReviewProgress} from './SourceProgress.js';
import {publishPreferences} from './workspace-preferences.js';

afterEach(()=>publishPreferences({language:'pt'}));
it('separates reading progress from what the source gave as climbs, and never counts facts',()=>{
  publishPreferences({language:'en'});
  const progress={capture:{state:'complete',pages:20,totalPages:20,bytesReceived:null},
    extraction:{completed:1,total:20},verification:{completed:1,total:20},presentation:{completed:20,total:20},
    facts:{ready:822,awaitingVerification:0,reviewed:0,pagesWithReady:18}} as SourceProgress;
  const render=()=>renderToStaticMarkup(<><SourceCaptureProgress progress={progress} kind="file"/>
    <SourceReviewProgress progress={progress}/></>).replace(/<[^>]+>/g,'');
  for(const label of ['Pages fully extracted: 1 / 20','Pages fully checked: 1 / 20','Pages available to view: 20 / 20','No climbs from this source yet'])
    expect(render()).toContain(label);
  expect(render()).not.toMatch(/facts/u);
  progress.climbs={listed:30,imported:12,complete:11,open:9,delivering:1,failed:0,awaitingReview:0,
    reasons:[{code:'sector_access_incomplete',count:4},{code:'source_definition_pending',count:5}]};
  for(const label of ['12 climbs in RockSuite','6 on the way',"4 held, waiting for its sector's parking and approach"])expect(render()).toContain(label);
});
it('shows durable work, the physical admission reason and required memory without claiming a finished page',()=>{
  publishPreferences({language:'en'});
  const progress={activity:'Queued for processing',automatedComplete:false,
    stageProgress:[{stage:'PDF processing stages',pageNumber:4,completedUnits:2,totalUnits:3,updatedAt:'2026-10-09T10:00:00Z'},
      {stage:'Source verification passes',pageNumber:null,completedUnits:1,totalUnits:4,updatedAt:'2026-10-09T10:00:00Z'}],
    admission:[{stage:'Extraction',job:'rockingest-ingestion',reason:'memory_capacity',
      queuedAt:'2026-10-09T09:00:00Z',starved:true,capacity:{availableMiB:3000,requiredMiB:3072,
        workerMiB:1536,hostReserveMiB:1536,unusedActiveReservationMiB:0}}],
    linkedSources:{total:0,complete:0},issues:[{kind:'defect',stage:'Extraction',code:'capacity_starvation',
      message:'Processing has waited too long for capacity',count:1,retryAt:null}],
    workflow:{runId:'e481e270-e050-4a4b-b527-62003b0c887b',state:'active',discoveryClosed:false,acceptedAt:'2026-10-07T10:00:00Z',
      startedAt:'2026-10-09T09:00:00Z',completedAt:null,remainingTasks:17,readyTasks:4,runningTasks:1,
      timing:{originalRealSeconds:176400,runRealSeconds:9000,runActiveSeconds:7200,excludedSeconds:1800},
      interruptions:{working:2,defective:3,external:1}},
    remaining:[{stage:'Extraction',count:17}],lastProgressAt:'2026-10-09T10:00:00Z'} as SourceProgress;
  const render=()=>renderToStaticMarkup(<SourceActivityProgress progress={progress} nextCheckAt={null}/>).replace(/<[^>]+>/g,'');
  const text=render();
  for(const label of ['PDF processing stages · Page 4: 2 / 3','Source verification passes: 1 / 4',
    'Saved work; full ingestion is reported separately',
    'Waiting for memory capacity','3,000 MiB available · 3,072 MiB required, including the host reserve',
    'Processing failure','capacity_starvation','Work remaining','Automated work remaining: 17',
    '4 ready to run · 1 running','Discovering source scope',
    'Interruptions: 2 expected · 3 defective · 1 external','Since original upload: 49 h 0 min',
    'This run: 2 h 30 min elapsed · 2 h 0 min active',
    'Recorded pauses and downtime excluded: 0 h 30 min'])expect(text).toContain(label);
  expect(text).not.toContain('100% ingested');
  progress.admission![0]!.reason='retry_backoff';
  progress.admission![0]!.retryAt='2026-10-09T11:00:00Z';
  expect(render()).toContain('Waiting for the scheduled worker retry');
  expect(render()).toContain('Automatic retry:');
  progress.admission![0]!.reason='runtime_image_unavailable';
  expect(render()).toContain('Required processing worker image is unavailable');
  delete progress.stageProgress;delete progress.admission;
  expect(render()).toContain('Work remaining');
});
