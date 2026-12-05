"""Prove local attached ink on a repeated captioned number, not a route trace."""
from collections import defaultdict
from hashlib import sha256
import io
import math

import cv2
import numpy as np
from PIL import Image

from numbered_web_photo import colour_mask, verified_number

RECIPE='repeated-caption-number-attached-ink-v1'
MAX_MARKS=200


def attached_ink(image, mark):
    """One native chromatic component must touch a filled numeral and leave it.

    No morphology, bridging, interpolation, colour-only route identity, ordered
    line or extrapolation. The result is a local membership observation.
    """
    w,h=image.size
    r=mark.get('radiusPixels',0)
    if not (isinstance(r,(int,float)) and 8<=r<=63 and
            all(isinstance(mark.get(k),(int,float)) and 0<mark[k]<1 for k in ('x','y'))):
        return None
    x,y=round(mark['x']*w),round(mark['y']*h)
    pad=math.ceil(3*r)
    if min(x,y,w-1-x,h-1-y)<pad:
        return None
    bounds=[x-pad,y-pad,x+pad+1,y+pad+1]
    tile=image.crop(bounds).convert('RGB')
    rgb=np.asarray(tile)
    hsv=cv2.cvtColor(rgb,cv2.COLOR_RGB2HSV)
    yy,xx=np.ogrid[-pad:pad+1,-pad:pad+1]
    distance=np.hypot(xx,yy)/r
    mask=colour_mask(hsv,mark['colour'])!=0
    _,ids,_,_=cv2.connectedComponentsWithStats(mask.astype(np.uint8),connectivity=8)
    disc=distance<.92
    candidates=[]
    for component in np.unique(ids[disc&mask&(distance>.5)]):
        connected=ids==component
        outside=connected&(distance>1.22)&(distance<2.40)
        reach=float(distance[connected].max())
        occupancy=float((connected&disc).sum()/disc.sum())
        count=int(outside.sum())
        if occupancy>=.61 and reach>=2.25 and 2*r<=count<.90*r*r:
            candidates.append((round(reach,3),count,round(occupancy,3)))
    if len(candidates)!=1:
        return None
    reach,count,occupancy=candidates[0]
    with io.BytesIO() as sink:
        tile.save(sink,'PNG')
        data=sink.getvalue()
    return {'sourcePixelBox':bounds,'pixels':list(tile.size),'sha256':sha256(data).hexdigest(),
            'reachRadii':reach,'annularInkPixels':count,'discFraction':occupancy},data


def observations(image,reading,save_crop):
    """Only checked repeated numeric marks in an actual numbered panorama."""
    from website_cross_view_wall import foreign_wall_mark
    if not reading.get('panorama') or not reading.get('originalSha256') or list(image.size)!=reading.get('pixels'):
        return {}
    marks=reading.get('marks',())
    if len(marks)>MAX_MARKS:
        return {}
    pending={i.get('label') for i in reading.get('held',()) if i.get('code')=='disconnected_numbered_markers'}
    completed={v['label'] for v in reading.get('lines',())}
    groups=defaultdict(list)
    for mark in marks:
        if mark.get('label') in pending-completed and verified_number(mark) and not foreign_wall_mark(reading,mark):
            groups[mark['label']].append(mark)
    result={}
    for label,items in groups.items():
        if not 2<=len(items)<=12 or len({m['colour'] for m in items})!=1:
            continue
        proofs=[]
        for mark in items:
            found=attached_ink(image,mark)
            if found:
                measurement,data=found
                if save_crop(data)!=measurement['sha256']:
                    raise ValueError('Repeated numeral crop digest differs')
                proofs.append({'marker':mark,'crop':{**measurement,'sourceOriginalSha256':reading['originalSha256']}})
        if proofs:
            result[label]={'recipe':RECIPE,'originalSha256':reading['originalSha256'],'number':label,
                           'framePixels':reading['pixels'],'verifiedMarkers':items,'attachments':proofs}
    return result
