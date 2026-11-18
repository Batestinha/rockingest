import {z} from 'zod';
import {ClimbingRecordSchema} from '@batestinha/rockexplorer/climbing/model';
import {mediaForRecord} from '@batestinha/rockexplorer/climbing/published-media';
import {mediaViews} from '@batestinha/rockexplorer/climbing/media-views';

const Input=z.object({records:z.array(ClimbingRecordSchema).max(50000),ids:z.array(z.string()).max(100)});
export function visualInventory(input:unknown){
  const {records,ids}=Input.parse(input);
  const graph=new Map(records.map(r=>[r.id,r]));
  return ids.flatMap(id=>{
    const record=graph.get(id);
    if(!record||record.stage==='ARCHIVED'||record.visibility!=='PUBLIC') return [];
    const media=mediaForRecord(record,graph);
    const images=mediaViews(media).map(group=>({
      key:'image:'+group.key,kind:'image',originals:[group.key],
      publication:group.processed?.publication??null,
      bindings:{members:group.members.map(m=>({id:m.id,sha256:m.sha256,revision:m.revision,
        problemIds:m.problemIds??[],presentation:m.presentation??null,publication:m.publication??null})).sort((a,b)=>a.id.localeCompare(b.id)),
        original:group.original?.id??null,processed:group.processed?.id??null,pending:group.pending,failed:group.failed},
    }));
    // Review each original page, figure and joined drawing, including the binding
    // to its printed pages. Map card layout remains owned by the shared viewer.
    const maps=record.media.filter(m=>m.kind==='SOURCE_MAP'&&m.source&&m.sha256&&m.status!=='ARCHIVED')
      .map(m=>({key:'map:'+m.id,kind:'map',originals:[m.sha256!],publication:null,bindings:m.source}));
    return [{id,revision:record.revision,visuals:[...images,...maps]}];
  });
}
