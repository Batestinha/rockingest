/** A guide map often draws one walk in legs: a leg from the parking, the next from where that one ends, a branch from one
 * of its vertices. Cabo da Roca's Ponta Atlântica (2026-11-20) has five named lines, only one of them from the parking;
 * delivered one approach per line, every other leg started hundreds of metres from any parking, so it was given a long
 * generated connector, and the first leg alone "ended 170 m short". Here the legs are read as one network: each approach
 * is the walk from the parking through the legs to its own line's destination, every leg piece is one shared segment, and
 * a leg no parking reaches is held, never delivered alone. */
import type {ApproachCoordinate} from '@batestinha/rockexplorer/climbing/approach-network';

/** Two legs meet where an end of one is this close to a vertex of the other. */
export const LEG_JOIN_METRES=15;
/** A leg starts at its parking when its first vertex is this close to the parking's point. */
export const LEG_PARKING_METRES=30;

export type NetworkLeg={coordinates:readonly ApproachCoordinate[];parking?:ApproachCoordinate|null};
/** One piece of a leg between two network nodes, oriented as walked from the parking. */
export type LegPiece={leg:number;from:number;to:number;coordinates:ApproachCoordinate[]};
export type LegPlan={
  /** Per leg: the ordered pieces of its walk from the parking (indexes into pieces), or why it is not an approach. */
  routes:Map<number,{pieces:number[];root:number}|{held:'unreachable'}|{prefix:true}>;
  pieces:LegPiece[];
};

export function metres(a:readonly number[],b:readonly number[]){
  const lat=(a[1]!+b[1]!)/2*Math.PI/180;
  return 111_320*Math.hypot(a[1]!-b[1]!,(a[0]!-b[0]!)*Math.cos(lat));
}

