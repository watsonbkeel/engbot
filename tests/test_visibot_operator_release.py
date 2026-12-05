"""Explicit owner release uses real API state and never hardware."""
import json
import pytest

from tests.test_visibot_voice_control import owner_api, headers
from tests.test_visibot_public import relay, PARENT


@pytest.mark.parametrize('body',[{'release':'true'},{'release':1},{'release':None},
    {'release':True,'takeover':True},{'release':True,'idle_takeover':True},
    {'release':True,'unknown':False}])
def test_release_request_is_strict_and_mutually_exclusive(owner_api,body):
    web,app,vision=owner_api;h=headers('release-browser-owner')
    web.post('/api/operator',headers=h,json={})
    assert web.post('/api/operator',headers=h,json=body).status_code==422
    assert app.state.runtime.operator.view('release-browser-owner')['operator'] is True


def test_idle_owner_release_allows_normal_voice_claim_without_takeover(owner_api):
    web,app,vision=owner_api;h=headers('release-browser-owner')
    web.post('/api/operator',headers=h,json={})
    released=web.post('/api/operator',headers=h,json={'release':True})
    assert released.status_code==200
    assert released.json()=={'operator':False,'occupied':False,'controller':None,'remaining_seconds':0.0}
    assert web.post('/api/operator',headers=headers('release-voice-owner'),json={}).json()['operator'] is True
    assert app.state.runtime.camera.process is None


def test_foreign_and_duplicate_release_never_clear_or_extend_new_owner(owner_api):
    web,app,vision=owner_api;old=headers('release-old-browser');new=headers('release-new-voice')
    web.post('/api/operator',headers=old,json={})
    assert web.post('/api/operator',headers=old,json={'release':True}).status_code==200
    assert not web.post('/api/operator',headers=old,json={'release':True}).json()['occupied']
    web.post('/api/operator',headers=new,json={})
    until=app.state.runtime.operator.until
    foreign=web.post('/api/operator',headers=old,json={'release':True})
    assert foreign.status_code==200 and foreign.json()['occupied'] and not foreign.json()['operator']
    assert app.state.runtime.operator.view('release-new-voice')['operator'] is True
    assert app.state.runtime.operator.until==until


@pytest.mark.parametrize('state',['queued','running','paused','stopping','interrupted','awaiting_confirmation'])
def test_current_owner_cannot_release_unfinished_task_including_unstarted_goal(owner_api,state):
    web,app,vision=owner_api;h=headers('release-browser-owner')
    web.post('/api/operator',headers=h,json={})
    task=app.state.coordinator.create(dict(request_id='release-protected-goal',description='找手机',target_kind='other',quantity='all'))
    if state!='queued':app.state.coordinator.record(task['task_id'],'test-state',state=state)
    until=app.state.runtime.operator.until
    response=web.post('/api/operator',headers=h,json={'release':True})
    assert response.status_code==409
    assert app.state.runtime.operator.view('release-browser-owner')['operator'] is True
    assert app.state.runtime.operator.until==until
    assert app.state.coordinator.current(task['task_id'])['state']==state


@pytest.mark.parametrize('kind',['inflight','manual_inflight'])
def test_current_owner_cannot_release_during_inflight_hardware(owner_api,kind):
    web,app,vision=owner_api;h=headers('release-browser-owner')
    web.post('/api/operator',headers=h,json={})
    owner=app.state.coordinator
    setattr(owner,kind,'owned-goal' if kind=='inflight' else True)
    try:
        assert web.post('/api/operator',headers=h,json={'release':True}).status_code==409
        assert app.state.runtime.operator.view('release-browser-owner')['operator'] is True
    finally:setattr(owner,kind,None if kind=='inflight' else False)


def test_release_without_client_identity_cannot_clear_owner(owner_api):
    web,app,vision=owner_api;web.post('/api/operator',headers=headers('release-browser-owner'),json={})
    h={'Authorization':'Bearer voice-test-private-control-token'}
    assert web.post('/api/operator',headers=h,json={'release':True}).status_code==422
    assert app.state.runtime.operator.view('release-browser-owner')['operator'] is True


