"""Handoff waits must let the real preview pump progress and keep stop live."""
import base64
import threading
import time

import pytest

from tests.test_visibot_paired_scan import rig
from tests.test_visibot_stream_scan import stream_rig
from tests.test_visibot_task_handoff import replacement, settled


def delayed_camera(rt,monkeypatch):
    old=rt.camera.call;previews=[];fresh=threading.Event()
    def camera(body):
        action=body['action']
        if action=='capabilities':return {'bottle':True}
        if action=='start':return {'active':True}
        if action=='preview':
            frame=old({'action':'frame'});previews.append(frame['sequence'])
            if len(previews)==1:frame['monotonic']=time.monotonic()-5
            else:fresh.set()
            return frame
        return old(body)
    monkeypatch.setattr(rt.camera,'call',camera)
    rt.camera_active=False;rt.preview_frame=None;rt.vision.lights_on=False
    return previews,fresh


def test_initial_stale_preview_can_refresh_before_handoff_start(stream_rig,monkeypatch):
    import pi.vision_runtime as runtime_module
    rt,owner,task,trace,peak=stream_rig
    monkeypatch.setattr(runtime_module,'HANDOFF_TIMEOUT',.5)
    previews,fresh=delayed_camera(rt,monkeypatch);starts=[]
    def start(ident):
        starts.append(ident)
        assert fresh.is_set() and rt.status()['camera_fresh']
        return owner.current(ident)
    monkeypatch.setattr(rt,'start',start)
    rt.handoff(replacement(task),'handoff-review-client')
    receipt=settled(rt,timeout=2)
    assert receipt['phase']=='started',receipt
    assert len(previews)>=2 and starts==[receipt['new_task_id']]
    assert not [e for e in trace if e[0] in ('move','light','capture')]


def test_stop_during_delayed_camera_start_is_not_blocked_and_never_starts_goal(stream_rig,monkeypatch):
    rt,owner,task,trace,peak=stream_rig
    entered=threading.Event();release=threading.Event();stopped=threading.Event();starts=[]
    delayed_camera(rt,monkeypatch);old=rt.camera.call
    def camera(body):
        if body['action']=='start':entered.set();assert release.wait(2)
        return old(body)
    monkeypatch.setattr(rt.camera,'call',camera)
    monkeypatch.setattr(rt,'start',lambda ident:starts.append(ident))
    rt.handoff(replacement(task),'handoff-review-client')
    assert entered.wait(1)
    def stop():owner.halt({'request_id':'handoff-camera-stop'});stopped.set()
    thread=threading.Thread(target=stop,daemon=True);thread.start()
    try:assert stopped.wait(.5),'stop waited for camera startup'
    finally:release.set();thread.join(1)
    receipt=settled(rt,timeout=2)
    assert receipt['phase']=='blocked' and receipt['new_task_id'] is None
    assert starts==[] and not [e for e in trace if e[0] in ('move','light','capture')]


@pytest.mark.parametrize('change',['pose','range','lights','stop','owner'])
def test_fresh_frame_wait_rechecks_live_safety_before_creating_goal(stream_rig,monkeypatch,change):
    rt,owner,task,trace,peak=stream_rig
    pumping=threading.Event();release=threading.Event();starts=[]
    delayed_camera(rt,monkeypatch);old=rt.camera.call
    def camera(body):
        if body['action']=='preview' and rt.preview_frame is not None:
            pumping.set();assert release.wait(2)
        return old(body)
    monkeypatch.setattr(rt.camera,'call',camera)
    monkeypatch.setattr(rt,'start',lambda ident:starts.append(ident))
    rt.handoff(replacement(task),'handoff-review-client')
    # This is the real preview_loop acquiring self.lock after camera_control.
    assert pumping.wait(1),'preview pump could not run during handoff wait'
    if change=='pose':rt.vision.x+=1
    elif change=='range':rt.calibration.profile['x_max']-=1
    elif change=='lights':rt.vision.lights_on=True
    elif change=='stop':owner.halt({'request_id':'handoff-refresh-stop'})
    else:rt.operator.claim('handoff-other-controller',True)
    release.set();receipt=settled(rt,timeout=2)
    assert receipt['phase']=='blocked' and receipt['new_task_id'] is None
    assert starts==[] and not [e for e in trace if e[0] in ('move','light','capture')]


def test_stop_during_camera_capabilities_does_not_dispatch_later_camera_start(stream_rig,monkeypatch):
    rt,owner,task,trace,peak=stream_rig
    entered=threading.Event();release=threading.Event();calls=[]
    delayed_camera(rt,monkeypatch);old=rt.camera.call
    def camera(body):
        calls.append(body['action'])
        if body['action']=='capabilities':entered.set();assert release.wait(2)
        return old(body)
    monkeypatch.setattr(rt.camera,'call',camera)
    rt.handoff(replacement(task),'handoff-review-client')
    assert entered.wait(1)
    owner.halt({'request_id':'handoff-capability-stop'})
    release.set();receipt=settled(rt,timeout=2)
    assert receipt['phase']=='blocked' and receipt['new_task_id'] is None
    assert calls==['capabilities']
