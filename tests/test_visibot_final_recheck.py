"""Final-photo regressions; camera and provider doubles exist only in tests."""
import threading
import time

import pytest

from pi.visibot import TaskError, TaskInput
from tests.test_visibot_paired_scan import rig
from tests.test_visibot_paired_field import engine_for, paired_target, install_photo


def setup_photo(rig):
    engine=engine_for(rig);target=paired_target(engine)
    install_photo(rig,[dict(box=[.45,.42,.1,.16],confidence='high')])
    return engine,target


@pytest.mark.parametrize('failure',['empty','service','quality'])
def test_transient_rejection_rechecks_new_exposure_without_moving(rig,failure):
    engine,target=setup_photo(rig);rt,owner,task,trace,_=rig
    original=rt.perception.perceive;calls=[]
    def perceive(*args):
        calls.append(args[2])
        if len(calls)==1:
            if failure=='service':raise ValueError('temporary provider outage')
            if failure=='empty':return dict(sequence=args[2],detections=[])
        return original(*args)
    rt.perception.perceive=perceive
    camera=rt.camera.call
    def capture(body):
        result=camera(body)
        if body['action']=='photo_evidence' and len(calls)==1 and failure=='quality':result['sharpness']=0
        return result
    rt.camera.call=capture
    engine.verify_target(target)
    assert len(calls)==2 and len(set(calls))==2
    captures=[i for i,e in enumerate(trace) if e[0]=='capture']
    assert not any(e[0]=='move' for e in trace[captures[0]:])
    assert target['corrections']==0 and target['photo_status']=='verified'
    assert len(owner.current(engine.ident)['photos'])==1
    engine.signal(target)
    assert [e for e in trace if e[0]=='light']==[('light',True),('light',False)]


def test_three_empty_photos_fail_with_specific_reason_and_no_light(rig):
    engine,target=setup_photo(rig);rt,owner,task,trace,_=rig
    rt.perception.perceive=lambda data,goal,sequence,*a:dict(sequence=sequence,detections=[])
    with pytest.raises(TaskError,match='未识别到目标'):engine.verify_target(target)
    assert rt.camera.captures==3
    assert target.get('corrections',0)==0
    assert not owner.current(engine.ident)['photos']
    assert not any(e[0]=='light' for e in trace)
    assert not list(rt.directory.glob('task_*.jpg'))


def test_stop_during_final_provider_wait_does_not_accept_late_result(rig):
    engine,target=setup_photo(rig);rt,owner,task,trace,_=rig
    entered=threading.Event();release=threading.Event();original=rt.perception.perceive;errors=[]
    def slow(*args):
        entered.set();release.wait(3);return original(*args)
    rt.perception.perceive=slow
    def run():
        try:engine.verify_target(target)
        except TaskError as exc:errors.append(exc)
    thread=threading.Thread(target=run);thread.start()
    try:
        assert entered.wait(2)
        owner.halt({'request_id':'final-recheck-stop'})
        thread.join(.5)
        assert not thread.is_alive()
        assert errors and not owner.current(engine.ident)['photos']
    finally:release.set();thread.join(3)
    assert not any(e[0]=='light' for e in trace)


def test_budget_expires_without_accepting_late_result_or_releasing_busy_slot(rig,monkeypatch):
    import pi.vision_paired_scan as module
    monkeypatch.setattr(module,'FINAL_VERIFY_SECONDS',.45,raising=False)
    engine,target=setup_photo(rig);rt,owner,task,trace,_=rig
    entered=threading.Event();release=threading.Event();finished=threading.Event();original=rt.perception.perceive
    def slow(*args):
        entered.set()
        try:release.wait(3);return original(*args)
        finally:finished.set()
    rt.perception.perceive=slow
    try:
        with pytest.raises(TaskError,match='复核超时'):engine.verify_target(target)
        assert entered.is_set() and not finished.is_set()
        assert rt.recognition_slots.acquire(blocking=False)
        assert not rt.recognition_slots.acquire(blocking=False)
        rt.recognition_slots.release()
        assert not owner.current(engine.ident)['photos']
    finally:release.set();finished.wait(3)


