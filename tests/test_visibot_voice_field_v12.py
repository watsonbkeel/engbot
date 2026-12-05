"""Field command regressions; no camera, microphone or provider side effects."""
import asyncio
import json
import threading
from unittest.mock import Mock

import httpx
import pytest

from tests.test_visibot_speech_v12 import wav_bytes
from tests.test_visibot_speech_routes_v12 import DEVICE, PREFIX
from tests.test_visibot_public import relay
from tests.test_visibot_voice_control import owner_api, headers


@pytest.mark.parametrize('text', [
    '识别房间全部人', '请识别房间里的所有人', '找出所有的人',
    '帮我找出房间里的人', '识别全部人脸', '找一个特别帅的男人',
])
def test_full_people_command_uses_body_unless_face_is_explicit(text):
    from pi.vision_client import parse_task_intent
    goal = parse_task_intent(text)
    assert goal.get('target_kind') == ('face' if '人脸' in text else 'person'), goal
    assert goal['description'] == ('人脸' if '人脸' in text else '人体')
    assert goal['quantity'] == ('single' if '一个' in text else 'all')


@pytest.mark.parametrize('text', ['找出', '帮我找出', '找出来', '找出并拍照', '识别', '请识别一下', '找出全部',
                                '识别房间里所有的', '找出房间里全部', '识别在这个房间里的所有'])
def test_incomplete_goal_cannot_claim_control_or_create_a_task(text, monkeypatch):
    from pi.vision_client import VisionClient
    from pi.visibot_prompts import PROMPTS
    monkeypatch.setenv('VISION_WEB_TOKEN', 'field-test-control-token')
    def unexpected(request):
        pytest.fail('Incomplete goal must not send any owner request')
    client = VisionClient(transport=httpx.MockTransport(unexpected))
    assert client.task_text(text) == PROMPTS['repeat']


@pytest.mark.parametrize('text', ['不要识别房间全部人', '别识别房间全部人', '别帮我找出全部人', '识别人脸但别拍照'])
def test_negation_still_blocks_a_recognition_task(text):
    from pi.vision_client import parse_task_intent
    from pi.visibot_prompts import PROMPTS
    assert parse_task_intent(text) == {'clarification': PROMPTS['negated']}


def test_look_for_robot_is_not_classified_as_a_human():
    from pi.vision_client import parse_task_intent
    assert parse_task_intent('识别所有机器人')['target_kind'] == 'other'


@pytest.mark.parametrize('text', ['识别开关', '识别关闭的门'])
def test_recognition_followed_by_manual_verb_is_not_negation(text):
    from pi.vision_client import parse_task_intent
    result = parse_task_intent(text)
    assert result.get('target_kind') == 'other', result
    assert 'clarification' not in result


def test_reported_command_creates_the_correct_owner_task(owner_api,monkeypatch):
    from pi.vision_client import VisionClient
    from pi.visibot_voice import VisualVoice
    monkeypatch.setenv('VISIBOT_SPEECH_URL','https://speech.test/device')
    monkeypatch.setenv('VISIBOT_SPEECH_TOKEN','device-test-intent-token')
    web, app, vision = owner_api
    vision.web_calibrated = True
    app.state.runtime.status = lambda: {'execution_ready': True, 'camera_active': True, 'camera_fresh': True}
    def start(ident, **kwargs):
        app.state.coordinator.begin(ident)
        return app.state.coordinator.current(ident)
    app.state.runtime.start = start
    def forward(request):
        if request.url.path=='/device/speech/intent':
            return httpx.Response(200,json={'intent':dict(description='人体',target_kind='person',quantity='all',
                match_mode='category',framing_version=2,execution_mode='scan_then_align')})
        result = web.request(request.method, request.url.path, headers=dict(request.headers), content=request.content)
        return httpx.Response(result.status_code, json=result.json())
    client = VisionClient(transport=httpx.MockTransport(forward))
    client.watch = lambda ident: None
    voice = VisualVoice(client=client)
    assert voice.handle('防空营长，识别房间全部人', None)
    tasks = web.get('/api/tasks', headers=headers('field-read')).json()['tasks']
    assert len(tasks) == 1
    assert tasks[0]['state'] == 'running'
    assert tasks[0]['goal']['description'] == '人体'
    assert tasks[0]['goal']['target_kind'] == 'person'
    assert tasks[0]['goal']['quantity'] == 'all'


def test_valid_empty_provider_transcript_is_no_speech_not_an_outage(monkeypatch):
    from english_class.visibot_speech import VisibotSpeechAdapter, SpeechServiceError
    monkeypatch.setenv('VISIBOT_ASR_API_KEY', 'test-provider-only-key')
    adapter = VisibotSpeechAdapter(transport=httpx.MockTransport(lambda request: httpx.Response(
        200, json={'text': '  ', 'request_id': 'empty-transcript', 'duration_ms': 200})))
    with pytest.raises(SpeechServiceError) as error:
        asyncio.run(adapter.transcribe(wav_bytes()))
    assert error.value.code == 'NoSpeechDetected'


