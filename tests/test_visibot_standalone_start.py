"""Standalone voice setup with HTTP-only test doubles; no physical devices."""
import json
import threading
import time

import httpx
import pytest

from pi.vision_client import VisionClient
from pi.visibot_prompts import PROMPTS


def client(monkeypatch, *, ready=True, opened=False, fresh=True, occupied=False, failure=False, task=None):
    monkeypatch.setenv('VISION_WEB_TOKEN','standalone-test-owner-token')
    state={'execution_ready':ready,'calibrated':ready,'camera_active':opened,'camera_fresh':opened and fresh}
    calls=[]
    def transport(req):
        body=json.loads(req.content) if req.content else None
        calls.append((req.method,req.url.path,body))
        if req.url.path=='/api/operator':
            assert not body.get('takeover') and not body.get('idle_takeover')
            return httpx.Response(200,json={'operator':not occupied,'occupied':occupied})
        if req.url.path=='/api/status':return httpx.Response(200,json=state)
        if req.url.path=='/api/tasks' and req.method=='GET':return httpx.Response(200,json={'tasks':[task] if task else []})
        if req.url.path=='/api/camera':
            if failure:return httpx.Response(503,json={'detail':'camera failed'})
            state.update(camera_active=body['on'],camera_fresh=body['on'] and fresh)
            return httpx.Response(200,json=state)
        if req.url.path=='/api/tasks':return httpx.Response(201,json={'task_id':'standalone-goal','state':'queued'})
        if req.url.path.endswith('/control'):
            result={'task_id':task['task_id'] if task else 'standalone-goal','state':'paused' if body['action']=='pause' else 'running'}
            if task:task.update(state=result['state'])
            return httpx.Response(200,json=result)
        if req.url.path=='/api/stop':return httpx.Response(200,json={'stopping':False})
        if req.url.path=='/api/commands':return httpx.Response(200,json={'message':'操作已完成。'})
        pytest.fail('unexpected '+req.url.path)
    obj=VisionClient(transport=httpx.MockTransport(transport));obj.watch=lambda ident:None
    return obj,state,calls


def test_closed_camera_opens_and_starts_without_browser(monkeypatch):
    v,s,calls=client(monkeypatch)
    assert v.task_text('找到手机')=='收到，开始全范围查找。'
    paths=[p for _,p,_ in calls]
    assert paths.index('/api/camera')<next(i for i,(m,p,b) in enumerate(calls) if p=='/api/tasks' and m=='POST')
    assert sum(p=='/api/camera' for p in paths)==1


@pytest.mark.parametrize('ready,occupied,failed,expected',[
    (False,False,False,'请先确认位置和安全范围。'),
    (True,True,False,'设备已占用，请稍后再试。'),
    (True,False,True,'相机开启失败，请检查设备。'),
])
def test_unavailable_preparation_never_creates_or_moves(monkeypatch,ready,occupied,failed,expected):
    v,s,calls=client(monkeypatch,ready=ready,occupied=occupied,failure=failed)
    assert v.task_text('找到手机')==expected
    assert not any(m=='POST' and (p=='/api/tasks' or p=='/api/commands') for m,p,b in calls)
    if not ready or occupied:assert not any(p=='/api/camera' for m,p,b in calls)


def test_camera_without_fresh_frame_times_out_without_task(monkeypatch):
    v,s,calls=client(monkeypatch,fresh=False)
    v.camera_wait_seconds=.05
    assert v.task_text('找到手机')=='画面未就绪，请稍后重试。'
    assert not any(m=='POST' and p=='/api/tasks' for m,p,b in calls)
    assert sum(p=='/api/camera' for m,p,b in calls)==1


def test_stop_while_waiting_for_frame_prevents_create(monkeypatch):
    v,s,calls=client(monkeypatch,fresh=False)
    valid=threading.Event();valid.set();result=[]
    def run():
        with v.dispatch_scope(valid.is_set,1):result.append(v.task_text('找到手机'))
    worker=threading.Thread(target=run);worker.start()
    until=time.monotonic()+1
    while not any(p=='/api/camera' for m,p,b in calls) and time.monotonic()<until:time.sleep(.005)
    valid.clear()
    with v.dispatch_scope(lambda:True,2):v.task_text('停止任务')
    worker.join(1)
    assert not worker.is_alive()
    assert any(p=='/api/stop' for m,p,b in calls)
    assert not any(m=='POST' and p=='/api/tasks' for m,p,b in calls)


def test_manual_move_never_treats_boot_software_position_as_trusted(monkeypatch):
    v,s,calls=client(monkeypatch,ready=False)
    assert v.execute({'direction':'center','angle':0,'actions':['move']})=='请先确认位置和安全范围。'
    assert not any(p=='/api/commands' for m,p,b in calls)


