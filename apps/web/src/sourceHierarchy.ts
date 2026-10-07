import type {SourceOverviewSchema} from '@topomare/rockingest-core';
import type {z} from 'zod';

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
