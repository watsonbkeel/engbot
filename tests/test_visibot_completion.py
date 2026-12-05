"""Model-free live-region verification and completion signal regressions."""
import time
import cv2
import numpy as np
import pytest
from pi.vision_cloud import ObservationChanged
from tests.test_visibot_runtime import execution


def region_scene():
    rng=np.random.default_rng(23)
    # Rich smooth texture stands in for a cloud-detected region, never a model.
    image=cv2.GaussianBlur(rng.integers(20,235,(180,320),dtype=np.uint8),(3,3),0)
    return image


def verifier(source,current,history=None,box=(.38,.28,.24,.44),age=4):
    from pi.vision_worker import Worker
    now=time.monotonic();w=Worker()
    w.anchor={'sequence':1,'monotonic':now-age,'gray':cv2.resize(source,(160,90))}
    images=history or [current]*34
    for i,gray in enumerate(images):
        f={'sequence':i+2,'monotonic':now-(len(images)-1-i)/15,'motion':.2,'sharpness':100,'brightness':float(gray.mean())}
        w.history.append({**f,'gray':cv2.resize(gray,(160,90))})
    w.latest_frame={**f,'image':cv2.cvtColor(current,cv2.COLOR_GRAY2BGR),'captured_at':time.time(),'jpeg':'test-only'}
    return w,{'sequence':1,'detections':[{'box':list(box),'confidence':'high'}]}


def test_background_changes_do_not_reject_a_fresh_stationary_cloud_target():
    source=region_scene();current=source.copy();current[:,:100]=255
    w,body=verifier(source,current)
    result=w.validate_cloud(body)
    assert result['cloud_stable_seconds']>=2 and result['cloud_stable_frames']>=30
    assert result['sequence']>body['sequence'] and result['live_validation']=='target_region'


def test_blink_like_local_change_preserves_match_without_reusing_old_box():
    source=region_scene();current=source.copy();current[67:72,135:180]=15
    w,body=verifier(source,current)
    result=w.validate_cloud(body)
    assert result['detections'][0]['box']==pytest.approx(body['detections'][0]['box'],abs=.006)


def test_small_target_translation_updates_fresh_box_and_cannot_count_off_center_as_stable():
    source=region_scene();current=np.roll(source,10,axis=1)
    w,body=verifier(source,current)
    result=w.validate_cloud(body)
    assert result['detections'][0]['box'][0]==pytest.approx(.38+10/320,abs=.006)
    assert result['cloud_stable_seconds']==0


def test_recent_target_movement_does_not_count_network_wait_as_two_seconds_stable():
    source=region_scene();history=[np.roll(source,8,axis=1)]*20+[source]*14
    w,body=verifier(source,source,history)
    result=w.validate_cloud(body)
    assert result['cloud_stable_seconds']<1 and result['cloud_stable_frames']<=14


@pytest.mark.parametrize('mode',['replaced','expired','ambiguous'])
def test_region_verification_still_rejects_changed_stale_or_ambiguous_target(mode):
    source=region_scene();current=source.copy();age=4
    if mode=='replaced':current=255-source
    elif mode=='expired':age=41
    else:
        # Two identical narrow target patches within the permitted search area.
        box=(.45,.4,.05,.14);x,y,w,h=144,72,16,25
        current[y:y+h,x-22:x-22+w]=source[y:y+h,x:x+w]
        current[y:y+h,x+22:x+22+w]=source[y:y+h,x:x+w]
        current[y:y+h,x:x+w]=0
        worker,body=verifier(source,current,box=box)
        with pytest.raises(ObservationChanged):worker.validate_cloud(body)
        return
    worker,body=verifier(source,current,age=age)
    with pytest.raises(ObservationChanged):worker.validate_cloud(body)


def test_verified_photo_triggers_two_second_on_off_signal_once(execution):
    runtime,owner,task=execution;events=[]
    runtime.vision.set_lights=lambda on:events.append((on,time.monotonic()))
    runtime.start(task['task_id']);runtime.thread.join(8)
    saved=owner.current(task['task_id'])
    assert saved['state']=='completed' and len(saved['photos'])==1
    assert [on for on,_ in events]==[True,False]
    assert 1.9<=events[1][1]-events[0][1]<=3
    assert any(e['kind']=='completion_signal' and e['data']['state']=='done' for e in saved['events'])


def test_failed_photo_never_signals_success(execution):
    runtime,owner,task=execution;events=[]
    runtime.vision.set_lights=lambda on:events.append(on)
    runtime.camera.sharpness=10
    runtime.started=time.monotonic();runtime.lease_until=time.monotonic()+30
    owner.begin(task['task_id']);task=owner.current(task['task_id'])
    def invalid(*args):raise ValueError('复核失败')
    runtime.perception.verify_photo=invalid
    # Run directly with a stable live frame and deliberately rejected photo.
    original=runtime.camera.call
    def camera(body):
        result=original(body)
        if body['action']!='capture':result['sharpness']=100
        return result
    runtime.camera.call=camera
    runtime.run(task)
    assert owner.current(task['task_id'])['state']=='failed' and events==[]


def test_stop_during_completion_signal_turns_off_promptly_and_never_marks_task_completed(execution):
    from threading import Event
    runtime,owner,task=execution;entered=Event();events=[]
    def light(on):
        events.append((on,time.monotonic()))
        if on:entered.set()
    runtime.vision.set_lights=light
    runtime.start(task['task_id']);assert entered.wait(7)
    stopped_at=time.monotonic();owner.halt({'request_id':'stop-success-pulse'})
    runtime.thread.join(2)
    assert [on for on,_ in events]==[True,False]
    assert events[-1][1]-stopped_at<.5
    assert owner.current(task['task_id'])['state']=='stopped'


@pytest.mark.parametrize('failed_on',[True,False])
def test_signal_failure_is_visible_without_erasing_a_verified_photo(execution,failed_on):
    runtime,owner,task=execution;events=[]
    def light(on):
        events.append(on)
        if on==failed_on:raise RuntimeError('test-only lamp failure')
    runtime.vision.set_lights=light
    runtime.start(task['task_id']);runtime.thread.join(8)
    saved=owner.current(task['task_id'])
    assert saved['state']=='completed' and saved['photos'][0]['data']['verified']
    assert events==[True,False]
    signal=next(e for e in saved['events'] if e['kind']=='completion_signal')
    assert signal['data']['state']=='failed' and signal['data']['reason']
