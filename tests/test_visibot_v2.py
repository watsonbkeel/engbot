"""V2 regression coverage: real gates/validation; hardware boundaries stay in tests."""
import pytest
from pi.visibot import TaskInput
from tests.test_visibot_runtime import execution


def test_person_and_self_reference_are_different_task_modes():
    assert TaskInput(request_id='v2-person-request',description='找人',target_kind='person',quantity='single',framing_version=2).target_kind=='person'
    goal=dict(request_id='v2-self-request',description='只找本人',target_kind='reference',quantity='single',reference_id='a'*32,subject=[0,0,1,1],match_mode='face',framing_version=2)
    assert TaskInput(**goal).match_mode=='face'
    with pytest.raises(ValueError): TaskInput(**{**goal,'target_kind':'person'})


def test_visual_gate_requires_three_new_sharp_exposure_stable_frames():
    from pi.vision_geometry import VisualStableGate
    gate=VisualStableGate()
    def f(seq,t,**kw):
        return dict(sequence=seq,monotonic=t,identity='T001',visible=True,error_x=.01,error_y=0,motion=0,sharpness=100,brightness=100,**kw)
    assert not gate.update(f(1,1),1)['ready']
    assert not gate.update(f(2,1.1),1.1)['ready']
    assert gate.update(f(3,1.21),1.21)['ready']
    assert not gate.update(f(3,1.21),1.21)['ready'], 'replay must reset'
    gate.reset()
    for i,brightness in enumerate([50,100,150]):
        frame=f(i+4,2+i*.1);frame['brightness']=brightness
        assert not gate.update(frame,frame['monotonic'])['ready']
    frame=f(9,3);frame['sharpness']=10
    assert not gate.update(frame,3)['ready']


def test_visual_servo_caps_steps_and_reports_best_effort_without_infinite_oscillation():
    from pi.vision_geometry import VisualServo
    c=dict(x_min=-60,x_max=60,y_min=-10,y_max=30,x_sign=1,y_sign=-1,max_step=10)
    servo=VisualServo()
    assert servo.update(.35,0,0,0,c)['dx']==5
    assert servo.update(.08,0,5,0,c)['dx']==2
    assert servo.update(.04,0,7,0,c)['dx']==1
    for ex in [-.04,.04,-.04]: result=servo.update(ex,0,8,0,c)
    assert result['best_effort'] and result['dx']==result['dy']==0
    assert result['accepted_error']==pytest.approx(.04)


def test_reference_auto_subject_is_explicitly_optional_but_face_mode_validated():
    from pi.vision_runtime import ReferenceInput
    assert ReferenceInput(data='a',match_mode='face').subject is None
    with pytest.raises(ValueError): ReferenceInput(data='a',match_mode='unknown')


def test_face_reference_never_falls_back_to_generic_face_or_orb(tmp_path):
    import numpy as np
    from pi.vision_cv import Perception
    engine=Perception(tmp_path)
    with pytest.raises(ValueError,match='人脸比对模型'):
        engine.detect(np.zeros((100,100,3),dtype=np.uint8),{'target_kind':'reference','match_mode':'face'},np.zeros((100,100,3),dtype=np.uint8))


def test_control_lease_excludes_viewers_and_expires_without_extending_on_read():
    from pi.vision_live import OperatorLease
    now=[0.]
    lease=OperatorLease(clock=lambda:now[0])
    assert lease.claim('browser-a')['operator']
    assert not lease.claim('browser-b')['operator']
    with pytest.raises(Exception):lease.require('browser-b')
    now[0]=29
    assert lease.view('browser-a')['remaining_seconds']==1
    now[0]=31
    assert lease.claim('browser-b')['operator']


def test_binary_preview_header_is_twelve_bytes_and_sequence_ordered():
    from pi.vision_live import pack_preview,unpack_preview
    blob=pack_preview(b'\xff\xd8jpeg',sequence=42,timestamp_ms=123)
    assert len(blob)==12+6
    assert unpack_preview(blob)==(42,123,b'\xff\xd8jpeg')
    with pytest.raises(ValueError):unpack_preview(b'bad')


def test_v2_executor_uses_three_stable_frames_and_same_photo_verification(execution):
    import time
    runtime,owner,task=execution
    owner.control(task['task_id'],{'request_id':'v2-stop-prior','action':'stop'})
    task=owner.create(dict(request_id='v2-create-red-balloon',description='红气球',target_kind='red_balloon',quantity='single',framing_version=2))
    original=runtime.camera.call
    def camera(body):
        result=original(body);result['brightness']=100
        return result
    runtime.camera.call=camera
    runtime.start(task['task_id']);runtime.thread.join(5)
    saved=owner.current(task['task_id'])
    assert saved['state']=='completed',saved['events'][-3:]
    assert saved['photos'][0]['data']['stable_frames']==3
    assert saved['photos'][0]['data']['stable_seconds']<2
    assert not saved['photos'][0]['data']['best_effort']
    assert saved['photos'][0]['data']['verified']


def test_signed_photo_scope_expiration_and_tamper_are_enforced():
    from english_class.vision_media import MediaSigner
    now=[100.]
    signer=MediaSigner(key=b'x'*32,clock=lambda:now[0])
    token=signer.issue('camera-a','s001','assets','task_'+'a'*32+'.jpg')
    assert signer.verify(token)['device_id']=='camera-a'
    with pytest.raises(ValueError):signer.verify(token+'z')
    now[0]=401
    with pytest.raises(ValueError):signer.verify(token)
    with pytest.raises(ValueError):signer.issue('camera-a','s001','assets','../other.jpg')


