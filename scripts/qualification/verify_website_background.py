"""Separate positively observed source paint and native foreground from background comparison."""
from math import ceil

import cv2
import numpy as np
from PIL import Image

from verify_website_source_markings import has_photographed_stroke, renderer_uses_white, white_renderer_rim


BACKGROUND_POLICY = 'photo-background-with-measured-foreground-v1'
PREVIEW_SIZE = 256
ROCK_ERROR_LIMIT = 5
ROCK_MIN_FRACTION = .80
ROCK_TILE_MIN_FRACTION = .60


def preview(photo):
    return np.asarray(photo.resize((PREVIEW_SIZE,PREVIEW_SIZE),Image.Resampling.LANCZOS),dtype=np.int16)


def mask_coverage(error, keep):
    """Apply the existing error limit to measured rock, without dilution by excluded pixels."""
    def tiles(image):
        return image.reshape(4,64,4,64).sum(axis=(1,3))
    area = tiles(keep)
    tile_fraction = area/64**2
    coverage = float(keep.mean())
    if coverage<ROCK_MIN_FRACTION or tile_fraction.min()<ROCK_TILE_MIN_FRACTION:
        return {'supported':False,'rockCoverage':round(coverage,4),
                'minimumTileCoverage':round(float(tile_fraction.min()),4)}
    worst = float((tiles(error)/area).max())
    mean = float(error.sum()/keep.sum())
    return {'supported':True,'rockCoverage':round(coverage,4),'minimumTileCoverage':round(float(tile_fraction.min()),4),
            'untouchedRockError':round(mean,4),'worstRockTileError':round(worst,4),
            'passed':max(mean,worst)<=ROCK_ERROR_LIMIT}


def compare_rock(underlay, changed, foreground):
    # Return each explained pixel to its exact authenticated underlay before
    # applying the original preview reduction. Unknown differences, including
    # content beside a drawing, remain in the comparison.
    outside = changed.copy()
    outside[foreground] = underlay[foreground]
    error = np.abs(preview(Image.fromarray(outside))-preview(Image.fromarray(underlay))).mean(axis=2)
    keep = cv2.resize((~foreground).astype(np.float32),(PREVIEW_SIZE,PREVIEW_SIZE),interpolation=cv2.INTER_AREA)
    return mask_coverage(error,keep)


def measured_source_paint(source, swatches):
    # Require the photographer's original pixels to carry the measured
    # saturated pigment. Include a small rim for the local repair response,
    # never the rectangle containing a grade, route or annotation.
    lab = cv2.cvtColor(source,cv2.COLOR_RGB2LAB)
    saturation = cv2.cvtColor(source,cv2.COLOR_RGB2HSV)[:,:,1]
    core = np.zeros(lab.shape[:2],dtype=bool)
    for color in swatches:
        # A component can include JPEG edges of the anchored swatch. Testing
        # on the matching original avoids licensing a saturated candidate edit.
        lower = np.clip(np.ceil(np.asarray(color)-30),0,255).astype(np.uint8)
        upper = np.clip(np.floor(np.asarray(color)+30),0,255).astype(np.uint8)
        core |= cv2.inRange(lab,lower,upper)!=0
    core &= saturation>=145
    area,dims = core.size,source.shape[:2]
    if not .0001*area<=core.sum()<=.12*area:
        return np.zeros_like(core)
    # A thin printed stroke can be mixed with pixels from a disc. Large solid
    # natural features of a similar colour cannot license a broad exclusion.
    depth = cv2.distanceTransform(core.astype(np.uint8),cv2.DIST_L2,cv2.DIST_MASK_5)
    core &= depth<=max(8,round(min(dims)*.012))
    radius = max(2,min(6,round(min(dims)*.0025)))
    return cv2.dilate(core.astype(np.uint8),cv2.getStructuringElement(cv2.MORPH_ELLIPSE,(2*radius+1,2*radius+1)))!=0


def rendered_foreground(cleaned, published, placements, brush_diameter):
    """Observe narrow paired paint and rims inside the current cut's measured geometry."""
    h,w = cleaned.shape[:2]
    foreground = np.zeros((h,w),dtype=bool)
    if not placements or len(placements)>8 or not 3<=brush_diameter<=256:
        return foreground
    # These are upper bounds for the signed v2 renderer geometry, using the
    # authenticated source recording's preset and the renderer's label scale.
    label_size = max(28,round(min(h,w)*.1))/3
    label_reach = ceil(label_size*1.35)
    center_reach = ceil(brush_diameter/2)+3
    outline_radius = max(2,ceil(label_size*.06)+1)
    label_depth = max(3,ceil(label_size*.08))
    changed = np.max(cv2.absdiff(cleaned,published),axis=2)>=32
    for hex_color,paths in placements.items():
        color = np.asarray(list(bytes.fromhex(hex_color[1:])))
        if np.ptp(color)<80:
            continue
        corridors = np.zeros((h,w),np.uint8)
        curves = [np.rint(np.asarray([(p['x'],p['y']) for p in points])*[w,h]).astype(np.int32) for points in paths]
        cv2.polylines(corridors,curves,False,1,1)
        distance = cv2.distanceTransform(1-corridors,cv2.DIST_L2,cv2.DIST_MASK_5)
        lower,upper = np.uint8(np.maximum(0,color-31)),np.uint8(np.minimum(255,color+31))
        core = (cv2.inRange(published,lower,upper)!=0)&changed
        depth = cv2.distanceTransform(core.astype(np.uint8),cv2.DIST_L2,cv2.DIST_MASK_5)
        narrow = core & (((distance<=center_reach)&(depth<=ceil(brush_diameter/2)+2)) |
                         ((distance<=label_reach)&(depth<=label_depth)))
        # Count only lightly/fully white additions verifiably tracing the
        # compositor's rim alongside supported new chromatic pixels.
        foreground |= narrow
        if renderer_uses_white(color):
            foreground |= white_renderer_rim(cleaned,published,narrow,outline_radius)
    return foreground


def observed_swatches(reference, source_pixels):
    """Use only the frozen colour measurements corroborated on the publisher photo."""
    controls = reference.get('platePaintControls') or ({'sourceInkLab':reference['sourceInkLab'],'path':reference['path']},)
    observed = []
    for control in controls:
        color = np.asarray(control['sourceInkLab'],dtype=float)
        if has_photographed_stroke(source_pixels,color,control['path'],reference['frame']):
            observed.append(color)
    return observed