@pytest.mark.parametrize('description',['找到一个充电宝并瞄准','一个充电宝'])
def test_explicit_one_conflicting_with_all_is_rejected_before_creation(description):
    body=dict(request_id='powerbank-count',description=description,target_kind='other',
              quantity='all',framing_version=2,execution_mode='scan_then_align')
    with pytest.raises(ValueError,match='数量.*冲突'):TaskInput(**body)
    assert TaskInput(**{**body,'quantity':'single'}).target_count==1


def test_stop_between_empty_photos_never_takes_second_photo(rig):
    engine,target=setup_photo(rig);rt,owner,task,trace,_=rig
    rt.perception.perceive=lambda data,goal,sequence,*a:dict(sequence=sequence,detections=[])
    record=owner.record
    def stop(ident,kind,data=None,**kwargs):
        result=record(ident,kind,data,**kwargs)
        if kind=='photo_recheck':owner.halt({'request_id':'stop-between-reviews'})
        return result
    owner.record=stop
    with pytest.raises(TaskError):engine.verify_target(target)
    assert rt.camera.captures==1
    assert not any(e[0]=='light' for e in trace)


def test_three_service_failures_report_service_not_off_center(rig):
    engine,target=setup_photo(rig);rt,owner,task,trace,_=rig
    def unavailable(*args):raise ValueError('provider unavailable')
    rt.perception.perceive=unavailable
    with pytest.raises(TaskError,match='复核服务不可用'):engine.verify_target(target)
    assert rt.camera.captures==3
    assert not any(e[0]=='light' for e in trace)


@pytest.mark.parametrize('exhausted',['time','attempts'])
def test_resumed_exhausted_review_never_moves_before_rejecting(rig,exhausted):
    engine,target=setup_photo(rig);rt,owner,task,trace,_=rig
    if exhausted=='time':target['verification_started_at']=time.time()-60
    else:target.update(verification_attempt=3,verification_reason='not_detected')
    with pytest.raises(TaskError):engine.verify_target(target)
    assert not any(e[0] in ('move','capture','light') for e in trace)


def test_voice_terminal_reason_distinguishes_missing_target(monkeypatch):
    import pi.vision_client as module
    class Inline:
        def __init__(self,target,**kwargs):self.target=target
        def start(self):self.target()
    monkeypatch.setattr(module,'Thread',Inline)
    client=module.VisionClient()
    client.request=lambda *a:{'state':'failed','events':[
        {'sequence':1,'kind':'photo_recheck','data':{'retrying':True}},
        {'sequence':2,'kind':'target_failed','data':{'reason':'最终照片未识别到目标，未亮灯'}}]}
    client.watch('final-recheck-voice',renew=False)
    assert client.poll_message()=='目标未识别到，未亮灯。'
    assert client.poll_message() is None
    client.close()


def test_cloud_telemetry_has_error_class_and_status_without_payload(monkeypatch,caplog):
    import httpx
    from fastapi.testclient import TestClient
    from english_class.vision_cloud import create_app
    from tests.test_visibot_cloud import config,request
    config(monkeypatch)
    def unavailable(req):return httpx.Response(503,json={'error':'primary-private-key secret image contents'})
    with TestClient(create_app(transport=httpx.MockTransport(unavailable))) as client:
        response=client.post('/perceive',json=request(),headers={'Authorization':'Bearer gateway-private-token-test'})
    assert response.status_code==502
    messages=[r.getMessage() for r in caplog.records if r.name=='english_class.vision_cloud']
    assert len(messages)==2
    assert all('elapsed_ms=' in m and 'status=503' in m and 'HTTPStatusError' in m for m in messages)
    assert all('private-key' not in m and 'image contents' not in m and 'private-token' not in m for m in messages)
