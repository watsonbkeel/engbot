import json

import httpx
import pytest
from fastapi.testclient import TestClient

from english_class.public_api import create_app


PARENT = {'Authorization': 'Bearer Parent_A_very_long_token'}


def test_bounded_setup_contract_is_parent_scoped_and_forwards_no_optical_values(relay):
    from tests.test_visibot_bounded import profile
    client, seen = relay
    url='/api/vision/devices/camera-a/calibration?student_id=s001'
    assert client.post(url,json=profile()).status_code==401
    assert seen==[]
    assert client.post(url,json=profile(),headers=PARENT).status_code==200
    body=json.loads(seen[-1].content)
    assert body['mode']=='bounded' and body['fov_x'] is None and not body['measured']
    assert body['x_min']==-110 and body['y_max']==30


@pytest.fixture
def relay(db, tmp_path, monkeypatch):
    db.add_student('s001', 'Parent_A_very_long_token', 'Brain_A_very_long_token')
    db.add_student('s002', 'Parent_B_very_long_token', 'Brain_B_very_long_token')
    config = tmp_path / 'devices.json'
    config.write_text(json.dumps({'camera-a': {'base_url': 'http://100.73.202.93:8765',
        'token_env': 'VISION_RELAY_TEST_TOKEN', 'students': ['s001']}}))
    config.chmod(0o600)
    monkeypatch.setenv('VISIBOT_MP_STATE_DIR',str(tmp_path/'mp-state'))
    monkeypatch.setenv('VISION_DEVICES_FILE', str(config))
    monkeypatch.setenv('VISION_RELAY_TEST_TOKEN', 'private-device-token-test')
    seen = []
    def handler(request):
        seen.append(request)
        if request.url.path == '/api/status':
            return httpx.Response(200, json={'device_id': 'camera-a', 'unified_control': True, 'startup_check': {'state':'ready','position_source':'servo_feedback','position':{'pan':-50.,'tilt':0.}}})
        return httpx.Response(200, json={'tasks': []})
    # Injection is an explicit test seam, never a runtime fallback.
    app = create_app(db, vision_transport=httpx.MockTransport(handler))
    with TestClient(app) as client:
        yield client, seen


def test_visual_permission_is_explicit_and_device_scoped(relay):
    client, seen = relay
    url = '/api/vision/devices/camera-a/status?student_id=s001'
    assert client.get(url).status_code == 401
    assert client.get(url, headers={'Authorization': 'Bearer Brain_A_very_long_token'}).status_code == 403
    assert client.get(url.replace('s001', 's002'), headers=PARENT).status_code == 403
    assert client.get(url.replace('s001', 's002'), headers={'Authorization': 'Bearer Parent_B_very_long_token'}).status_code == 403
    assert client.get(url.replace('camera-a', 'camera-b'), headers=PARENT).status_code == 403
    assert seen == []
    response = client.get(url, headers=PARENT)
    assert response.status_code == 200
    assert seen[0].headers['Authorization'] == 'Bearer private-device-token-test'
    assert seen[0].headers['X-Vision-Device'] == 'camera-a'
    devices = client.get('/api/vision/devices?student_id=s001', headers=PARENT)
    assert devices.json() == {'devices': [{'device_id': 'camera-a'}]}
    assert 'private-device-token-test' not in devices.text
    assert '100.73.202.93' not in devices.text
    assert client.post('/internal/tts?student_id=s001', headers=PARENT,
                       json={'segments': [{'text': 'test', 'language': 'en'}]}).status_code == 403


def test_visual_relay_allowlist_and_no_implicit_grant(db):
    db.add_student('s001', 'Parent_A_very_long_token', 'Brain_A_very_long_token')
    with TestClient(create_app(db)) as client:
        assert client.get('/api/vision/devices?student_id=s001', headers=PARENT).json() == {'devices': []}
        assert client.get('/api/vision/devices/camera-a/status?student_id=s001', headers=PARENT).status_code == 403
        assert client.post('/api/vision/devices/camera-a/internal/tts?student_id=s001', headers=PARENT, json={}).status_code == 404


def test_relay_uses_fixed_upstream_and_does_not_replay_post(relay):
    client, seen = relay
    body = {'request_id': 'create-visual-001', 'description': '找一个水瓶', 'target_kind': 'bottle',
            'quantity': 'single', 'match_mode': 'category'}
    result = client.post('/api/vision/devices/camera-a/tasks?student_id=s001', headers=PARENT, json=body)
    assert result.status_code == 200
    assert len(seen) == 1
    assert seen[0].url.path == '/api/tasks'
    assert json.loads(seen[0].content)['description'] == body['description']