def test_relay_forwards_explicit_release_with_client_and_no_extra_fields(relay):
    web,seen=relay
    response=web.post('/api/vision/devices/camera-a/operator?student_id=s001',
                      headers={**PARENT,'X-Vision-Client':'release-browser-owner'},json={'release':True})
    assert response.status_code==200
    assert json.loads(seen[-1].content)=={'release':True}
    assert seen[-1].headers['X-Vision-Client']=='release-browser-owner'


@pytest.mark.parametrize('body',[{'release':'true'},{'release':1},{'release':True,'idle_takeover':True}])
def test_relay_rejects_invalid_release_before_upstream(relay,body):
    web,seen=relay
    assert web.post('/api/vision/devices/camera-a/operator?student_id=s001',headers=PARENT,json=body).status_code==422
    assert not seen


def operator_message(socket):
    while True:
        message=socket.receive_json()
        if message.get('type')=='operator':return message['payload']


def test_websocket_viewer_stays_viewer_and_idle_heartbeat_cannot_renew_owner(owner_api):
    web,app,vision=owner_api;runtime=app.state.runtime
    clock=[0.];runtime.operator.clock=lambda:clock[0]
    h=headers('release-browser-owner')
    web.post('/api/operator',headers=h,json={})
    with web.websocket_connect('/api/live') as socket:
        socket.send_json({'type':'hello','token':'voice-test-private-control-token',
                          'client_id':'release-browser-owner','control':False})
        assert operator_message(socket)['operator']
        until=runtime.operator.until
        clock[0]=10
        socket.send_json({'type':'heartbeat'})
        # An invalid control reply is a deterministic barrier behind heartbeat.
        socket.send_json({'type':'claim','release':'invalid'})
        assert 'error' in operator_message(socket)
        assert runtime.operator.until==until
        task=app.state.coordinator.create(dict(request_id='heartbeat-queued-goal',description='找手机',target_kind='other',quantity='all'))
        clock[0]=20
        socket.send_json({'type':'heartbeat','task_id':task['task_id']})
        socket.send_json({'type':'claim','release':'invalid'})
        assert 'error' in operator_message(socket)
        assert runtime.operator.until==50
    assert runtime.camera.process is None


def test_websocket_explicit_release_preserves_viewer_and_refuses_queued_task(owner_api):
    web,app,vision=owner_api;runtime=app.state.runtime
    with web.websocket_connect('/api/live') as socket:
        socket.send_json({'type':'hello','token':'voice-test-private-control-token',
                          'client_id':'release-browser-owner','control':False})
        assert not operator_message(socket)['occupied']
        socket.send_json({'type':'claim'})
        assert operator_message(socket)['operator']
        task=app.state.coordinator.create(dict(request_id='websocket-release-queued',description='找手机',target_kind='other',quantity='all'))
        socket.send_json({'type':'claim','release':True})
        blocked=operator_message(socket)
        assert blocked['operator'] and 'error' in blocked
        app.state.coordinator.control(task['task_id'],dict(request_id='websocket-release-stop',action='stop'))
        socket.send_json({'type':'claim','release':True})
        assert not operator_message(socket)['occupied']
        assert app.state.coordinator.current(task['task_id'])['state']=='stopped'


def test_release_rechecks_voice_epoch_after_waiting_for_owner_lock(owner_api,monkeypatch):
    import threading
    web,app,vision=owner_api;runtime=app.state.runtime;owner=app.state.coordinator
    h={**headers('voice-release-same'),'X-Vision-Voice-Epoch':'1','X-Vision-Device':'camera'}
    assert web.post('/api/operator',headers=h,json={}).json()['operator']
    arrived=threading.Event();result=[];validate=runtime.operator.validate_client
    def observed(client):
        validate(client)
        if threading.current_thread().name!='MainThread':arrived.set()
    monkeypatch.setattr(runtime.operator,'validate_client',observed)
    def old_release():result.append(web.post('/api/operator',headers=h,json={'release':True}))
    with owner.lock:
        thread=threading.Thread(target=old_release);thread.start()
        assert arrived.wait(2)
        renewed=web.post('/api/operator',headers={**h,'X-Vision-Voice-Epoch':'2'},json={})
        assert renewed.json()['operator']
    thread.join(2)
    assert not thread.is_alive()
    assert result[0].status_code==409
    assert runtime.operator.view('voice-release-same')['operator'] is True


