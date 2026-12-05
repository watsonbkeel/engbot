"""Explicit replacement fences the observed old round and waits for safety."""
import threading
import time

import pytest

from pi.visibot import TaskCoordinator, TaskStore, TaskError
from tests.test_visibot_paired_scan import rig
from tests.test_visibot_stream_scan import stream_rig
from tests.test_visibot_voice_control import owner_api, headers


@pytest.fixture(autouse=True)
def fresh_camera_for_local_handoff(request):
    if 'stream_rig' in request.fixturenames:
        rt=request.getfixturevalue('stream_rig')[0]
        rt.preview_frame={'monotonic':time.monotonic()}


def replacement(task, **changes):
    return dict(request_id='handoff-explicit-once', old_task_id=task['task_id'],
                expected_generation=task['generation'], new_goal={**task['goal'],
                'request_id':'handoff-new-goal-once', 'description':'找一个杯子',
                'quantity':'single', 'target_count':1}, **changes)


def settled(rt, request_id='handoff-explicit-once', timeout=5):
    end=time.monotonic()+timeout
    while time.monotonic()<end:
        receipt=rt.handoff_status(request_id)
        if receipt['phase']!='waiting':return receipt
        time.sleep(.01)
    pytest.fail('handoff did not settle')


def parked_worker(rt):
    entered=threading.Event();release=threading.Event()
    def parked():entered.set();release.wait(5)
    rt.thread=threading.Thread(target=parked,daemon=True);rt.thread.start()
    assert entered.wait(1)
    return release


def test_handoff_waits_for_old_worker_and_lamp_off_then_runs_one_full_goal(stream_rig):
    rt,owner,task,trace,peak=stream_rig
    rt.operator.claim('handoff-browser-old');rt.vision.lights_on=True
    release=parked_worker(rt)
    receipt=rt.handoff(replacement(task),'handoff-voice-current')
    assert receipt['phase']=='waiting' and receipt['new_task_id'] is None
    assert owner.current(task['task_id'])['state']=='stopped'
    assert not trace
    assert len(owner.history()['tasks'])==2
    # Neither a stopped state nor an idle action slot proves the old worker
    # and its delayed lamp cleanup have finished.
    time.sleep(.08)
    assert rt.handoff_status(receipt['request_id'])['phase']=='waiting'
    rt.vision.lights_on=False;release.set()
    receipt=settled(rt)
    assert receipt['phase']=='started',receipt
    rt.thread.join(12)
    saved=owner.current(receipt['new_task_id'])
    assert saved['state']=='completed',saved['events'][-5:]
    assert saved['result_summary']['returned_home'] is True
    assert len(saved['photos'])==1
    assert [entry for entry in trace if entry[0]=='light']==[('light',True),('light',False)]
    assert sum(e['kind']=='returned_home' for e in saved['events'])==1
    assert rt.handoff(replacement(task),'handoff-voice-current')==rt.handoff_status(receipt['request_id'])
    assert len(owner.history()['tasks'])==3


@pytest.mark.parametrize('change',['generation','successor','owner_release','same_owner_reclaim','voice_epoch','stop'])
def test_waiting_handoff_cannot_replace_a_later_owner_or_task(stream_rig,change):
    rt,owner,task,trace,peak=stream_rig;rt.vision.lights_on=False
    release=parked_worker(rt);allowed=[True]
    def guard():
        if not allowed[0]:raise TaskError('expired voice epoch')
    rt.handoff(replacement(task),'handoff-voice-current',request_guard=guard)
    if change=='generation':owner.control(task['task_id'],dict(request_id='handoff-later-stop',action='stop'))
    elif change=='successor':
        successor=owner.create({**task['goal'],'request_id':'handoff-unrelated-successor'})
    elif change=='owner_release':
        rt.operator.claim('handoff-later-controller',True);rt.operator.release('handoff-later-controller')
    elif change=='same_owner_reclaim':rt.operator.claim('handoff-voice-current')
    elif change=='voice_epoch':allowed[0]=False
    else:owner.halt(dict(request_id='handoff-global-stop'))
    identity=rt.operator.identity();release.set();receipt=settled(rt)
    assert receipt['phase']=='blocked' and receipt['new_task_id'] is None
    assert rt.operator.identity()==identity
    assert trace==[]
    if change=='successor':assert owner.current(successor['task_id'])['state']=='queued'


