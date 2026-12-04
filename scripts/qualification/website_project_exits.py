"""Verify a numbered project foot that joins an independently traced boulder exit."""
from collections import Counter, defaultdict
from math import ceil

import cv2
import numpy as np
from scipy.spatial import cKDTree

from climbing_ingest_worker.numbered_topo import GRAPH_LIMITS, disc_ink, outward, stroke_network
from climbing_ingest_worker.topo_extraction import simplify_path
from numbered_web_photo import verified_number
from rockingest_engine.db import digest
from rockingest_engine.project_grades import is_project_marker
from solid_web_lines import continues_behind, dense_path
from website_boulder_exits import MAX_COMPONENT_PIXELS, follow_limb, foreign_numbers, numbered_ink, published_boulders
from website_decimal_boulders import walk
from website_printed_grades import grade_key, paired_annotations
from website_repeated_boulders import foot_word, observable_mark, source_scope


RECIPE = "numbered-boulder-project-shared-exit-v1"
MAX_PROJECTS = 12


def matching_exit(tail,approach,points,radius):
    """The verified peer must enter along the other limb and follow the full shared suffix."""
    guide=dense_path(points)
    if len(guide)<2:
        return False
    tolerance=min(6,.4*radius)
    join=int(np.linalg.norm(guide-tail[0],axis=1).argmin())
    if join<2*radius or np.linalg.norm(guide[join]-tail[0])>tolerance or np.linalg.norm(guide[-1]-tail[-1])>tolerance:
        return False
    incoming=dense_path(approach)
    limit=min(len(incoming),round(1.7*radius))
    if limit<radius or cKDTree(guide[:join+1]).query(incoming[:limit])[0].max()>tolerance:
        return False
    own=dense_path(tail)
    nearest,index=cKDTree(guide[join:]).query(own)
    return (nearest.max()<=tolerance and cKDTree(own).query(guide[join:])[0].max()<=tolerance
            and np.max(np.maximum.accumulate(index)-index)<=ceil(tolerance))


def local_intervals(edges,neighbours,node,numbered,radius,normalize):
    """Hold only observed numbered ink through the first locally resolved branches."""
    arms=[]
    all_boundaries=[]
    for key in neighbours[node]:
        if not (limb:=walk(edges,neighbours,node,key,numbered)):
            continue
        path,tip,arrived,marks,kind=limb
        substantial=np.linalg.norm(np.diff(path,axis=0),axis=1).sum()>=1.6*radius
        side="upper" if node[1]-tip[1]>radius else "lower" if tip[1]-node[1]>radius else "level"
        if substantial:
            arms.append((side,path,tip,kind,marks))
        elif kind!="junction":
            continue
        alternatives=[]
        if kind=="junction":
            for edge in neighbours[tip]:
                if edge==arrived or not (alternative:=walk(edges,neighbours,tip,edge,numbered)):
                    continue
                option,_,_,seen,outcome=alternative
                if np.linalg.norm(np.diff(option,axis=0),axis=1).sum()>=1.6*radius:
                    alternatives.append({"points":normalize(option),"boundary":outcome,"numbers":[m["label"] for m in seen]})
        all_boundaries.append({"direction":side,"point":normalize(path)[-1],"boundary":kind,
                               "encounteredNumbers":[m["label"] for m in marks],"alternatives":alternatives,
                               **({} if substantial else {"nearNumeral":True})})
    intervals=[]
    for direction in ("upper","lower"):
        matching=[a for a in arms if a[0]==direction]
        if len(matching)==1 and not any(a[0]=="level" for a in arms):
            _,part,_,kind,marks=matching[0]
            if not marks and kind in ("junction","terminal"):
                points=normalize(part)
                intervals.append({"direction":direction,"points":points if direction=="upper" else points[::-1],
                                  "boundary":kind})
    return intervals,all_boundaries