def test_media_vault_encrypts_new_files_and_reads_legacy_without_modifying(tmp_path):
    from pi.vision_media import PhotoVault
    vault=PhotoVault(tmp_path)
    path=tmp_path/'new.jpg';raw=b'\xff\xd8private-image';path.write_bytes(raw)
    vault.seal(path)
    assert raw not in path.read_bytes()
    assert vault.read(path)==raw
    assert (tmp_path/'vision-media.key').stat().st_mode&0o077==0
    old=tmp_path/'legacy.jpg';old.write_bytes(raw)
    assert vault.read(old)==raw and old.read_bytes()==raw


def test_saved_safety_profile_can_be_reused_only_after_known_position(execution):
    from pi.vision_runtime import Calibration
    runtime,owner,task=execution
    saved=runtime.calibration.path
    runtime.calibration=Calibration(saved)
    owner.vision.web_calibrated=False
    assert not runtime.reuse_safety_profile()
    owner.vision.web_calibrated=True
    assert runtime.reuse_safety_profile()
    assert runtime.status()['execution_ready']


@pytest.mark.asyncio
async def test_wechat_login_is_real_and_session_cannot_be_used_as_classroom_parent(tmp_path,db,monkeypatch):
    import json,httpx
    from english_class.vision_mp import MiniSessions
    from english_class.public_api import create_app
    from fastapi.testclient import TestClient
    db.add_student('s001','Parent_A_very_long_token','Brain_A_very_long_token')
    path=tmp_path/'devices.json';path.write_text(json.dumps({'camera-a':{'base_url':'http://100.73.202.93:8765','token_env':'VISION_RELAY_TEST_TOKEN','students':['s001']}}));path.chmod(0o600)
    monkeypatch.setenv('VISION_DEVICES_FILE',str(path));monkeypatch.setenv('VISION_RELAY_TEST_TOKEN','test-private-device-token')
    monkeypatch.setenv('VISIBOT_MP_STATE_DIR',str(tmp_path/'mp'))
    monkeypatch.setenv('VISIBOT_WECHAT_APP_ID','wx-test-app');monkeypatch.setenv('VISIBOT_WECHAT_APP_SECRET','test-server-secret')
    seen=[]
    def wechat(request):
        seen.append(request)
        return httpx.Response(200,json={'openid':'test-only-openid','session_key':'not-persisted'})
    manager=MiniSessions(tmp_path/'mp',db.authenticate,lambda device,who:True,transport=httpx.MockTransport(wechat))
    session=await manager.login({'code':'test-wechat-code','parent_credential':'Parent_A_very_long_token','student_id':'s001','device_id':'camera-a'})
    assert seen[0].url.host=='api.weixin.qq.com'
    who=manager.authenticate(session['token'])
    assert who['vision_device']=='camera-a'
    with TestClient(create_app(db,vision_transport=httpx.MockTransport(lambda r:httpx.Response(200,json={})))) as client:
        headers={'Authorization':'Bearer '+session['token']}
        assert client.get('/api/vision/devices?student_id=s001',headers=headers).status_code==200
        assert client.get('/api/vision/devices/camera-b/status?student_id=s001',headers=headers).status_code==403
        assert client.get('/api/config?student_id=s001',headers=headers).status_code==401
        assert client.get('/openapi.json').status_code==404
    contents=manager.path.read_bytes()
    assert b'Parent_A_very_long_token' not in contents and b'test-server-secret' not in contents and b'not-persisted' not in contents
    manager.revoke(session['token'],True)
    assert manager.authenticate(session['token']) is None


@pytest.mark.asyncio
async def test_unconfigured_wechat_never_issues_a_placeholder_session(tmp_path,monkeypatch):
    from english_class.vision_mp import MiniSessions
    monkeypatch.delenv('VISIBOT_WECHAT_APP_SECRET',raising=False)
    with pytest.raises(ValueError,match='尚未配置'):
        await MiniSessions(tmp_path,lambda _:None,lambda *a:None).login({'code':'test-code'})
    assert not (tmp_path/'visibot-mp.sqlite3').exists()


def test_live_auth_and_operator_fencing_never_start_camera_or_motion(tmp_path,monkeypatch):
    from pi.vision import Vision
    from pi.vision_api import create_app
    from fastapi.testclient import TestClient
    from starlette.websockets import WebSocketDisconnect
    monkeypatch.setenv('VISION_UNIFIED_CONTROL','1');monkeypatch.setenv('VISION_TASK_DB',str(tmp_path/'tasks.sqlite'))
    monkeypatch.setenv('VISION_HOME_FILE',str(tmp_path/'home-missing.json'))
    def forbidden(*a,**k):pytest.fail('live connection must not operate hardware')
    with TestClient(create_app(Vision(runner=forbidden),'test-device-credential')) as client:
        with pytest.raises(WebSocketDisconnect),client.websocket_connect('/api/live') as socket:
            socket.send_json({'type':'hello','token':'wrong'});socket.receive_json()
        with client.websocket_connect('/api/live') as socket:
            socket.send_json({'type':'hello','token':'test-device-credential','client_id':'browser-primary'})
            assert socket.receive_json()['payload']['operator']
            headers={'Authorization':'Bearer test-device-credential'}
            body={'request_id':'v2-live-task-create','description':'红气球','target_kind':'red_balloon','quantity':'single'}
            assert client.post('/api/tasks',headers=headers,json=body).status_code==409
            assert client.post('/api/tasks',headers={**headers,'X-Vision-Client':'browser-viewer'},json=body).status_code==409
            assert client.post('/api/tasks',headers={**headers,'X-Vision-Client':'browser-primary'},json=body).status_code==201
            assert client.post('/api/stop',headers=headers,json={'request_id':'v2-viewer-emergency-stop'}).status_code==200
            assert not client.get('/api/status',headers=headers).json()['camera_active']
