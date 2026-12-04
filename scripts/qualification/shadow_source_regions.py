"""Match a model's citation against independently measured ink on the exact native sheet."""
from hashlib import sha256
from io import BytesIO
import json


def read_regions(registrations, originals):
    from PIL import Image
    import numpy as np

    by_digest={}
    for path in originals:
        with path.open('rb') as stream:
            digest=sha256(stream.read()).hexdigest()
        by_digest[digest]=path
    found={}
    for path in registrations:
        data=json.loads(path.read_bytes())
        original=data['original']
        if data['schema']!='rockingest.independent-original-text-citations.v1' or original not in by_digest:
            raise ValueError('registered visual citation sheet missing')
        with Image.open(by_digest[original]) as img:
            if list(img.size)!=data['frame']:
                raise ValueError('registered native image has a different frame')
            rgb=np.asarray(img.convert('RGB')).astype(np.int16)
            img.thumbnail((1280,1280),Image.Resampling.LANCZOS)
            with BytesIO() as preview:
                img.convert('RGB').save(preview,format='JPEG',quality=82)
                preview_digest=sha256(preview.getvalue()).hexdigest()
        for reg in data['regions']:
            x,y,r,b=reg['inkBox']
            patch=rgb[y:b,x:r]
            red,green,blue=patch.transpose(2,0,1)
            pigments={'white':(patch.min(axis=2)>190)&(patch.max(axis=2)-patch.min(axis=2)<40),
                      'red':red-np.maximum(green,blue)>35,'cyan':np.minimum(green,blue)-red>35,
                      'yellow':np.minimum(red,green)-blue>35}
            yy,xx=np.nonzero(pigments[reg['pigment']])
            if len(xx)<10:
                raise ValueError('registered text has insufficient printed ink')
            for n in reg['numbers']:
                ident=(original,data['slot'],reg['kind'],n,tuple(reg['referenceBox']))
                if ident in found:
                    raise ValueError('duplicate independent region')
                found[ident]=(data,reg['inkBox'],xx+x,yy+y,preview_digest)
    return found


def box_matches(case,ref,witness,cite,measured):
    original=ref['original'];slot=ref.get('slot');bounds=cite.get('box')
    body=witness['body']
    if (witness['source']!=original or body.get('kind')!='visualRead'
            or body.get('slot')!=slot or body.get('representation')!='source-preview'
            or not isinstance(bounds,list) or len(bounds)!=4 or
            not all(type(v) in (float,int) and 0<=v<=1 for v in bounds)):
        return False
    ident=(original,slot,case['kind'],case['subject'].get('number'),tuple(ref.get('box',())))
    if ident not in measured:
        return False
    rule,ink,xs,ys,preview_digest=measured[ident]
    if witness['sha256'] not in (original,preview_digest):
        return False
    width,height=rule['frame'];x,y,r,b=(bounds[i]*v for i,v in enumerate((width,height,width,height)))
    area=(r-x)*(b-y);dx,dy=ink[2]-ink[0],ink[3]-ink[1]
    if x>=r or y>=b or area>rule['maximumBoxAreaRelativeToTextRow']*dx*dy:
        return False
    # A rectangle covering a nearby row can overlap a few pixels of the target.
    # Require the centre to be on the measured row as well as covering its glyphs.
    pad=rule['pixelRoundingAllowance']
    if not (ink[0]-pad<=(x+r)/2<=ink[2]+pad and ink[1]-pad<=(y+b)/2<=ink[3]+pad):
        return False
    return float(((xs>=x-pad)&(xs<=r+pad)&(ys>=y-pad)&(ys<=b+pad)).mean())>=rule['minimumCitedFractionOfGlyphPixels']
