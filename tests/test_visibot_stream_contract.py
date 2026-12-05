"""Contract and runtime scheduling safety for the explicit six-point pipeline."""
import json
import time
import pytest

from pi.visibot import TaskInput, ControlInput, TaskError
from tests.test_visibot_paired_scan import rig
from tests.test_visibot_public import relay, PARENT

MODE='scan_then_align'


@pytest.mark.parametrize('quantity', ['single','all'])
def test_six_point_pipeline_is_versioned_without_reinterpreting_legacy(quantity):
    goal=dict(request_id='stream-contract-1',description='人脸',target_kind='face',quantity=quantity)
    assert TaskInput(**goal).execution_mode=='standard'
    assert TaskInput(**goal,framing_version=2,execution_mode=MODE).execution_mode==MODE
    with pytest.raises(ValueError):TaskInput(**goal,execution_mode=MODE)
    assert TaskInput(**goal,framing_version=2,execution_mode='paired_scan_as_you_go').execution_mode=='paired_scan_as_you_go'


@pytest.mark.parametrize('action',['start','restart'])
def test_only_explicit_start_can_upgrade_the_execution_schedule(action):
    assert ControlInput(request_id='stream-upgrade-1',action=action,execution_mode=MODE).execution_mode==MODE
    with pytest.raises(ValueError):ControlInput(request_id='stream-upgrade-2',action='resume',execution_mode=MODE)


def test_new_mode_is_preserved_by_parent_relay_but_does_not_grant_brain_access(relay):
    client,seen=relay
    url='/api/vision/devices/camera-a/tasks?student_id=s001'
    body=dict(request_id='stream-public-1',description='全部人脸',target_kind='face',quantity='all',framing_version=2,execution_mode=MODE)
    assert client.post(url,headers={'Authorization':'Bearer Brain_A_very_long_token'},json=body).status_code==403
    assert seen==[]
    assert client.post(url,headers=PARENT,json=body).status_code==200
    assert json.loads(seen[-1].content)['execution_mode']==MODE
    control=url.replace('/tasks?','/tasks/'+'a'*32+'/control?')
    assert client.post(control,headers=PARENT,json={'request_id':'stream-public-2','action':'restart','execution_mode':MODE}).status_code==200
    assert json.loads(seen[-1].content)['execution_mode']==MODE


def test_six_point_plan_is_relative_to_saved_home_not_current_off_center_pose(rig):
    runtime,owner,task,trace,peak=rig
    runtime.vision.x=20;runtime.vision.y=10
    assert runtime.stream_positions()==[[-60,10],[-40,10],[-20,10],[0,10],[20,10],[40,10]]
    assert trace==[]


def test_expired_recognition_deadline_cannot_start_a_provider_call(rig):
    runtime,owner,task,trace,peak=rig
    owner.begin(task['task_id']);task=owner.current(task['task_id'])
    runtime.started=time.monotonic();runtime.lease_until=time.monotonic()+30
    runtime.perception.perceive=lambda *a:pytest.fail('Expired work reached provider')
    with pytest.raises(TimeoutError):
        runtime.perceive_limited(task['task_id'],task['generation'],'unused',task['goal'],1,deadline=time.monotonic()-.1)
    assert runtime.model_requests==0


def test_deadline_includes_waiting_for_both_inflight_recognition_slots(rig):
    runtime,owner,task,trace,peak=rig
    owner.begin(task['task_id']);task=owner.current(task['task_id'])
    runtime.started=time.monotonic();runtime.lease_until=time.monotonic()+30
    runtime.perception.perceive=lambda *a:pytest.fail('Queued expired work reached provider')
    runtime.recognition_slots.acquire();runtime.recognition_slots.acquire()
    try:
        with pytest.raises(TimeoutError):
            runtime.perceive_limited(task['task_id'],task['generation'],'unused',task['goal'],1,deadline=time.monotonic()+.02)
        assert runtime.model_requests==0
    finally:
        runtime.recognition_slots.release();runtime.recognition_slots.release()


def test_store_reports_double_evidence_photo_basis_for_new_single_and_all(rig):
    runtime,owner,task,trace,peak=rig
    owner.halt({'request_id':'stream-clear-old-1'})
    goal={**task['goal'],'request_id':'stream-summary-1','execution_mode':MODE}
    created=owner.create(goal)
    assert created['result_summary']['completion_basis']=='paired_verified_photo'
    assert created['result_summary']['returned_home'] is False
    assert created['result_summary']['returned_origin'] is False
