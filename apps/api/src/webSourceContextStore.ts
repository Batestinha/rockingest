import {createHash} from 'node:crypto';
import {join} from 'node:path';
import {storageConfig} from './storageConfig.js';
import {openStorageFileInsideRoot} from './routes/documents.js';
import {evidenceHash,type EvidenceClient} from './evidenceReviewStore.js';
import {buildWebSourceContext,capturedContentLinks,WEB_REVIEW_RECIPE,type WebSourceContext} from './webSourceContext.js';
import type {TopoPage} from './topoRecords.js';

export async function webSourceContext(client:EvidenceClient,runId:string,sourceSha256:string,pages:readonly TopoPage[],persist=false):Promise<WebSourceContext>{
  const inputSha256=evidenceHash({sourceSha256,recipe:WEB_REVIEW_RECIPE,pages:pages.map(p=>({id:p.id,pageNumber:p.pageNumber,sourceUrl:p.sourceUrl,sourceTitle:p.sourceTitle??null,artifact:p.artifact}))});
  const retained=(await client.query(`SELECT payload FROM extraction_artifacts WHERE ingestion_run_id=$1
    AND artifact_type='web_source_context_v1' AND extractor_version=$2 AND payload->>'inputSha256'=$3
    ORDER BY created_at DESC,id DESC LIMIT 1`,[runId,WEB_REVIEW_RECIPE,inputSha256])).rows[0]?.payload as {context?:WebSourceContext}|undefined;
  if(retained?.context){const {sha256,...content}=retained.context;if(evidenceHash(content)===sha256)return retained.context;}
  const links:Record<string,{url:string;label:string}[]>={};
  for(const p of pages){
    const ref=(p.artifact as any)?.webSnapshot?.normalizedHtml;
    if(!ref||!p.sourceUrl||!/^blobs\/sha256\/[a-f0-9]{2}\/[a-f0-9]{64}$/u.test(ref.storagePath??''))continue;
    let handle:Awaited<ReturnType<typeof openStorageFileInsideRoot>>|undefined;
    try{
      handle=await openStorageFileInsideRoot(storageConfig.STORAGE_DIR,join(storageConfig.STORAGE_DIR,'web-capture',ref.storagePath));
      const stat=await handle.stat();if(!stat.isFile()||stat.size>8*1024*1024)continue;
      const bytes=await handle.readFile();if(createHash('sha256').update(bytes).digest('hex')!==ref.sha256)continue;
      links[p.id]=capturedContentLinks(bytes.toString('utf8'),p.sourceUrl);
    }catch{/* Incomplete retained links cannot establish a cross-page parent. */}finally{await handle?.close();}
  }
  const context=buildWebSourceContext(pages,links);
  for(const p of pages)if((p.artifact as any)?.source?.kind==='web_snapshot'&&!Object.hasOwn(links,p.id))
    context.issues.push({code:'retained_links_unavailable',pageId:p.id,message:'Retained HTML links are missing or do not match their capture hash'});
  const {sha256:_old,...content}=context;context.sha256=evidenceHash(content);
  if(persist&&!context.issues.some(i=>i.code==='retained_links_unavailable'))await client.query(`INSERT INTO extraction_artifacts(ingestion_run_id,artifact_type,extractor_name,extractor_version,payload)
    VALUES($1,'web_source_context_v1','retained-html-structure',$2,$3::jsonb)`,[runId,WEB_REVIEW_RECIPE,JSON.stringify({inputSha256,sourceSha256,context})]);
  return context;
}
