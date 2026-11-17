"""Exact pixel-coordinate union of native work rectangles, never ink masks."""
POLICY = 'bounded-source-work-union-v2'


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


def compact(regions, width, height, *, max_parts, part_share):
    """Tile the exact union when repeated halving wastes its work allowance.

    Integer boundaries retain every proposed pixel. Each rectangle chooses a
    bounded grid; neither the part count nor the per-part area limit changes.
    These are work crops, never masks or evidence that any ink was removed.
    """
    budget = int(width * height * part_share)
    result = []
    for region in regions:
        left, top, right, bottom = [round(region[name] * size) for name, size in
            (('left', width), ('top', height), ('right', width), ('bottom', height))]
        w, h = right - left, bottom - top
        if w <= 0 or h <= 0:
            raise ValueError('topo_ink_region_empty')
        remaining = max_parts - len(result)
        options = []
        for rows in range(1, min(h, remaining) + 1):
            cell_height = (h + rows - 1) // rows
            capacity = budget // cell_height
            if not capacity:
                continue
            columns = (w + capacity - 1) // capacity
            if rows * columns <= remaining:
                cell_width = (w + columns - 1) // columns
                aspect = max(cell_width, cell_height) / min(cell_width, cell_height)
                options.append((rows * columns, aspect, rows, columns))
        if not options:
            raise ValueError('topo_ink_work_bound')
        _, _, rows, columns = min(options)
        for y in range(rows):
            for x in range(columns):
                result.append({**region,
                    'left': (left + w * x // columns) / width,
                    'right': (left + w * (x + 1) // columns) / width,
                    'top': (top + h * y // rows) / height,
                    'bottom': (top + h * (y + 1) // rows) / height})
    return result
