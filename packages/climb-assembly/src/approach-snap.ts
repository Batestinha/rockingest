import {DEFAULT_APPROACH_SNAP_RADIUS_METRES,approachLength,approachMetres,type ApproachCoordinate} from '@batestinha/rockexplorer/climbing/approach-network';

/** An existing authored trail an imported line may follow. */
export type SnapCandidate={id:string;coordinates:readonly ApproachCoordinate[]};
/** An imported approach line, rewritten as a chain of existing segments and new free stretches. */
export type SnappedPart={kind:'EXISTING';segmentId:string}|{kind:'NEW';coordinates:ApproachCoordinate[]};
type Sample={coordinate:ApproachCoordinate;at:number;vertex:boolean};
type Projection={fraction:number;coordinate:ApproachCoordinate;distance:number};
type Coverage={id:string;first:number;last:number};

const earthRadius=6_371_008.8,radians=Math.PI/180;
/** Points sampled along the line at most this many metres apart, so a trail cannot slip between two checks. */
const SAMPLE_STEP_FACTOR=0.5,MAXIMUM_SAMPLES=20_000;
const same=(a:ApproachCoordinate,b:ApproachCoordinate)=>a[0]===b[0]&&a[1]===b[1];
export function cumulativeMetres(line:readonly ApproachCoordinate[]):number[]{
  const lengths=[0];for(let i=1;i<line.length;i++)lengths.push(lengths[i-1]!+approachMetres(line[i-1]!,line[i]!));return lengths;
}
/** The point of a polyline nearest to a point. Each span is projected in the
 * local planar metre frame of the point and clamped to its ends, and the
 * distance is the great-circle distance, as the editor's path search does. */
export function nearestOnLine(point:ApproachCoordinate,line:readonly ApproachCoordinate[],lengths:readonly number[]=cumulativeMetres(line)):Projection|undefined{
  const total=lengths[lengths.length-1]!;if(!total)return undefined;
  const scaleX=Math.cos(point[1]*radians)*radians*earthRadius,scaleY=radians*earthRadius;let best:Projection|undefined;
  for(let i=1;i<line.length;i++){
    const a=line[i-1]!,b=line[i]!,ax=(a[0]-point[0])*scaleX,ay=(a[1]-point[1])*scaleY,dx=(b[0]-a[0])*scaleX,dy=(b[1]-a[1])*scaleY,dd=dx*dx+dy*dy;
    const t=dd===0?0:Math.max(0,Math.min(1,-(ax*dx+ay*dy)/dd));
    const coordinate:ApproachCoordinate=t===0?[a[0],a[1]]:t===1?[b[0],b[1]]:[a[0]+(b[0]-a[0])*t,a[1]+(b[1]-a[1])*t];
    const distance=approachMetres(point,coordinate);
    if(!best||distance<best.distance-1e-6)best={fraction:(lengths[i-1]!+(lengths[i]!-lengths[i-1]!)*t)/total,coordinate,distance};
  }
  return best;
}
/** Every vertex plus points at most `step` metres apart along each span. */
export function sampleLine(line:readonly ApproachCoordinate[],step:number,lengths:readonly number[]=cumulativeMetres(line)):Sample[]{
  const total=lengths[lengths.length-1]!,pace=Math.max(step,total/MAXIMUM_SAMPLES),samples:Sample[]=[];
  for(let i=1;i<line.length;i++){
    const a=line[i-1]!,b=line[i]!,span=lengths[i]!-lengths[i-1]!;
    samples.push({coordinate:a,at:lengths[i-1]!,vertex:true});
    for(let d=pace;d<span-1e-9;d+=pace){const t=d/span;
      samples.push({coordinate:[a[0]+(b[0]-a[0])*t,a[1]+(b[1]-a[1])*t],at:lengths[i-1]!+d,vertex:false});}
  }
  samples.push({coordinate:line[line.length-1]!,at:total,vertex:true});
  return samples;
}
type Box=[number,number,number,number];
const bounds=(line:readonly ApproachCoordinate[]):Box=>line.reduce<Box>((b,[x,y])=>[Math.min(b[0],x),Math.min(b[1],y),Math.max(b[2],x),Math.max(b[3],y)],[Infinity,Infinity,-Infinity,-Infinity]);

/** Does the imported line run along this trail for the trail's whole length?
 * The trail is covered when a contiguous stretch of the line's samples projects
 * onto it within the radius, that stretch starts within one radius of the
 * trail's start and ends within one radius of its end, walks it forwards, and
 * the trail itself never leaves the radius of that stretch. */
