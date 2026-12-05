"""Three percent must agree across servo, sensor history and completion proof."""
import time
import pytest
from tests.test_visibot_runtime import execution
from tests.test_visibot_face_acceptance import face_execution
from tests.test_visibot_completion import region_scene,verifier


@pytest.mark.parametrize('error',[.025,-.025,.03,-.03])
def test_cloud_face_within_three_percent_finishes_and_pulses_without_further_movement(execution,error):
    runtime,owner,task,target=face_execution(execution);lights=[];original=runtime.camera.call
    runtime.perception.cloud=True
    def camera(body):
        frame=original(body)
        if body['action']!='capture':
            frame['detections'][0]['box']=[.45+error,.42+error,.1,.16]
            frame.update(cloud_stable_seconds=2.1,cloud_stable_frames=33)
        return frame
    runtime.camera.call=camera;runtime.vision.set_lights=lambda on:lights.append(on)
    runtime.align(task['task_id'],task['generation'],task['goal'],None,target)
    target['status']='completed';owner.save_targets(task['task_id'],[target],task['generation'])
    owner.record(task['task_id'],'finished',{},state='completed',generation=task['generation'])
    summary=owner.current(task['task_id'])['result_summary']
    assert summary['outcome']=='success' and summary['positioned']==1
    assert lights==[True,False]
    phase=next(e for e in owner.current(task['task_id'])['events'] if e['kind']=='motion_phase')
    assert phase['data']['phase']=='stabilizing' and phase['data']['dx']==phase['data']['dy']==0


@pytest.mark.parametrize('error,accepted',[(.025,True),(.03,True),(.031,False)])
def test_worker_stability_uses_explicit_three_percent_and_default_stays_two(error,accepted):
    source=region_scene();box=(.4+error,.4+error,.2,.2)
    worker,body=verifier(source,source,box=box)
    # The internal protocol carries the goal's limit; arbitrary overrides fail.
    strict=worker.validate_cloud(body)
    assert strict['cloud_stable_seconds']==0
    result=worker.validate_cloud({**body,'centering_tolerance':.03})
    assert (result['cloud_stable_seconds']>=2)==accepted


def test_cloud_perception_passes_face_limit_to_sensor_worker():
    from pi.vision_cloud import CloudPerception
    cloud=CloudPerception();seen=[]
    cloud.perceive=lambda *args:{'detections':[],'provider':{}}
    class Camera:
        def call(self,body):
            seen.append(body);return {'cloud_evaluated_sequence':7}
    for goal in [{'framing_version':2,'target_kind':'face','quantity':'single'}, {'framing_version':2,'target_kind':'bottle','quantity':'single'}]:
        cloud.observe(Camera(),{'jpeg':'test-only','sequence':7},goal,None,None)
    assert [b.get('centering_tolerance') for b in seen]==[.03,.02]


def test_face_proof_outside_three_percent_cannot_be_counted(execution):
    runtime,owner,task,target=face_execution(execution)
    proof={'target_id':'T001','stable_seconds':2.1,'stable_frames':33,'frame_age':.1,'centering_error':.031,'confidence':'high'}
    target.update(status='completed',completion_basis='live_centered_2s',position_verification=proof)
    owner.record(task['task_id'],'position_confirmed',proof,generation=task['generation'])
    owner.save_targets(task['task_id'],[target],task['generation'])
    assert owner.current(task['task_id'])['result_summary']['succeeded']==0


@pytest.mark.parametrize('tolerance',[.04,1,None,True,'0.03'])
def test_worker_refuses_unbounded_tolerance_override(tolerance):
    source=region_scene();worker,body=verifier(source,source)
    with pytest.raises(ValueError,match='阈值'):
        worker.validate_cloud({**body,'centering_tolerance':tolerance})


def test_three_percent_does_not_bypass_two_seconds_or_both_axes():
    from pi.vision_geometry import CloudStableGate
    gate=CloudStableGate(tolerance=.03)
    frame=dict(sequence=1,monotonic=10,visible=True,error_x=.025,error_y=-.025,motion=0,sharpness=100,brightness=100,cloud_stable_seconds=1.9,cloud_stable_frames=30)
    assert not gate.update(frame,10)['ready']
    frame.update(sequence=2,cloud_stable_seconds=2.1,error_y=.031)
    assert not gate.update(frame,10)['ready']
    frame.update(sequence=3,error_y=-.03)
    assert gate.update(frame,10)['ready']
