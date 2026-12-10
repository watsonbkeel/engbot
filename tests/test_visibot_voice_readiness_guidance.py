"""Speak actionable preflight failures without creating an unstarted task."""
import time
import httpx
import pytest

from pi.vision_client import VisionClient,parse_task_intent
from pi.visibot_voice import VisualVoice, Speech
from pi.visibot_prompts import PROMPTS, REFRESH_HINT, speech_text


@pytest.mark.parametrize('status,expected,reason',[
    ({'execution_ready':True,'camera_active':False,'camera_fresh':False},'相机开启失败，请检查设备。','camera_open_failed'),
    ({'execution_ready':True,'camera_active':True,'camera_fresh':False},'画面未就绪，请稍后重试。','frame_unavailable'),
    ({'execution_ready':False,'camera_active':False,'camera_fresh':False},'请先确认位置和安全范围。','not_ready'),
])
def test_spoken_preflight_is_specific_local_and_does_not_leave_task_or_open_session(monkeypatch,caplog,status,expected,reason):
    monkeypatch.setenv('VISION_WEB_TOKEN','readiness-test-private-token')
    calls=[];spoken=[]
    def request(req):
        calls.append((req.method,req.url.path))
        if req.url.path=='/api/operator':return httpx.Response(200,json={'operator':True})
        if req.url.path=='/api/status':return httpx.Response(200,json=status)
        if req.url.path=='/api/tasks' and req.method=='GET':return httpx.Response(200,json={'tasks':[]})
        if req.url.path=='/api/camera':return httpx.Response(503,json={'detail':'camera failed'})
        pytest.fail('Rejected preflight must not create or start tasks')
    client=VisionClient(transport=httpx.MockTransport(request))
    client.resolve_intent=parse_task_intent
    client.camera_wait_seconds=.01
    voice=VisualVoice(client=client,speak=spoken.append)
    with caplog.at_level('INFO',logger='visibot-voice'):
        voice.handle('防空营长，找到手机',None)
    assert spoken==[expected,*REFRESH_HINT]
    assert voice.refresh_until>time.monotonic()
    assert speech_text(expected)==expected and len(expected)<=16
    assert expected in PROMPTS.values(), 'Fixed response must use the local prompt pack'
    assert reason in caplog.text
    assert voice.until==0, 'Rejected command must not keep uploading ambient speech'
    assert ('GET','/api/status') in calls
    assert not any(method=='POST' and path not in ('/api/operator','/api/camera') for method,path in calls)
    assert not client.watching_task
    # Speech.render must read the exact fixed recording without network/TTS.
    class Cache:
        def read(self,ident):
            assert PROMPTS[ident]==expected
            return b'existing-local-audio'
    speech=object.__new__(Speech);speech.cache=Cache()
    assert speech.render(expected)==b'existing-local-audio'


def test_ready_phone_command_still_creates_and_starts_once(monkeypatch):
    monkeypatch.setenv('VISION_WEB_TOKEN','readiness-test-private-token')
    calls=[]
    def request(req):
        calls.append((req.method,req.url.path))
        payload=({'operator':True} if req.url.path=='/api/operator' else
                 {'execution_ready':True,'camera_active':True,'camera_fresh':True} if req.url.path=='/api/status' else
                 {'tasks':[]} if req.url.path=='/api/tasks' and req.method=='GET' else
                 {'task_id':'new-phone','state':'queued'} if req.url.path=='/api/tasks' else
                 {'task_id':'new-phone','state':'running'})
        return httpx.Response(200,json=payload)
    client=VisionClient(transport=httpx.MockTransport(request));client.watch=lambda _:None
    assert client.task_text('找到手机')==PROMPTS['accepted_all']
    assert calls.count(('POST','/api/tasks'))==1
    assert calls.count(('POST','/api/tasks/new-phone/control'))==1
