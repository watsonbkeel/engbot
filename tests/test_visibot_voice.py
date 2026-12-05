import httpx
import pytest


def test_unified_voice_uses_owner_and_never_falls_back(monkeypatch):
    from pi.vision_client import VisionClient
    monkeypatch.setenv('VISION_DEVICE_ID', 'camera-a')
    monkeypatch.setenv('VISION_WEB_TOKEN', 'visibot-test-control-token')
    seen = []
    def handler(request):
        seen.append(request)
        return httpx.Response(200,json={'operator':True}) if request.url.path=='/api/operator' else httpx.Response(503, json={'detail': 'offline'})
    client = VisionClient(transport=httpx.MockTransport(handler))
    message = client.execute({'actions': ['move'], 'direction': 'right', 'angle': 10})
    assert '未确认' in message
    assert len(seen)==3 and [r.url.path for r in seen]==['/api/operator','/api/status','/api/operator']
    import json
    assert json.loads(seen[-1].content)=={'release':True}
    assert seen[0].headers['X-Vision-Device'] == 'camera-a'
    assert client.last_error


@pytest.mark.parametrize('text,kind,quantity', [
    ('帮我找到这个房间里的全部红气球，逐个对准并拍照', 'red_balloon', 'all'),
    ('找到一瓶水并拍照', 'bottle', 'single'),
    ('找到一个人脸并拍照', 'face', 'single'),
])
def test_voice_target_intent(text, kind, quantity):
    from pi.vision_client import parse_task_intent
    intent = parse_task_intent(text)
    assert intent['target_kind'] == kind and intent['quantity'] == quantity


def test_voice_does_not_guess_quantity_or_reference(monkeypatch):
    from pi.vision_client import parse_task_intent, VisionClient
    intent = parse_task_intent('帮我找红气球并拍照')
    assert intent['quantity']=='all' and intent['execution_mode']=='scan_then_align'
    intent = parse_task_intent('帮我找和照片相似的物品')
    assert intent=={'action':'start_selected','reference_only':True}
    monkeypatch.setenv('VISION_WEB_TOKEN', 'visibot-test-control-token')
    client = VisionClient(transport=httpx.MockTransport(lambda request: httpx.Response(200,json={'tasks':[]})))
    from pi.visibot_prompts import PROMPTS
    assert client.task_text('帮我找和照片相似的物品')==PROMPTS['no_task']


def test_chat_selects_unified_client_only_when_enabled(monkeypatch):
    from tests.legacy_voice_contract import Chat
    from pi.vision_client import VisionClient
    monkeypatch.setenv('VISION_UNIFIED_CONTROL', '1')
    monkeypatch.setenv('VISION_WEB_TOKEN', 'visibot-test-control-token')
    assert isinstance(Chat().vision, VisionClient)


def test_voice_stop_exits_mode_and_stops_autonomous_task(monkeypatch):
    import time
    from unittest.mock import Mock
    from tests.legacy_voice_contract import Chat,route
    monkeypatch.setenv('VISION_UNIFIED_CONTROL','1')
    chat=Chat();chat.vision_until=time.monotonic()+30
    chat.vision.request=Mock(return_value={'stopping':False})
    chat.vision_message=Mock()
    edge=Mock(active=False,starting=False,final_reply=None,busy=False,pending=None)
    assert route(edge,chat,'停止',.99,b'')=='vision_exit'
    chat.vision.request.assert_called_once()
    assert chat.vision.request.call_args.args[:2]==('POST','/api/stop')


@pytest.mark.parametrize('kind,state,expected', [
    ('red_balloon','queued',None),
    ('reference','queued','start'),
    ('reference','paused','resume'),
    ('reference','running',None),
])
def test_reference_voice_starts_only_reference_and_resumes_paused(monkeypatch,kind,state,expected):
    from pi.vision_client import VisionClient
    from unittest.mock import Mock
    task={'task_id':'a'*32,'state':state,'goal':{'target_kind':kind}}
    client=VisionClient()
    client.request=Mock(side_effect=lambda method,path,body=None:
        {'operator':True} if path=='/api/operator' else
        {'execution_ready':True,'camera_active':True,'camera_fresh':True} if path=='/api/status' else
        {'tasks':[task]} if method=='GET' else {**task,'state':'running'})
    client.watch=Mock()
    message=client.task_text('开始参考图任务')
    posts=[c for c in client.request.call_args_list if c.args[0]=='POST' and c.args[1]!='/api/operator']
    if expected:
        assert len(posts)==1 and posts[0].args[2]['action']==expected
        client.watch.assert_called_once_with(task['task_id'])
    else:
        assert not posts
        from pi.visibot_prompts import PROMPTS
        assert message==PROMPTS['reference_needed' if kind!='reference' else 'busy']


def test_voice_person_search_and_reference_identity_guidance_are_v2_specific():
    from pi.vision_client import parse_task_intent
    goal=parse_task_intent('找到一个人并居中拍照')
    assert goal['target_kind']=='person' and goal['framing_version']==2
    assert parse_task_intent('按我的头像找我')['clarification']
    assert parse_task_intent('按我的头像找我')['clarification']=='不支持人物身份匹配。'
