"""User-requested six-shot estimate completion, not live verification."""
import time
import pytest
from tests.test_visibot_runtime import execution
from tests.test_visibot_six_point import setup_six


def test_six_samples_then_one_estimated_destination_and_lamp_without_live_recheck(execution):
    runtime,owner,task,moves,samples,calls=setup_six(execution);lights=[]
    original=runtime.camera.call
    def camera(body):
        if body['action'] in ('frame','capture') and len(calls)>=6:pytest.fail('no seventh observation or final capture')
        return original(body)
    runtime.camera.call=camera
    runtime.vision.set_lights=lambda on:lights.append((on,time.monotonic()))
    runtime.start(task['task_id']);runtime.thread.join(8)
    saved=owner.current(task['task_id'])
    assert saved['state']=='completed',saved['events'][-3:]
    assert len(samples)==len(calls)==6 and runtime.camera.captures==0
    assert [on for on,_ in lights]==[True,False] and lights[1][1]-lights[0][1]>=1.9
    assert saved['result_summary']['completion_basis']=='snapshot_estimated'
    assert saved['result_summary']['estimated']==1 and saved['result_summary']['positioned']==0
    assert saved['result_summary']['photos_verified']==0 and not saved['photos']
    assert saved['targets'][0]['completion_basis']=='snapshot_estimated'
    assert not any(e['kind']=='position_confirmed' for e in saved['events'])


def test_snapshot_angle_estimate_uses_both_axes_and_refuses_out_of_range():
    from pi.vision_geometry import snapshot_destination
    from tests.test_visibot_six_point import calibration
    target={'pose':[-50,10],'box':[.55,.32,.1,.16]}
    result=snapshot_destination(target,calibration())
    assert result['destination']==[-44,14]
    assert result['method']=='nominal_fov_estimate' and result['fov_measured'] is False
    with pytest.raises(ValueError,match='安全范围'):
        snapshot_destination({**target,'pose':[0,10]},calibration())


def test_stop_during_estimated_success_lamp_never_completes(execution):
    from threading import Event
    runtime,owner,task,moves,samples,calls=setup_six(execution);entered=Event();lights=[]
    def light(on):
        lights.append(on)
        if on:entered.set()
    runtime.vision.set_lights=light
    runtime.start(task['task_id']);assert entered.wait(6)
    owner.halt({'request_id':'stop-estimated-pulse'});runtime.thread.join(2)
    saved=owner.current(task['task_id'])
    assert saved['state']=='stopped' and saved['result_summary']['succeeded']==0
    assert lights==[True,False] and not saved['photos']


def test_stop_during_estimated_movement_prevents_lamp_and_completion(execution):
    runtime,owner,task,moves,samples,calls=setup_six(execution);lights=[];old=runtime.vision.execute
    def execute(body,**kw):
        result=old(body,**kw)
        if len(calls)==6:owner.halt({'request_id':'stop-estimate-motion'})
        return result
    runtime.vision.execute=execute;runtime.vision.set_lights=lambda on:lights.append(on)
    runtime.start(task['task_id']);runtime.thread.join(6)
    saved=owner.current(task['task_id'])
    assert saved['state']=='stopped' and saved['result_summary']['succeeded']==0
    assert lights==[] and not saved['photos']


def test_old_estimated_evidence_cannot_complete_a_restarted_round(execution):
    runtime,owner,task,moves,samples,calls=setup_six(execution)
    runtime.start(task['task_id']);runtime.thread.join(8)
    saved=owner.current(task['task_id']);target=saved['targets'][0]
    assert saved['result_summary']['succeeded']==1
    owner.begin(task['task_id'],restart=True);new=owner.current(task['task_id'])
    owner.save_targets(task['task_id'],[target],new['generation'])
    assert owner.current(task['task_id'])['result_summary']['succeeded']==0


def test_expired_selected_snapshot_cannot_move_or_pulse(execution):
    runtime,owner,task,moves,samples,calls=setup_six(execution);old=runtime.record_observation;lights=[]
    def record(ident,frame,pose):
        name=old(ident,frame,pose);frame['captured_at']-=121
        return name
    runtime.record_observation=record;runtime.vision.set_lights=lambda on:lights.append(on)
    runtime.start(task['task_id']);runtime.thread.join(6)
    saved=owner.current(task['task_id'])
    assert saved['state']=='failed' and lights==[]
    assert '有效期' in saved['events'][-2]['data'].get('reason','')