def graph_project(graph,own,numbered,frame,origin,mask,printing,row,peers):
    edges,neighbours,anchors=graph
    centre,radius,mark=own
    node=anchors.get(mark["index"])
    if node is None or len(numbered[node])!=1 or np.linalg.norm(np.asarray(node)+origin-centre)>.65*radius:
        return None,{"reason":"numbered_stroke_unverified"}

    def normalize(points):
        return ((np.asarray(simplify_path(points.tolist(),epsilon_pixels=.8))+origin)/frame).round(7).tolist()

    intervals,bounds=local_intervals(edges,neighbours,node,numbered,radius,normalize)
    partial={"intervals":intervals,"boundaries":bounds}
    if len(neighbours[node])!=1:
        return None,{"reason":"independent_terminal_foot_unverified",**partial}
    first,=neighbours[node]
    measured=walk(edges,neighbours,node,first,numbered)
    if not measured:
        return None,{"reason":"project_foot_ink_unverified",**partial}
    own_limb,join,incoming,marks,kind=measured
    if (kind!="junction" or len(neighbours[join])!=3 or marks or node[1]-join[1]<3*radius or
            own_limb[:,1].max()>node[1]+.65*radius or own_limb[:,1].min()<join[1]-.65*radius):
        return None,{"reason":"three_way_join_unverified",**partial}
    word=foot_word(own_limb,printing,frame,origin,radius,row["grade"])
    if not word:
        return None,{"reason":"own_project_printing_unverified",**partial}
    arms=[np.asarray(outward(edges[e],join)) for e in neighbours[join] if e!=incoming]
    down=[p for p in arms if p[-1,1]-join[1]>.22*radius and p[:,1].min()>=join[1]-.58*radius]
    if len(down)!=1:
        return None,{"reason":"competing_uphill_exits",**partial}
    onward,issue=follow_limb(edges,neighbours,join,radius,True,incoming=incoming)
    if issue:
        return None,{"reason":"shared_exit_"+issue,**partial}
    tail,nodes=onward
    if (join[1]-tail[-1,1]<4*radius or
            foreign_numbers(tail,nodes,join,numbered,neighbours,radius) is None):
        return None,{"reason":"shared_terminal_unverified",**partial}
    matches=[(identity,line) for identity,line in peers if matching_exit(
        tail,down[0],np.asarray(line["points"])*frame-origin,radius)]
    if len(matches)!=1:
        return None,{"reason":"shared_peer_unverified" if not matches else "competing_peer_exits",**partial}
    full=np.vstack((own_limb,tail[1:]))
    tips=full[[0,-1]]+origin
    if np.min(np.minimum(tips,frame-1-tips))<radius or continues_behind(full+origin,mask,(*centre,radius)):
        return None,{"reason":"endpoints_unverified",**partial}
    identity,peer=matches[0]
    return {"ownPoints":normalize(own_limb),"sharedPoints":normalize(tail),"photographedGrade":word,
            "ownExtentInNumeralRadii":round(float(np.linalg.norm(np.asarray(join)-node)/radius),3),
            "peerNumber":peer["label"],"peerSourceRowId":identity["sourceRowId"],"peerPathSha256":digest(peer["points"])},None


def observe(rgb,reading,selected,roster):
    lattice=numbered_ink(rgb,reading)
    if lattice is None:
        return {},dict.fromkeys(selected,{"reason":"observation_limit"})
    small,frame,colours=lattice
    found,holds={},{}
    for colour,discs in colours.items():
        candidates=[d for d in discs if d[2]["label"] in selected]
        if not candidates:
            continue
        mask=disc_ink(small,discs)
        _,components,stats,_=cv2.connectedComponentsWithStats(mask)
        groups={}
        for centre,radius,mark in candidates:
            label=mark["label"]
            x,y=centre
            component=components[y,x]
            if not component:
                holds[label]={"reason":"numbered_stroke_unverified"}
                continue
            left,top,w,h,area=stats[component]
            if area>MAX_COMPONENT_PIXELS:
                holds[label]={"reason":"observation_limit"}
                continue
            origin=np.array([left,top])
            if component not in groups:
                local=[((a-left,b-top),r,m) for (a,b),r,m in discs if components[b,a]==component]
                try:
                    graph=stroke_network(components[top:top+h,left:left+w]==component,local)
                except ValueError as error:
                    if str(error) not in GRAPH_LIMITS:
                        raise
                    groups[component]=None
                else:
                    numbered=defaultdict(list)
                    for _,_,m in local:
                        if m["index"] in graph[2]:
                            numbered[graph[2][m["index"]]].append(m)
                    groups[component]=graph,numbered
            if groups[component] is None:
                holds[label]={"reason":"observation_limit"}
                continue
            peers=[(roster[line["label"]],line) for line in reading["lines"]
                   if line["label"] in roster and line["label"]!=label and line["colour"]==colour and
                   not line.get("projectExitProof") and
                   line.get("originalSha256")==reading["originalSha256"] and
                   roster[line["label"]]["place"]==roster[label]["place"] and len(line["points"])>=2]
            graph,numbered=groups[component]
            proof,issue=graph_project(graph,(centre,radius,mark),numbered,frame,origin,mask,reading.get("printing",()),
                                      selected[label],peers)
            if issue:
                holds[label]=issue
            else:
                found[label]={"recipe":RECIPE,"originalSha256":reading["originalSha256"],"number":label,
                              "numeral":observable_mark(mark),"colour":colour,**selected[label],**proof}
    return found,holds


