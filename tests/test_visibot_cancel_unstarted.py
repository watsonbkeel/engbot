"""Conditional cleanup preserves any task that may be user-owned or started."""
import json
import pytest
from pi.visibot import ControlInput, TaskError
from tests.test_visibot_voice_control import owner_api,headers
from tests.test_visibot_public import relay,PARENT


def create(owner_api):
    web,app,vision=owner_api;h=headers('voice-cleanup-current')
    assert web.post('/api/operator',headers=h,json={}).json()['operator']
    task=web.post('/api/tasks',headers=h,json=dict(request_id='cleanup-created-goal',description='找润肤露',target_kind='other',quantity='all')).json()
    return web,app,vision,h,task


def body(task,request_id='cleanup-unstarted-once'):
    return dict(request_id=request_id,action='cancel_unstarted',expected_generation=task['generation'],expected_revision=task['events'][-1]['sequence'])


def test_rejected_preflight_cleanup_is_atomic_idempotent_and_keeps_history(owner_api):
    web,app,vision,h,task=create(owner_api);path='/api/tasks/'+task['task_id']+'/control'
    assert web.post(path,headers=h,json=dict(request_id='cleanup-rejected-start',action='start')).status_code==409
    cancelled=web.post(path,headers=h,json=body(task))
    assert cancelled.status_code==200,cancelled.text
    saved=cancelled.json()
    assert saved['state']=='stopped' and saved['generation']==task['generation']+1
    assert saved['goal']==task['goal'] and [e['kind'] for e in saved['events']]==['created','cancel_unstarted']
    assert web.post(path,headers=h,json=body(task)).json()==saved
    assert app.state.runtime.camera.process is None
    assert web.post('/api/operator',headers=h,json={'release':True}).json()['occupied'] is False


@pytest.mark.parametrize('field,value',[('expected_generation',None),('expected_revision',None),('expected_generation',True),
    ('expected_revision','1'),('expected_generation',0),('expected_revision',1.0)])
def test_cleanup_requires_strict_positive_version_fields(field,value):
    payload=dict(request_id='cleanup-schema-contract',action='cancel_unstarted',expected_generation=1,expected_revision=1)
    payload[field]=value
    with pytest.raises(ValueError):ControlInput(**payload)


def test_cleanup_schema_accepted_and_other_controls_cannot_use_its_conditions():
    assert ControlInput(request_id='cleanup-schema-valid',action='cancel_unstarted',expected_generation=1,expected_revision=1).expected_revision==1
    with pytest.raises(ValueError):ControlInput(request_id='cleanup-schema-other',action='pause',expected_generation=1,expected_revision=1)


@pytest.mark.parametrize('field',['expected_generation','expected_revision'])
def test_stale_cleanup_version_does_not_change_task(owner_api,field):
    web,app,vision,h,task=create(owner_api);payload=body(task);payload[field]+=1
    assert web.post('/api/tasks/'+task['task_id']+'/control',headers=h,json=payload).status_code==409
    assert app.state.coordinator.current(task['task_id'])['state']=='queued'


@pytest.mark.parametrize('state',['running','paused','interrupted','stopping','awaiting_confirmation','completed','failed','stopped'])
def test_cleanup_rejects_other_states_even_with_latest_version(owner_api,state):
    web,app,vision,h,task=create(owner_api);owner=app.state.coordinator
    owner.record(task['task_id'],'test-transition',state=state);current=owner.current(task['task_id'])
    assert web.post('/api/tasks/'+task['task_id']+'/control',headers=h,json=body(current)).status_code==409
    assert owner.current(task['task_id'])==current


def test_user_edited_goal_never_cancelled_even_with_current_version(owner_api):
    web,app,vision,h,task=create(owner_api);owner=app.state.coordinator
    edited=owner.edit(task['task_id'],{**task['goal'],'description':'用户修改的手机目标','request_id':'cleanup-user-edit',
                      'expected_generation':task['generation'],'expected_revision':task['events'][-1]['sequence']})
    assert web.post('/api/tasks/'+task['task_id']+'/control',headers=h,json=body(edited)).status_code==409
    assert owner.current(task['task_id'])==edited


