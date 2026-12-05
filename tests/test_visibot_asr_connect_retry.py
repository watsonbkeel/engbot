"""ASR retries only known pre-upload failures; actions and uncertain uploads never replay."""
import io
import math
import struct
import wave

import httpx
import pytest
from pi.visibot_voice import DeviceASR


def audio():
    out=io.BytesIO()
    with wave.open(out,'wb') as w:
        w.setparams((1,2,16000,0,'NONE','not compressed'))
        w.writeframes(b''.join(struct.pack('<h',int(1500*math.sin(i*.17))) for i in range(8000)))
    return out.getvalue()


def setup(monkeypatch,outcomes):
    monkeypatch.setenv('VISIBOT_SPEECH_URL','https://speech.test.invalid/api/device')
    monkeypatch.setenv('VISIBOT_SPEECH_TOKEN','private-test-device-token')
    calls=[];real=httpx.Client
    def handle(request):
        calls.append(request)
        value=outcomes[min(len(calls)-1,len(outcomes)-1)]
        if isinstance(value,type) and issubclass(value,Exception):raise value('private upstream detail',request=request)
        return httpx.Response(value,json={'text':'找到一个杯子'})
    def client(**kwargs):
        kwargs['transport']=httpx.MockTransport(handle)
        return real(**kwargs)
    monkeypatch.setattr(httpx,'Client',client)
    return DeviceASR(),calls


@pytest.mark.parametrize('error',[httpx.ConnectTimeout,httpx.ConnectError])
def test_one_connect_retry_sends_same_recording(monkeypatch,error,caplog):
    asr,calls=setup(monkeypatch,[error,200]);wav=audio()
    assert asr(wav)['text']=='找到一个杯子'
    assert len(calls)==2 and calls[0].content==calls[1].content==wav
    assert 'private-test-device-token' not in caplog.text and 'private upstream detail' not in caplog.text
    getattr(asr,'close',lambda:None)()


@pytest.mark.parametrize('outcomes,expected',[
    ([httpx.ConnectTimeout,httpx.ConnectError],httpx.ConnectError),
    ([httpx.ConnectTimeout,408],httpx.HTTPStatusError),
    ([408,httpx.ConnectTimeout],httpx.ConnectTimeout),
])
def test_connection_and_408_share_two_attempt_budget(monkeypatch,outcomes,expected):
    asr,calls=setup(monkeypatch,outcomes)
    try:
        with pytest.raises(expected):asr(audio())
        assert len(calls)==2
    finally:getattr(asr,'close',lambda:None)()


@pytest.mark.parametrize('failure',[httpx.WriteTimeout,httpx.ReadTimeout,httpx.RemoteProtocolError,429,503])
def test_uncertain_send_or_provider_response_never_retries(monkeypatch,failure):
    asr,calls=setup(monkeypatch,[failure,200])
    try:
        with pytest.raises(httpx.HTTPError):asr(audio())
        assert len(calls)==1
    finally:getattr(asr,'close',lambda:None)()


def test_cancel_between_connect_failure_and_retry_prevents_second_upload(monkeypatch):
    asr,calls=setup(monkeypatch,[httpx.ConnectTimeout,200])
    try:
        with pytest.raises(RuntimeError,match='撤销'):asr(audio(),guard=lambda:len(calls)==0)
        assert len(calls)==1
    finally:getattr(asr,'close',lambda:None)()