def test_relay_errors_hide_upstream_secrets(db, tmp_path, monkeypatch):
    db.add_student('s001', 'Parent_A_very_long_token', 'Brain_A_very_long_token')
    config = tmp_path / 'devices.json'
    config.write_text(json.dumps({'camera-a': {'base_url': 'http://127.0.0.1:8765',
        'token_env': 'VISION_RELAY_TEST_TOKEN', 'students': ['s001']}}))
    config.chmod(0o600)
    monkeypatch.setenv('VISION_DEVICES_FILE', str(config))
    monkeypatch.setenv('VISION_RELAY_TEST_TOKEN', 'private-device-token-test')
    def handler(request):
        raise httpx.ConnectError('private-device-token-test', request=request)
    with TestClient(create_app(db, vision_transport=httpx.MockTransport(handler))) as client:
        result = client.get('/api/vision/devices/camera-a/status?student_id=s001', headers=PARENT)
        assert result.status_code == 503
        assert 'private-device-token-test' not in result.text
        assert result.json()['error_code'] == 'VisionOffline'


def test_public_to_owner_contract_and_web_use_same_tasks(db, tmp_path, monkeypatch):
    from pi.vision import Vision
    from pi.vision_api import create_app as owner_app
    db.add_student('s001', 'Parent_A_very_long_token', 'Brain_A_very_long_token')
    monkeypatch.setenv('VISION_UNIFIED_CONTROL','1')
    monkeypatch.setenv('VISION_DEVICE_ID','camera-a')
    monkeypatch.setenv('VISION_TASK_DB',str(tmp_path/'visual.sqlite3'))
    monkeypatch.setenv('VISION_RELAY_TEST_TOKEN','private-device-token-test')
    config=tmp_path/'devices.json'
    config.write_text(json.dumps({'camera-a':{'base_url':'http://127.0.0.1:8765','token_env':'VISION_RELAY_TEST_TOKEN','students':['s001']}}))
    config.chmod(0o600);monkeypatch.setenv('VISION_DEVICES_FILE',str(config))
    vision=Vision(runner=lambda *a,**k:pytest.fail('契约测试不得操作硬件'))
    owner=owner_app(vision,'private-device-token-test')
    with TestClient(owner) as local, TestClient(create_app(db,vision_transport=httpx.ASGITransport(app=owner))) as public:
        web=public.get('/vision/')
        assert web.status_code==200 and 'data-access="parent"' in web.text
        assert 'private-device-token-test' not in web.text
        prefix='/api/vision/devices/camera-a'
        task=public.post(prefix+'/tasks?student_id=s001',headers=PARENT,json={
            'request_id':'end-to-end-create','description':'找一瓶水','target_kind':'bottle','quantity':'single'}).json()
        assert task['state']=='queued'
        local_task=local.get('/api/tasks/'+task['task_id'],headers={'Authorization':'Bearer private-device-token-test'}).json()
        assert local_task==task
        assert public.post(prefix+'/stop?student_id=s001',headers=PARENT,json={'request_id':'end-to-end-stop'}).status_code==200
        assert local.get('/api/tasks/'+task['task_id'],headers={'Authorization':'Bearer private-device-token-test'}).json()['state']=='stopped'


def test_visual_relay_has_total_deadline_not_only_read_timeout(relay, db, monkeypatch):
    import asyncio
    monkeypatch.setattr('english_class.vision_relay.RELAY_DEADLINE_SECONDS',0.01,raising=False)
    class SlowStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            await asyncio.sleep(0.05)
            yield b'{"tasks":[]}'
    def handler(request):
        return httpx.Response(200,stream=SlowStream())
    with TestClient(create_app(db,vision_transport=httpx.MockTransport(handler))) as client:
        result=client.get('/api/vision/devices/camera-a/tasks?student_id=s001',headers=PARENT)
        assert result.status_code==503
        assert result.json()['error_code']=='VisionOffline'


@pytest.mark.parametrize('method,path,body',[
    ('GET','/references',None),('GET','/preview.jpg',None),('GET','/observation',None),
    ('POST','/references',{'data':'not_an_image','subject':[0,0,1,1]}),
    ('POST','/camera',{'on':True}),
    ('POST','/tasks/'+('a'*32)+'/lease',None),
    ('POST','/tasks/'+('a'*32)+'/confirm',{'request_id':'confirm-123','target_id':'T001','accept':True}),
    ('DELETE','/references/'+('a'*32),None),
    ('DELETE','/tasks/'+('a'*32)+'/artifacts',None),
    ('GET','/assets/task_'+('a'*32)+'.jpg',None),
])
def test_all_new_visual_routes_require_parent_and_device_grant(relay,method,path,body):
    client,seen=relay
    url='/api/vision/devices/camera-a'+path+'?student_id=s001'
    assert client.request(method,url,json=body).status_code==401
    assert client.request(method,url,headers={'Authorization':'Bearer Brain_A_very_long_token'},json=body).status_code==403
    assert client.request(method,url.replace('s001','s002'),headers={'Authorization':'Bearer Parent_B_very_long_token'},json=body).status_code==403
    assert seen==[]


