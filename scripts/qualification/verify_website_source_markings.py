"""Compare an independently frozen source stroke, printed grade and untouched rock."""
from math import ceil
import cv2
import numpy as np

from check_sector_markings import sample


MIN_GRADE_PIXELS = 8
MIN_STROKE_PIXELS = 20
ROCK_PATCH_RADIUS = 3
NATIVE_GRADE_POLICY = 'native-source-grade-and-verified-renderer-v1'


def marking_controls(controls, frame):
    """Validate a measured paint colour, grade box and distinct rock patches."""
    colour = np.asarray(controls.get('sourceInkLab'),dtype=float)
    grade = np.asarray(controls.get('gradeBox'),dtype=float)
    rock = np.asarray(controls.get('naturalControls'),dtype=float)
    width,height = frame
    if colour.shape!=(3,) or not np.isfinite(colour).all() or (colour<0).any() or (colour>255).any():
        raise ValueError('Frozen source marking controls require a measured Lab stroke colour')
    if grade.shape!=(4,) or not np.isfinite(grade).all():
        raise ValueError('Frozen source marking controls require a printed grade box')
    x,y,X,Y = np.rint(grade).astype(int)
    pad = max(3,round((Y-y)*.5))
    if not (4<=X-x<=120 and 4<=Y-y<=90 and pad<=x<X<=width-pad and pad<=y<Y<=height-pad):
        raise ValueError('Frozen printed grade and its comparison margin must fit the photograph')
    if (rock.ndim!=2 or rock.shape[1]!=2 or not 3<=len(rock)<=12 or not np.isfinite(rock).all()):
        raise ValueError('Frozen source marking controls require at least three untouched rock samples')
    rocks = np.rint(rock).astype(int)
    radius = ROCK_PATCH_RADIUS
    if (rocks<radius).any() or (rocks>=np.asarray(frame)-radius).any() or any(
        np.linalg.norm(point-other)<2*radius+1 for index,point in enumerate(rocks) for other in rocks[:index]
    ):
        raise ValueError('Frozen rock samples must be distinct and inside the photograph')
    return colour,(x,y,X,Y,pad),rocks


def ink_near_colour(image, colour):
    lab = cv2.cvtColor(image,cv2.COLOR_RGB2LAB).astype(np.int16)
    return np.linalg.norm(lab-colour,axis=2)<=30


def grade_detail(image, box):
    x,y,X,Y,pad = box
    patch = image[y-pad:Y+pad,x-pad:X+pad]
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE,(2*pad+1,2*pad+1))
    contrast = cv2.morphologyEx(patch.min(axis=2),cv2.MORPH_TOPHAT,kernel)
    return patch[pad:-pad,pad:-pad],contrast[pad:-pad,pad:-pad]


def native_grade_region(image, grade, reference_frame):
    # Project the frozen rectangle to this immutable frame before rounding.
    # Measure only the small grade region. The path and rock controls still
    # use the independently frozen comparison frame.
    box = np.asarray(grade)*np.tile(image.size,2)/np.tile(reference_frame,2)
    x,y,X,Y = np.r_[np.floor(box[:2]),np.ceil(box[2:])].astype(int)
    pad = max(3,round((Y-y)*.5))
    if (not (pad<=x<X<=image.width-pad and pad<=y<Y<=image.height-pad) or
            (X-x+2*pad)*(Y-y+2*pad)>2_000_000):
        raise ValueError('Frozen grade region cannot be isolated at native resolution')
    return np.array(image.crop((x-pad,y-pad,X+pad,Y+pad))),pad


def grade_signal(patch, pad):
    h,w = patch.shape[:2]
    pixels,detail = grade_detail(patch,(pad,pad,w-pad,h-pad,pad))
    glyph = (pixels.min(axis=2)>=197)&(np.ptp(pixels,axis=2)<35)&(detail>=25)
    return glyph,detail


def renderer_uses_white(color):
    # The v2 render contract sets white rims on dark line pigment.
    srgb = np.asarray(color)/255
    linear = np.where(srgb<=.04045,srgb/12.92,((srgb+.055)/1.055)**2.4)
    return float(linear@[.2126,.7152,.0722])<=.45


