"""Bounded descriptor correspondence for cloud-authorized image regions.

This module compares supplied ORB descriptors only. It neither detects objects
nor loads OpenCV, models, cameras or providers in the coordinator process.
Geometry, confidence, independent frame and freshness checks belong to callers.
"""
from __future__ import annotations

import base64
import binascii
import math
from statistics import median


def _features(features, box):
    if not isinstance(features, dict) or not isinstance(box, (list, tuple)) or len(box) != 4:
        return None
    if any(type(v) not in (int, float) or not math.isfinite(v) for v in box):
        return None
    x, y, width, height = box
    if width <= 0 or height <= 0 or x < 0 or y < 0 or x+width > 1.000001 or y+height > 1.000001:
        return None
    count, points, encoded = features.get('count'), features.get('points'), features.get('descriptors')
    if type(count) is not int or not 6 <= count <= 64 or not isinstance(points, list) or len(points) != count:
        return None
    if not isinstance(encoded, str) or len(encoded) > 2732:
        return None
    for point in points:
        if not isinstance(point, (list, tuple)) or len(point) != 2:
            return None
        if any(type(v) not in (int, float) or not math.isfinite(v) for v in point):
            return None
        if not (x-1e-6 <= point[0] <= x+width+1e-6 and y-1e-6 <= point[1] <= y+height+1e-6):
            return None
    try:
        raw = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error):
        return None
    if len(raw) != count*32:
        return None
    descriptors = [int.from_bytes(raw[i:i+32], 'little') for i in range(0, len(raw), 32)]
    return points, descriptors


def region_correspondence(first, second, first_box, second_box):
    """Return conservative mutual ORB translation evidence and small diagnostics.

    Features contain at most 64 full-frame normalized ``points``, a ``count``
    and base64-encoded contiguous 32-byte ORB ``descriptors``. Every successful
    match needs distributed unique points inside both cloud-authorized boxes.
    A color histogram, repeated texture or an untextured patch cannot pass.
    """
    result = dict(matched=False, reason='invalid_features', matches=0, inliers=0, inlier_ratio=0.)
    a, b = _features(first, first_box), _features(second, second_box)
    if a is None or b is None:
        return result
    ap, ad = a
    bp, bd = b
    distances = [[(left ^ right).bit_count() for right in bd] for left in ad]

    def nearest(values):
        ordered = sorted(enumerate(values), key=lambda pair:pair[1])
        (index, best), (_, runner_up) = ordered[:2]
        # The absolute bound also rejects a unique "best" among random bytes.
        return index if best <= 64 and best < .75*runner_up else None

    forward = [nearest(values) for values in distances]
    backward = [nearest([distances[i][j] for i in range(len(ad))]) for j in range(len(bd))]
    matches = [(i, j) for i, j in enumerate(forward) if j is not None and backward[j] == i]
    result.update(matches=len(matches), reason='insufficient_unique_matches')
    if len(matches) < 6:
        return result
    # Different ORB pyramid levels can describe one corner several times. They
    # cannot count as six spatially independent supporting points.
    unique = []
    for i, j in matches:
        if any(math.dist(ap[i], ap[k]) < .006 or math.dist(bp[j], bp[l]) < .006 for k, l in unique):
            continue
        unique.append((i, j))
    result['matches'] = len(unique)
    if len(unique) < 6:
        return result
    dx = median(bp[j][0]-ap[i][0] for i, j in unique)
    dy = median(bp[j][1]-ap[i][1] for i, j in unique)
    inliers = [(i, j) for i, j in unique
               if math.hypot(bp[j][0]-ap[i][0]-dx, bp[j][1]-ap[i][1]-dy) <= .02]
    result.update(inliers=len(inliers), inlier_ratio=round(len(inliers)/len(unique), 4),
                  translation=[round(dx, 5), round(dy, 5)], reason='inconsistent_translation')
    if len(inliers) < 6 or len(inliers)/len(unique) < .6:
        return result
    for points, index, box in ((ap, 0, first_box), (bp, 1, second_box)):
        for axis in (0, 1):
            values = [points[pair[index]][axis] for pair in inliers]
            if max(values)-min(values) < .2*box[axis+2]:
                result['reason'] = 'insufficient_spatial_spread'
                return result
    result.update(matched=True, reason='mutual_orb_translation')
    return result
