import cv2
import numpy as np
import pytest


def test_red_balloon_rejects_rectangle_and_small_red_noise():
    from pi.vision_cv import Perception
    image=np.zeros((360,640,3),np.uint8)
    cv2.circle(image,(180,180),45,(0,0,255),-1)
    cv2.rectangle(image,(350,80),(450,240),(0,0,255),-1)
    cv2.circle(image,(40,40),2,(0,0,255),-1)
    found=Perception().detect(image,{'target_kind':'red_balloon'})
    assert len(found)==1
    assert abs(found[0]['box'][0]+found[0]['box'][2]/2-180/640)<.02


def test_reference_uses_geometric_features_not_same_color():
    from pi.vision_cv import Perception
    rng=np.random.default_rng(42)
    reference=rng.integers(0,256,(160,180,3),dtype=np.uint8)
    cv2.putText(reference,'FIND ME',(8,80),cv2.FONT_HERSHEY_SIMPLEX,.7,(0,0,255),2)
    frame=np.full((360,640,3),100,np.uint8);frame[100:260,200:380]=reference
    engine=Perception()
    matches=engine.reference(frame,reference)
    assert matches and matches[0]['confidence']=='high'
    assert matches[0]['evidence']['inliers']>=12
    blank=np.full_like(reference,(0,0,255))
    assert engine.reference(frame,blank)==[]


def test_stability_requires_fresh_continuous_identity_and_two_seconds():
    from pi.vision_geometry import StableGate
    gate=StableGate()
    def frame(seq,t,identity='a',error=.01,motion=0):
        return {'sequence':seq,'monotonic':t,'identity':identity,'error_x':error,'error_y':0,'motion':motion,'visible':True}
    assert not gate.update(frame(1,0),0)['ready']
    assert not gate.update(frame(2,2),2)['ready']  # a two-second gap is not continuous
    for n in range(3,12): state=gate.update(frame(n,2+(n-2)*.25),2+(n-2)*.25)
    assert state['ready']
    assert not gate.update(frame(12,4.5,identity='b'),4.5)['ready']
    assert not gate.update(frame(13,4.75,error=.1),4.75)['ready']
    assert not gate.update(frame(13,4.75),5.5)['ready']  # stale/replayed frame


def test_scan_overlap_bounds_and_association_does_not_merge_similar_neighbors():
    from pi.vision_geometry import scan_positions, TargetMap
    calibration={'x_min':-40,'x_max':40,'y_min':0,'y_max':30,'fov_x':60,'fov_y':40,'overlap':.4}
    positions=scan_positions(calibration)
    assert positions[0]==(-40,0) and any(p[0]==40 for p in positions)
    assert all(-40<=x<=40 and 0<=y<=30 for x,y in positions)
    targets=TargetMap(calibration)
    a={'box':[.25,.3,.15,.3],'signature':[1.,0.], 'confidence':'high','evidence':{}}
    b={**a,'box':[.6,.3,.15,.3]}
    targets.add([a,b],0,0)
    targets.add([a,b],0,0)
    assert len(targets.freeze())==2
    assert [t['target_id'] for t in targets.freeze()]==['T001','T002']


def test_uncertain_association_is_retained_as_candidate():
    from pi.vision_geometry import TargetMap
    c={'fov_x':60,'fov_y':40}
    targets=TargetMap(c)
    targets.add([{'box':[.3,.3,.2,.3],'signature':[1,0],'confidence':'medium','evidence':{}}],0,0)
    result=targets.freeze()
    assert result[0]['status']=='pending_confirmation'


def test_bottle_capability_requires_available_caffe_backend(tmp_path,monkeypatch):
    from types import SimpleNamespace
    from pi.vision_cv import Perception
    for name in ('deploy.prototxt','mobilenet_iter_73000.caffemodel'):(tmp_path/name).write_bytes(b'test-only')
    monkeypatch.setattr(cv2,'dnn',SimpleNamespace())
    assert not Perception(tmp_path).capabilities()['bottle']


def test_ambiguous_target_cannot_self_confirm_on_a_later_unique_view():
    from pi.vision_geometry import TargetMap
    targets=TargetMap({'fov_x':60,'fov_y':40})
    d={'box':[.35,.4,.1,.2],'signature':[1,0],'confidence':'high','evidence':{}}
    targets.add([d,{**d,'box':[.39,.4,.1,.2]}],0,0)
    targets.add([{**d,'box':[.37,.4,.1,.2]}],0,0)
    assert targets.targets[-1]['ambiguous']
    targets.add([{**d,'box':[.37,.4725,.1,.2]}],0,0)
    assert targets.targets[-1]['views']==2
    assert targets.targets[-1]['status']=='pending_confirmation'


def test_yunet_maps_scaled_face_coordinates_and_does_not_require_frontal_haar(tmp_path,monkeypatch):
    from pi.vision_cv import Perception
    (tmp_path/'face_detection_yunet_2023mar.onnx').write_bytes(b'test-only')
    class Detector:
        def setInputSize(self,size):self.size=size
        def detect(self,image):
            assert image.shape[:2]==(180,320)
            return None,np.array([[64,36,64,72]+[0]*10+[.93]],np.float32)
    monkeypatch.setattr(cv2,'FaceDetectorYN_create',lambda *a,**k:Detector())
    engine=Perception(tmp_path)
    assert engine.capabilities()['face']
    d=engine.detect(np.zeros((720,1280,3),np.uint8),{'target_kind':'face'})[0]
    assert d['box']==pytest.approx([.2,.2,.2,.4])
    assert d['evidence']['adapter']=='yunet_face_region'
    assert d['evidence']['identity']=='not_identified'
