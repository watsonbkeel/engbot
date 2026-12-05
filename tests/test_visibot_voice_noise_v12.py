"""Wake-session noise and ACK-overlap regressions; no live audio or provider."""
import time
from unittest.mock import Mock

import httpx
import pytest

from english_class.visibot_speech import SpeechServiceError
from pi.visibot_prompts import PROMPTS
from pi.visibot_voice import CommandPipeline, VisualVoice
from tests.test_visibot_speech_v12 import wav_bytes


def setup(transcribe):
    client=Mock();client.poll_terminal.return_value=False;client.watching_task=False
    client.task_text.return_value=PROMPTS['accepted_all']
    speech=Mock(playing=False,guard_until=0,epoch=1)
    voice=VisualVoice(client=client,speak=speech.say);voice.until=time.monotonic()+120
    return CommandPipeline(voice,speech,transcribe=transcribe),voice,speech,client


def settle(pipeline):
    deadline=time.monotonic()+2
    while pipeline.pending_epoch is not None and time.monotonic()<deadline:time.sleep(.001)
    assert pipeline.pending_epoch is None


@pytest.mark.parametrize('noise',['unparsed','no_speech'])
def test_empty_local_noise_cannot_consume_the_next_real_command_after_wake(noise):
    calls=[]
    def transcribe(data):
        calls.append(data)
        if len(calls)==1:
            if noise=='no_speech':raise SpeechServiceError('NoSpeechDetected')
            return {'text':'嗯嗯好吧'}
        return {'text':'找到房间所有人并居中拍照'}
    pipeline,voice,speech,client=setup(transcribe)
    try:
        assert pipeline.submit(wav_bytes(1),'',0)
        settle(pipeline)
        assert voice.until>time.monotonic()
        speech.say.assert_not_called()
        assert pipeline.submit(wav_bytes(2),'找到房间所有人并居中拍照',1)
        settle(pipeline)
        client.task_text.assert_called_once_with('找到房间所有人并居中拍照')
        assert len(calls)==2
    finally:pipeline.close()


def test_noise_budget_is_bounded_and_never_extends_session_or_repeats_prompts():
    calls=[]
    def transcribe(data):calls.append(data);raise SpeechServiceError('NoSpeechDetected')
    pipeline,voice,speech,client=setup(transcribe)
    original_until=voice.until
    try:
        for _ in range(2):
            assert pipeline.submit(wav_bytes(1),'',0);settle(pipeline)
            assert voice.until==original_until
            speech.say.assert_not_called()
        assert pipeline.submit(wav_bytes(1),'',0);settle(pipeline)
        assert voice.until==0
        assert pipeline.submit(wav_bytes(1),'',0) is False
        assert len(calls)==3
        speech.say.assert_called_once_with(PROMPTS['repeat'])
        client.task_text.assert_not_called()
    finally:pipeline.close()


def test_noise_grace_deadline_cannot_start_another_retry_window():
    pipeline,voice,speech,client=setup(lambda _: (_ for _ in ()).throw(SpeechServiceError('NoSpeechDetected')))
    pipeline.noise_deadline=time.monotonic()-1
    try:
        assert pipeline.submit(wav_bytes(1),'',0);settle(pipeline)
        assert voice.until==0
        speech.say.assert_called_once_with(PROMPTS['repeat'])
    finally:pipeline.close()


def test_explicit_cloud_clarification_is_not_hidden_as_noise():
    pipeline,voice,speech,client=setup(lambda _: {'text':'不要找人'})
    try:
        assert pipeline.submit(wav_bytes(1),'',0);settle(pipeline)
        assert voice.until==0
        speech.say.assert_called_once_with(PROMPTS['negated'])
        client.task_text.assert_not_called()
    finally:pipeline.close()


def test_completed_local_command_after_ack_tail_still_requires_cloud_recognition():
    cloud=Mock(return_value={'text':'找到房间所有人并居中拍照'})
    pipeline,voice,speech,client=setup(cloud)
    try:
        # Historical echo=True can come from an ACK merged into the VAD prefix;
        # playback and its guard have ended by the time the user finishes.
        assert pipeline.submit(wav_bytes(2),'找到房间所有人并居中拍照',1,echo=True)
        settle(pipeline)
        cloud.assert_called_once()
        client.task_text.assert_called_once_with('找到房间所有人并居中拍照')
    finally:pipeline.close()


