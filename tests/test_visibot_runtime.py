import base64
import io
import time

import pytest
from PIL import Image

from pi.visibot import TaskInput, TaskStore, TaskCoordinator, TaskError


def test_reference_contract_requires_explicit_subject_and_reference():
    goal=dict(request_id='request-123',description='寻找相似包装',target_kind='reference',quantity='all',match_mode='appearance',reference_id='a'*32,subject=(0,0,1,1))
    assert TaskInput(**goal).reference_id=='a'*32
    with pytest.raises(ValueError): TaskInput(**{**goal,'subject':None})
    with pytest.raises(ValueError): TaskInput(**{**goal,'subject':(.8,0,.4,1)})


def test_calibration_is_separate_from_saved_home_and_clears_position_on_restart(tmp_path):
    from pi.vision_runtime import Calibration
    home=tmp_path/'vision-home.json';home.write_text('{"x":-50,"y":0}')
    c=Calibration(tmp_path/'calibration.json')
    assert not c.ready(False)
    profile=dict(x=-50,y=0,x_min=-70,x_max=-30,y_min=0,y_max=20,fov_x=60,fov_y=40,x_sign=1,y_sign=-1,min_step=1,max_step=5,backlash=1,overlap=.4,measured=True)
    c.save(profile)
    assert c.ready(True) and not c.ready(False)
    assert home.read_text()=='{"x":-50,"y":0}'
    assert not Calibration(c.path).ready(True)  # restart requires on-site confirmation


def test_software_start_cannot_move_or_open_camera_before_calibration(tmp_path):
    from pi.vision_runtime import Runtime
    class Hardware:
        web_calibrated=False
        def execute(self,*a,**kw): pytest.fail('hardware must not be called')
    owner=TaskCoordinator(TaskStore(tmp_path/'tasks.sqlite','camera'),Hardware())
    runtime=Runtime(owner,tmp_path)
    task=owner.create(dict(request_id='create-123',description='红气球',target_kind='red_balloon',quantity='all'))
    with pytest.raises(TaskError,match='标定'): runtime.start(task['task_id'])
    assert runtime.camera.process is None
    runtime.close()


def test_upload_rejects_fake_image_and_missing_subject(tmp_path):
    from pi.vision_assets import Assets
    from pi.vision_runtime import CameraWorker
    worker=CameraWorker(python=__import__('sys').executable)
    assets=Assets(tmp_path,worker)
    try:
        with pytest.raises(TaskError): assets.upload({'data':base64.b64encode(b'not image').decode(),'subject':[0,0,1,1]})
        stream=io.BytesIO();Image.new('RGB',(120,100),'red').save(stream,format='JPEG')
        with pytest.raises(TaskError,match='线上视觉网关未配置'): assets.upload({'data':base64.b64encode(stream.getvalue()).decode()})
    finally: worker.close()


@pytest.fixture
def execution(tmp_path):
    from pi.vision_runtime import Runtime
    from threading import Event
    class Hardware:
        web_calibrated=True
        x=y=0
        last_error=None
        def set_lights(self,on):self.lights_on=bool(on)
        def execute(self,*a,**kw):pytest.fail('centered fixture must not move')
    class Camera:
        process=None
        sequence=0
        sharpness=100
        capture_entered=Event()
        release_capture=None
        captures=0
        def call(self,body):
            self.sequence+=1
            detection={'box':[.45,.42,.1,.16],'signature':[1,0],'confidence':'high','evidence':{'adapter':'test_only'}}
            data={'sequence':self.sequence,'monotonic':time.monotonic(),'captured_at':time.time(),'motion':0.,'detections':[detection],'sharpness':self.sharpness}
            if body['action']=='capture':
                self.captures+=1;self.capture_entered.set()
                if self.release_capture:self.release_capture.wait(6)
                Image.new('RGB',(640,360),'red').save(body['path'])
            else:
                s=io.BytesIO();Image.new('RGB',(640,360),'red').save(s,format='JPEG');data['jpeg']=base64.b64encode(s.getvalue()).decode()
            return data
        def close(self):pass
    owner=TaskCoordinator(TaskStore(tmp_path/'tasks.sqlite','camera'),Hardware())
    runtime=Runtime(owner,tmp_path);runtime.camera=Camera();runtime.camera_active=True
    runtime.capabilities={k:True for k in ('red_balloon','person','face','bottle','reference')}
    from types import SimpleNamespace
    runtime.perception=SimpleNamespace(cloud=False,
        observe=lambda camera,frame,goal,reference,vault:frame,
        verify_photo=lambda camera,photo,path,goal,reference,vault:photo)
    runtime.calibration.save(dict(x=0,y=0,x_min=0,x_max=0,y_min=0,y_max=0,fov_x=60,fov_y=40,x_sign=1,y_sign=-1,min_step=1,max_step=5,backlash=0,overlap=.4,measured=True))
    task=owner.create(dict(request_id='executor-create',description='红气球',target_kind='red_balloon',quantity='all'))
    yield runtime,owner,task
    runtime.close()


