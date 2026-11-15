"""Exact pixel-coordinate union of native work rectangles, never ink masks."""
POLICY = 'bounded-source-work-union-v1'


def disjoint(regions, width, height):
    # Sweep the native proposal's bounded edges, not image pixels, retaining
    # exactly the same rounded pixel coverage.
    if len(regions) > 32:
        raise ValueError('topo_ink_work_bound')
    boxes = [(round(r['left']*width), round(r['top']*height),
              round(r['right']*width), round(r['bottom']*height), r['reason']) for r in regions]
    if any(x1 <= x0 or y1 <= y0 for x0, y0, x1, y1, _ in boxes):
        raise ValueError('topo_ink_region_empty')
    edges = sorted({y for _, y0, _, y1, _ in boxes for y in (y0, y1)})
    complete, previous = [], {}
    for top, bottom in zip(edges, edges[1:]):
        intervals = sorted((x0, x1) for x0, y0, x1, y1, _ in boxes if y0 < bottom and y1 > top)
        merged = []
        for left, right in intervals:
            if merged and left <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(right, merged[-1][1]))
            else:
                merged.append((left, right))
        current = {}
        for left, right in merged:
            rectangle = previous.pop((left, right), [left, top, right, bottom])
            rectangle[3] = bottom
            current[left, right] = rectangle
        complete.extend(previous.values())
        previous = current
    complete.extend(previous.values())
    result = []
    for left, top, right, bottom in sorted(complete, key=lambda b: (b[1], b[0], b[3], b[2])):
        reasons = dict.fromkeys(reason for x0, y0, x1, y1, reason in boxes
                               if x0 < right and x1 > left and y0 < bottom and y1 > top)
        result.append({'left':left/width, 'top':top/height, 'right':right/width, 'bottom':bottom/height,
                       'reason':' | '.join(reasons)})
    return result