function coverage(samples:readonly Sample[],candidate:SnapCandidate,radius:number):Coverage|undefined{
  const lengths=cumulativeMetres(candidate.coordinates),total=lengths[lengths.length-1]!;
  if(candidate.coordinates.length<2||!(total>0))return undefined;
  const near=samples.map(sample=>{const p=nearestOnLine(sample.coordinate,candidate.coordinates,lengths);return p&&p.distance<=radius?p:undefined;});
  const first=near.findIndex(Boolean);if(first<0)return undefined;
  let last=first;while(last+1<near.length&&near[last+1])last++;
  if(last===first)return undefined;
  const start=near[first]!,end=near[last]!;
  if(start.fraction*total>radius||(1-end.fraction)*total>radius||start.fraction>=end.fraction)return undefined;
  const slack=radius/total;
  for(let i=first;i<last;i++)if(near[i+1]!.fraction<near[i]!.fraction-slack)return undefined;
  const stretch=samples.slice(first,last+1).map(s=>s.coordinate),stretchLengths=cumulativeMetres(stretch);
  for(const point of sampleLine(candidate.coordinates,Math.max(1,radius*SAMPLE_STEP_FACTOR),lengths)){
    const back=nearestOnLine(point.coordinate,stretch,stretchLengths);if(!back||back.distance>radius)return undefined;}
  return {id:candidate.id,first,last};
}

/** Rewrite an imported approach line the way the editor's Follow paths flow
 * does for authored trails: where the line runs within `radius` metres along an
 * existing segment, reference that segment; only the stretches with no trail
 * become new free segments, joined to the followed segments' exact endpoints. */
export function snapLineToSegments(line:readonly ApproachCoordinate[],candidates:readonly SnapCandidate[],
  radius=DEFAULT_APPROACH_SNAP_RADIUS_METRES):SnappedPart[]{
  if(line.length<2||!(approachLength(line)>0))throw Error('An approach line needs visible geometry');
  if(!(radius>=1&&radius<=100))throw Error('Choose a snapping radius from 1 to 100 metres');
  const copy=()=>[{kind:'NEW' as const,coordinates:line.map(([x,y])=>[x,y] as ApproachCoordinate)}];
  const box=bounds(line),dy=radius/111_195,dx=dy/Math.cos(((box[1]+box[3])/2)*radians);
  const nearby=candidates.filter(c=>{if(c.coordinates.length<2)return false;const b=bounds(c.coordinates);
    return b[0]<=box[2]+dx&&b[2]>=box[0]-dx&&b[1]<=box[3]+dy&&b[3]>=box[1]-dy;});
  if(!nearby.length)return copy();
  const samples=sampleLine(line,Math.max(1,radius*SAMPLE_STEP_FACTOR));
  const covered=nearby.map(c=>coverage(samples,c,radius)).filter((c):c is Coverage=>Boolean(c))
    .sort((a,b)=>a.first-b.first||(b.last-b.first)-(a.last-a.first)||a.id.localeCompare(b.id));
  // Followed trails cannot overlap along the line beyond the radius on each side
  // of a shared endpoint; the earliest, longest wins.
  const chosen:Coverage[]=[];
  for(const c of covered){const previous=chosen[chosen.length-1];
    if(!previous||samples[c.first]!.at>=samples[previous.last]!.at-2*radius&&c.first>previous.first&&c.last>previous.last)chosen.push(c);}
  if(!chosen.length)return copy();
  const byId=new Map(nearby.map(c=>[c.id,c]));
  const parts:SnappedPart[]=[];
  const fresh=(points:ApproachCoordinate[])=>{
    const cleaned:ApproachCoordinate[]=[];for(const p of points)if(!cleaned.length||!same(cleaned[cleaned.length-1]!,p))cleaned.push([p[0],p[1]]);
    if(cleaned.length>=2)parts.push({kind:'NEW',coordinates:cleaned});
  };
  // The imported geometry between two sample indices: the samples at both ends and the line's own vertices between.
  const between=(from:number,to:number)=>from>to?[]:samples.slice(from,to+1).filter((s,i,all)=>i===0||i===all.length-1||s.vertex).map(s=>s.coordinate);
  // A line that starts or ends within the radius of a followed trail's endpoint
  // starts or ends exactly there, as a tap beside a trail point lands on it.
  let cursor=0,previousEnd:ApproachCoordinate|undefined;
  for(const c of chosen){const segment=byId.get(c.id)!;
    if(previousEnd||c.first>0)fresh([...(previousEnd?[previousEnd]:[]),...between(cursor,c.first),segment.coordinates[0]!]);
    parts.push({kind:'EXISTING',segmentId:c.id});
    previousEnd=segment.coordinates[segment.coordinates.length-1]!;cursor=c.last;
  }
  if(cursor<samples.length-1)fresh([previousEnd!,...between(cursor,samples.length-1)]);
  return parts;
}