def test_real_executor_requires_continuous_stability_and_verified_photo(execution):
    runtime,owner,task=execution
    runtime.start(task['task_id']);runtime.thread.join(7)
    saved=owner.current(task['task_id'])
    assert saved['state']=='completed',saved['events'][-3:]
    assert runtime.camera.captures==1 and len(saved['photos'])==1
    assert saved['photos'][0]['data']['stable_seconds']>=2
    assert saved['targets'][0]['status']=='completed'
    assert (runtime.directory/saved['photos'][0]['name']).is_file()


def test_stop_during_capture_never_commits_completion_or_orphan_photo(execution):
    from threading import Event
    runtime,owner,task=execution
    runtime.camera.release_capture=Event()
    runtime.start(task['task_id'])
    assert runtime.camera.capture_entered.wait(6)
    result=owner.halt({'request_id':'stop-during-capture'})
    assert result['stopping']
    runtime.camera.release_capture.set();runtime.thread.join(3)
    saved=owner.current(task['task_id'])
    assert saved['state']=='stopped' and saved['photos']==[]
    assert list(runtime.directory.glob('task_*.jpg'))==[]


def test_worker_freshness_keeps_sensor_age_instead_of_resetting_on_delivery(monkeypatch):
    import numpy as np
    import pi.vision_worker as module
    class Request:
        def get_metadata(self):return {'SensorTimestamp':9_700_000_000}
        def make_array(self,stream):return np.zeros((540,640),dtype=np.uint8)
        def release(self):pass
    class Camera:
        def capture_request(self):return Request()
    worker=module.Worker();worker.camera=Camera()
    monkeypatch.setattr(module.time,'CLOCK_BOOTTIME',7,raising=False)
    monkeypatch.setattr(module.time,'clock_gettime_ns',lambda clock:10_000_000_000)
    monkeypatch.setattr(module.time,'monotonic',lambda:100.)
    monkeypatch.setattr(module.time,'time',lambda:1000.)
    frame=worker.call({'action':'frame'})
    assert frame['monotonic']==pytest.approx(99.7)
    assert frame['captured_at']==pytest.approx(999.7)


@pytest.mark.parametrize('failures', [1, 2, 3])
def test_changed_cloud_observation_retries_fresh_frames_with_a_limit(execution, failures):
    from pi.vision_cloud import ObservationChanged
    runtime, owner, task = execution
    owner.begin(task['task_id']); runtime.started=time.monotonic(); runtime.lease_until=time.monotonic()+30
    calls=[]
    def perceive(camera, frame, *args):
        calls.append(frame['sequence'])
        if len(calls)<=failures: raise ObservationChanged('等待云端期间画面或目标已变化')
        return frame
    runtime.perception.observe=perceive
    if failures==3:
        with pytest.raises(TaskError, match='3次.*画面|画面.*3次'): runtime.observe(task['goal'])
        assert runtime.observed_jpeg is None
    else:
        frame=runtime.observe(task['goal'])
        assert frame['sequence']==calls[-1]
    assert len(calls)==min(failures+1,3) and len(set(calls))==len(calls)
    assert runtime.model_requests==len(calls)
    assert len([e for e in owner.current(task['task_id'])['events'] if e['kind']=='observation_retry'])==min(failures,2)
    assert runtime.camera.captures==0