def staged(proof,line,reading,ref,marks):
    peers=[other for other in reading["lines"] if other["label"]==proof["peerNumber"]]
    witnesses=proof["pairedOriginals"]
    own,tail=proof["ownPoints"],proof["sharedPoints"]
    return (line["recipe"]==proof["recipe"]==RECIPE and proof["number"]==ref["label"] and
            proof["originalSha256"]==reading["originalSha256"] and ref["citation"] in proof["captionCitations"] and
            grade_key(ref["grade"]).casefold()==grade_key(proof["photographedGrade"]["grade"]).casefold() and
            len(marks)==1 and verified_number(marks[0]) and observable_mark(marks[0])==proof["numeral"] and
            own[-1]==tail[0] and line["points"]==own+tail[1:] and len(peers)==1 and
            peers[0]["colour"]==line["colour"] and digest(peers[0]["points"])==proof["peerPathSha256"] and
            {"slot":ref["slot"],"originalSha256":reading["originalSha256"],
             "ownExtentInNumeralRadii":proof["ownExtentInNumeralRadii"]} in witnesses and any(
                v["slot"]!=ref["slot"] and v["originalSha256"]!=reading["originalSha256"] and
                abs(v["ownExtentInNumeralRadii"]-proof["ownExtentInNumeralRadii"])>2 for v in witnesses))


def recover_project_exits(entries,plates,original_rgb):
    observations=defaultdict(list)
    slots={}
    for slot,roster in sorted(published_boulders(entries,plates,supported=bool).items()):
        reading=plates[slot]["reading"]
        if reading.get("panorama") or not reading.get("marks"):
            continue
        marks={m["label"]:m for m in reading["marks"] if verified_number(m)}
        counts=Counter(m["label"] for m in reading["marks"])
        existing={line["label"] for line in reading["lines"]}
        selected={label:row for label,row in roster.items() if label.isdigit() and label not in existing and
                  is_project_marker(row["grade"]) and label in marks and counts[label]==1}
        if not selected:
            continue
        if len(selected)>MAX_PROJECTS:
            found,holds={},dict.fromkeys(selected,{"reason":"observation_limit"})
        else:
            found,holds=observe(original_rgb(slot),reading,selected,roster)
        slots[slot]=(selected,holds,marks)
        for label,proof in found.items():
            earlier=reading.get("locatedGrades",{}).get(label)
            if earlier and grade_key(earlier["grade"]).casefold()!=grade_key(proof["photographedGrade"]["grade"]).casefold():
                holds[label]={"reason":"conflicting_project_printing"}
                continue
            observations[source_scope(proof,label),proof["peerSourceRowId"]].append((slot,proof))
    for views in observations.values():
        paired=[{"slot":slot,"originalSha256":proof["originalSha256"],
                 "ownExtentInNumeralRadii":proof["ownExtentInNumeralRadii"]} for slot,proof in views]
        for slot,proof in views:
            if not any(witness["originalSha256"]!=proof["originalSha256"] and
                       abs(witness["ownExtentInNumeralRadii"]-proof["ownExtentInNumeralRadii"])>2
                       for witness in paired):
                slots[slot][1][proof["number"]]={"reason":"independent_matching_original_unverified"}
                continue
            proof["pairedOriginals"]=paired
            reading=plates[slot]["reading"]
            label=proof["number"]
            reading["lines"].append({"label":label,"colour":proof["colour"],"recipe":RECIPE,
                "originalSha256":proof["originalSha256"],"sourceAnchors":[[proof["numeral"]["x"],proof["numeral"]["y"]]],
                "points":proof["ownPoints"]+proof["sharedPoints"][1:],"projectExitProof":proof})
            if "locatedGrades" not in reading:
                reading["locatedGrades"]=paired_annotations(reading)
            reading["locatedGrades"][label]=proof["photographedGrade"]
    for slot,(roster,holds,marks) in slots.items():
        reading=plates[slot]["reading"]
        observed={p["label"] for p in reading["lines"] if p.get("projectExitProof")}
        issues=[]
        for label,details in sorted(holds.items()):
            original=reading["originalSha256"]
            issues.append({"code":"project_boulder_"+details["reason"],"label":label,"originalSha256":original,
                           "point":[marks[label]["x"],marks[label]["y"]],
                           "projectInterval":{**roster[label],"numeral":observable_mark(marks[label]),
                                              "number":label,"originalSha256":original,**details}})
        for name in ("sourceHolds","held"):
            reading[name]=[h for h in reading.get(name,[]) if not (
                h.get("label") in observed|holds.keys() and h["code"]=="ambiguous_junction") and
                not (h.get("label") in roster and h["code"].startswith("project_boulder_"))]+issues
    return sorted(slots)
