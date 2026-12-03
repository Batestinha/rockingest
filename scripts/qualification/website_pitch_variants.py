"""Resolve locally numbered pitch photographs whose source explicitly lists alternative pitches."""
import re
from collections import defaultdict

import cv2
import numpy as np
from scipy.sparse.csgraph import dijkstra

from numbered_web_photo import verified_number
from rockingest_engine.web_sector_reading import caption_rows, normalized
from website_pitch_topo import GRADE, ink_graph, pitch_grades, segment_options, simplified
from website_pitch_views import original_frame

RECIPE="printed-variant-pitch-stations-v1"
VARIANT=re.compile(r",\s*vari\w*\s+L\d+\s+(?:e|and)\s+L\d+\s*:\s*",re.I)
OPTION=re.compile(r"\(\s*(?:opção|option)\s+([a-z0-9]+)\s*\)",re.I)


def sequence(text):
    """Retain the source's full option text and the separately stated alternative sequence."""
    main,*alternate=VARIANT.split(text,maxsplit=1)
    if alternate and not pitch_grades(alternate[0]):
        return None
    parts=[s.strip() for s in re.split("[,;]",main)]
    if not 2<=len(parts)<=12:
        return None
    options={}
    for i,part in enumerate(parts):
        if pitch_grades(part+", V"):
            continue
        choices=re.split(r"\s+(?:ou|or)\s+",part,flags=re.I)
        if len(choices)!=2:
            return None
        values=[]
        for choice in choices:
            option=OPTION.search(choice)
            if not option or not pitch_grades(OPTION.sub("",choice)+", V"):
                return None
            values.append(dict(label=option[1],grade=OPTION.sub("",choice).strip()))
        options[i]=values
    return parts,options,alternate


def level_stations(net,start,height):
    """Measure a short traversing pitch, including a dip or rise between its two belays."""
    nodes,starts,centres,xx,yy,zones,graph=net
    x,y,r=nodes[start]
    numbered={n for group in starts.values() for n in group}
    goals=[j for j,(X,Y,R) in enumerate(nodes) if j not in numbered and j!=start
           and max(4*r,.025*height)<abs(X-x)<.25*height and abs(Y-y)<.48*abs(X-x)]
    if not goals:
        return []
    costs,back=dijkstra(graph,indices=centres[start],return_predecessors=True)
    found=[]
    for goal in goals:
        if not np.isfinite(costs[centres[goal]]):
            continue
        at=centres[goal];chain=[]
        while at!=centres[start] and at>=0 and len(chain)<1800:
            chain.append(at);at=back[at]
        if at!=centres[start]:
            continue
        chain.append(at);chain.reverse()
        if set(zones[chain]) - {-1,start,goal}:
            continue
        curve=np.stack([xx[chain],yy[chain]],axis=1);X,Y,R=nodes[goal]
        chord=np.hypot(X-x,Y-y)
        if (np.linalg.norm(np.diff(curve,axis=0),axis=1).sum()>1.65*chord or
                curve[:,1].max()-max(y,Y)>.31*chord or min(y,Y)-curve[:,1].min()>.31*chord):
            continue
        found.append((goal,curve))
    return found


def featured_lines(rgb,reading,rows):
    frame=original_frame(rgb);height,width=frame.shape[:2];size=np.array([width,height])
    result=[]
    for colour in sorted({m["colour"] for m in reading["marks"]}):
        marks=[(round(m["x"]*width),round(m["y"]*height),max(2,round(m["radiusPixels"]*width/rgb.shape[1])),m["label"])
               for m in reading["marks"] if m["colour"]==colour and verified_number(m)]
        if not marks or not (net:=ink_graph(frame,colour,marks)):
            continue
        nodes,starts=net[:2];neighbours={}
        for row in rows:
            number=row["label"]; parsed=sequence(row["grade"])
            if not parsed or number not in starts:
                continue
            grades,options,_=parsed
            foot=max(starts[number],key=lambda j:nodes[j][1])
            paths=[([foot],[])]
            for grade in grades:
                next_paths=[]
                for used,segments in paths:
                    here=used[-1]
                    if here not in neighbours:
                        ordinary=dict(segment_options(net,here,height))
                        ordinary.update(level_stations(net,here,height))
                        neighbours[here]=ordinary
                    for end,line in neighbours[here].items():
                        if end not in used:
                            next_paths.append(([*used,end],[*segments,line]))
                paths=next_paths if len(next_paths)<=96 else []
            # An independently counted pitch must reach a terminal belay. Drop a path that
            # merely inserts the same two horizontal stations in the opposite order.
            paths=[(used,segments) for used,segments in paths if not segment_options(net,used[-1],height)]
            if len(paths)!=1:
                continue
            _,paths_ink=paths[0];segments=[simplified(line,size) for line in paths_ink]
            points=segments[0]+[p for line in segments[1:] for p in line[1:]]
            result.append(dict(label=number,colour=colour,points=points,sourceAnchors=[points[0]],
                           pitchSegments=segments,printedPitchGrades=grades,printedOptions={str(i+1):v for i,v in options.items()},
                           sourceLegend=row["quote"],originalSha256=reading["originalSha256"],recipe=RECIPE))
    return result


def refine_featured(entries,plates,read_rgb):
    selected=defaultdict(list)
    measured=False
    for entry in entries:
        if not entry.get("table") or not entry.get("name"):
            continue
        grade=entry["table"][0]["fields"]["Grade"]
        if not (VARIANT.search(grade) or OPTION.search(grade)):
            continue
        for ref in entry["legends"]:
            if (ref.get("embeddedKey") or ref["label"]==entry["label"] or not ref.get("name") or
                    normalized(ref["name"])!=normalized(entry["name"])):
                continue
            selected[ref["slot"]].append(ref["label"])
    for slot,numbers in selected.items():
        if slot not in plates:
            continue
        reading=plates[slot]["reading"]
        if not reading.get("panorama"):
            continue
        rows=[r for r in caption_rows(reading["caption"]) if r["label"] in numbers]
        found=featured_lines(read_rgb(slot),reading,rows)
        labels={r["label"] for r in found}
        if labels:
            measured=True
            reading["lines"]=[v for v in reading["lines"] if v["label"] not in labels]+found
            reading["sourceHolds"]=[v for v in reading["sourceHolds"] if v.get("label") not in labels
                                    or v["code"]!="unresolved_pitch_sequence"]
    if measured:
        from website_pitch_views import register_pitch_views
        register_pitch_views(entries,plates,read_rgb,source_recipe=RECIPE)