/** The plan, or undefined when every leg already starts at its parking (each line is its own approach, as before). */
export function planLegNetwork(legs:readonly NetworkLeg[],arrives?:(coordinates:readonly ApproachCoordinate[])=>boolean,
  /** A leg the guide itself names as this sector's access: its own approach even where other walks continue from it. */
  keep?:(leg:number)=>boolean):LegPlan|undefined{
  if(legs.length<2)return undefined;
  const atParking=legs.map(l=>Boolean(l.parking&&l.coordinates.length&&metres(l.coordinates[0]!,l.parking)<=LEG_PARKING_METRES));
  if(atParking.every(Boolean))return undefined;
  // Union-find over (leg, vertex) items: two legs meet where an END of one is near a vertex of the other.
  const id=(leg:number,vertex:number)=>leg+':'+vertex;
  const parent=new Map<string,string>();
  const find=(x:string):string=>{const p=parent.get(x)??x;if(p===x)return x;const r=find(p);parent.set(x,r);return r;};
  const union=(a:string,b:string)=>{const ra=find(a),rb=find(b);if(ra!==rb)parent.set(rb,ra);};
  const nodes=legs.map(l=>new Set<number>(l.coordinates.length?[0,l.coordinates.length-1]:[]));
  const canonical=new Map<string,ApproachCoordinate>();
  for(let a=0;a<legs.length;a++){
    const la=legs[a]!.coordinates;if(la.length<2)continue;
    for(const end of [0,la.length-1]){
      // Every other leg passing this close (its nearest vertex): three legs can meet at one point.
      const matches:{leg:number;vertex:number;d:number}[]=[];
      for(let b=0;b<legs.length;b++){
        if(b===a)continue;
        const lb=legs[b]!.coordinates;let best:{leg:number;vertex:number;d:number}|undefined;
        for(let v=0;v<lb.length;v++){const d=metres(la[end]!,lb[v]!);if(d<=LEG_JOIN_METRES&&(!best||d<best.d))best={leg:b,vertex:v,d};}
        if(best)matches.push(best);
      }
      matches.sort((x,y)=>x.d-y.d||x.leg-y.leg);
      for(const m of matches){
        nodes[m.leg]!.add(m.vertex);
        union(id(m.leg,m.vertex),id(a,end));
      }
      // The nearest vertex joined onto is the junction's exact point: every piece meeting there starts or ends on it.
      const first=matches[0];
      if(first&&![...canonical.keys()].some(k=>find(k)===find(id(a,end))))canonical.set(id(first.leg,first.vertex),legs[first.leg]!.coordinates[first.vertex]!);
    }
  }
  const point=(leg:number,vertex:number):ApproachCoordinate=>{
    const root=find(id(leg,vertex));
    for(const [key,value] of canonical)if(find(key)===root)return value;
    return legs[leg]!.coordinates[vertex]!;
  };
  // Pieces between consecutive nodes of each leg.
  const pieces:LegPiece[]=[];
  for(let l=0;l<legs.length;l++){
    const c=legs[l]!.coordinates;if(c.length<2)continue;
    const cuts=[...nodes[l]!].sort((x,y)=>x-y);
    for(let k=0;k+1<cuts.length;k++){
      const from=cuts[k]!,to=cuts[k+1]!;
      const coordinates=c.slice(from,to+1).map(p=>[p[0],p[1]] as ApproachCoordinate);
      coordinates[0]=point(l,from);coordinates[coordinates.length-1]=point(l,to);
      pieces.push({leg:l,from,to,coordinates});
    }
  }
  // Dijkstra from every leg start at its parking.
  const node=(leg:number,vertex:number)=>find(id(leg,vertex));
  const edges=new Map<string,{piece:number;to:string;forward:boolean;length:number}[]>();
  pieces.forEach((p,i)=>{
    const a=node(p.leg,p.from),b=node(p.leg,p.to),length=approachMetres(p.coordinates);
    (edges.get(a)??edges.set(a,[]).get(a)!).push({piece:i,to:b,forward:true,length});
    (edges.get(b)??edges.set(b,[]).get(b)!).push({piece:i,to:a,forward:false,length});
  });
  const distance=new Map<string,number>(),via=new Map<string,{piece:number;from:string;forward:boolean}>(),rootOf=new Map<string,number>();
  const queue:{n:string;d:number}[]=[];
  legs.forEach((_,l)=>{if(atParking[l]&&legs[l]!.coordinates.length>1){const n=node(l,0);if(!distance.has(n)){distance.set(n,0);rootOf.set(n,l);queue.push({n,d:0});}}});
  while(queue.length){
    queue.sort((x,y)=>x.d-y.d);
    const {n,d}=queue.shift()!;
    if(d>distance.get(n)!)continue;
    for(const e of edges.get(n)??[]){
      const next=d+e.length;
      if(next<(distance.get(e.to)??Infinity)){distance.set(e.to,next);via.set(e.to,{piece:e.piece,from:n,forward:e.forward});
        rootOf.set(e.to,rootOf.get(n)!);queue.push({n:e.to,d:next});}
    }
  }
  const walk=(target:string)=>{
    const steps:{piece:number;forward:boolean}[]=[];
    for(let n=target;via.has(n);n=via.get(n)!.from)steps.unshift({piece:via.get(n)!.piece,forward:via.get(n)!.forward});
    return steps;
  };
  // Orient every walked piece as walked from the parking (a tree: one way only).
  const routes:LegPlan['routes']=new Map();
  const destinations=new Map<number,string>();
  for(let l=0;l<legs.length;l++){
    const c=legs[l]!.coordinates;if(c.length<2){routes.set(l,{held:'unreachable'});continue;}
    const ends=[node(l,c.length-1),node(l,0)].filter(n=>distance.has(n));
    if(!ends.length){routes.set(l,{held:'unreachable'});continue;}
    const route=(n:string)=>joined(walk(n).map(s=>s.forward?pieces[s.piece]!.coordinates:[...pieces[s.piece]!.coordinates].reverse()));
    const arriving=arrives?ends.filter(n=>arrives(route(n))):[];
    const target=arriving[0]??ends.reduce((x,y)=>distance.get(y)!>distance.get(x)!?y:x);
    destinations.set(l,target);
  }
  // A leg whose walk only leads on to other legs' walks, and never reaches the sector itself, is a shared leg, not an approach.
  const through=new Set<string>();
  for(const [,target] of destinations){let n=target;while(via.has(n)){n=via.get(n)!.from;through.add(n);}}
  const backwards=new Set<number>();
  for(const [l,target] of destinations){
    const steps=walk(target);
    const walkCoordinates=joined(steps.map(s=>s.forward?pieces[s.piece]!.coordinates:[...pieces[s.piece]!.coordinates].reverse()));
    if(through.has(target)&&!(arrives?.(walkCoordinates)??false)&&!keep?.(l)){routes.set(l,{prefix:true});continue;}
    // In a tree every walk passes a piece the same way: each piece is turned once.
    for(const s of steps)if(!s.forward)backwards.add(s.piece);
    routes.set(l,{pieces:steps.map(s=>s.piece),root:rootOf.get(target)!});
  }
  for(const i of backwards){const p=pieces[i]!;pieces[i]={...p,from:p.to,to:p.from,coordinates:[...p.coordinates].reverse()};}
  return {routes,pieces};
}

function joined(parts:readonly (readonly ApproachCoordinate[])[]){
  const out:ApproachCoordinate[]=[];
  for(const p of parts)out.push(...(out.length?p.slice(1):p));
  return out;
}

function approachMetres(c:readonly ApproachCoordinate[]){
  let total=0;for(let i=1;i<c.length;i++)total+=metres(c[i-1]!,c[i]!);return total;
}

/** Comparable place words: accents, case, spacing and punctuation never decide. */
export function placeWords(text:string|null|undefined){
  return (text??'').normalize('NFD').replace(/\p{M}/gu,'').toLocaleLowerCase('pt').replace(/[^\p{L}\p{N}]+/gu,' ').trim();
}
/** Whether a drawn leg's name is the guide's access to this sector ("Acesso Ponta Atlântica" for Ponta Atlântica). */
export function namesSectorAccess(name:string|null|undefined,sectorName:string|null|undefined){
  const sector=placeWords(sectorName);
  if(!sector)return false;
  const words=placeWords(name).replace(/^(acesso|access|approach|aproximacao|caminho|trilho)( (a|ao|as|aos|de|do|da|dos|das|para|to))? /u,'');
  return words===sector;
}
