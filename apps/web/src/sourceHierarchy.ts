import type {SourceOverviewSchema} from '@topomare/rockingest-core';
import type {z} from 'zod';
import {t} from './i18n.js';

type Source=z.infer<typeof SourceOverviewSchema>['items'][number];
const priority={ready_for_review:0,processing:1,approved:2} as const;

/** A family's most urgent status chooses its section; each row keeps its status. */
export function sourceFamilies<T extends Source>(items:T[]){
  const ids=new Set(items.map(item=>item.sourceId));
  return items.filter(item=>!item.parentSourceId||!ids.has(item.parentSourceId)).map(parent=>{
    const children=items.filter(item=>item.parentSourceId===parent.sourceId);
    const rows=[parent,...children];
    const status=rows.reduce((selected,row)=>priority[row.status]<priority[selected]?row.status:selected,parent.status);
    return {parent,children,rows,status};
  });
}

/** Where a source comes from. A child is a PDF its website links to (it has that address) or a file inside an
 *  uploaded archive (it has none): an archive's files were all called "PDF linked from this website" (2026-11-21).
 *  Being in one archive never makes its files one guidebook. */
export function sourceOrigin(row:Source,items:readonly Source[]){
  if(!row.parentSourceId)return row.sourceKind==='web'?row.sourceUrl??'':row.originPageUrl?t('Linked PDF'):t('Uploaded file');
  if(row.sourceUrl)return t('PDF linked from this website');
  const archive=items.find(item=>item.sourceId===row.parentSourceId);
  return archive?t('File from {0}',archive.displayName):t('File from an uploaded archive');
}
