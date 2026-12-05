"""Voice must claim and renew the same owner as the web client."""
import json
import httpx
import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def owner_api(tmp_path,monkeypatch):
    from pi.vision import Vision
    from pi.vision_api import create_app
    monkeypatch.setenv('VISION_UNIFIED_CONTROL','1')
    monkeypatch.setenv('VISION_TASK_DB',str(tmp_path/'tasks.sqlite3'))
    monkeypatch.setenv('VISION_HOME_FILE',str(tmp_path/'missing-home.json'))
    monkeypatch.setenv('VISION_WEB_TOKEN','voice-test-private-control-token')
    monkeypatch.setenv('VISION_DEVICE_ID','camera')
    vision=Vision(runner=lambda *a,**k:pytest.fail('contract test must never operate hardware'))
    app=create_app(vision,'voice-test-private-control-token')
    with TestClient(app) as client:
        yield client,app,vision


def headers(client_id):
    return {'Authorization':'Bearer voice-test-private-control-token','X-Vision-Client':client_id}


def test_voice_claims_free_device_and_starts_without_browser_control(owner_api):
    from pi.vision_client import VisionClient
    web,app,vision=owner_api;web_headers=headers('browser-primary')
    vision.web_calibrated=True
    app.state.runtime.status=lambda:{'execution_ready':True,'camera_active':True,'camera_fresh':True}
    def start(ident,**kwargs):
        app.state.coordinator.begin(ident)
        return app.state.coordinator.current(ident)
    app.state.runtime.start=start
    seen=[]
    def forward(request):
        seen.append((request.method,request.url.path))
        response=web.request(request.method,request.url.path,headers=dict(request.headers),content=request.content)
        return httpx.Response(response.status_code,json=response.json())
    voice=VisionClient(transport=httpx.MockTransport(forward));voice.watch=lambda ident:None
    message=voice.task_text('找到一个人脸并居中对齐拍照')
    assert message=='收到，寻找人脸。',message
    assert seen[0]==('POST','/api/operator')
    task=web.get('/api/tasks',headers=web_headers).json()['tasks'][0]
    assert task['state']=='running' and task['goal']['framing_version']==2 and task['goal']['target_kind']=='face'
    assert task['goal']['execution_mode']=='scan_then_align'
    assert len(message)<=16
    assert not web.get('/api/status',headers=web_headers).json()['operator']['operator']


@pytest.mark.parametrize('busy',['running','paused','manual'])
def test_idle_voice_takeover_never_stops_busy_device(owner_api,busy):
    web,app,vision=owner_api;h=headers('browser-primary')
    web.post('/api/operator',headers=h,json={});vision.web_calibrated=True
    if busy=='manual':app.state.coordinator.manual_inflight=True
    else:
        task=web.post('/api/tasks',headers=h,json={'request_id':'busy-test-create','description':'找到一个人脸','target_kind':'face','quantity':'single','framing_version':2}).json()
        app.state.coordinator.begin(task['task_id'])
        if busy=='paused':app.state.coordinator.control(task['task_id'],{'request_id':'busy-test-pause','action':'pause'})
    response=web.post('/api/operator',headers=headers('voice-new-controller'),json={'idle_takeover':True})
    assert response.status_code==409,response.text
    assert web.get('/api/status',headers=h).json()['operator']['operator']
    if busy!='manual':assert app.state.coordinator.current(task['task_id'])['state']==busy
    app.state.coordinator.manual_inflight=False


