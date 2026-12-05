"""Real bounded pixel evidence preserves weaker distributed label corners."""
import base64

import cv2
import numpy as np
import pytest

from pi.vision_region import region_correspondence
from pi.vision_worker import Worker

BOX=[250/640,30/360,140/640,290/360]


def target_image(seed=15):
    rng=np.random.default_rng(seed)
    image=np.full((360,640,3),170,np.uint8)
    # A strong textured cap and a weaker printed label in one authorized box.
    image[40:90,265:375]=rng.integers(0,256,(50,110,3),dtype=np.uint8)
    image[180:280,265:375]=rng.integers(100,180,(100,110,3),dtype=np.uint8)
    return image


def extract(image,box=BOX):
    return Worker.__new__(Worker).evidence(image,[{'box':box,'confidence':'high'}])['detections'][0]['region_features']


@pytest.mark.parametrize('seed',[3,15,29])
def test_strong_cap_does_not_discard_weaker_independent_label_evidence(seed):
    image=target_image(seed)
    second=cv2.warpAffine(image,np.float32([[1,0,2],[0,1,1]]),(640,360),borderValue=(170,170,170))
    shifted=[BOX[0]+2/640,BOX[1]+1/360,*BOX[2:]]
    first_features,second_features=extract(image),extract(second,shifted)
    result=region_correspondence(first_features,second_features,BOX,shifted)
    assert result['matched'],result
    assert result['inliers']>=6 and result['inlier_ratio']>=.6
    assert result['translation']==pytest.approx([2/640,1/360],abs=.01)
    # Existing matching gates still need distributed evidence on both images.
    assert any(point[1]>.45 for point in first_features['points'])
    for features,box in ((first_features,BOX),(second_features,shifted)):
        assert 6<=features['count']<=64
        assert len(features['points'])==features['count']
        assert len(base64.b64decode(features['descriptors']))==features['count']*32
        assert all(box[0]-1e-6<=x<=box[0]+box[2]+1e-6 and box[1]-1e-6<=y<=box[1]+box[3]+1e-6
                   for x,y in features['points'])


@pytest.mark.parametrize('kind',['blank','unrelated','repeated','localized'])
def test_distributed_sampling_cannot_confirm_weak_or_unrelated_evidence(kind):
    first=extract(target_image())
    if kind=='blank':second=extract(np.full((360,640,3),170,np.uint8))
    elif kind=='unrelated':second=extract(target_image(999))
    elif kind=='repeated':
        repeated=base64.b64encode(bytes(range(32))*first['count']).decode()
        first={**first,'descriptors':repeated};second=first
    else:
        first={**first,'points':[[.5,.15+i*.0001] for i in range(first['count'])]};second=first
    assert not region_correspondence(first,second,BOX,BOX)['matched']


def test_features_never_use_texture_outside_provider_box_or_invent_detections():
    image=target_image();worker=Worker.__new__(Worker)
    assert worker.evidence(image,[])=={'detections':[]}
    empty=extract(image,[.01,.01,.1,.1])
    assert empty=={'count':0,'points':[],'descriptors':''}
    assert not region_correspondence(empty,empty,[.01,.01,.1,.1],[.01,.01,.1,.1])['matched']
