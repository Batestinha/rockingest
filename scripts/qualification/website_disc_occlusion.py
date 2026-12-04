"""Prove a single painted stroke hidden by a different printed route disc."""
import re
from time import monotonic

import cv2
import numpy as np

from numbered_web_photo import flagged_one, topology_digit
from website_description_sheets import words
from website_panorama import paint_core
from website_plate_evidence import type_read
from website_repeated_pitches import direction, stroke_word_distance
from website_swatch_numbers import bitmap_crops, glyph_atlas, placed_disc, same_disc, shape_read


RECIPE = "foreign-numeral-rim-continuation-v1"
FREE = re.compile(r"\(\s*([3-9][abc][+-]?)\s*([)}])",re.I)


def matching_rims(rgb, swatch, centre, radius):
    """Fit the same pigment on both rims. A close parallel stroke can stay outside the disc."""
    h,w=rgb.shape[:2]
    x,y=centre
    reach=round(2.2*radius)
    if not reach<=x<w-reach or not reach<=y<h-reach:
        return None
    ink=paint_core(rgb[y-reach:y+reach+1,x-reach:x+reach+1],swatch)
    connected=cv2.morphologyEx(ink,cv2.MORPH_CLOSE,np.ones((3,3),np.uint8))
    yy,xx=np.ogrid[-reach:reach+1,-reach:reach+1]
    distance=np.hypot(xx,yy)
    shell=(distance>=.9*radius)&(distance<=2.05*radius)
    _,ids,stats,_=cv2.connectedComponentsWithStats(np.uint8((connected!=0)&shell))
    exits=[]
    for index,area in enumerate(stats[1:,4],1):
        region=(ids==index)&(ink!=0)
        if area<.75*radius or region.sum()<.65*radius:
            continue
        rr=distance[region]
        if rr.min()>1.20*radius or rr.max()<1.74*radius:
            continue
        selected=np.column_stack(np.where(region)[::-1])-reach
        near=selected[rr<=rr.min()+max(2,.16*radius)].mean(axis=0)
        far=selected[rr>=rr.max()-max(2,.18*radius)].mean(axis=0)
        axis=direction(near,far)
        dx,dy=(selected-near).T
        offsets=np.abs(axis[0]*dy-axis[1]*dx)
        if (np.linalg.norm(far-near)<.56*radius or np.quantile(offsets,.9)>.19*radius or
                np.dot(axis,direction(np.zeros(2),near))<.75):
            return None
        exits.append((near,far,axis))
    if len(exits)!=2:
        return None
    upper,lower=sorted(exits,key=lambda item:item[0][1])
    chord=direction(upper[0],lower[0])
    if (chord[1]<.84 or np.dot(-chord,upper[2])<.90 or np.dot(chord,lower[2])<.90 or
            abs(chord[0]*upper[0][1]-chord[1]*upper[0][0])>.56*radius):
        return None
    position=np.array(centre)
    return [{"rim":(p+position).round(2).tolist(),"outward":(q+position).round(2).tolist()} for p,q,_ in (lower,upper)]


def measured_digits(parts):
    """Read segmented glyphs without the photograph's atlas or an expected label."""
    measurements=[]
    for part in parts:
        if flagged_one(part):
            measurements.append({"digit":"1","method":"flagged_stem"})
        elif match:=topology_digit(part):
            digit,score=match
            measurements.append({"digit":digit,"method":"contour_and_counters","score":score})
        else:
            return None
    return "".join(item["digit"] for item in measurements),measurements


def confirm_foreign_label(rgb, centre, radius, atlas, label, deadline, *, hold=None):
    readings=[]
    measured=[]
    votes=[]
    for threshold,ink,parts in bitmap_crops(rgb,*centre,radius):
        shape=shape_read(parts,atlas)
        if not shape or shape[1]<.78:
            continue
        independent=measured_digits(parts)
        specimen=shape_read(parts,atlas,use_topology=False)
        if independent:
            number,glyphs=independent
            votes.append(number)
            if specimen and specimen[0]==number:
                measured.append({"threshold":threshold,"label":number,"atlasScore":specimen[1],"glyphs":glyphs})
        ys,xs=np.where(ink)
        crop=ink[ys.min():ys.max()+1,xs.min():xs.max()+1]
        tile=cv2.resize((1-crop)*255,None,fx=2,fy=2,interpolation=cv2.INTER_NEAREST)
        tile=cv2.copyMakeBorder(tile,12,12,12,12,cv2.BORDER_CONSTANT,value=255)
        found=words(tile,7,"eng",timeout=min(2,max(0,deadline-monotonic())))
        if len(found)==1:
            found=found[0]
            readings.append({"threshold":threshold,"glyph":shape[0],"score":shape[1],
                             "ocr":found["text"][:24],"confidence":found["confidence"]})
    conflict=(any(item["label"]!=label for item in measured) or
              any((item["glyph"]!=label and item["score"]>=.82) or
                  (item["ocr"].isdigit() and item["ocr"]!=label and item["confidence"]>=80) for item in readings))
    exact=max((item["confidence"] for item in readings if item["ocr"]==label),default=0)
    if not conflict and sum(item["glyph"]==label for item in readings)>=2 and exact>=75:
        return readings
    if not conflict and set(votes)=={label} and len(measured)>=3 and exact>=60:
        # A weaker OCR read can corroborate an independently measured number.
        # Characters from competing OCR words are never recast as digits.
        return [*readings,{"method":"constrained_native_digits","label":label,"measurements":measured}]
    if hold is not None:
        reason="insufficient_independent_numeric_measurements"
        if conflict:
            reason="conflicting_numeric_reading"
        elif not readings and not votes:
            reason="no_eligible_glyph_measurement"
        elif exact<60:
            reason="no_exact_literal_reading"
        elif len(set(votes))>1:
            reason="inconsistent_numeric_measurements"
        hold.update(reason=reason,opticalObservations=readings,numericMeasurements=measured)
    return None


