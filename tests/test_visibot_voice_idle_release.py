"""Voice lease cleanup is idle-only and never repeats camera/motor operations."""
import json

import httpx
import pytest

from pi.vision_client import VisionClient
from pi.visibot_prompts import PROMPTS
from tests.test_visibot_voice_control import owner_api,headers  # noqa: F401


class Owner:
    def __init__(self,ready=True,release_failed=False):
        self.owner=None;self.ready=ready;self.release_failed=release_failed
        self.task_state=None;self.calls=[];self.opened=True

    def answer(self,request):
        body=json.loads(request.content) if request.content else None
        client=request.headers['X-Vision-Client'];path=request.url.path
        self.calls.append((request.method,path,body,client))
        if path=='/api/operator':
            if body.get('release'):
                if self.release_failed:return httpx.Response(503,json={})
                if self.owner==client:
                    if self.task_state in ('queued','running','paused','stopping','interrupted','awaiting_confirmation'):
                        return httpx.Response(409,json={})
                    self.owner=None
            elif self.owner in (None,client):self.owner=client
            return httpx.Response(200,json={'operator':self.owner==client,'occupied':self.owner is not None})
        if path=='/api/status':
            return httpx.Response(200,json={
                'execution_ready':self.ready,'camera_active':self.opened,'camera_fresh':self.opened,
                'active_task':None,'operation_in_progress':False,'lights_on':False,
                'operator':{'operator':self.owner==client,'occupied':self.owner is not None},
            })
        if path=='/api/tasks':return httpx.Response(200,json={'tasks':[]})
        if path=='/api/tasks/short-task':return httpx.Response(200,json={'state':self.task_state,'events':[]})
        if path=='/api/camera':self.opened=body['on'];return httpx.Response(200,json={'camera_active':self.opened})
        if path=='/api/commands':return httpx.Response(200,json={'ok':True})
        if path=='/api/stop':return httpx.Response(200,json={'stopping':False})
        pytest.fail('unexpected '+path)


def voice(monkeypatch,**kwargs):
    monkeypatch.setenv('VISION_WEB_TOKEN','voice-idle-release-test-token')
    owner=Owner(**kwargs)
    return VisionClient(transport=httpx.MockTransport(owner.answer)),owner


@pytest.mark.parametrize('kind',['goal','manual'])
def test_preparation_failure_releases_voice_lease_immediately(monkeypatch,kind):
    client,owner=voice(monkeypatch,ready=False)
    result=(client.task_text('找到手机') if kind=='goal' else client.execute({'actions':['move'],'direction':'left','angle':10}))
    assert result==PROMPTS['not_ready'] and owner.owner is None
    assert not any(path=='/api/commands' for _,path,_,_ in owner.calls)
    assert [body for _,path,body,_ in owner.calls if path=='/api/operator'][-1]=={'release':True}


@pytest.mark.parametrize('text',['打开摄像头','关闭摄像头'])
def test_finished_camera_action_allows_next_client_without_takeover(monkeypatch,text):
    client,owner=voice(monkeypatch)
    assert client.task_text(text)==PROMPTS['camera_on' if text.startswith('打开') else 'camera_closed']
    assert owner.owner is None
    next_client=VisionClient(transport=client.transport)
    next_client.acquire_control()
    assert owner.owner==next_client.client_id


@pytest.mark.parametrize('release_failed',[False,True])
def test_manual_success_is_not_repeated_or_changed_by_release_failure(monkeypatch,release_failed):
    client,owner=voice(monkeypatch,release_failed=release_failed)
    assert client.execute({'actions':['move'],'direction':'left','angle':10})==PROMPTS['manual_done']
    assert client.last_error is None
    assert sum(path=='/api/commands' for _,path,_,_ in owner.calls)==1
    assert sum(path=='/api/operator' and body=={'release':True} for _,path,body,_ in owner.calls)==1
    if not release_failed:assert owner.owner is None


@pytest.mark.parametrize('state',['completed','failed','stopped','deleted'])
@pytest.mark.parametrize('foreign',[False,True])
def test_terminal_watcher_releases_only_its_own_lease(monkeypatch,state,foreign):
    import pi.vision_client as module
    class Inline:
        def __init__(self,target,**kwargs):self.target=target
        def start(self):self.target()
    monkeypatch.setattr(module,'Thread',Inline)
    client,owner=voice(monkeypatch);client.acquire_control();owner.task_state=state
    if foreign:owner.owner='browser-new-owner'
    client.watch('short-task')
    assert owner.owner==('browser-new-owner' if foreign else None)
    releases=[call for call in owner.calls if call[1]=='/api/operator' and call[2]=={'release':True}]
    assert len(releases)==1 and releases[0][3]==client.client_id