@pytest.mark.parametrize('lights',[None,True])
def test_unknown_or_on_light_blocks_replacement_without_automatic_replay(stream_rig,lights):
    rt,owner,task,trace,peak=stream_rig;rt.vision.lights_on=lights
    rt.handoff(replacement(task),'handoff-voice-current')
    receipt=settled(rt)
    assert receipt['phase']=='blocked' and receipt['error_code']=='light_off_unconfirmed'
    assert len(owner.history()['tasks'])==2 and trace==[]


def test_stale_snapshot_never_stops_the_edited_round(stream_rig):
    rt,owner,task,trace,peak=stream_rig
    edited=owner.edit(task['task_id'],{**task['goal'],'request_id':'handoff-user-edited',
        'description':'用户后来的目标','expected_generation':task['generation'],
        'expected_revision':task['events'][-1]['sequence']})
    with pytest.raises(TaskError):rt.handoff(replacement(task),'handoff-voice-current')
    assert owner.current(task['task_id'])==edited and trace==[]


def test_handoff_recovery_blocks_waiting_receipt_without_motion(stream_rig):
    rt,owner,task,trace,peak=stream_rig;rt.vision.lights_on=False
    release=parked_worker(rt)
    rt.handoff(replacement(task),'handoff-voice-current')
    replacement_owner=TaskCoordinator(TaskStore(owner.store.path,owner.store.device_id),rt.vision)
    replacement_owner.recover()
    assert rt.handoff_status('handoff-explicit-once')['phase']=='blocked'
    release.set();time.sleep(.1)
    assert rt.handoff_status('handoff-explicit-once')['phase']=='blocked'
    assert len(owner.history()['tasks'])==2 and not trace


def test_waiting_for_an_uninterruptible_worker_is_bounded_without_replay(stream_rig,monkeypatch):
    import pi.vision_runtime as runtime_module
    rt,owner,task,trace,peak=stream_rig;rt.vision.lights_on=False
    monkeypatch.setattr(runtime_module,'HANDOFF_TIMEOUT',.05)
    release=parked_worker(rt)
    try:
        rt.handoff(replacement(task),'handoff-voice-current')
        receipt=settled(rt)
        assert receipt['phase']=='blocked' and receipt['error_code']=='settlement_timeout'
        assert owner.current(task['task_id'])['state']=='stopped'
        assert len(owner.history()['tasks'])==2 and not trace
    finally:release.set()


def test_handoff_start_preflight_still_required_and_leaves_no_queued_phantom(stream_rig):
    rt,owner,task,trace,peak=stream_rig;rt.vision.lights_on=False;rt.vision.web_calibrated=False
    rt.handoff(replacement(task),'handoff-voice-current')
    receipt=settled(rt)
    assert receipt['phase']=='blocked' and receipt['error_code']=='preparation_failed'
    assert not [t for t in owner.history()['tasks'] if t['state'] in ('running','queued')]
    assert trace==[]


def test_regular_renewal_preserves_waiting_handoff_tenure(stream_rig):
    rt,owner,task,trace,peak=stream_rig;rt.vision.lights_on=False
    release=parked_worker(rt)
    rt.handoff(replacement(task),'handoff-voice-current')
    before=rt.operator.control_identity()
    rt.operator.renew('handoff-voice-current')
    assert rt.operator.control_identity()==before
    release.set();receipt=settled(rt)
    assert receipt['phase']=='started',receipt


@pytest.mark.parametrize('off_fails',[False,True])
def test_real_old_signal_must_settle_before_replacement_can_start(stream_rig,off_fails):
    rt,owner,task,trace,peak=stream_rig
    light_on=threading.Event();off_entered=threading.Event();off_release=threading.Event()
    original=rt.vision.set_lights
    def light(on):
        original(on)
        if on:rt.vision.lights_on=True;light_on.set()
        else:
            if not off_entered.is_set():
                off_entered.set();assert off_release.wait(4)
                if off_fails:raise RuntimeError('test-only off confirmation failure')
            rt.vision.lights_on=False
    rt.vision.set_lights=light
    rt.operator.claim('handoff-browser-old');rt.start(task['task_id'])
    assert light_on.wait(4)
    current=owner.current(task['task_id']);old_worker=rt.thread
    rt.handoff(replacement(current),'handoff-voice-current')
    assert off_entered.wait(1)
    assert owner.inflight==task['task_id']
    assert rt.handoff_status('handoff-explicit-once')['phase']=='waiting'
    assert len(owner.history()['tasks'])==2
    off_release.set();old_worker.join(3);receipt=settled(rt)
    saved=owner.current(task['task_id'])
    result=saved['paired_scan']['signal_results'][saved['paired_scan']['signal_target']]
    assert result['off_confirmed'] is (not off_fails)
    if off_fails:
        assert receipt['phase']=='blocked' and receipt['error_code']=='light_off_unconfirmed'
        assert len(owner.history()['tasks'])==2
    else:
        assert receipt['phase']=='started',receipt
        rt.thread.join(12)
        assert owner.current(receipt['new_task_id'])['result_summary']['returned_home']