def test_renew_never_claims_expired_or_foreign_lease(owner_api):
    web,app,vision=owner_api;runtime=app.state.runtime;clock=[0.];runtime.operator.clock=lambda:clock[0]
    owner_h=headers('renew-original-owner');foreign_h=headers('renew-foreign-owner')
    assert web.post('/api/operator',headers=owner_h,json={}).json()['operator']
    until=runtime.operator.until
    foreign=web.post('/api/operator',headers=foreign_h,json={'renew':True})
    assert foreign.status_code==200 and not foreign.json()['operator']
    assert runtime.operator.until==until
    clock[0]=10
    renewed=web.post('/api/operator',headers=owner_h,json={'renew':True})
    assert renewed.status_code==200 and renewed.json()['operator']
    assert runtime.operator.until==40
    clock[0]=41
    expired=web.post('/api/operator',headers=owner_h,json={'renew':True})
    assert expired.status_code==200 and not expired.json()['operator'] and not expired.json()['occupied']
    assert runtime.operator.until==40


@pytest.mark.parametrize('transition',['expiry','foreign_claim'])
def test_queued_renew_checks_current_identity_and_expiry_inside_lease_lock(transition):
    import threading
    from pi.vision_live import OperatorLease
    clock=[0.];lease=OperatorLease(lambda:clock[0]);lease.claim('renew-original-owner')
    entered=threading.Event();results=[]
    def renew():
        entered.set();results.append(lease.renew('renew-original-owner'))
    with lease.lock:
        thread=threading.Thread(target=renew);thread.start();assert entered.wait(1)
        if transition=='expiry':clock[0]=31
        else:lease.claim('renew-successor-owner',True)
        identity=lease.identity();until=lease.until
    thread.join(1)
    assert not thread.is_alive() and results and not results[0]['operator']
    assert lease.identity()==identity and lease.until==until


@pytest.mark.parametrize('body',[{'renew':1},{'renew':'true'},{'renew':True,'release':True},
    {'renew':True,'takeover':True},{'renew':True,'idle_takeover':True}])
def test_operator_renew_contract_strict_mutually_exclusive(owner_api,body):
    web,app,vision=owner_api
    assert web.post('/api/operator',headers=headers('renew-original-owner'),json=body).status_code==422


def test_renew_relay_preserves_explicit_flag(relay):
    web,seen=relay
    result=web.post('/api/vision/devices/camera-a/operator?student_id=s001',headers={**PARENT,'X-Vision-Client':'renew-original-owner'},json={'renew':True})
    assert result.status_code==200
    assert json.loads(seen[-1].content)=={'renew':True}


def test_websocket_explicit_renew_cannot_reclaim_expired_or_foreign_owner(owner_api):
    web,app,vision=owner_api;runtime=app.state.runtime;clock=[0.];runtime.operator.clock=lambda:clock[0]
    with web.websocket_connect('/api/live') as socket:
        socket.send_json({'type':'hello','token':'voice-test-private-control-token',
                          'client_id':'renew-browser-owner','control':False})
        assert not operator_message(socket)['occupied']
        socket.send_json({'type':'claim'});assert operator_message(socket)['operator']
        clock[0]=10
        socket.send_json({'type':'claim','renew':True});assert operator_message(socket)['operator']
        assert runtime.operator.until==40
        clock[0]=41
        socket.send_json({'type':'claim','renew':True});assert not operator_message(socket)['occupied']
        web.post('/api/operator',headers=headers('renew-new-owner'),json={})
        identity=runtime.operator.identity();until=runtime.operator.until
        socket.send_json({'type':'claim','renew':True});view=operator_message(socket)
        assert not view['operator'] and view['occupied']
        assert runtime.operator.identity()==identity and runtime.operator.until==until
