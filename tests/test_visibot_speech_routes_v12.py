"""Device-only speech boundary: parent grants do not grant provider access."""
import io
import wave

from tests.test_visibot_public import relay


DEVICE = {'Authorization': 'Bearer private-device-token-test', 'X-Vision-Device': 'camera-a'}
PREFIX = '/api/vision/devices/camera-a/speech'


class SpeechStub:
    def __init__(self):
        self.calls = []

    async def synthesize(self, text):
        self.calls.append(('tts', text))
        out = io.BytesIO()
        with wave.open(out, 'wb') as wav:
            wav.setparams((1, 2, 16000, 0, 'NONE', 'not compressed'))
            wav.writeframes(b'\x01\x00' * 1600)
        return out.getvalue()

    async def transcribe(self, audio):
        self.calls.append(('asr', audio))
        return {'text': '找花', 'provider': 'deepseek', 'confidence': None,
                'request_id': 'provider-request', 'duration_ms': 1000}


def test_speech_requires_exact_device_credentials_before_provider_call(relay):
    client, upstream = relay
    service = SpeechStub()
    client.app.state.visibot_speech = service
    for headers in ({}, {'Authorization': 'Bearer Parent_A_very_long_token'},
                    {'Authorization': 'Bearer Brain_A_very_long_token'},
                    {**DEVICE, 'X-Vision-Device': 'camera-b'}):
        response = client.post(PREFIX + '/tts?student_id=s001', headers=headers, json={'text': '到，请指示！'})
        assert response.status_code in (401, 403)
    assert service.calls == [] and upstream == []
    response = client.post(PREFIX + '/tts', headers=DEVICE, json={'text': '到，请指示！'})
    assert response.status_code == 200 and response.content.startswith(b'RIFF')
    assert response.headers['cache-control'] == 'private, no-store'
    assert service.calls == [('tts', '到，请指示！')] and upstream == []


def test_speech_asr_keeps_nullable_confidence_and_never_forwards_to_pi(relay):
    client, upstream = relay
    service = SpeechStub()
    client.app.state.visibot_speech = service
    response = client.post(PREFIX + '/asr', headers={**DEVICE, 'Content-Type': 'audio/wav'}, content=b'RIFF-test')
    assert response.status_code == 200
    assert response.json()['confidence'] is None
    assert response.json()['provider'] == 'deepseek'
    assert service.calls == [('asr', b'RIFF-test')] and upstream == []


def test_speech_limits_reject_unbounded_audio_and_text_before_provider(relay):
    client, _ = relay
    service = SpeechStub()
    client.app.state.visibot_speech = service
    assert client.post(PREFIX + '/tts', headers=DEVICE, json={'text': '字' * 17}).status_code == 422
    assert client.post(PREFIX + '/tts', headers=DEVICE, json={'text': ' '}).status_code == 422
    assert client.post(PREFIX + '/tts', headers=DEVICE, json={'text': '到', 'voice': 'secret'}).status_code == 422
    assert client.post(PREFIX + '/asr', headers={**DEVICE, 'Content-Type': 'audio/wav'}, content=b'x' * 640045).status_code == 413
    assert client.post(PREFIX + '/asr', headers=DEVICE, json={'audio': 'x'}).status_code == 415
    assert service.calls == []
