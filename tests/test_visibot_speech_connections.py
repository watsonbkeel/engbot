"""HTTP/1.1 connection reuse and shutdown; server substitutes stay here."""
import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest

from tests.test_visibot_speech_v12 import wav_bytes
from tests.test_visibot_public import relay


@pytest.fixture
def http_server():
    requests=[]
    class Handler(BaseHTTPRequestHandler):
        protocol_version='HTTP/1.1'
        def log_message(self,*args):pass
        def do_POST(self):
            self.rfile.read(int(self.headers.get('Content-Length',0)))
            requests.append((self.client_address,self.headers.get('Authorization')))
            result=(dict(intent=dict(description='杯子',target_kind='bottle',quantity='single',target_count=1,
                match_mode='category',framing_version=2,execution_mode='scan_then_align'))
                if self.path.endswith('/intent') else dict(text='找一个杯子',request_id='test-request',duration_ms=200))
            raw=wav_bytes() if self.path.endswith('/tts') else json.dumps(result).encode()
            self.send_response(200);self.send_header('Content-Length',str(len(raw)));self.end_headers()
            self.wfile.write(raw)
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    try:yield 'http://127.0.0.1:'+str(server.server_port),requests
    finally:server.shutdown();server.server_close();thread.join(2)


def test_server_speech_reuses_tcp_and_closes_pool(http_server,monkeypatch):
    from english_class.visibot_speech import VisibotSpeechAdapter
    base,seen=http_server
    monkeypatch.setenv('VISIBOT_ASR_BASE_URL',base);monkeypatch.setenv('VISIBOT_ASR_API_KEY','test-provider-key')
    adapter=VisibotSpeechAdapter()
    adapter.persistent=True
    async def run():
        await adapter.transcribe(wav_bytes());await adapter.transcribe(wav_bytes())
        assert seen[0][0]==seen[1][0], 'each utterance reopened the TCP connection'
        client=adapter._shared_client
        await adapter.aclose()
        assert client.is_closed
    asyncio.run(run())


def test_pi_asr_reuses_connection_without_reusing_old_credentials(http_server,monkeypatch):
    from pi.visibot_voice import DeviceASR
    base,seen=http_server
    monkeypatch.setenv('VISIBOT_SPEECH_URL',base);monkeypatch.setenv('VISIBOT_SPEECH_TOKEN','first-device-test-token')
    asr=DeviceASR()
    asr(wav_bytes())
    monkeypatch.setenv('VISIBOT_SPEECH_TOKEN','second-device-test-token')
    asr(wav_bytes())
    assert seen[0][0]==seen[1][0], 'ASR discarded the keep-alive connection'
    assert [r[1] for r in seen]==['Bearer first-device-test-token','Bearer second-device-test-token']
    asr.close()


def test_shared_pi_speech_pool_keeps_stop_independent_and_does_not_retry_posts():
    from pi.visibot_http import SpeechHTTP
    entered=threading.Event();release=threading.Event();seen=[]
    def handler(request):
        seen.append(request.url.path)
        if request.url.path=='/slow':entered.set();assert release.wait(3)
        return httpx.Response(503)
    pool=SpeechHTTP(transport=httpx.MockTransport(handler))
    thread=threading.Thread(target=lambda:pool.post('https://test.invalid/slow'));thread.start()
    try:
        assert entered.wait(1)
        assert pool.post('https://test.invalid/other').status_code==503
        assert seen==['/slow','/other']
    finally:release.set();thread.join(3);pool.close()
    with pytest.raises(RuntimeError):pool.post('https://test.invalid/closed')


def test_asr_intent_and_dynamic_tts_share_one_connection(http_server,monkeypatch):
    from pi.visibot_http import SpeechHTTP
    from pi.visibot_voice import DeviceASR, Speech
    from pi.vision_client import VisionClient
    base,seen=http_server
    monkeypatch.setenv('VISIBOT_SPEECH_URL',base);monkeypatch.setenv('VISIBOT_SPEECH_TOKEN','test-device-speech-key')
    closed=threading.Event();closed.set()
    pool=SpeechHTTP();speech=Speech(closed,pool);client=VisionClient(speech_http=pool)
    try:
        assert DeviceASR(pool)(wav_bytes())['text']=='找一个杯子'
        assert client.resolve_intent('帮我找一个杯子')['target_count']==1
        assert speech.render('正在寻找蓝色试验杯。')==wav_bytes()
        assert len(seen)==3 and len({r[0] for r in seen})==1
    finally:speech.close();pool.close()


def test_public_lifespan_enables_pool_on_lazy_adapter(relay,http_server,monkeypatch):
    client,_=relay;base,seen=http_server
    monkeypatch.setenv('VISIBOT_ASR_BASE_URL',base);monkeypatch.setenv('VISIBOT_ASR_API_KEY','test-provider-key')
    headers={'Authorization':'Bearer private-device-token-test','X-Vision-Device':'camera-a','Content-Type':'audio/wav'}
    for _ in range(2):
        assert client.post('/api/vision/devices/camera-a/speech/asr',headers=headers,content=wav_bytes()).status_code==200
    assert len(seen)==2 and seen[0][0]==seen[1][0]
    assert client.app.state.visibot_speech.persistent


def test_close_during_inflight_request_defers_cleanup_but_rejects_new_work():
    from pi.visibot_http import SpeechHTTP
    entered=threading.Event();release=threading.Event();result=[]
    def handler(request):
        entered.set();assert release.wait(3)
        return httpx.Response(200)
    pool=SpeechHTTP(transport=httpx.MockTransport(handler))
    thread=threading.Thread(target=lambda:result.append(pool.post('https://test.invalid/active').status_code));thread.start()
    try:
        assert entered.wait(1);client=pool._client
        pool.close()
        assert not client.is_closed
        with pytest.raises(RuntimeError):pool.post('https://test.invalid/new')
    finally:release.set();thread.join(3)
    assert result==[200] and client.is_closed