@pytest.mark.parametrize('detail,expected',[
    ('请先在现场开启连续相机预览。','请先在现场开启连续相机预览。'),
    ('设备由任务占用，请先停止或明确手动接管','设备由任务占用，请先停止或明确手动接管'),
    ('主体缺少纹理，不能可靠进行几何外观匹配；请拍清楚有图案的正面','主体缺少纹理，不能可靠进行几何外观匹配；请拍清楚有图案的正面'),
    ('主体范围无效','主体范围无效'),
    ('unexpected private-device-token-test',None),
])
def test_relay_preserves_only_known_safe_device_guidance(relay,db,detail,expected):
    client,_=relay
    with TestClient(create_app(db,vision_transport=httpx.MockTransport(
        lambda request:httpx.Response(409,json={'detail':detail})))) as public:
        result=public.get('/api/vision/devices/camera-a/status?student_id=s001',headers=PARENT)
        assert result.status_code==409
        if expected:assert result.json()['detail']==expected
        else:assert 'private-device-token-test' not in result.text


@pytest.mark.parametrize('action',['restart','delete'])
def test_management_actions_remain_parent_and_device_scoped(relay,action):
    client,seen=relay
    url='/api/vision/devices/camera-a/tasks/'+'a'*32+'/control?student_id=s001'
    body={'request_id':'management-request','action':action}
    assert client.post(url,json=body).status_code==401
    assert client.post(url,json=body,headers={'Authorization':'Bearer Brain_A_very_long_token'}).status_code==403
    assert not seen
    assert client.post(url,json=body,headers=PARENT).status_code==200
    assert json.loads(seen[-1].content)==body


def test_task_edit_and_fast_restart_relay_parent_scope(relay):
    client,seen=relay
    url='/api/vision/devices/camera-a/tasks/'+'a'*32+'/edit?student_id=s001'
    body={'request_id':'edit-public-request','description':'找花','target_kind':'other','quantity':'single','expected_generation':2,'expected_revision':9}
    assert client.post(url,json=body).status_code==401
    assert client.post(url,json=body,headers={'Authorization':'Bearer Brain_A_very_long_token'}).status_code==403
    assert client.post(url.replace('s001','s002'),json=body,headers={'Authorization':'Bearer Parent_B_very_long_token'}).status_code==403
    assert not seen
    assert client.post(url,json=body,headers=PARENT).status_code==200
    forwarded=json.loads(seen[-1].content)
    assert forwarded['expected_generation']==2 and forwarded['expected_revision']==9
    control=url.replace('/edit?','/control?')
    assert client.post(control,json={'request_id':'fast-public-request','action':'restart','execution_mode':'find_and_return'},headers=PARENT).status_code==200
    assert json.loads(seen[-1].content)['execution_mode']=='find_and_return'
    assert client.post(control,json={'request_id':'invalid-public-request','action':'delete','execution_mode':'find_and_return'},headers=PARENT).status_code==422


def test_bluetooth_configuration_is_parent_device_scoped_and_strict(relay):
    client,seen=relay;url='/api/vision/devices/camera-a/bluetooth?student_id=s001'
    body={'action':'select','address':'11:22:33:44:55:66','profile':'hfp','microphone':True}
    assert client.get(url).status_code==401
    assert client.post(url,json=body,headers={'Authorization':'Bearer Brain_A_very_long_token'}).status_code==403
    assert client.post(url.replace('camera-a','camera-b'),json=body,headers=PARENT).status_code==403
    assert seen==[]
    assert client.post(url,json={**body,'address':'bad; reboot'},headers=PARENT).status_code==422
    assert seen==[]
    assert client.post(url,json=body,headers=PARENT).status_code==200
    assert seen[-1].url.path=='/api/bluetooth' and json.loads(seen[-1].content)==body
    assert client.get(url,headers=PARENT).status_code==200
    assert seen[-1].method=='GET'


def test_volume_routes_preserve_user_device_scope_without_claiming_motion(relay):
    client,seen=relay
    path='/api/vision/devices/camera-a/audio/volume?student_id=s001'
    assert client.get(path).status_code==401
    assert client.get(path.replace('s001','s002'),headers=PARENT).status_code==403
    assert client.get(path,headers={'Authorization':'Bearer Brain_A_very_long_token'}).status_code==403
    assert not seen
    assert client.get(path,headers=PARENT).status_code==200
    assert seen[-1].url.path=='/api/audio/volume'
    assert client.post(path,headers=PARENT,json={'volume':90,'output_id':'a'*64}).status_code==200
    assert json.loads(seen[-1].content)=={'volume':90,'output_id':'a'*64}
    count=len(seen)
    assert client.post(path,headers=PARENT,json={'volume':True,'output_id':'a'*64}).status_code==422
    assert len(seen)==count


def test_startup_feedback_status_relay_is_authorized_and_lossless(relay):
    client,seen=relay
    url='/api/vision/devices/camera-a/status?student_id=s001'
    assert client.get(url).status_code==401
    assert not seen
    status=client.get(url,headers=PARENT).json()['startup_check']
    assert status=={'state':'ready','position_source':'servo_feedback','position':{'pan':-50.,'tilt':0.}}
