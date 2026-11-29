"""Read georeferenced rock labels from the printed aerial sketch, in its own orientation."""
from functools import lru_cache
import math
from pathlib import Path
import re
import subprocess

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont


def mask_lines(rgb):
    grey=cv2.cvtColor(rgb,cv2.COLOR_RGB2GRAY)
    spread=np.ptp(rgb.astype(np.int16),axis=2)
    # The satellite base is deliberately washed out. Dark, near-neutral print
    # also includes the cartographer's outlines, so require real OCR of each row.
    ink=((grey<176)&(spread<20)).astype(np.uint8)*255
    height,width=ink.shape
    components=cv2.connectedComponentsWithStats(ink)[2][1:]
    spans=np.zeros_like(ink)
    for x,y,w,h,area in components:
        if 4<=h<=height*.035 and w<width*.07 and area>=4 and w<4*h:
            spans[y:y+h,x:x+w]=255
    joined=cv2.dilate(spans,np.ones((1,max(6,round(width*.007))),np.uint8))
    boxes=cv2.connectedComponentsWithStats(joined)[2][1:]
    boxes=[(int(x),int(y),int(w),int(h)) for x,y,w,h,_ in boxes if width*.015<=w<=width*.45 and 7<=h<=height*.042]
    rows=[]
    for x,y,w,h in sorted(boxes):
        last=next((i for i,(lx,ly,lw,lh) in enumerate(rows) if 0<=x-lx-lw<max(h,lh)*1.8
                   and abs(y+h-ly-lh)<.30*max(h,lh)),None)
        if last is None:
            rows.append((x,y,w,h))
        else:
            lx,ly,lw,lh=rows[last]
            rows[last]=(lx,min(ly,y),x+w-lx,max(y+h,ly+lh)-min(y,ly))
    return [row for row in rows if row[2]>=width*.055]


