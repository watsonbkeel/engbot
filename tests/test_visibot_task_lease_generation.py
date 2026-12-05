"""A previous monitor round must never renew a restarted task."""
import json
import pytest
from tests.test_visibot_voice_control import owner_api,headers
from tests.test_visibot_public import relay,PARENT


def running(owner_api):
    web,app,vision=owner_api;h=headers('voice-generation-monitor');vision.web_calibrated=True
    web.post('/api/operator',headers=h,json={})
    task=app.state.coordinator.create(dict(request_id='lease-generation-create',description='找手机',target_kind='other',quantity='all'))
    app.state.coordinator.begin(task['task_id'])
    return web,app,h,app.state.coordinator.current(task['task_id'])


def test_stale_generation_cannot_renew_restarted_task(owner_api):
    web,app,h,task=running(owner_api);owner=app.state.coordinator
    owner.record(task['task_id'],'finished',state='completed',generation=task['generation'])
    owner.begin(task['task_id'],restart=True)
    current=owner.current(task['task_id']);until=app.state.runtime.lease_until
    path='/api/tasks/'+task['task_id']+'/lease'
    assert web.post(path,headers=h,json={'expected_generation':task['generation']}).status_code==409
    assert app.state.runtime.lease_until==until
    fresh=web.post(path,headers=h,json={'expected_generation':current['generation']})
    assert fresh.status_code==200 and fresh.json()['ok']
    assert app.state.runtime.lease_until>until


@pytest.mark.parametrize('value',[True,'1',1.0,0,-1])
def test_generation_lease_condition_is_strict_positive_integer(owner_api,value):
    web,app,h,task=running(owner_api);until=app.state.runtime.lease_until
    assert web.post('/api/tasks/'+task['task_id']+'/lease',headers=h,json={'expected_generation':value}).status_code==422
    assert app.state.runtime.lease_until==until


def test_conditional_lease_refuses_paused_round_and_legacy_empty_body_is_compatible(owner_api):
    web,app,h,task=running(owner_api);path='/api/tasks/'+task['task_id']+'/lease'
    assert web.post(path,headers=h).status_code==200
    assert web.post(path,headers=h,json={}).status_code==200
    owner=app.state.coordinator
    owner.control(task['task_id'],dict(request_id='lease-generation-pause',action='pause'))
    current=owner.current(task['task_id']);until=app.state.runtime.lease_until
    assert web.post(path,headers=h,json={'expected_generation':current['generation']}).status_code==409
    assert app.state.runtime.lease_until==until


def test_lease_relay_forwards_generation_condition(relay):
    web,seen=relay;payload={'expected_generation':3}
    response=web.post('/api/vision/devices/camera-a/tasks/'+'a'*32+'/lease?student_id=s001',headers={**PARENT,'X-Vision-Client':'lease-parent-owner'},json=payload)
    assert response.status_code==200
    assert json.loads(seen[-1].content)==payload


@pytest.mark.parametrize('transition',['generation','controller'])
def test_queued_task_lease_rechecks_round_and_controller_under_owner_lock(owner_api,monkeypatch,transition):
    import threading
    web,app,h,task=running(owner_api);owner=app.state.coordinator;runtime=app.state.runtime
    arrived=threading.Event();responses=[];require=runtime.operator.require
    def observed(client):
        view=require(client);arrived.set();return view
    monkeypatch.setattr(runtime.operator,'require',observed)
    def old_lease():
        responses.append(web.post('/api/tasks/'+task['task_id']+'/lease',headers=h,json={'expected_generation':task['generation']}))
    until=runtime.lease_until
    with owner.lock:
        thread=threading.Thread(target=old_lease);thread.start();assert arrived.wait(2)
        if transition=='generation':
            owner.record(task['task_id'],'finished',state='completed',generation=task['generation'])
            owner.begin(task['task_id'],restart=True)
        else:runtime.operator.claim('lease-successor-owner',True)
    thread.join(2)
    assert not thread.is_alive() and responses[0].status_code==409
    assert runtime.lease_until==until
