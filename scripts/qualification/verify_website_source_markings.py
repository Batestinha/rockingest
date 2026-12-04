"""Compare frozen source markings and untouched rock at the reference scale."""
import cv2
import numpy as np

from check_sector_markings import sample


MIN_GRADE_PIXELS = 8
MIN_STROKE_PIXELS = 20
ROCK_PATCH_RADIUS = 3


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


def source_controls(reference):
    """Locate positive ink evidence in the identified frozen photographed frame."""
    frame = reference['frame']
    raw = reference.get('sourcePixels')
    if raw is None or raw.shape!=(frame[1],frame[0],3) or raw.dtype!=np.uint8:
        raise ValueError('The comparison requires the exact frozen source photograph at reference scale')
    colour,box,rocks = marking_controls(reference,frame)
    band = np.zeros(raw.shape[:2],dtype=np.uint8)
    flank = np.zeros_like(band)
    path = np.rint(reference['path']).astype(np.int32)
    cv2.polylines(band,[path],False,1,5)
    cv2.polylines(flank,[path],False,1,17)
    stroke = ink_near_colour(raw,colour)
    spine = band!=0
    near = (flank!=0)&~spine
    source_ink = stroke&spine
    coordinates = np.rint(sample(reference['path'],3)).astype(int)
    if (coordinates<0).any() or (coordinates>=np.asarray(frame)).any() or len(coordinates)<12:
        raise ValueError('Frozen stroke does not span a measurable line inside the photograph')
    distance = cv2.distanceTransform((~source_ink).astype(np.uint8),cv2.DIST_L2,cv2.DIST_MASK_PRECISE)
    segments = np.array_split(distance[coordinates[:,1],coordinates[:,0]],4)
    if (source_ink.sum()<MIN_STROKE_PIXELS or not near.any() or
            stroke[spine].mean()-stroke[near].mean()<.07 or any((segment<=3).mean()<.65 for segment in segments)):
        raise ValueError('Frozen stroke colour is unmeasurable along the full photographed line')
    grade_pixels,contrast = grade_detail(raw,box)
    glyph = (grade_pixels.min(axis=2)>=197)&(np.ptp(grade_pixels,axis=2)<35)&(contrast>=25)
    if glyph.sum()<MIN_GRADE_PIXELS:
        raise ValueError('Frozen printed grade has insufficient distinguishable ink')
    x,y,X,Y,pad = box
    for rx,ry in rocks:
        radius = ROCK_PATCH_RADIUS
        if (flank[ry-radius:ry+radius+1,rx-radius:rx+radius+1].any() or
                x-pad-radius<=rx<X+pad+radius and y-pad-radius<=ry<Y+pad+radius):
            raise ValueError('An untouched rock sample intersects the frozen source markings')
    return colour,box,rocks,source_ink,glyph,np.maximum(16,contrast[glyph]*.60)


def compare_source_markings(reference, original, cleaned, published):
    colour,box,rocks,stroke,glyph,grade_floor = source_controls(reference)

    def fractions(image):
        ink = ink_near_colour(image,colour)
        _,detail = grade_detail(image,box)
        return float(ink[stroke].mean()),float((detail[glyph]>grade_floor).mean())

    projected = fractions(original)
    if min(projected)<.70:
        raise ValueError('Projected original does not retain the frozen stroke and grade controls')
    clean_route,clean_grade = fractions(cleaned)
    published_route,published_grade = fractions(published)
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
    return {'checks':checks,'passed':all(checks.values()),
            'sourceStrokePixels':int(stroke.sum()),'sourceGradePixels':int(glyph.sum()),
            'projectedMarkSupport':{'stroke':round(projected[0],4),'grade':round(projected[1],4)},
            'remainingStrokeFractions':{'clean':round(clean_route,4),'published':round(published_route,4)},
            'remainingGradeFractions':{'clean':round(clean_grade,4),'published':round(published_grade,4)},
            'rockErrors':{'projected':[round(n,3) for n in raw_rock],
                          'clean':[round(n,3) for n in clean_rock],'published':[round(n,3) for n in render_rock]}}