@pytest.mark.parametrize('response', [
    {'text': '', 'request_id': None, 'duration_ms': 200},
    {'request_id': 'missing-text', 'duration_ms': 200},
    {'text': 12, 'request_id': 'wrong-text', 'duration_ms': 200},
])
def test_invalid_provider_response_still_reports_failure(monkeypatch, response):
    from english_class.visibot_speech import VisibotSpeechAdapter, SpeechServiceError
    monkeypatch.setenv('VISIBOT_ASR_API_KEY', 'test-provider-only-key')
    adapter = VisibotSpeechAdapter(transport=httpx.MockTransport(lambda request: httpx.Response(200, json=response)))
    with pytest.raises(SpeechServiceError) as error:
        asyncio.run(adapter.transcribe(wav_bytes()))
    assert error.value.code == 'ASRUnavailable'


def test_no_speech_is_422_with_its_own_code(relay):
    from english_class.visibot_speech import SpeechServiceError
    client, forwarded = relay
    class Silent:
        async def transcribe(self, audio):
            raise SpeechServiceError('NoSpeechDetected')
    client.app.state.visibot_speech = Silent()
    result = client.post(PREFIX + '/asr', headers={**DEVICE, 'Content-Type': 'audio/wav'}, content=wav_bytes())
    assert result.status_code == 422
    assert result.json()['error_code'] == 'NoSpeechDetected'
    assert forwarded == []


@pytest.mark.parametrize('success,expected', [(0, 'failed'), (1, 'partial')])
def test_image_failure_does_not_claim_command_asr_failed(monkeypatch, success, expected):
    import pi.vision_client as module
    from pi.visibot_prompts import PROMPTS
    class Inline:
        def __init__(self, target, **kwargs): self.target = target
        def start(self): self.target()
    monkeypatch.setattr(module, 'Thread', Inline)
    client = module.VisionClient()
    client.request = lambda *args: {
        'state': 'failed',
        'events': [{'sequence': 1, 'kind': 'finished', 'data': {
            'completion_basis': 'paired_verified_photo', 'failure_type': 'recognition_unavailable',
            'success': success, 'failed': 1, 'returned_origin': True}}],
        'result_summary': {'completion_basis': 'paired_verified_photo', 'returned_origin': True},
    }
    client.watch('field-image-failure')
    assert client.poll_message() == PROMPTS[expected]
    assert client.poll_message() is None
    assert client.watching_task is False


@pytest.mark.parametrize('wake_only', [False, True])
def test_device_no_speech_never_sounds_like_a_provider_outage(monkeypatch, wake_only):
    import pi.visibot_voice as module
    from pi.visibot_prompts import PROMPTS
    monkeypatch.setenv('VISIBOT_SPEECH_URL', 'https://speech.test/device')
    monkeypatch.setenv('VISIBOT_SPEECH_TOKEN', 'device-test-token-only')
    original = httpx.Client
    transport = httpx.MockTransport(lambda request: httpx.Response(422, json={'error_code': 'NoSpeechDetected'}))
    monkeypatch.setattr(module.httpx, 'Client', lambda **kwargs: original(transport=transport, **kwargs))
    voice = Mock(until=99999999999)
    voice.client.watching_task = False
    speech = Mock(playing=False, guard_until=0, epoch=8)
    pipeline = module.CommandPipeline(voice, speech)
    assert pipeline.submit(wav_bytes(), '防空营长' if wake_only else '没听准的命令', .99)
    pipeline.workers.shutdown(wait=True)
    actual = [call.args[0] for call in speech.say.call_args_list]
    assert actual == [PROMPTS['wake'] if wake_only else PROMPTS['repeat']]
    pipeline.close()
    voice.handle.assert_not_called()


def test_monitor_disconnection_preserves_local_stop_for_a_possibly_running_task(monkeypatch):
    import pi.vision_client as module
    from pi.visibot_voice import VisualVoice, CommandPipeline
    class Inline:
        def __init__(self, target, **kwargs): self.target = target
        def start(self): self.target()
    monkeypatch.setattr(module, 'Thread', Inline)
    client = module.VisionClient()
    def disconnected(*args): raise RuntimeError('temporarily offline')
    client.request = disconnected
    client.watch('possibly-still-running')
    assert client.watching_task is True
    voice = VisualVoice(client=client)
    voice.until = 0
    stopped = threading.Event()
    client.task_text = lambda text: stopped.set() or '已停止。'
    speech = Mock(playing=False, guard_until=0)
    transcribe = Mock()
    pipeline = CommandPipeline(voice, speech, transcribe=transcribe)
    assert pipeline.submit(wav_bytes(), '停止任务', .99)
    assert stopped.wait(1)
    pipeline.close()
    transcribe.assert_not_called()