def test_voice_monitor_renews_operator_before_task_lease_and_reports_estimate(monkeypatch):
    import pi.vision_client as module
    seen=[];reads=[0]
    class Inline:
        def __init__(self,target,**kw):self.target=target
        def start(self):self.target()
    monkeypatch.setattr(module,'Thread',Inline);monkeypatch.setattr(module.time,'sleep',lambda t:None)
    voice=module.VisionClient()
    def request(method,path,body=None):
        seen.append((method,path,body))
        if path=='/api/operator':return {'operator':True}
        if path.endswith('/lease'):return {'ok':True}
        reads[0]+=1
        return {'state':'running' if reads[0]==1 else 'completed','events':[] if reads[0]==1 else [{'sequence':1,'kind':'finished','data':{'success':1,'failed':0}}],
                'result_summary':{'completion_basis':'snapshot_estimated','succeeded':1,'outcome':'success'}}
    voice.request=request;voice.watch('face-task')
    assert ('POST','/api/operator',{'renew':True}) in seen
    assert seen.index(('POST','/api/operator',{'renew':True}))<seen.index(('POST','/api/tasks/face-task/lease',None))
    message=voice.poll_message()
    assert '估算定位' in message and '合格照片' not in message


def test_voice_busy_reason_is_actionable_and_cannot_leak_response(monkeypatch):
    from pi.vision_client import VisionClient
    monkeypatch.setenv('VISION_WEB_TOKEN','voice-test-private-control-token')
    voice=VisionClient(transport=httpx.MockTransport(lambda r:httpx.Response(409,json={'detail':'private-device-token-test'})))
    message=voice.task_text('找到一个人脸并居中对齐拍照')
    assert '占用' in message and '稍后' in message and len(message)<=16 and 'private' not in message


def test_voice_does_not_take_over_even_an_idle_browser_lease(owner_api):
    from pi.vision_client import VisionClient
    web,app,vision=owner_api;h=headers('browser-primary')
    assert web.post('/api/operator',headers=h,json={}).json()['operator']
    seen=[]
    def forward(req):
        seen.append((req.method,req.url.path,json.loads(req.content) if req.content else None))
        result=web.request(req.method,req.url.path,headers=dict(req.headers),content=req.content)
        return httpx.Response(result.status_code,json=result.json())
    voice=VisionClient(transport=httpx.MockTransport(forward))
    assert voice.task_text('找到手机')=='其他控制端正在操作。'
    assert seen==[('POST','/api/operator',{}),('GET','/api/status',None)]
    assert web.get('/api/status',headers=h).json()['operator']['operator']
    assert web.get('/api/tasks',headers=h).json()['tasks']==[]


def test_original_voice_can_renew_while_running_without_stopping_task(owner_api):
    web,app,vision=owner_api;h=headers('voice-original-controller')
    web.post('/api/operator',headers=h,json={});vision.web_calibrated=True
    task=web.post('/api/tasks',headers=h,json={'request_id':'voice-renew-active','description':'找到一个人脸','target_kind':'face','quantity':'single','framing_version':2}).json()
    app.state.coordinator.begin(task['task_id'])
    for body in [{},{'idle_takeover':True}]:
        response=web.post('/api/operator',headers=h,json=body)
        assert response.status_code==200 and response.json()['operator']
        assert app.state.coordinator.current(task['task_id'])['state']=='running'


@pytest.mark.parametrize('body',[{'idle_takeover':'true'},{'idle_takeover':1},{'idle_takeover':True,'takeover':True}])
def test_idle_control_flag_is_strict_and_has_no_stop_side_effect(owner_api,body):
    web,app,vision=owner_api;h=headers('browser-primary')
    web.post('/api/operator',headers=h,json={})
    assert web.post('/api/operator',headers=headers('voice-new-controller'),json=body).status_code==422
    assert web.get('/api/status',headers=h).json()['operator']['operator']


def test_voice_monitor_losing_operator_never_renews_task_or_takes_over(monkeypatch):
    import pi.vision_client as module
    class Inline:
        def __init__(self,target,**kw):self.target=target
        def start(self):self.target()
    monkeypatch.setattr(module,'Thread',Inline);seen=[];voice=module.VisionClient()
    def request(method,path,body=None):
        seen.append((method,path,body))
        return {'operator':False} if path=='/api/operator' else {'state':'running','events':[]}
    voice.request=request;voice.watch('face-task')
    assert seen==[('GET','/api/tasks/face-task',None),('POST','/api/operator',{'renew':True})]
    assert voice.poll_message()=='连接中断，请查看页面。'