def renderer_outline(cleaned, published, frame_size, publication):
    """Recognize fresh, locally corroborated v2 outlines in a verified clean/PNG pair."""
    outline = np.zeros(cleaned.shape[:2],dtype=bool)
    if not publication or (publication.get('contract'),publication.get('renderer'))!=(
            'rocksuite.topo-publication.v2','rocksuite.topo-renderer.v2'):
        return outline

    # Both width bounds come from the versioned renderer's stroke and label
    # geometry. The label rim is half the difference between the two SVG strokes.
    label_size = max(28,round(min(frame_size)*.1))/3
    radius = max(2,ceil(label_size*.06)+1)
    colors = {tuple(bytes.fromhex(route['color'][1:])) for route in publication['routes']}
    old,new = cleaned.astype(np.int16),published.astype(np.int16)
    changed = np.max(abs(new-old),axis=2)>=32
    core = np.zeros_like(outline)
    for color in colors:
        if max(color)-min(color)>=80 and renderer_uses_white(color):
            core |= changed & (np.max(abs(new-color),axis=2)<32)
    if not core.any():
        return outline

    # A rim has to be paired with actual, newly composited chromatic paint
    # of the authenticated cut. Isolated coloured pixels cannot account for
    # adjacent grade printing. White alone is never renderer evidence.
    _,components,stats,_ = cv2.connectedComponentsWithStats(core.astype(np.uint8))
    supported = (stats[:,4]>=2*radius)&(np.max(stats[:,2:4],axis=1)>=radius)
    supported[0] = False
    if not supported.any():
        return outline
    return white_renderer_rim(cleaned,published,supported[components],radius)


def white_renderer_rim(cleaned, published, core, radius):
    if not core.any():
        return np.zeros_like(core)
    distance = cv2.distanceTransform((~core).astype(np.uint8),cv2.DIST_L2,cv2.DIST_MASK_PRECISE)
    eligible = (distance<=radius)&(published.min(axis=2)>=196)
    # Limit the per-channel compositing measurement to candidate pixels.
    old,new = cleaned[eligible].astype(np.int16),published[eligible].astype(np.int16)
    opacity = (new-old)/np.maximum(8,255-old)
    eligible[eligible] = ((np.max(abs(new-old),axis=1)>=32)&
                          (opacity.min(axis=1)>=.56)&(np.ptp(opacity,axis=1)<.18))
    return eligible


def native_grade_comparison(regions, frame_size, publication):
    (source,source_pad),(original,pad),(cleaned,clean_pad),(published,published_pad) = regions
    if original.shape!=cleaned.shape or original.shape!=published.shape or pad!=clean_pad or pad!=published_pad:
        raise ValueError('The projected, prepared and published grade regions use different coordinates')
    raw,_ = grade_signal(source,source_pad)
    projected,detail = grade_signal(original,pad)
    if np.count_nonzero(raw)<MIN_GRADE_PIXELS or np.count_nonzero(projected)<MIN_GRADE_PIXELS:
        raise ValueError('Frozen printed grade has insufficient distinguishable ink at native resolution')
    native_support = cv2.resize(raw.astype(np.float32),projected.shape[::-1],interpolation=cv2.INTER_AREA)
    # Exactly reproduced JPEG bytes are already required. Allow one projected
    # pixel for sampling phase at the crop boundary, not a shifted grade.
    native_support = cv2.dilate((native_support>=.25).astype(np.uint8),np.ones((3,3),np.uint8))!=0
    glyph = projected & native_support
    overlap = glyph.sum()/projected.sum()
    if glyph.sum()<MIN_GRADE_PIXELS or overlap<.70:
        raise ValueError('Projected original does not retain the frozen native grade')
    cutoff = np.maximum(16,detail[glyph]*.60)
    _,cleaned_detail = grade_signal(cleaned,pad)
    _,published_detail = grade_signal(published,pad)
    clean = cleaned_detail[glyph]>cutoff
    residual = published_detail[glyph]>cutoff
    rendered = renderer_outline(cleaned,published,frame_size,publication)[pad:-pad,pad:-pad][glyph]
    # The clean photo must independently pass. A retained clean-background
    # pixel never gets hidden from the comparison by a new annotation.
    explained = residual & rendered & ~clean
    return {'nativeSourceGradePixels':int(raw.sum()),'sourceGradePixels':int(glyph.sum()),
            'projectedGradeSupport':float(overlap),'cleanGrade':float(clean.mean()),
            'publishedGrade':float((residual & ~explained).mean()),'rawPublishedGrade':float(residual.mean()),
            'rendererOutlinePixels':int(explained.sum())}


def photographed_stroke(raw, colour, path, frame):
    band = np.zeros(raw.shape[:2],dtype=np.uint8)
    flank = np.zeros_like(band)
    vertices = np.rint(path).astype(np.int32)
    cv2.polylines(band,[vertices],False,1,5)
    cv2.polylines(flank,[vertices],False,1,17)
    stroke = ink_near_colour(raw,colour)
    spine = band!=0
    near = (flank!=0)&~spine
    source_ink = stroke&spine
    coordinates = np.rint(sample(path,3)).astype(int)
    if (coordinates<0).any() or (coordinates>=np.asarray(frame)).any() or len(coordinates)<12:
        raise ValueError('Frozen stroke does not span a measurable line inside the photograph')
    distance = cv2.distanceTransform((~source_ink).astype(np.uint8),cv2.DIST_L2,cv2.DIST_MASK_PRECISE)
    segments = np.array_split(distance[coordinates[:,1],coordinates[:,0]],4)
    if (source_ink.sum()<MIN_STROKE_PIXELS or not near.any() or
            stroke[spine].mean()-stroke[near].mean()<.07 or any((segment<=3).mean()<.65 for segment in segments)):
        raise ValueError('Frozen stroke colour is unmeasurable along the full photographed line')
    return source_ink,flank


