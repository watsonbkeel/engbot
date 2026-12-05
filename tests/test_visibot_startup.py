"""Boot readiness must come from feedback, never software zero or a move."""
import json
import time
from threading import Event
from unittest.mock import Mock

import httpx
import pytest

from pi.vision import Vision
from pi.visibot import TaskCoordinator, TaskStore
from pi.vision_runtime import Runtime
from pi.vision_client import VisionClient, VisionControlError

PROFILE = dict(mode='bounded', x=-50, y=0, x_min=-110, x_max=10, y_min=-5, y_max=20,
               x_sign=1, y_sign=-1, min_step=1, max_step=10, measured=False,
               range_confirmed=True, directions_confirmed=True)

@pytest.fixture
def boot(tmp_path, monkeypatch):
    monkeypatch.setenv('VISION_HOME_FILE', str(tmp_path/'vision-home.json'))
    monkeypatch.setenv('VISION_STARTUP_CHECK', 'pan_tilt_feedback')
    (tmp_path/'vision-home.json').write_text('{"x":-50,"y":0}')
    (tmp_path/'vision-calibration.json').write_text(json.dumps(PROFILE))
    vision=Vision();vision._hardware=Mock(side_effect=AssertionError('boot must not move'))
    runtime=Runtime(TaskCoordinator(TaskStore(tmp_path/'tasks.db','camera'),vision),tmp_path)
    yield runtime
    runtime.close()


def run_check(runtime):
    runtime.start_startup_check()
    if runtime.startup_thread:runtime.startup_thread.join(2)
    return runtime.status()


def test_saved_range_and_real_position_restore_readiness_without_actions(boot, monkeypatch):
    from pi import vision_startup
    reader=Mock(return_value={'pan':-49.58,'tilt':.09})
    monkeypatch.setattr(vision_startup,'read_position',reader)
    before=boot.calibration.path.read_bytes()
    result=run_check(boot)
    assert result['execution_ready'] is True
    assert result['startup_check']['state']=='ready'
    assert result['startup_check']['position']=={'pan':-49.58,'tilt':.09}
    assert (boot.vision.x,boot.vision.y)==(-50,0)
    assert boot.calibration.path.read_bytes()==before
    assert boot.camera.process is None and not boot.camera_active
    boot.vision._hardware.assert_not_called()
    boot.start_startup_check();assert reader.call_count==1


def test_disabled_startup_never_reads_hardware(boot, monkeypatch):
    monkeypatch.delenv('VISION_STARTUP_CHECK')
    from pi import vision_startup
    monkeypatch.setattr(vision_startup,'read_position',Mock(side_effect=AssertionError('disabled')))
    assert run_check(boot)['startup_check']['state']=='disabled'
    assert not boot.vision.web_calibrated


@pytest.mark.parametrize('fault', ['no_profile','no_home','bad_home','outside','invalid','servo_error'])
def test_invalid_or_unconfirmed_boot_does_not_become_ready(boot, monkeypatch,fault):
    from pi import vision_startup
    if fault=='no_profile':boot.calibration.profile=None
    if fault=='no_home':boot.vision.home_file.unlink()
    if fault=='bad_home':boot.vision.home_file.write_text('{"x":100,"y":0}')
    reader=Mock(return_value={'pan':-111 if fault=='outside' else -50,'tilt':True if fault=='invalid' else 0})
    if fault=='servo_error':reader.side_effect=vision_startup.StartupError('servo_error')
    monkeypatch.setattr(vision_startup,'read_position',reader)
    status=run_check(boot)
    assert status['startup_check']['state']=='failed'
    assert not status['execution_ready'] and not boot.vision.web_calibrated
    if fault in ('no_profile','no_home','bad_home'):reader.assert_not_called()


@pytest.mark.parametrize('interrupt',['stop','close'])
def test_late_feedback_cannot_revive_stopped_or_closed_runtime(boot,monkeypatch,interrupt):
    from pi import vision_startup
    entered,release=Event(),Event()
    def read(_):
        entered.set();assert release.wait(2);return {'pan':-50,'tilt':0}
    monkeypatch.setattr(vision_startup,'read_position',read)
    boot.start_startup_check();assert entered.wait(1)
    assert boot.status()['startup_check']['state']=='checking'
    if interrupt=='stop':boot.owner.halt({'request_id':'stop-startup-123'})
    else:boot.closed.set()
    release.set();boot.startup_thread.join(2)
    assert not boot.status()['execution_ready']
    assert not boot.owner.manual_inflight


def test_boot_does_not_resume_recovered_task(boot,monkeypatch):
    from pi import vision_startup
    task=boot.owner.create(dict(request_id='create-startup',description='红气球',target_kind='red_balloon',quantity='single'))
    boot.owner.recover()
    before=boot.owner.history()
    monkeypatch.setattr(vision_startup,'read_position',lambda _:dict(pan=-50,tilt=0))
    assert run_check(boot)['execution_ready']
    assert boot.owner.history()==before
    assert boot.thread is None