def test_terminal_watcher_closes_idle_camera_before_releasing_voice_lease(monkeypatch):
    import pi.vision_client as module
    class Inline:
        def __init__(self,target,**kwargs):self.target=target
        def start(self):self.target()
    monkeypatch.setattr(module,'Thread',Inline)
    client,owner=voice(monkeypatch);client.acquire_control();owner.task_state='completed'
    client.watch('short-task')
    cleanup=[(path,body) for _,path,body,_ in owner.calls if path in ('/api/status','/api/camera','/api/operator')]
    close_index=cleanup.index(('/api/camera',{'on':False}))
    release_index=cleanup.index(('/api/operator',{'release':True}))
    assert close_index<release_index
    assert owner.opened is False and owner.owner is None


@pytest.mark.parametrize('state',['paused','interrupted','awaiting_confirmation'])
def test_unfinished_watcher_does_not_release_voice_lease(monkeypatch,state):
    import pi.vision_client as module
    class Inline:
        def __init__(self,target,**kwargs):self.target=target
        def start(self):self.target()
    monkeypatch.setattr(module,'Thread',Inline)
    client,owner=voice(monkeypatch);client.acquire_control();owner.task_state=state
    client.watch('short-task')
    assert owner.owner==client.client_id
    assert not any(body=={'release':True} for _,path,body,_ in owner.calls if path=='/api/operator')


def test_old_cleanup_cannot_release_a_newer_voice_operation_lease(monkeypatch):
    client,owner=voice(monkeypatch);client.acquire_control();old=client._lease_generation
    client.acquire_control();client.release_idle_control(old)
    assert owner.owner==client.client_id
    assert not any(body=={'release':True} for _,path,body,_ in owner.calls if path=='/api/operator')


def test_cleanup_never_waits_behind_an_inflight_claim_and_delays_stop_reply(monkeypatch):
    import threading
    client,owner=voice(monkeypatch);client.acquire_control();generation=client._lease_generation
    entered=threading.Event();release=threading.Event();done=threading.Event()
    def claim_inflight():
        with client._lease_lock:entered.set();release.wait(2)
    holder=threading.Thread(target=claim_inflight);holder.start();assert entered.wait(1)
    cleanup=threading.Thread(target=lambda:(client.release_idle_control(generation),done.set()))
    try:
        cleanup.start()
        assert done.wait(.2),'best effort cleanup must not wait behind a slow claim'
    finally:release.set();holder.join(1);cleanup.join(1)


def real_voice(owner_api):
    web,app,vision=owner_api;calls=[]
    def forward(request):
        calls.append((request.method,request.url.path,json.loads(request.content) if request.content else None))
        result=web.request(request.method,request.url.path,headers=dict(request.headers),content=request.content)
        return httpx.Response(result.status_code,json=result.json())
    return VisionClient(transport=httpx.MockTransport(forward)),calls


@pytest.mark.parametrize('kind',['goal','manual','camera_on'])
def test_real_owner_is_available_immediately_after_idle_voice_operation(owner_api,kind):
    web,app,vision=owner_api
    app.state.runtime.status=lambda:{'execution_ready':False,'camera_active':True,'camera_fresh':True}
    client,calls=real_voice(owner_api)
    result=(client.execute({'actions':['move'],'direction':'left','angle':10}) if kind=='manual' else
            client.task_text('打开摄像头' if kind=='camera_on' else '找到手机'))
    assert result==PROMPTS['camera_on' if kind=='camera_on' else 'not_ready']
    next_owner=web.post('/api/operator',headers=headers('next-browser-client'),json={})
    assert next_owner.status_code==200 and next_owner.json()['operator'] is True
    assert sum(path=='/api/operator' and body=={'release':True} for _,path,body in calls)==1


def test_real_very_short_task_terminal_cleanup_does_not_leak_lease(owner_api,monkeypatch):
    import pi.vision_client as module
    class Inline:
        def __init__(self,target,**kwargs):self.target=target
        def start(self):self.target()
    monkeypatch.setattr(module,'Thread',Inline)
    web,app,vision=owner_api;vision.web_calibrated=True
    app.state.runtime.status=lambda:{'execution_ready':True,'camera_active':True,'camera_fresh':True}
    def start(ident,**kwargs):
        app.state.coordinator.begin(ident)
        app.state.coordinator.record(ident,'instant-completion',state='completed')
        return {'task_id':ident,'state':'running'}
    app.state.runtime.start=start
    client,calls=real_voice(owner_api)
    assert client.task_text('找到手机')==PROMPTS['accepted_all']
    next_owner=web.post('/api/operator',headers=headers('next-browser-client'),json={})
    assert next_owner.status_code==200 and next_owner.json()['operator'] is True
    assert sum(path=='/api/operator' and body=={'release':True} for _,path,body in calls)==1