@pytest.mark.parametrize('started',[False,True])
def test_resumed_queued_goal_is_never_cleanup_candidate(owner_api,started):
    web,app,vision,h,task=create(owner_api);owner=app.state.coordinator;vision.web_calibrated=True
    if started:owner.begin(task['task_id'])
    owner.control(task['task_id'],dict(request_id='cleanup-pause-first',action='pause'))
    owner.control(task['task_id'],dict(request_id='cleanup-resume-queued',action='resume'))
    current=owner.current(task['task_id'])
    assert current['state']=='queued'
    assert web.post('/api/tasks/'+task['task_id']+'/control',headers=h,json=body(current)).status_code==409
    assert owner.current(task['task_id'])==current


@pytest.mark.parametrize('kind',['inflight','manual_inflight'])
def test_cleanup_refuses_global_inflight_without_touching_task(owner_api,kind):
    web,app,vision,h,task=create(owner_api);owner=app.state.coordinator
    setattr(owner,kind,'some-other-task' if kind=='inflight' else True)
    try:
        assert web.post('/api/tasks/'+task['task_id']+'/control',headers=h,json=body(task)).status_code==409
        assert owner.current(task['task_id'])['state']=='queued'
    finally:setattr(owner,kind,None if kind=='inflight' else False)


def test_foreign_controller_cleanup_is_not_emergency_stop(owner_api):
    web,app,vision,h,task=create(owner_api)
    assert web.post('/api/tasks/'+task['task_id']+'/control',headers=headers('cleanup-foreign-client'),json=body(task)).status_code==409
    assert app.state.coordinator.current(task['task_id'])['state']=='queued'


def test_expired_voice_epoch_cleanup_rechecked_at_owner_boundary(owner_api):
    web,app,vision,h,task=create(owner_api)
    voice_h={**h,'X-Vision-Device':'camera','X-Vision-Voice-Epoch':'2'}
    assert web.get('/api/status',headers=voice_h).status_code==200
    marker=app.state.voice_epoch_context.set(('voice-cleanup-current',1))
    try:
        with pytest.raises(TaskError,match='过期|撤销'):app.state.coordinator.control(task['task_id'],body(task))
    finally:app.state.voice_epoch_context.reset(marker)
    assert app.state.coordinator.current(task['task_id'])['state']=='queued'


def test_cleanup_relay_forwards_only_explicit_conditions(relay):
    web,seen=relay;payload=dict(request_id='cleanup-relay-once',action='cancel_unstarted',expected_generation=1,expected_revision=1)
    result=web.post('/api/vision/devices/camera-a/tasks/'+'a'*32+'/control?student_id=s001',headers={**PARENT,'X-Vision-Client':'cleanup-parent-owner'},json=payload)
    assert result.status_code==200,result.text
    assert json.loads(seen[-1].content)==payload


def test_replayed_cleanup_does_not_cancel_later_user_edit(owner_api):
    web,app,vision,h,task=create(owner_api);owner=app.state.coordinator;path='/api/tasks/'+task['task_id']+'/control'
    cancelled=web.post(path,headers=h,json=body(task)).json()
    edited=owner.edit(task['task_id'],{**task['goal'],'description':'用户的新目标','request_id':'cleanup-edit-after-stop',
                      'expected_generation':cancelled['generation'],'expected_revision':cancelled['events'][-1]['sequence']})
    assert web.post(path,headers=h,json=body(task)).json()==cancelled
    assert owner.current(task['task_id'])==edited and edited['state']=='queued'


def test_cleanup_without_current_operator_does_not_cancel_goal(owner_api):
    web,app,vision,h,task=create(owner_api)
    app.state.runtime.operator.release()
    assert web.post('/api/tasks/'+task['task_id']+'/control',headers=h,json=body(task)).status_code==409
    assert app.state.coordinator.current(task['task_id'])['state']=='queued'


def test_start_and_cleanup_are_mutually_exclusive_at_owner_boundary(owner_api):
    import threading
    from concurrent.futures import ThreadPoolExecutor
    web,app,vision,h,task=create(owner_api);owner=app.state.coordinator;vision.web_calibrated=True
    barrier=threading.Barrier(2)
    def attempt(action):
        barrier.wait(1)
        try:
            if action=='start':owner.begin(task['task_id'])
            else:owner.control(task['task_id'],body(task))
            return action
        except TaskError:return None
    with ThreadPoolExecutor(max_workers=2) as pool:
        results=list(pool.map(attempt,['start','cancel']))
    assert sum(result is not None for result in results)==1
    current=owner.current(task['task_id']);kinds=[event['kind'] for event in current['events']]
    assert ('started' in kinds)!=('cancel_unstarted' in kinds)
    assert current['state']==('running' if 'started' in kinds else 'stopped')
