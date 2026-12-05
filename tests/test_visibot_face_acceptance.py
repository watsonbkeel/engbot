"""Position completion and photo-quality outcomes are distinct for single faces."""
import time
import pytest
from tests.test_visibot_runtime import execution


def face_execution(execution):
    runtime,owner,old=execution
    owner.control(old['task_id'],{'request_id':'face-finish-prior','action':'stop'})
    task=owner.create(dict(request_id='face-position-only',description='找到人脸并居中',target_kind='face',quantity='single',framing_version=2))
    owner.begin(task['task_id']);runtime.started=time.monotonic();runtime.lease_until=time.monotonic()+30
    task=owner.current(task['task_id']);target={'target_id':'T001','box':[.45,.42,.1,.16],'track_box':[.45,.42,.1,.16],'signature':[1,0],'pose':[0,0],'status':'confirmed'}
    owner.save_targets(task['task_id'],[target],task['generation'])
    # A real sensor history is supplied by the worker in production; this
    # non-cloud fixture must itself wait two continuous seconds.
    original=runtime.camera.call
    def camera(body):
        result=original(body);result['brightness']=100
        return result
    runtime.camera.call=camera
    runtime.perception.verify_photo=lambda *args:pytest.fail('position completion must not request another cloud photo judgment')
    return runtime,owner,task,target


def test_stable_face_position_completes_and_signals_without_claiming_photo_verified(execution):
    runtime,owner,task,target=face_execution(execution);lights=[]
    runtime.vision.set_lights=lambda on:lights.append((on,time.monotonic()))
    started=time.monotonic();runtime.align(task['task_id'],task['generation'],task['goal'],None,target)
    assert time.monotonic()-started>=4
    target['status']='completed';owner.save_targets(task['task_id'],[target],task['generation'])
    owner.record(task['task_id'],'finished',{'success':1},state='completed',generation=task['generation'])
    saved=owner.current(task['task_id'])
    assert target['completion_basis']=='live_centered_2s'
    assert target['position_verification']['stable_seconds']>=2
    assert [on for on,_ in lights]==[True,False] and lights[1][1]-lights[0][1]>=1.9
    assert saved['state']=='completed' and saved['result_summary']['outcome']=='success'
    assert saved['result_summary']['succeeded']==1 and saved['result_summary']['photos_verified']==0
    assert len(saved['photos'])==1 and saved['photos'][0]['data']['verified'] is False
    assert any(e['kind']=='photo_saved' for e in saved['events'])
    assert not any(e['kind']=='photo_verified' for e in saved['events'])


def test_optional_photo_failure_does_not_cancel_confirmed_face_position_or_lamp(execution):
    runtime,owner,task,target=face_execution(execution);lights=[];camera=runtime.camera.call
    runtime.vision.set_lights=lambda on:lights.append(on)
    def call(body):
        if body['action']=='capture':raise RuntimeError('test-only capture error')
        return camera(body)
    runtime.camera.call=call
    runtime.align(task['task_id'],task['generation'],task['goal'],None,target)
    assert owner.current(task['task_id'])['state']=='running'
    assert target['completion_basis']=='live_centered_2s' and target['photo_status']=='failed'
    assert lights==[True,False] and owner.current(task['task_id'])['photos']==[]


def test_unproved_completed_target_cannot_forge_position_success(execution):
    runtime,owner,task,target=face_execution(execution)
    target.update(status='completed',completion_basis='live_centered_2s')
    owner.save_targets(task['task_id'],[target],task['generation']);owner.record(task['task_id'],'finished',{},state='completed',generation=task['generation'])
    assert owner.current(task['task_id'])['result_summary']['succeeded']==0


@pytest.mark.parametrize('stage',['lamp','photo'])
def test_stopping_face_completion_revokes_success_and_cleans_optional_photo(execution,stage):
    from threading import Event,Thread
    from pi.visibot import TaskError
    runtime,owner,task,target=face_execution(execution);entered=Event();lights=[];errors=[]
    def light(on):
        lights.append(on)
        if on and stage=='lamp':entered.set()
    runtime.vision.set_lights=light
    if stage=='photo':
        runtime.camera.release_capture=Event()
        entered=runtime.camera.capture_entered
    def align():
        try:runtime.align(task['task_id'],task['generation'],task['goal'],None,target)
        except TaskError as error:errors.append(error)
    thread=Thread(target=align);thread.start()
    assert entered.wait(8)
    owner.halt({'request_id':'stop-position-'+stage})
    if stage=='photo':runtime.camera.release_capture.set()
    thread.join(3)
    assert not thread.is_alive() and errors
    saved=owner.current(task['task_id'])
    assert saved['state']=='stopped' and saved['result_summary']['succeeded']==0
    assert lights==[True,False] and saved['photos']==[]
    assert not list(runtime.directory.glob('task_*.jpg'))


def test_restarted_face_round_cannot_reuse_previous_position_evidence(execution):
    runtime,owner,task,target=face_execution(execution)
    proof={'target_id':'T001','stable_seconds':2,'stable_frames':30,'frame_age':.1,'centering_error':0,'confidence':'high'}
    target.update(status='completed',completion_basis='live_centered_2s',position_verification=proof)
    owner.record(task['task_id'],'position_confirmed',proof,generation=task['generation'])
    owner.save_targets(task['task_id'],[target],task['generation'])
    owner.record(task['task_id'],'finished',{},state='completed',generation=task['generation'])
    assert owner.current(task['task_id'])['result_summary']['succeeded']==1
    owner.begin(task['task_id'],restart=True);new=owner.current(task['task_id'])
    owner.save_targets(task['task_id'],[target],new['generation'])
    assert owner.current(task['task_id'])['result_summary']['succeeded']==0


def test_historical_verified_face_photo_keeps_its_original_success(execution):
    runtime,owner,task,target=face_execution(execution)
    target['status']='completed'
    owner.save_targets(task['task_id'],[target],task['generation'])
    name='task_'+'a'*32+'.jpg'
    runtime.camera.call({'action':'capture','path':str(runtime.directory/name)})
    runtime.vault.seal(runtime.directory/name)
    owner.save_photo(task['task_id'],'T001',name,{'verified':True},task['generation'])
    owner.record(task['task_id'],'finished',{},state='completed',generation=task['generation'])
    summary=owner.current(task['task_id'])['result_summary']
    assert summary['outcome']=='success' and summary['succeeded']==1
    assert summary['completion_basis']=='verified_photo' and summary['positioned']==0