def test_ack_overlap_local_command_is_never_a_fallback_for_unparsed_cloud_text():
    pipeline,voice,speech,client=setup(lambda _: {'text':'嗯嗯好吧'})
    try:
        assert pipeline.submit(wav_bytes(2),'找到房间所有人并居中拍照',1,echo=True)
        settle(pipeline)
        client.task_text.assert_not_called();client.execute.assert_not_called()
        speech.say.assert_called_once_with(PROMPTS['repeat'])
        assert voice.until==0
    finally:pipeline.close()


@pytest.mark.parametrize('kind',['playing','guard','unparsed','prompt'])
def test_actual_playback_or_unproven_echo_never_starts_a_command(kind):
    cloud=Mock(return_value={'text':'找到房间所有人并居中拍照'})
    pipeline,voice,speech,client=setup(cloud)
    text='找到房间所有人并居中拍照'
    if kind=='playing':speech.playing=True
    elif kind=='guard':speech.guard_until=time.monotonic()+.5
    elif kind=='unparsed':text='嗯嗯好吧'
    else:text=PROMPTS['repeat']
    try:
        assert pipeline.submit(wav_bytes(1),text,1,echo=True) is False
        cloud.assert_not_called();client.task_text.assert_not_called()
    finally:pipeline.close()


def device_asr(monkeypatch, statuses, on_request=None):
    import pi.visibot_voice as module
    monkeypatch.setenv('VISIBOT_SPEECH_URL','https://speech.test/device')
    monkeypatch.setenv('VISIBOT_SPEECH_TOKEN','test-only-device-speech-token')
    requests=[]
    def answer(request):
        requests.append(request)
        if on_request:on_request(len(requests))
        status=statuses[min(len(requests)-1,len(statuses)-1)]
        return httpx.Response(status,json={'text':'找手机'} if status==200 else {'error_code':'NoSpeechDetected' if status==422 else 'AudioUploadTimeout'})
    original=httpx.Client
    monkeypatch.setattr(module.httpx,'Client',lambda **kwargs: original(transport=httpx.MockTransport(answer),**kwargs))
    return module.DeviceASR(),requests


def test_upload_408_retries_the_identical_complete_wav_once(monkeypatch,caplog):
    asr,requests=device_asr(monkeypatch,[408,200])
    wav=wav_bytes(1)
    assert asr(wav)['text']=='找手机'
    assert len(requests)==2 and all(request.content==wav for request in requests)
    assert 'status=408' in caplog.text and 'attempt=1' in caplog.text
    assert '找手机' not in caplog.text


def test_repeated_upload_408_stops_after_one_retry(monkeypatch):
    asr,requests=device_asr(monkeypatch,[408,408,200])
    with pytest.raises(httpx.HTTPStatusError):asr(wav_bytes(1))
    assert len(requests)==2


@pytest.mark.parametrize('status',[422,401,503,500,429,400])
def test_other_asr_errors_never_retry_the_audio_upload(monkeypatch,status):
    asr,requests=device_asr(monkeypatch,[status,200])
    with pytest.raises(SpeechServiceError if status==422 else httpx.HTTPStatusError):asr(wav_bytes(1))
    assert len(requests)==1


def test_stop_during_408_retry_discards_the_late_successful_transcript(monkeypatch):
    holder=[]
    def on_request(attempt):
        if attempt==2:assert holder[0].submit(wav_bytes(1),'停止',1)
    asr,requests=device_asr(monkeypatch,[408,200],on_request)
    pipeline,voice,speech,client=setup(asr);holder.append(pipeline)
    try:
        assert pipeline.submit(wav_bytes(1),'找手机',1)
        settle(pipeline)
        pipeline.stop_workers.shutdown(wait=True)
        assert len(requests)==2
        client.task_text.assert_called_once_with('停止任务')
        client.execute.assert_not_called()
    finally:pipeline.close()


def test_stop_before_408_response_prevents_uploading_the_retry(monkeypatch):
    holder=[]
    def on_request(attempt):
        if attempt==1:assert holder[0].submit(wav_bytes(1),'停止',1)
    asr,requests=device_asr(monkeypatch,[408,200],on_request)
    pipeline,voice,speech,client=setup(asr);holder.append(pipeline)
    try:
        assert pipeline.submit(wav_bytes(1),'找手机',1)
        settle(pipeline)
        pipeline.stop_workers.shutdown(wait=True)
        assert len(requests)==1,'a cancelled old ASR epoch must not retransmit its WAV'
        client.task_text.assert_called_once_with('停止任务')
        client.execute.assert_not_called()
    finally:pipeline.close()