def occluding_discs(rgb, reduced, origin, scale, radius, colour, pigments, marks, family, *, optical_holds=None):
    """Only a measured disc with the independently cited companion number can cover the gap."""
    candidates=[]
    deadline=monotonic()+8
    rr=radius*scale.mean()
    kernel=cv2.getStructuringElement(cv2.MORPH_ELLIPSE,(2*max(2,round(.78*rr))+1,)*2)
    for name,swatch in sorted(pigments.items()):
        if name==colour:
            continue
        solid=cv2.morphologyEx(paint_core(reduced,swatch),cv2.MORPH_CLOSE,kernel)
        d=cv2.distanceTransform(solid,cv2.DIST_L2,5)
        peaks=(d==cv2.dilate(d,np.ones((7,7),np.uint8)))&(.57*rr<=d)&(d<=1.26*rr)
        _,_,_,centres=cv2.connectedComponentsWithStats(np.uint8(peaks))
        if len(centres)>96:
            return []
        for point in centres[1:]:
            x,y=np.rint(point/scale+origin).astype(int)
            if not (disc:=placed_disc(rgb,swatch,x,y,round(radius))):
                continue
            x,y,r,inner,outer,exits=disc
            if len(exits)<2 or not (rim:=matching_rims(rgb,pigments[colour],[x,y],r)):
                continue
            item={"recipe":RECIPE,"centre":[x,y],"radiusPixels":r,"pigment":name,"swatch":swatch,
                  "rimAgreement":inner,"outerPaintFraction":outer,"strokeRims":rim}
            if not any(same_disc(item,old) for old in candidates):
                candidates.append(item)
                if len(candidates)>8:
                    return []
    if not candidates:
        return []
    height,width=rgb.shape[:2]
    # A specimen must come from a different printed disc, even when the ordinary
    # numeral reader has already reported this circle in some runtime.
    atlas=glyph_atlas(rgb,[mark for mark in marks if not any(
        np.hypot(mark["x"]*width-x,mark["y"]*height-y)<=max(candidate["radiusPixels"],mark["radiusPixels"])
        for candidate in candidates for x,y in (candidate["centre"],))])
    confirmed=[]
    for mark in candidates:
        hold={}
        readings=confirm_foreign_label(rgb,mark["centre"],mark["radiusPixels"],atlas,family["label"],deadline,hold=hold)
        if readings:
            confirmed.append({**mark,"label":family["label"],"opticalObservations":readings})
        elif optical_holds is not None:
            optical_holds.append({**mark,**hold,"expectedLabel":family["label"]})
    return confirmed


def photographed_free_grade(rgb, path, printing, radius, aid):
    """Read the parenthetical free grade next to its authored aid heading and painted span."""
    h,w=rgb.shape[:2]
    frame=np.array([w,h,w,h])
    # "printing" uses local analysis frame boxes. Raw words supply native crop coordinates.
    matches=[]
    deadline=monotonic()+8
    for heading,heading_box in printing:
        if not heading.get("recognized") or heading["text"].upper()!=aid or stroke_word_distance(path,heading_box,radius) is None:
            continue
        (ax,ay),(aX,aY)=np.asarray(heading["box"]).reshape(2,2)*[w,h]
        native_height=aY-ay
        for word,box in printing:
            if word is heading or np.linalg.norm(box.mean(axis=0)-heading_box.mean(axis=0))>3.1*radius:
                continue
            (x,y),(X,Y)=np.asarray(word["box"]).reshape(2,2)*[w,h]
            if not .2*native_height<y-aY<1.6*native_height or abs((x+X-ax-aX)/2)>native_height:
                continue
            if stroke_word_distance(path,box,radius) is None:
                continue
            left=max(0,round(min(ax,x)-.41*native_height))
            right=min(w,round(max(aX,X)+.39*native_height))
            top=max(0,round(y-.17*native_height))
            bottom=min(h,round(Y+.15*native_height))
            tile=rgb[top:bottom,left:right]
            if not tile.size or tile.shape[0]>2.0*native_height or max(tile.shape[:2])>280:
                continue
            raw=[type_read(tile,level,native_height,timeout=min(2,max(0,deadline-monotonic())))
                 for level in (206,216,224,233)]
            reads=[item for item in raw if item and FREE.fullmatch(item[0])]
            if (len(reads)<2 or not any(text.endswith(")") for text,_ in reads) or
                    len({FREE.fullmatch(text)[1].casefold() for text,_ in reads})!=1):
                continue
            if np.ptp([xy for _,xy in reads],axis=0).max()>.22*native_height:
                continue
            left_box,top_box,right_box,bottom_box=np.r_[np.min([xy[:2] for _,xy in reads],axis=0),
                                                        np.max([xy[2:] for _,xy in reads],axis=0)]
            measured=(np.array([left_box,top_box,right_box,bottom_box])+[left,top,left,top])/frame
            grade=FREE.fullmatch(reads[0][0])[1].casefold()
            matches.append({"grade":grade,"box":measured.tolist(),"printedGroup":f"{heading['text']} ({grade})",
                            "aidHeading":{"text":heading["text"],"box":heading["box"]},
                            "opticalReadings":[text for text,_ in reads]})
    return matches[0] if len(matches)==1 else None
