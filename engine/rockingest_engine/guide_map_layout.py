"""Bounded scan cleanup and evidence-based translation of original map pages.

Only a persistent scanner frame can be trimmed. Several independent crossing
strokes must agree before a page is shifted. No stretching, invented connecting
ink, or content-box crop is used; the canvas expands to retain both pages.
"""
import math


def frame_box(image):
    import numpy as np
    gray = np.asarray(image.convert('L'))
    height, width = gray.shape

    def inset(array):
        depth = min(32, max(3, round(array.shape[1] * .012)))
        if depth < 6 or array.shape[0] < 200:
            return 0
        # Ink crossing a margin occupies a small part of a band. A scanner
        # frame instead has the same luminance transition along the whole edge.
        bands = np.array_split(array[round(len(array)*.08):round(len(array)*.92), :depth], 6)
        positions = []
        for band in bands:
            profile = np.median(band, axis=0)
            step = np.diff(profile)
            position = int(np.argmax(step)) + 1
            if step[position-1] < 9 or position >= depth-2:
                return 0
            positions.append(position)
        if max(positions)-min(positions) > 4:
            return 0
        return max(positions)

    left, right = inset(gray), inset(gray[:, ::-1])
    top, bottom = inset(gray.T), inset(gray[::-1].T)
    return (left, top, width-right, height-bottom)


def crossings(image, side):
    """Line intercepts and slopes at a gutter, estimated from nearby ink."""
    import cv2
    import numpy as np
    gray = np.asarray(image.convert('L'))
    height, width = gray.shape
    depth = min(100, max(30, round(width*.05)))
    if min(height, width) < 200:
        return []
    band = gray[:, -depth:] if side == 'right' else gray[:, :depth]
    ink = cv2.subtract(cv2.GaussianBlur(band, (0, 0), 9), band)
    mask = ((ink > 35) & (band < 165)).astype('uint8') * 255
    # Ignore scanner rims and printed footers; retain genuine crossing strokes.
    mask[:round(height*.04)] = 0
    mask[round(height*.94):] = 0
    mask[:, :3] = 0
    mask[:, -3:] = 0
    lines = cv2.HoughLinesP(mask, 1, math.pi/720, threshold=round(depth*.35),
                            minLineLength=depth*.55, maxLineGap=depth*.35)
    ink_y, ink_x = np.nonzero(mask)
    result = []
    for x1, y1, x2, y2 in ([] if lines is None else lines.reshape(-1, 4)):
        if abs(x2-x1) < depth*.5:
            continue
        slope = float((y2-y1)/(x2-x1))
        if abs(slope) > 2:
            continue
        # Hough may select either edge of a thick stroke. Refit its ink centre
        # so stroke thickness cannot become a spurious page displacement.
        near = np.abs(ink_y-(y1+slope*(ink_x-x1))) <= 3
        if near.sum() < depth*.5:
            continue
        slope, origin = np.polyfit(ink_x[near], ink_y[near], 1)
        intercept = float(origin+slope*(depth if side == 'right' else 0))
        if not height*.04 < intercept < height*.94:
            continue
        if any(abs(intercept-old[0]) < 8 and abs(slope-old[1]) < .15 for old in result):
            continue
        result.append((intercept, slope))
    return sorted(result)


def translation(left, right):
    """Refuse ambiguous or geographically inconsistent joins instead of warping."""
    import numpy as np
    a, b = crossings(left, 'right'), crossings(right, 'left')
    height = min(left.height, right.height)
    limit, tolerance = height*.035, max(2, height*.003)
    candidates = [(i, j, x[0]-y[0]) for i, x in enumerate(a) for j, y in enumerate(b)
                  if abs(x[1]-y[1]) <= .2 and abs(x[0]-y[0]) <= limit]
    fits = []
    for _, _, delta in candidates:
        used_a, used_b, matching = set(), set(), []
        for i, j, offset in sorted(candidates, key=lambda item: abs(item[2]-delta)):
            if abs(offset-delta) > tolerance or i in used_a or j in used_b:
                continue
            used_a.add(i); used_b.add(j); matching.append((i, j, offset))
        if len(matching) < max(3, math.ceil(min(len(a), len(b))*.65)):
            continue
        span = max(a[i][0] for i, _, _ in matching)-min(a[i][0] for i, _, _ in matching)
        if span < height*.2:
            continue  # Parallel edges of one road are not independent support.
        shift = float(np.median([offset for _, _, offset in matching]))
        residual = float(np.sqrt(np.mean([(offset-shift)**2 for _, _, offset in matching])))
        before = float(np.sqrt(np.mean([offset**2 for _, _, offset in matching])))
        fits.append((len(matching), residual, shift, before))
    if not fits:
        return 0, {'status': 'insufficient_matching_ink', 'crossings': [len(a), len(b)]}
    fits.sort(key=lambda fit: (-fit[0], fit[1], abs(fit[2])))
    best = fits[0]
    if any(fit[0] >= best[0]*.8 and abs(fit[2]-best[2]) > tolerance*2 for fit in fits[1:]):
        return 0, {'status': 'ambiguous_matching_ink'}
    count, residual, shift, before = best
    if abs(shift) < 2 or residual >= before*.75:
        return 0, {'status': 'already_aligned', 'matchedStrokes': count}
    return round(shift), {'status': 'translated', 'matchedStrokes': count,
                          'beforeRmsPixels': round(before, 2), 'afterRmsPixels': round(residual, 2)}


def assemble(images, continuous=False):
    from PIL import Image
    boxes = [frame_box(image) for image in images]
    clean = [image.crop(box) for image, box in zip(images, boxes, strict=True)]
    try:
        positions, joins = [0], []
        for left, right in zip(clean, clean[1:]):
            shift, proof = translation(left, right) if continuous else (0, {'status': 'facing_originals'})
            positions.append(positions[-1] + shift)
            joins.append(proof)
        evidence = joins[0] if len(joins) == 1 else {'status': 'multiple_joins'}
        origin = min(positions)
        height = max(y+image.height for y, image in zip(positions, clean, strict=True))-origin
        full = Image.new('RGB', (sum(image.width for image in clean), height), 'white')
        x = 0
        for image, y in zip(clean, positions, strict=True):
            full.paste(image, (x, y-origin)); x += image.width
        return full, {'recipe': 'guide-map-layout-v1', 'frameBoxes': [list(box) for box in boxes],
                      'verticalOffsets': positions, 'joins': joins, **evidence}
    finally:
        for image in clean:
            image.close()