def read_row(rgb,box,config=()):
    x,y,w,h=box
    grey=cv2.cvtColor(rgb[y:y+h,x:x+w],cv2.COLOR_RGB2GRAY)
    background=cv2.morphologyEx(grey,cv2.MORPH_CLOSE,np.ones((max(3,h//3),max(3,h//3)),np.uint8))
    dark=255-np.clip((background.astype(np.int16)-grey.astype(np.int16))*4,0,255).astype('uint8')
    data=cv2.resize(cv2.copyMakeBorder(dark,4,4,4,4,cv2.BORDER_CONSTANT,value=255),None,fx=3,fy=3,interpolation=cv2.INTER_CUBIC)
    result=subprocess.run(["tesseract","stdin","stdout","--psm","7",*config],input=cv2.imencode(".png",data)[1].tobytes(),
                          capture_output=True,check=True,timeout=7)
    return result.stdout.decode().strip()


def read_letter(bits):
    canvas=cv2.copyMakeBorder(255-bits*255,4,4,4,4,cv2.BORDER_CONSTANT,value=255)
    canvas=cv2.resize(canvas,None,fx=5,fy=5,interpolation=cv2.INTER_CUBIC)
    for count,psm in ((1,"10"),(3,"7"),(3,"13")):
        row=np.tile(canvas,(1,count))
        result=subprocess.run(["tesseract","stdin","stdout","--psm",psm,"-c",
                               "tessedit_char_whitelist=ABCDEFGHIJKLMNOPQRSTUVWXYZ"],
                              input=cv2.imencode(".png",row)[1].tobytes(),capture_output=True,timeout=5,check=True)
        text=result.stdout.decode().strip().replace(" ","")
        if len(text)==count and len(set(text))==1:
            return text[0]
    return None


def map_letter(grey, x, y, w, h, bits):
    # JPEG compression moves the apparent boundary of an eleven-pixel letter.
    # Re-segment the same glyph across thresholds and retain recognitions that
    # agree with a typeface or a distinctive stem. The neighbouring dot and
    # shaded-polygon checks establish that this is a rock label.
    pad=max(2,h//4)
    image=grey[y-pad:y+h+pad,x-pad:x+w+pad]
    old=np.zeros_like(image,bool)
    old[pad:pad+h,pad:pad+w]=bits.astype(bool)
    matches={}
    observations=[]
    for threshold in (85,65,110,140):
        _,cc,stats,_=cv2.connectedComponentsWithStats((image<threshold).astype(np.uint8))
        same=cc[old]
        if not (same>0).any():
            continue
        index=int(np.bincount(same[same>0]).argmax())
        left,top,width,height,_=stats[index]
        glyph=(cc[top:top+height,left:left+width]==index).astype(np.uint8)
        predicted,score,gap=classify(glyph)
        read=read_letter(glyph)
        observations.append(read)
        if predicted==read and score>=.52 and gap>=.006:
            matches[read]=max(score,matches.get(read,0))
        # A sans-serif capital I is a single straight stem. OCR commonly drops
        # it as punctuation. A J has one right-hand stem and a left-facing hook.
        upper=glyph[:max(1,height//2)]
        lower=glyph[height//2:]
        if width <= height*.27 and glyph.mean()>.85 and predicted=="I" and gap>.25:
            matches["I"]=score
        if (read=="J" and width>height*.4 and upper[:,:max(1,width//3)].mean()<.08
                and lower[:,:max(1,width//3)].mean()>.16 and upper[:,width//2:].mean()>.28):
            matches["J"]=max(.60,matches.get("J",0))
        if len(matches)==1 and (read in matches and score>.75 and gap>.08 or observations.count(read)>=2 and read in matches):
            break
    if len(matches)!=1:
        return None
    return next(iter(matches.items()))


def symbols(rgb):
    grey=cv2.cvtColor(rgb,cv2.COLOR_RGB2GRAY)
    dark=(grey<85).astype(np.uint8)*255
    _,cc,stats,_=cv2.connectedComponentsWithStats(dark)
    small=stats[1:]
    small=small[(small[:,2]>=2)&(small[:,3]>=2)]
    candidates=[]
    for i,(x,y,w,h,area) in enumerate(stats[1:],1):
        if not .008*grey.shape[0] <= h <= .025*grey.shape[0] or not .12*h<=w<=1.5*h:
            continue
        if not .10*w*h<=area or x<6 or y<6:
            continue
        margin=max(3,round(h*.50))
        sample=rgb[y-margin:y+h+margin,x-margin:x+w+margin]
        med=np.median(sample.reshape(-1,3),axis=0)
        # A rock is a numbered polygon with a uniform grey fill behind the
        # bold black letter. Ordinary map text sits on the aerial background.
        flat=np.max(np.abs(sample.astype(float)-med),axis=2)<8
        # Rock labels sit inside a shaded polygon with black route dots and
        # smaller printed numbers around it. Road names can use the same font.
        near=small[(abs(small[:,0]-x)<4.2*h)&(abs(small[:,1]-y)<4.2*h)]
        dots=near[(near[:,2]>=.18*h)&(near[:,2]<=.58*h)&(near[:,3]>=.18*h)&(near[:,3]<=.58*h)
                  &(abs(near[:,2]-near[:,3])<=1)&(near[:,4]>=.54*near[:,2]*near[:,3])]
        # On small drawn rocks the letter and its route dots take up most of
        # the polygon. Require multiple dots when little of the fill remains.
        if (not len(dots) or not 177<med.min()<=med.max()<212 or np.ptp(med)>12
                or flat.mean()<(.13 if len(dots)>=3 else .23)):
            continue
        bits=(cc[y:y+h,x:x+w]==i).astype(np.uint8)
        found=map_letter(grey,x,y,w,h,bits)
        if not found:
            continue
        letter,score=found
        # A cartographic prime is a short ink stroke at the glyph's upper right.
        primes=[True for j,(lx,ly,lw,lh,la) in enumerate(stats[1:],1) if i!=j and
                x+w-1<=lx<=x+w+h*.35 and abs(ly-y)<.21*h and .15*h<=lh<=.50*h and lw<=.32*h]
        candidates.append((letter+("'" if primes else ""),round(score,2),(x+w/2,y+h/2)))
    # A numbered rock field is a group of glyphs. Isolated lettering on the
    # road or scale bar can share the font and must not become a rock position.
    neighbourhood=.16*max(rgb.shape[:2])
    return [c for c in candidates if sum(0<math.dist(c[2],v[2])<neighbourhood for v in candidates)>=2]


def shape(bits):
    return cv2.resize(bits.astype(np.float32),(26,36),interpolation=cv2.INTER_AREA)


@lru_cache(maxsize=1)
def alphabet():
    root=Path("/usr/share/fonts/truetype")
    fonts=[f for f in root.glob("*/*.ttf") if f.stem in
           {"DejaVuSans","DejaVuSans-Bold","LiberationSans-Regular","LiberationSans-Bold","Lato-Bold","DejaVuSansCondensed-Bold"}]
    result=[]
    for file in fonts:
        for size in (15,17,21,23,32,64):
            font=ImageFont.truetype(str(file),size)
            for ch in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
                im=Image.new("L",(96,96))
                ImageDraw.Draw(im).text((5,0),ch,font=font,fill=255)
                for threshold in (80,145):
                    binary=im.point(lambda p: 255 if p>threshold else 0)
                    g=np.asarray(binary.crop(binary.getbbox()))>0
                    result.append((ch,shape(g.astype(np.uint8)),g.shape[1]/g.shape[0]))
    return result


def classify(bitmap):
    pic=shape(bitmap)
    ratio=bitmap.shape[1]/bitmap.shape[0]
    scores={}
    for ch,glyph,aspect in alphabet():
        s=(np.minimum(pic,glyph).sum()/np.maximum(pic,glyph).sum() -
           .35*abs(np.log(ratio/aspect)))
        scores[ch]=max(scores.get(ch,-2),float(s))
    ordered=sorted(scores,key=scores.get,reverse=True)
    return ordered[0],scores[ordered[0]],scores[ordered[0]]-scores[ordered[1]]


def degrees(text):
    # OCR occasionally renders the minutes tick as a second degree sign.
    text=re.sub(r"\s+","",text).replace("’","'").replace("″",'"').replace("”",'"')
    match=re.fullmatch(r"(\d{1,3})[°º](\d{1,2})['°‘](\d{1,2}[.,]\d)[\"']{0,2}([NEWS])",text)
    if not match:
        return None
    d,m,s,h=match.groups();d,m,s=int(d),int(m),float(s.replace(",","."))
    if m>=60 or s>=60 or d>(90 if h in "NS" else 180):
        return None
    return (d+m/60+s/3600)*(-1 if h in "SW" else 1),h


def controls(rgb):
    candidates=[]
    for x,y,w,h in mask_lines(rgb):
        if 3.3<w/h<12:
            # Expand to catch a degree at the row's edge, clipped by the component filter.
            pad=max(2,h//3)
            if x<pad or x+w+pad>rgb.shape[1]:
                continue
            box=(x-pad,y-1,w+2*pad,h+2)
            reading=read_row(rgb,(x,y,w,h))
            value=degrees(reading)
            if not value:
                reading=read_row(rgb,box)
                value=degrees(reading)
            if value:
                candidates.append((x+w/2,y+h/2,h,value,reading))
    result=[]
    for x,y,h,(lat,hem),reading in candidates:
        if hem not in "NS":
            continue
        adjacent=[c for c in candidates if c[3][1] in "EW" and abs(c[0]-x)<h*1.5 and h*.6<c[1]-y<h*2.5]
        if len(adjacent)==1:
            lon=adjacent[0]
            result.append(dict(pixel=[x,y],lat=lat,lon=lon[3][0],printed=[reading,lon[4]]))
    return result


def positions(anchors,symbols,expected):
    """Similarity fit in a local tangent plane. An offset caption is an approximate control."""
    if len(anchors)<2:
        return {}
    xs=np.array([complex(*[a["pixel"][0],-a["pixel"][1]]) for a in anchors])
    lat=np.mean([a["lat"] for a in anchors]);lon=np.mean([a["lon"] for a in anchors])
    east=111320*math.cos(math.radians(lat));north=111132
    ys=np.array([complex((a["lon"]-lon)*east,(a["lat"]-lat)*north) for a in anchors])
    centre=xs.mean();z=xs-centre
    if abs(z).max()<20:
        return {}
    scale=np.vdot(z,ys-ys.mean())/np.vdot(z,z)
    residual=max(abs((xs-centre)*scale+ys.mean()-ys))
    if abs(scale)<=0 or residual>25:
        return {}
    result={}
    for name in expected:
        matches=[(score,pt) for n,score,pt in symbols if n==name]
        if len(matches)!=1:
            continue
        confidence,(x,y)=matches[0]
        location=(complex(x,-y)-centre)*scale+ys.mean()
        # The printed coordinates label a group, rather than a surveyed point on
        # a rock. Carry the fitting residual and extrapolation error explicitly.
        uncertainty=math.ceil(18+residual+abs(complex(x,-y)-centre)*abs(scale)*.15)
        result[name]=dict(latitude=round(float(lat+location.imag/north),7),longitude=round(float(lon+location.real/east),7),
                          uncertainty=uncertainty,pixel=[x,y],letterScore=confidence)
    return result
