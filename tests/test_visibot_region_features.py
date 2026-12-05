"""Real ORB pixels exercise the pure descriptor coordinator, without hardware."""
import base64

import cv2
import numpy as np
import pytest

from pi.vision_region import region_correspondence


def features(image, box):
    height, width = image.shape[:2]
    x, y, w, h = box
    mask = np.zeros((height, width), np.uint8)
    mask[round(y*height):round((y+h)*height), round(x*width):round((x+w)*width)] = 255
    orb = cv2.ORB_create(nfeatures=64, edgeThreshold=12, fastThreshold=8)
    points, descriptors = orb.detectAndCompute(image, mask)
    chosen = [i for i, point in enumerate(points or ())
              if x <= point.pt[0]/width <= x+w and y <= point.pt[1]/height <= y+h][:64]
    points = [points[i] for i in chosen]
    descriptors = descriptors[chosen] if descriptors is not None else np.empty((0,32), np.uint8)
    return dict(count=len(points), points=[[p.pt[0]/width, p.pt[1]/height] for p in points],
                descriptors=base64.b64encode(descriptors.tobytes()).decode())


def world(seed=14):
    rng = np.random.default_rng(seed)
    image = np.full((320,1000), 160, np.uint8)
    # This represents a printed, textured target with distinct local corners.
    patch = rng.integers(0,256,(192,350),dtype=np.uint8)
    patch = cv2.GaussianBlur(patch,(3,3),0)
    for _ in range(90):
        x, y = int(rng.integers(4,346)), int(rng.integers(4,188))
        cv2.circle(patch, (x,y), int(rng.integers(2,8)), int(rng.integers(0,256)), -1)
    image[64:256,300:650] = patch
    return image


def test_real_orb_retains_shared_texture_when_edge_crop_becomes_full_target():
    image = world()
    first_box, second_box = [300/480,.2,180/480,.6], [108/480,.2,350/480,.6]
    first, second = image[:,:480], image[:,192:672]
    result = region_correspondence(features(first,first_box), features(second,second_box), first_box, second_box)
    assert result['matched'], result
    assert result['inliers'] >= 6 and result['inlier_ratio'] >= .6
    assert result['translation'] == pytest.approx([-.4,0], abs=.02)


def test_real_orb_handles_same_pose_cloud_crop_jitter_without_lowering_histogram_thresholds():
    image = world()[:,192:672]
    first_box, second_box = [.225,.2,.7291666667,.6], [.265,.2,.6891666667,.6]
    result = region_correspondence(features(image,first_box), features(image.copy(),second_box), first_box, second_box)
    assert result['matched'], result
    assert result['translation'] == pytest.approx([0,0], abs=.02)


@pytest.mark.parametrize('kind', ['replacement', 'flat_same_color', 'repeated_descriptors', 'inconsistent_points', 'localized_points'])
def test_correspondence_rejects_nonunique_or_unrelated_evidence(kind):
    first_box, second_box = [.225,.2,.7291666667,.6], [.225,.2,.7291666667,.6]
    source = world()[:,192:672]
    first = features(source,first_box)
    second = features(source.copy(),second_box)
    if kind == 'replacement':
        second = features(world(91)[:,192:672], second_box)
    elif kind == 'flat_same_color':
        second = features(np.full_like(source,160),second_box)
    elif kind == 'repeated_descriptors':
        repeated = bytes(range(32))*first['count']
        first = {**first, 'descriptors':base64.b64encode(repeated).decode()}
        second = {**second, 'descriptors':base64.b64encode(repeated).decode()}
    elif kind == 'inconsistent_points':
        rng = np.random.default_rng(42)
        second = {**second, 'points':[[float(rng.uniform(.225,.954)),float(rng.uniform(.2,.8))]
                                      for _ in range(second['count'])]}
    elif kind == 'localized_points':
        first = {**first, 'points':[[.3+i*.0001,.3+i*.0001] for i in range(first['count'])]}
        second = {**second, 'points':first['points']}
    result = region_correspondence(first,second,first_box,second_box)
    assert not result['matched'], result


@pytest.mark.parametrize('value', [None, {}, {'count':65,'points':[],'descriptors':''},
                                  {'count':6,'points':[[.5,.5]]*6,'descriptors':'!'},
                                  {'count':6,'points':[[float('nan'),.5]]*6,'descriptors':''}])
def test_malformed_features_fail_closed(value):
    assert not region_correspondence(value,value,[0,0,1,1],[0,0,1,1])['matched']