@pytest.mark.parametrize('change', ['stop', 'pause', 'lease', 'pose', 'provider'])
def test_observation_retry_never_crosses_stop_pose_or_provider_failure(execution, change):
    from pi.vision_cloud import ObservationChanged
    runtime, owner, task=execution
    owner.begin(task['task_id']);runtime.started=time.monotonic();runtime.lease_until=time.monotonic()+30
    calls=[]
    def perceive(*args):
        calls.append(1)
        if change=='stop':owner.control(task['task_id'], {'request_id':'stop-reobserve-123', 'action':'stop'})
        if change=='pause':owner.control(task['task_id'], {'request_id':'pause-reobserve-123', 'action':'pause'})
        if change=='lease':runtime.lease_until=0
        if change=='pose':runtime.vision.x+=1
        if change=='provider':raise ValueError('线上视觉识别不可用')
        raise ObservationChanged('画面变化')
    runtime.perception.observe=perceive
    with pytest.raises(TaskError):runtime.observe(task['goal'])
    assert len(calls)==1 and runtime.observed_jpeg is None
    assert runtime.camera.captures==0


def test_worker_marks_changed_scene_as_retryable_without_accepting_old_boxes(monkeypatch):
    import numpy as np
    from pi.vision_cloud import ObservationChanged
    from pi.vision_worker import Worker
    worker=Worker()
    worker.anchor={'sequence':7, 'monotonic':time.monotonic(), 'gray':np.zeros((90,160),dtype=np.uint8)}
    monkeypatch.setattr(worker,'latest',lambda **kw:{'image':np.full((360,640,3),200,dtype=np.uint8)})
    with pytest.raises(ObservationChanged):worker.validate_cloud({'sequence':7,'detections':[]})


def test_retryable_observation_survives_worker_ipc(monkeypatch, capsys):
    import json
    import pi.vision_worker as worker_module
    from pi.vision_cloud import ObservationChanged
    from pi.vision_runtime import CameraWorker
    import pi.vision_runtime as runtime_module
    class Worker:
        def call(self, body):raise ObservationChanged('画面变化')
        def close(self):pass
    monkeypatch.setattr(worker_module,'Worker',Worker)
    monkeypatch.setattr(worker_module.sys,'stdin',io.StringIO('{"action":"validate_cloud"}\n'))
    worker_module.main()
    reply=capsys.readouterr().out
    assert json.loads(reply)['error_code']=='observation_changed'
    from types import SimpleNamespace
    process=SimpleNamespace(stdin=io.BytesIO(),stdout=SimpleNamespace(fileno=lambda:99))
    camera=CameraWorker();camera.process=process
    monkeypatch.setattr(runtime_module.select,'select',lambda *args:([process.stdout],[],[]))
    monkeypatch.setattr(runtime_module.os,'read',lambda *args:reply.encode())
    with pytest.raises(ObservationChanged):camera.call({'action':'validate_cloud'})
    assert camera.process is process, 'scene change must not close the continuous camera process'


def test_saved_unstarted_goal_allows_camera_and_calibration_preparation(tmp_path):
    from pi.vision_runtime import Runtime
    class Hardware:
        x = y = 0
        web_calibrated = False
        def execute(self, *args, **kwargs): pytest.fail('preparation must not move hardware')
    class Camera:
        process = None
        def call(self, body): return {'face': True} if body['action'] == 'capabilities' else {}
        def close(self): pass
    class Thread:
        def __init__(self, **kwargs): pass
        def start(self): pass
        def join(self, **kwargs): pass
    import unittest.mock
    owner = TaskCoordinator(TaskStore(tmp_path / 'tasks.sqlite', 'camera'), Hardware())
    runtime = Runtime(owner, tmp_path)
    runtime.camera = Camera()
    task = owner.create(dict(request_id='prepare-face-goal', description='找到一个人脸', target_kind='face', quantity='single'))
    with unittest.mock.patch('pi.vision_runtime.Thread', Thread):
        assert runtime.camera_control(True)['camera_active']
    profile = dict(x=0,y=0,x_min=-10,x_max=10,y_min=0,y_max=10,fov_x=60,fov_y=40,x_sign=1,y_sign=-1,min_step=1,max_step=2,backlash=0,overlap=.4,measured=True)
    assert runtime.calibrate(profile)['execution_ready']
    saved = owner.current(task['task_id'])
    assert saved['state'] == 'queued'
    assert [e['kind'] for e in saved['events']] == ['created']
    # Explicit prep allowance must not allow arbitrary manual movement.
    with pytest.raises(TaskError, match='任务占用'):
        with owner.manual_access(): pytest.fail('manual movement must remain blocked')
    runtime.close()