@pytest.mark.parametrize('failure', [None,'servo_error','unstable','missing','nonfinite','no_diagnostics'])
def test_serial_feedback_requires_stable_real_axes_and_diagnostics(failure):
    from pi.vision_startup import collect_position,StartupError
    class Clock:
        now=0
        def monotonic(self):return self.now
    clock=Clock()
    class Port:
        calls=[];n=0
        def write(self,raw):self.calls.append(json.loads(raw));return len(raw)
        def readline(self,size):
            clock.now+=.1;self.n+=1
            if self.n==1 and failure!='no_diagnostics':return b'{"T":4,"cmd":2}\n'
            if failure=='servo_error' and self.n==8:return b'{"T":1005,"id":2,"status":0}\n'
            frame={'T':1001,'pan':-50+(self.n%2*3 if failure=='unstable' else 0),'tilt':0}
            if failure=='missing':frame={'T':1001,'r':0,'p':0,'y':0}
            if failure=='nonfinite':frame['pan']=float('nan')
            return json.dumps(frame).encode()+b'\n'
        def reset_input_buffer(self):pass
    port=Port()
    if failure:
        with pytest.raises(StartupError):collect_position(port,clock=clock.monotonic)
    else:assert collect_position(port,clock=clock.monotonic)=={'pan':-50.,'tilt':0.}
    assert set(c['T'] for c in port.calls)<={137,605,143,4,130}
    assert port.calls[:4]==[{'T':137,'s':0,'y':0},{'T':605,'cmd':1},{'T':143,'cmd':1},{'T':4,'cmd':2}]
    assert port.calls[-2:]==[{'T':143,'cmd':0},{'T':605,'cmd':2}]


def test_voice_waits_for_startup_then_opens_camera(monkeypatch):
    monkeypatch.setenv('VISION_WEB_TOKEN','startup-test-token')
    statuses=iter([{'execution_ready':False,'startup_check':{'state':'checking'}},
                   {'execution_ready':True,'camera_active':False}])
    calls=[]
    def handler(req):
        calls.append((req.method,req.url.path))
        if req.url.path=='/api/status':return httpx.Response(200,json=next(statuses))
        if req.url.path=='/api/operator':return httpx.Response(200,json={'operator':True})
        if req.url.path=='/api/camera':return httpx.Response(200,json={'execution_ready':True,'camera_active':True,'camera_fresh':True})
        pytest.fail(req.url.path)
    c=VisionClient(transport=httpx.MockTransport(handler))
    try:assert c.prepare_camera()['execution_ready']
    finally:c.close()
    assert calls.count(('POST','/api/camera'))==1


@pytest.mark.parametrize('code,expected',[('servo_error','舵机反馈异常，请检查接线。'),('outside_range','当前位置超出已保存范围。')])
def test_voice_reports_specific_boot_failure(monkeypatch,code,expected):
    monkeypatch.setenv('VISION_WEB_TOKEN','startup-test-token')
    c=VisionClient(transport=httpx.MockTransport(lambda _:httpx.Response(200,json={
        'execution_ready':False,'startup_check':{'state':'failed','code':code,'message':'do not speak arbitrary server input'}})))
    try:
        with pytest.raises(VisionControlError,match=expected):c.prepare_camera()
    finally:c.close()


def test_voice_stop_interrupts_startup_wait(monkeypatch):
    monkeypatch.setenv('VISION_WEB_TOKEN','startup-test-token')
    c=VisionClient(transport=httpx.MockTransport(lambda _:httpx.Response(200,json={'execution_ready':False,'startup_check':{'state':'checking'}})))
    checks=iter([True,True,False])
    c.dispatch_context.value=(lambda:next(checks,False),)
    try:
        with pytest.raises(VisionControlError,match='停止'):c.prepare_camera()
    finally:c.close()


def test_api_lifespan_runs_check_once_and_get_is_passive(boot,monkeypatch):
    from fastapi.testclient import TestClient
    from pi.vision_api import create_app
    from pi import vision_startup
    monkeypatch.setenv('VISION_UNIFIED_CONTROL','1')
    monkeypatch.setenv('VISION_TASK_DB',str(boot.calibration.path.parent/'api.db'))
    reader=Mock(return_value={'pan':-50.,'tilt':0.})
    monkeypatch.setattr(vision_startup,'read_position',reader)
    app=create_app(boot.vision,'startup-private-test-token')
    with TestClient(app) as client:
        app.state.runtime.startup_thread.join(2)
        assert client.get('/api/status').status_code==401
        for _ in range(2):
            status=client.get('/api/status',headers={'Authorization':'Bearer startup-private-test-token'}).json()
            assert status['execution_ready'] and status['startup_check']['state']=='ready'
        assert reader.call_count==1
        boot.vision._hardware.assert_not_called()
