/** Read-only QA diagnostic for a sealed topo page and its independent passes. */
import pg from 'pg';
import {currentTopoSource} from '/app/apps/api/dist/topoRecordStore.js';
import {enumerateTopoUnits,extractTopoRecords} from '/app/apps/api/dist/topoRecords.js';
import {renderedHtmlSections} from '/app/apps/api/dist/topoHtmlText.js';

const jobId=process.env.QA_TOPO_JOB_ID;
const pageNumber=Number(process.env.QA_TOPO_PAGE_NUMBER);
if(!/^[0-9a-f]{8}-[0-9a-f-]{27}$/u.test(jobId??'')||
  !Number.isSafeInteger(pageNumber)||pageNumber<1)
  throw new Error('Set QA_TOPO_JOB_ID and QA_TOPO_PAGE_NUMBER');
const pool=new pg.Pool({connectionString:process.env.DATABASE_URL});
try {
  const job=(await pool.query('SELECT * FROM topo_record_jobs WHERE id=$1',[jobId])).rows[0];
  if(!job)throw new Error('Unknown QA topo job');
  const source=await currentTopoSource(pool,String(job.source_document_id),
    {verifySourceArchive:false,includeRawHtmlForTextComparison:true});
  const page=source.pages.find(item=>item.pageNumber===pageNumber);
  if(!page)throw new Error('Page is not present in source');
  const units=enumerateTopoUnits([page]);
  const records=extractTopoRecords(units,[page]);
  const passes=(await pool.query(`SELECT id,pass_kind,pass_number,output_json FROM topo_model_passes
    WHERE job_id=$1 AND source_page_id=$2 ORDER BY created_at,id`,[jobId,page.id])).rows;
  const selected=(kind)=>{
    const retry=passes.find(item=>item.pass_kind==='discrepancy_retry'&&
      item.pass_number===(kind==='extraction'?1:2))??
      passes.find(item=>item.pass_kind==='discrepancy_retry'&&item.pass_number===1);
    const matches=kind==='extraction'?Array.isArray(retry?.output_json?.result?.observations):
      Array.isArray(retry?.output_json?.result?.rows);
    return matches?retry:passes.find(item=>item.pass_kind===kind&&item.pass_number===1);
  };
  const censusPass=selected('source_census'),extractionPass=selected('extraction');
  const census=censusPass?.output_json?.result;
  const extraction=extractionPass?.output_json?.result;
  const routeUnits=units.filter(item=>item.kind==='route_row');
  const censusRows=new Map((census?.rows??[]).map(row=>[row.ordinal,row]));
  const columnDifferences=routeUnits.flatMap((unit,ordinal)=>{
    const observed=censusRows.get(ordinal)?.fields?.sourceColumns;
    if(!unit.columns||!observed)return [];
    return unit.columns.flatMap((column,index)=>{
      const actual=observed[index];
      return actual?.columnIndex===column.columnIndex&&actual?.header===column.header&&
        actual?.rawValue===column.rawValue?[]:[{ordinal,sourceUnitKey:unit.key,columnIndex:index,
          printed:{header:column.header,rawValue:column.rawValue},
          observed:actual?{header:actual.header,rawValue:actual.rawValue}:null}];
    });
  });
  console.log(JSON.stringify({pageNumber,sourceUrl:page.sourceUrl,
    selectedPasses:{extraction:{id:extractionPass?.id,kind:extractionPass?.pass_kind},
      source_census:{id:censusPass?.id,kind:censusPass?.pass_kind}},
    expectedHeadings:units.filter(item=>item.kind==='place_heading').map(item=>item.rawText),
    censusHeadings:census?.headings,
    expectedNotes:records.filter(item=>['access_note','safety_note'].includes(item.kind))
      .map(item=>({kind:item.kind,heading:item.fields.heading,text:item.fields.text})),
    renderedNotes:records.filter(item=>['access_note','safety_note'].includes(item.kind))
      .map(item=>({heading:item.fields.heading,text:renderedHtmlSections(page)
        .get(item.citations.text?.locator.sectionKey)})),
    censusNotes:census?.notes,
    extractionNotes:extraction?.observations?.filter(item=>['access_note','safety_note'].includes(item.kind)),
    rowCount:routeUnits.length,censusRows:census?.rows?.length,columnDifferences},null,2));
} finally {await pool.end();}