@pytest.mark.parametrize('state', ['running', 'paused', 'stopping', 'interrupted', 'awaiting_confirmation'])
def test_camera_and_calibration_preparation_do_not_bypass_owned_task(tmp_path, state):
    from pi.vision_runtime import Runtime
    class Hardware:
        web_calibrated = True
        def execute(self, *args, **kwargs): pytest.fail('must not move')
    owner = TaskCoordinator(TaskStore(tmp_path / 'tasks.sqlite', 'camera'), Hardware())
    runtime = Runtime(owner, tmp_path)
    task = owner.create(dict(request_id='prepare-locked-face', description='人脸', target_kind='face', quantity='single'))
    owner.record(task['task_id'], 'test-state', state=state)
    with pytest.raises(TaskError, match='任务占用'): runtime.camera_control(True)
    with pytest.raises(TaskError, match='任务占用'): runtime.calibrate({})
    assert runtime.camera.process is None
    runtime.close()


def test_recovery_keeps_never_started_goal_queued_without_starting_it(tmp_path):
    class Hardware:
        web_calibrated = False
        def execute(self, *args, **kwargs): pytest.fail('recovery must not move')
    owner = TaskCoordinator(TaskStore(tmp_path / 'tasks.sqlite', 'camera'), Hardware())
    task = owner.create(dict(request_id='recover-saved-face', description='人脸', target_kind='face', quantity='single'))
    owner.recover()
    saved = owner.current(task['task_id'])
    assert saved['state'] == 'queued'
    assert [e['kind'] for e in saved['events']] == ['created']


def test_recovery_still_interrupts_resumed_queued_execution(tmp_path):
    class Hardware:
        web_calibrated = True
    owner = TaskCoordinator(TaskStore(tmp_path / 'tasks.sqlite', 'camera'), Hardware())
    task = owner.create(dict(request_id='recover-resumed-face', description='人脸', target_kind='face', quantity='single'))
    owner.begin(task['task_id'])
    owner.control(task['task_id'], {'request_id':'pause-before-recovery','action':'pause'})
    owner.control(task['task_id'], {'request_id':'resume-before-recovery','action':'resume'})
    owner.recover()
    assert owner.current(task['task_id'])['state'] == 'interrupted'


def test_legacy_shutdown_interruption_of_never_started_goal_restores_preparation_only(tmp_path):
    class Hardware:
        web_calibrated=False
        def execute(self, *args, **kwargs):pytest.fail('migration must not move')
    owner=TaskCoordinator(TaskStore(tmp_path/'tasks.sqlite','camera'),Hardware())
    task=owner.create(dict(request_id='legacy-saved-goal',description='人脸',target_kind='face',quantity='single'))
    owner.record(task['task_id'],'interrupted',{'reason':'service_restarted'},state='interrupted')
    owner.recover()
    saved=owner.current(task['task_id'])
    assert saved['state']=='queued'
    assert saved['events'][-1]['kind']=='preparation_restored'
    assert not any(e['kind']=='started' for e in saved['events'])


def test_interruption_with_other_history_is_not_promoted_to_preparation(tmp_path):
    class Hardware:web_calibrated=True
    owner=TaskCoordinator(TaskStore(tmp_path/'tasks.sqlite','camera'),Hardware())
    task=owner.create(dict(request_id='legacy-paused-goal',description='人脸',target_kind='face',quantity='single'))
    owner.control(task['task_id'],{'request_id':'legacy-paused-before-start','action':'pause'})
    owner.record(task['task_id'],'interrupted',{'reason':'service_restarted'},state='interrupted')
    owner.recover()
    assert owner.current(task['task_id'])['state']=='interrupted'


def test_completed_task_restart_runs_fresh_stability_and_photo(execution):
    runtime,owner,task=execution
    runtime.start(task['task_id']);runtime.thread.join(7)
    assert owner.current(task['task_id'])['state']=='completed'
    runtime.start(task['task_id'],restart=True);runtime.thread.join(7)
    saved=owner.current(task['task_id'])
    assert saved['state']=='completed',saved['events'][-5:]
    assert runtime.camera.captures==2 and len(saved['photos'])==1
    assert saved['photos'][0]['data']['stable_seconds']>=2
    archive=next(e['data'] for e in saved['events'] if e['kind']=='restarted')
    assert len(archive['previous_photos'])==1
    assert (runtime.directory/archive['previous_photos'][0]['name']).is_file()
