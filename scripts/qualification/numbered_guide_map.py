"""Read georeferenced rock labels from the printed aerial sketch, in its own orientation."""
from functools import lru_cache
import math
from pathlib import Path
import re
import subprocess

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont
from rockingest_engine.pdf_map_ocr import GuideMapOcrTimeout


ROW_OCR_SECONDS = 7
GLYPH_OCR_SECONDS = 5


def optical_text(image, mode, config, *, operation, region, timeout):
    command = ["tesseract","stdin","stdout","--psm",mode,*config]
    try:
        result = subprocess.run(command,input=cv2.imencode(".png",image)[1].tobytes(),
                                capture_output=True,check=True,timeout=timeout)
    except subprocess.TimeoutExpired as error:
        if error.cmd != command:
            raise
        raise GuideMapOcrTimeout(operation,region,mode,error.timeout) from error
    return result.stdout.decode().strip()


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


def read_row(rgb,box,config=(),*,operation="read_map_row"):
    x,y,w,h=box
    crop=rgb[y:y+h,x:x+w]
    if min(x,y)<0 or not crop.size:
        raise ValueError("invalid_guide_map_ocr_region")
    height,width=crop.shape[:2]
    grey=cv2.cvtColor(crop,cv2.COLOR_RGB2GRAY)
    background=cv2.morphologyEx(grey,cv2.MORPH_CLOSE,np.ones((max(3,h//3),max(3,h//3)),np.uint8))
    dark=255-np.clip((background.astype(np.int16)-grey.astype(np.int16))*4,0,255).astype('uint8')
    data=cv2.resize(cv2.copyMakeBorder(dark,4,4,4,4,cv2.BORDER_CONSTANT,value=255),None,fx=3,fy=3,interpolation=cv2.INTER_CUBIC)
    return optical_text(data,"7",config,operation=operation,region=(x,y,width,height),timeout=ROW_OCR_SECONDS)


def read_letter(bits,*,region=None):
    canvas=cv2.copyMakeBorder(255-bits*255,4,4,4,4,cv2.BORDER_CONSTANT,value=255)
    canvas=cv2.resize(canvas,None,fx=5,fy=5,interpolation=cv2.INTER_CUBIC)
    for count,psm in ((1,"10"),(3,"7"),(3,"13")):
        row=np.tile(canvas,(1,count))
        text=optical_text(row,psm,("-c","tessedit_char_whitelist=ABCDEFGHIJKLMNOPQRSTUVWXYZ"),
                          operation="read_rock_glyph",region=region,timeout=GLYPH_OCR_SECONDS).replace(" ","")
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
        read=read_letter(glyph,region=(x-pad+left,y-pad+top,width,height))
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


def controls(rgb,names=None):
    candidates=[]
    rows=mask_lines(rgb)
    for x,y,w,h in rows:
        if 3.3<w/h<12:
            # Expand to catch a degree at the row's edge, clipped by the component filter.
            pad=max(2,h//3)
            if x<pad or x+w+pad>rgb.shape[1]:
                continue
            box=(x-pad,y-1,w+2*pad,h+2)
            reading=read_row(rgb,(x,y,w,h),operation="read_map_coordinate")
            value=degrees(reading)
            if not value:
                reading=read_row(rgb,box,operation="read_map_coordinate")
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
            point=dict(pixel=[x,y],lat=lat,lon=lon[3][0],printed=[reading,lon[4]])
            if names:
                bx,by,bw,bh=min(rows,key=lambda row:abs(row[0]+row[2]/2-x)+abs(row[1]+row[3]/2-y))
                captions=[box for box in rows if abs(box[0]+box[2]/2-x)<bw*.65 and
                          .5*bh<y-(box[1]+box[3]/2)<3.8*bh]
                for width in (.7,1.9,1.35):
                    rw,rh=round(bw*width),round(bh*1.65)
                    captions.append((round(x-rw/2),by-rh,rw,rh))
                joined=lambda text:"".join(c for c in text.casefold() if c.isalnum())
                for box in captions:
                    if box[0]<0 or box[1]<0 or box[0]+box[2]>rgb.shape[1]:
                        continue
                    text=read_row(rgb,box,operation="read_map_anchor_caption")
                    matches=[k for k,v in names.items() if len(joined(v))>=3 and joined(v) in joined(text)]
                    if len(matches)==1:
                        point.update(rock=matches[0],caption=text)
                        break
            result.append(point)
    return result


def scale_and_north(rgb):
    """Read a ticked metric scale and the adjacent compass needle in the original raster."""
    grey=cv2.cvtColor(rgb,cv2.COLOR_RGB2GRAY)
    _,width=grey.shape
    ink=(grey<155).astype(np.uint8)
    spans=cv2.morphologyEx(ink,cv2.MORPH_OPEN,np.ones((1,max(15,round(min(grey.shape)*.035))),np.uint8))
    candidates=[]
    for x,y,n,h,_ in cv2.connectedComponentsWithStats(spans)[2][1:]:
        if not (.035*min(grey.shape)<n<.19*width and h<=3 and n*.3<x<width-n*1.3 and y>n*1.4):
            continue
        ticks=[ink[y-8:y,edge-2:edge+3].max(axis=1).sum() for edge in (x,x+n-2)]
        if min(ticks)<3:
            continue
        size=round(n*.27)
        config=("-c","tessedit_char_whitelist=0123456789mkM")
        zero=read_row(rgb,(x-size//2,y-size,size,size-3),config,operation="read_map_scale")
        scale=re.fullmatch(r"(\d{1,4})\s*(km|m)",read_row(rgb,(x+n-size,y-size,2*size,size-3),config,
                                                          operation="read_map_scale"),re.I)
        if zero!="0" or not scale:
            continue
        left,top=x-round(n*.22),y-round(n*1.4)
        panel=grey[top:y-round(n*.32),left:x+round(n*1.22)]
        circles=cv2.HoughCircles(cv2.GaussianBlur(panel,(3,3),0),cv2.HOUGH_GRADIENT,1,n//2,
                                 param1=75,param2=16,minRadius=round(.22*n),maxRadius=round(.46*n))
        if circles is None or len(circles[0])!=1:
            continue
        cx,cy,radius=map(float,circles[0][0])
        cx+=left;cy+=top
        angles=np.deg2rad(np.arange(360))
        distances=np.linspace(.19*radius,.85*radius,28)
        xs=np.rint(cx+distances*np.cos(angles)[:,None]).astype(int)
        ys=np.rint(cy+distances*np.sin(angles)[:,None]).astype(int)
        darkness=grey[ys,xs].mean(axis=1)
        angle=int(darkness.argmin())
        other=np.abs((np.arange(360)-angle+180)%360-180)>22
        if darkness[other].min()-darkness[angle]<25:
            continue
        metres=int(scale[1])*(1000 if scale[2].lower()=="km" else 1)
        if metres>0:
            candidates.append(dict(barFromTo=[[int(x),int(y)],[int(x+n-1),int(y)]],metres=metres,
                                   compassCentre=[round(float(cx),1),round(float(cy),1)],northAngleDegrees=angle))
    return candidates[0] if len(candidates)==1 else None


def positions(anchors,symbols,expected,legend=None):
    """Use the printed north and scale when a coordinate caption names a mapped rock."""
    if len(anchors)<2:
        return {}
    glyphs={n:[(score,point) for name,score,point in symbols if name==n] for n in expected}
    fixed=[(a,glyphs[a["rock"]][0][1]) for a in anchors if len(glyphs.get(a.get("rock"),[]))==1] if legend else []
    controls=fixed or [(a,a["pixel"]) for a in anchors]
    xs=np.array([complex(point[0],-point[1]) for _,point in controls])
    lat=np.mean([a["lat"] for a in anchors]);lon=np.mean([a["lon"] for a in anchors])
    east=111320*math.cos(math.radians(lat));north=111132
    ys=np.array([complex((a["lon"]-lon)*east,(a["lat"]-lat)*north) for a,_ in controls])
    centre=xs.mean();z=xs-centre
    if fixed:
        angle=math.radians(legend["northAngleDegrees"])
        scale=1j*complex(math.cos(angle),math.sin(angle))*legend["metres"]/math.dist(*legend["barFromTo"])
        # The other printed coordinates provide an independent direction and
        # distance check. Captions can sit a short distance from the named rock.
        for anchor in anchors:
            x,y=anchor["pixel"]
            prediction=(complex(x,-y)-centre)*scale+ys.mean()
            observed=complex((anchor["lon"]-lon)*east,(anchor["lat"]-lat)*north)
            if abs(prediction-observed)>25:
                return {}
    else:
        if abs(z).max()<20:
            return {}
        scale=np.vdot(z,ys-ys.mean())/np.vdot(z,z)
    residual=max(abs((xs-centre)*scale+ys.mean()-ys))
    if abs(scale)<=0 or residual>25:
        return {}
    result={}
    for name in expected:
        matches=glyphs[name]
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