@pytest.mark.parametrize('opened',[False,True])
def test_explicit_camera_open_does_not_require_known_motor_position(monkeypatch,opened):
    v,state,calls=client(monkeypatch,ready=False,opened=opened)
    assert v.task_text('打开摄像头')==PROMPTS['camera_on']
    assert state['camera_active'] is True and state['camera_fresh'] is True
    assert not state['calibrated'] and not state['execution_ready']
    assert [body for method,path,body in calls if path=='/api/camera']==([] if opened else [{'on':True}])
    assert not any(method=='POST' and (path=='/api/tasks' or path.endswith('/control') or path=='/api/commands') for method,path,body in calls)


def test_explicit_camera_close_only_closes_camera(monkeypatch):
    v,state,calls=client(monkeypatch,ready=False,opened=True)
    assert v.task_text('关闭镜头')==PROMPTS['camera_closed']
    assert state['camera_active'] is False
    assert [body for method,path,body in calls if path=='/api/camera']==[{'on':False}]
    assert not any(path in ('/api/stop','/api/commands') or path.endswith('/control') for method,path,body in calls)


@pytest.mark.parametrize('busy_field',['active_task','operation_in_progress'])
def test_voice_camera_close_refuses_active_task_or_inflight_operation(monkeypatch,busy_field):
    v,state,calls=client(monkeypatch,opened=True)
    state[busy_field]={'task_id':'active-goal'} if busy_field=='active_task' else True
    assert v.task_text('关闭相机')==PROMPTS['need_stop']
    assert state['camera_active'] is True
    assert not any(path in ('/api/camera','/api/stop','/api/commands') for method,path,body in calls)


def test_capture_only_unknown_position_opens_camera_without_permitting_move(monkeypatch):
    v,state,calls=client(monkeypatch,ready=False)
    assert v.execute({'actions':['capture']})==PROMPTS['manual_done']
    commands=[body for method,path,body in calls if path=='/api/commands']
    assert len(commands)==1 and commands[0]['steps']==[{'action':'capture'}]
    assert state['camera_active'] is True and not state['execution_ready']
    assert v.execute({'actions':['move','capture'],'direction':'left','angle':10})==PROMPTS['not_ready']
    assert v.execute({'actions':['move'],'direction':'center','angle':0})==PROMPTS['not_ready']
    assert sum(path=='/api/commands' for method,path,body in calls)==1


@pytest.mark.parametrize('initial,text,action,mode,expected',[
    ('queued','开始已选任务','start','scan_then_align','task_resumed'),
    ('interrupted','开始已选任务','restart','scan_then_align','task_resumed'),
    ('paused','开始已选任务','resume',None,'task_resumed'),
    ('running','暂停任务','pause',None,'task_paused'),
    ('paused','继续任务','resume',None,'task_resumed'),
])
def test_selected_task_controls_prepare_camera_only_before_execution(monkeypatch,initial,text,action,mode,expected):
    task={'task_id':'selected-goal','state':initial,'goal':{'target_kind':'other','execution_mode':'paired_scan_as_you_go'}}
    v,state,calls=client(monkeypatch,task=task)
    assert v.task_text(text)==PROMPTS[expected]
    controls=[body for method,path,body in calls if path.endswith('/control')]
    assert len(controls)==1 and controls[0]['action']==action
    assert controls[0].get('execution_mode')==mode
    assert not any(method=='POST' and path=='/api/tasks' for method,path,body in calls)
    if action=='pause':assert not any(path=='/api/camera' for method,path,body in calls)
    else:
        assert state['camera_fresh'] is True
        assert next(i for i,(_,path,_) in enumerate(calls) if path=='/api/camera')<next(i for i,(_,path,_) in enumerate(calls) if path.endswith('/control'))


def test_selected_start_unknown_position_does_not_open_camera_or_send_start(monkeypatch):
    task={'task_id':'selected-goal','state':'queued','goal':{'target_kind':'other'}}
    v,state,calls=client(monkeypatch,ready=False,task=task)
    assert v.task_text('开始已选任务')==PROMPTS['not_ready']
    assert task['state']=='queued'
    assert not any(path=='/api/camera' or path.endswith('/control') for method,path,body in calls)


@pytest.mark.parametrize('task_state',['running','paused','stopping','interrupted','awaiting_confirmation'])
def test_camera_close_endpoint_cannot_bypass_owned_task(tmp_path,task_state):
    """Exercise the real runtime fence, including clients bypassing voice checks."""
    from pi.visibot import TaskCoordinator, TaskStore, TaskError
    from pi.vision_runtime import Runtime
    class Hardware:
        web_calibrated=False;x=y=0
        def execute(self,*args,**kwargs):pytest.fail('test must never move hardware')
    owner=TaskCoordinator(TaskStore(tmp_path/'camera-close.sqlite','standalone-camera'),Hardware())
    runtime=Runtime(owner,tmp_path)
    task=owner.create(dict(request_id='camera-close-owned',description='找手机',target_kind='other',quantity='all'))
    owner.record(task['task_id'],'test-state',state=task_state)
    seen=[]
    runtime.camera.call=lambda body:seen.append(body)
    runtime.camera_active=True
    try:
        with pytest.raises(TaskError,match='任务占用'):runtime.camera_control(False)
        assert runtime.camera_active is True and not seen
        assert owner.current(task['task_id'])['state']==task_state
    finally:runtime.close()