def test_auto_camera_preparation_waits_for_fresh_frame_and_preserves_position_guard(stream_rig,monkeypatch):
    rt,owner,task,trace,peak=stream_rig;rt.vision.lights_on=False;rt.camera_active=False
    calls=[]
    def prepare(on,*,request_guard=None):
        if request_guard:request_guard()
        calls.append(on);assert on
        assert owner.current(task['task_id'])['state']=='stopped'
        assert rt.vision.lights_on is False
        assert not owner.inflight and not owner.manual_inflight
        rt.camera_active=True;rt.preview_frame={'monotonic':time.monotonic()}
    monkeypatch.setattr(rt,'camera_control',prepare)
    rt.handoff(replacement(task),'handoff-voice-current')
    receipt=settled(rt)
    assert receipt['phase']=='started' and calls==[True]


def test_http_voice_epoch_is_retained_and_rechecked_inside_handoff_worker(owner_api):
    web,app,vision=owner_api;browser=headers('handoff-http-browser')
    assert web.post('/api/operator',headers=browser,json={}).json()['operator']
    task=web.post('/api/tasks',headers=browser,json=dict(request_id='handoff-epoch-old-task',
        description='旧目标',target_kind='bottle',quantity='single')).json()
    rt=app.state.runtime;vision.lights_on=False;release=parked_worker(rt)
    voice={**headers('voice-handoff-current'),'X-Vision-Device':'camera','X-Vision-Voice-Epoch':'7'}
    result=web.post('/api/task-handoffs',headers=voice,json=replacement(task))
    assert result.status_code==202,result.text
    voice['X-Vision-Voice-Epoch']='8'
    assert web.get('/api/task-handoffs/handoff-explicit-once',headers=voice).status_code==200
    release.set();receipt=settled(rt)
    assert receipt['phase']=='blocked' and receipt['new_task_id'] is None
    before=app.state.coordinator.history()
    assert web.get('/api/task-handoffs/handoff-explicit-once',headers=voice).json()==receipt
    assert app.state.coordinator.history()==before


def test_http_handoff_schema_and_unknown_receipt_are_side_effect_free(owner_api):
    web,app,vision=owner_api;h=headers('handoff-http-client')
    assert web.post('/api/operator',headers=h,json={}).json()['operator']
    task=web.post('/api/tasks',headers=h,json=dict(request_id='handoff-http-old-task',
        description='旧目标',target_kind='bottle',quantity='all',framing_version=2,
        execution_mode='scan_then_align')).json()
    assert web.get('/api/task-handoffs/unknown-receipt-id',headers=h).status_code==404
    for value in (True,'1',0):
        payload=replacement(task);payload['expected_generation']=value
        assert web.post('/api/task-handoffs',headers=h,json=payload).status_code==422
    payload=replacement(task);payload['new_goal']['target_count']=2
    assert web.post('/api/task-handoffs',headers=h,json=payload).status_code==422
    assert app.state.coordinator.current(task['task_id'])==task
    assert app.state.runtime.camera.process is None


def test_task_summary_uses_current_round_start_not_creation_or_resume(stream_rig):
    rt,owner,task,trace,peak=stream_rig
    assert owner.current(task['task_id'])['started_at'] is None
    owner.begin(task['task_id']);first=owner.current(task['task_id'])
    started=next(e['created_at'] for e in first['events'] if e['kind']=='started')
    assert first['started_at']==started
    owner.control(task['task_id'],dict(request_id='handoff-summary-pause',action='pause'))
    owner.control(task['task_id'],dict(request_id='handoff-summary-resume',action='resume'))
    owner.begin(task['task_id'])
    assert owner.current(task['task_id'])['started_at']==started
    assert next(t for t in owner.history()['tasks'] if t['task_id']==task['task_id'])['started_at']==started
    owner.control(task['task_id'],dict(request_id='handoff-summary-stop',action='stop'))
    owner.begin(task['task_id'],restart=True)
    restarted=owner.current(task['task_id'])
    boundary=max(e['sequence'] for e in restarted['events'] if e['kind']=='restarted')
    new_start=next(e['created_at'] for e in restarted['events'] if e['kind']=='started' and e['sequence']>boundary)
    assert restarted['started_at']==new_start and new_start>=started
