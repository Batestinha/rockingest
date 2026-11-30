"""Identify repeated secondary paint symbols from specimens on the same source photo."""
import cv2
import numpy as np

from numbered_web_photo import HUES, colour_mask, verified_number


def specimen_shapes(rgb, reading, maximum_width=2400):
    """Return normalized symbol boxes with a measured shape, pigment and route-paint neighbour."""
    oh,ow=rgb.shape[:2]
    ratio=min(1.,maximum_width/ow)
    w,h=round(ow*ratio),round(oh*ratio)
    small=cv2.resize(rgb,(w,h),interpolation=cv2.INTER_AREA) if ratio<1 else rgb
    hsv=cv2.cvtColor(small,cv2.COLOR_RGB2HSV)
    marks=reading["marks"]
    primary={m["colour"] for m in marks if verified_number(m)}
    rr=[m["radiusPixels"]*w/reading["pixels"][0] for m in marks if verified_number(m)]
    if not primary or not rr:
        return []
    radius=float(np.median(rr))
    nearby=np.zeros((h,w),np.uint8)
    for c in primary:
        nearby |= colour_mask(hsv,c)
    reach=max(3,round(3*radius))
    nearby=cv2.dilate(nearby,cv2.getStructuringElement(cv2.MORPH_ELLIPSE,(2*reach+1,2*reach+1)))
    result=[]
    tips=np.asarray([line["points"][-1] for line in reading["lines"]])*[w,h]
    for colour in sorted(set(HUES)-primary):
        seeds=[m for m in marks if m["colour"]==colour and m.get("label") is None]
        strong=colour_mask(hsv,colour)!=0
        swatches=[]
        for m in seeds:
            x,y=round(m["x"]*w),round(m["y"]*h)
            d=max(2,round(.65*m["radiusPixels"]*w/reading["pixels"][0]))
            tile=np.s_[max(0,y-d):min(h,y+d+1),max(0,x-d):min(w,x+d+1)]
            pixels=small[tile][strong[tile]]
            if len(pixels)>=d:
                swatches.append(np.median(pixels,axis=0))
        if len(swatches)>=2:
            swatch=np.median(swatches,axis=0).round().astype(int)
        else:
            # A small repeated sign need not look like a numeral disc. Sample
            # only at the ends of measured strokes; independent, separated
            # tops must then exhibit the same compact shape.
            zones=np.zeros((h,w),np.uint8)
            for tip in tips:
                cv2.circle(zones,tuple(np.rint(tip).astype(int)),round(2*radius),1,-1)
            pixels=small[(zones!=0)&strong&(hsv[:,:,1]>190)]
            if len(pixels)<max(18,.12*radius**2):
                continue
            bins=(pixels//24).astype(int)
            keys,cnt=np.unique(bins,axis=0,return_counts=True)
            most=keys[np.argmax(cnt)]
            swatch=np.median(pixels[(bins==most).all(1)],axis=0).round().astype(int)
        core=(strong&(np.abs(small.astype(np.int16)-swatch).max(axis=2)<47)).astype(np.uint8)
        _,ids,stats,_=cv2.connectedComponentsWithStats(core)
        shapes={}
        for i,(x,y,bw,bh,area) in enumerate(stats[1:],1):
            if not (.35*radius<=min(bw,bh)<=max(bw,bh)<=1.75*radius and
                    .66<=bw/bh<=1.5 and .18<=area/(bw*bh)<=.70 and nearby[y+bh//2,x+bw//2]):
                continue
            component=(ids[y:y+bh,x:x+bw]==i).astype(np.uint8)
            contours,_=cv2.findContours(component,cv2.RETR_EXTERNAL,cv2.CHAIN_APPROX_SIMPLE)
            if len(contours)!=1:
                continue
            hull=cv2.contourArea(cv2.convexHull(contours[0]))
            if not hull or not .25<=cv2.contourArea(contours[0])/hull<=.85:
                continue
            tile=cv2.resize(component*255,(24,24),interpolation=cv2.INTER_AREA)>100
            shapes[i]=(tile,x,y,bw,bh)
        specimen_ids={int(ids[round(m["y"]*h),round(m["x"]*w)]) for m in seeds}&shapes.keys()
        by_tip=[]
        if len(specimen_ids)<2:
            for tip in tips:
                nearby_ids={i for i,(_,x,y,bw,bh) in shapes.items()
                            if np.linalg.norm(tip-[x+bw/2,y+bh/2])<1.65*radius}
                if len(nearby_ids)==2:
                    by_tip.append(nearby_ids)
            if len(by_tip)<2 or not any(a.isdisjoint(b) for a in by_tip for b in by_tip):
                continue
            specimen_ids=set.union(*by_tip)
        for i,(mask,x,y,bw,bh) in shapes.items():
            matches=[]
            for key in specimen_ids:
                ref,_,_,rw,rh=shapes[key]
                if not (.75<=bw/rw<=1.3 and .75<=bh/rh<=1.3):
                    continue
                # JPEG phase and subpixel red edges can displace a thin arm
                # by a single cell in the normalized silhouette.
                padded=np.pad(ref,1)
                overlap=max(np.count_nonzero(mask & padded[dy:dy+24,dx:dx+24])
                            for dy in range(3) for dx in range(3))
                if overlap/max(1,np.count_nonzero(mask)+np.count_nonzero(ref)-overlap)>=.64:
                    matches.append(key)
            independent=not by_tip or any(a.isdisjoint(b) and a.intersection(matches) and b.intersection(matches)
                                          for a in by_tip for b in by_tip)
            if len(matches)>=2 and independent:
                result.append({"colour":colour,"rgb":swatch.tolist(),"box":[x/w,y/h,(x+bw)/w,(y+bh)/h],
                               "sourceSpecimens":len(matches),"originalSha256":reading["originalSha256"]})
    return result