def has_photographed_stroke(raw, colour, path, frame):
    try:
        photographed_stroke(raw,colour,path,frame)
    except ValueError:
        return False
    return True


def source_controls(reference, *, native_grade=False):
    """Locate positive ink evidence in the identified frozen photographed frame."""
    frame = reference['frame']
    raw = reference.get('sourcePixels')
    if raw is None or raw.shape!=(frame[1],frame[0],3) or raw.dtype!=np.uint8:
        raise ValueError('The comparison requires the exact frozen source photograph at reference scale')
    colour,box,rocks = marking_controls(reference,frame)
    source_ink,flank = photographed_stroke(raw,colour,reference['path'],frame)
    glyph = floor = None
    if not native_grade:
        grade_pixels,contrast = grade_detail(raw,box)
        glyph = (grade_pixels.min(axis=2)>=197)&(np.ptp(grade_pixels,axis=2)<35)&(contrast>=25)
        if glyph.sum()<MIN_GRADE_PIXELS:
            raise ValueError('Frozen printed grade has insufficient distinguishable ink')
        floor = np.maximum(16,contrast[glyph]*.60)
    x,y,X,Y,pad = box
    for rx,ry in rocks:
        radius = ROCK_PATCH_RADIUS
        if (flank[ry-radius:ry+radius+1,rx-radius:rx+radius+1].any() or
                x-pad-radius<=rx<X+pad+radius and y-pad-radius<=ry<Y+pad+radius):
            raise ValueError('An untouched rock sample intersects the frozen source markings')
    return colour,box,rocks,source_ink,glyph,floor


def compare_source_markings(reference, original, cleaned, published, *, native_grades=None, frame_size=None, publication=None):
    colour,box,rocks,stroke,glyph,grade_floor = source_controls(reference,native_grade=native_grades is not None)

    def stroke_fraction(image):
        return float(ink_near_colour(image,colour)[stroke].mean())

    projected_stroke,clean_route,published_route = (stroke_fraction(im) for im in (original,cleaned,published))
    if native_grades is not None:
        grade = native_grade_comparison(native_grades,frame_size,publication)
        grade_pixels = grade['sourceGradePixels']
        projected_grade,clean_grade,published_grade = (grade[k] for k in ('projectedGradeSupport','cleanGrade','publishedGrade'))
        details = {'gradeMeasurement':NATIVE_GRADE_POLICY,'nativeSourceGradePixels':grade['nativeSourceGradePixels'],
                   'rendererOutlinePixels':grade['rendererOutlinePixels'],
                   'rawPublishedGradeFraction':round(grade['rawPublishedGrade'],4)}
    else:
        def fraction(image):
            _,detail = grade_detail(image,box)
            return float((detail[glyph]>grade_floor).mean())

        projected_grade,clean_grade,published_grade = (fraction(im) for im in (original,cleaned,published))
        grade_pixels = int(glyph.sum())
        details = {}
    if min(projected_stroke,projected_grade)<.70:
        raise ValueError('Projected original does not retain the frozen stroke and grade controls')

    radius = ROCK_PATCH_RADIUS

    def rock_errors(image):
        diffs = []
        for x,y in rocks:
            window = np.s_[y-radius:y+radius+1,x-radius:x+radius+1]
            diffs.append(float(np.abs(original[window].astype(np.int16)-image[window]).mean()))
        return diffs

    raw_rock,clean_rock,render_rock = (rock_errors(image) for image in (reference['sourcePixels'],cleaned,published))
    if max(raw_rock)>5:
        raise ValueError('Projected original does not retain the frozen untouched rock samples')
    checks = {'strokeRemoved':max(clean_route,published_route)<=.15,
              'gradeRemoved':max(clean_grade,published_grade)<=.25,'rockPreserved':max(*clean_rock,*render_rock)<=5}
    return {**details,'checks':checks,'passed':all(checks.values()),
            'sourceStrokePixels':int(stroke.sum()),'sourceGradePixels':grade_pixels,
            'projectedMarkSupport':{'stroke':round(projected_stroke,4),'grade':round(projected_grade,4)},
            'remainingStrokeFractions':{'clean':round(clean_route,4),'published':round(published_route,4)},
            'remainingGradeFractions':{'clean':round(clean_grade,4),'published':round(published_grade,4)},
            'rockErrors':{'projected':[round(n,3) for n in raw_rock],
                          'clean':[round(n,3) for n in clean_rock],'published':[round(n,3) for n in render_rock]}}
