"""Field repeat-loop regressions; no production microphone/provider substitutes."""
import threading
import time
from unittest.mock import Mock

import httpx
import pytest

from english_class.visibot_speech import SpeechServiceError
from pi.visibot_prompts import PROMPTS
from pi.visibot_voice import CommandPipeline, VisualVoice
from tests.test_visibot_speech_v12 import wav_bytes


def active_voice():
    client=Mock();client.poll_terminal.return_value=False;client.watching_task=False
    client.task_text.return_value=PROMPTS['accepted_all']
    speech=Mock(playing=False,guard_until=0,epoch=1)
    voice=VisualVoice(client=client,speak=speech.say);voice.until=time.monotonic()+120
    return voice,speech,client


@pytest.mark.parametrize('text',['听不清请再讲一遍','找出','不要找人'])
def test_unrecognized_or_clarification_ends_session_after_one_response(text):
    voice,speech,client=active_voice()
    voice.handle(text,None)
    assert voice.until==0,'rejected speech must not reopen the command window'
    assert speech.say.call_count==1
    client.execute.assert_not_called()


@pytest.mark.parametrize('failure',[SpeechServiceError('NoSpeechDetected'),httpx.ReadTimeout('test')])
def test_failed_command_gives_one_prompt_and_requires_a_new_wake(failure):
    voice,speech,client=active_voice()
    def fail(_):raise failure
    pipeline=CommandPipeline(voice,speech,transcribe=fail)
    try:
        assert pipeline.submit(wav_bytes(),'找到房间所有人并居中拍照',.9)
        pipeline.workers.shutdown(wait=True)
        assert voice.until==0
        assert pipeline.submit(wav_bytes(),'背景声音',.9) is False
        assert speech.say.call_count==1
        client.task_text.assert_not_called()
    finally:pipeline.close()


@pytest.mark.parametrize('noise,confidence',[('',0),('嗯',.3),('啊',.69),('的',.99)])
def test_trailing_empty_or_weak_segment_cannot_cancel_a_pending_command(noise,confidence):
    voice,speech,client=active_voice()
    entered=threading.Event();release=threading.Event();seen=[]
    def transcribe(data):
        seen.append(data);entered.set();assert release.wait(2)
        return {'text':'找到房间所有人，并居中拍照'}
    pipeline=CommandPipeline(voice,speech,transcribe=transcribe)
    try:
        assert pipeline.submit(wav_bytes(.4),'找到房间所有人并居中拍照',.9)
        assert entered.wait(1)
        assert pipeline.submit(wav_bytes(.2),noise,confidence) is False
        release.set();pipeline.workers.shutdown(wait=True)
        assert len(seen)==1
        client.task_text.assert_called_once_with('找到房间所有人并居中拍照')
    finally:release.set();pipeline.close()


def test_empty_local_decoder_is_still_sent_to_cloud_when_no_command_is_pending():
    voice,speech,client=active_voice()
    pipeline=CommandPipeline(voice,speech,transcribe=lambda _: {'text':'找到房间所有人，并居中拍照'})
    try:
        assert pipeline.submit(wav_bytes(),'',0)
        pipeline.workers.shutdown(wait=True)
        client.task_text.assert_called_once_with('找到房间所有人并居中拍照')
    finally:pipeline.close()


def test_known_spoken_prompt_never_generates_another_repeat_or_cancels_pending_work():
    voice,speech,client=active_voice();transcribe=Mock()
    pipeline=CommandPipeline(voice,speech,transcribe=transcribe)
    try:
        assert pipeline.submit(wav_bytes(),PROMPTS['repeat'],.99) is False
        transcribe.assert_not_called();speech.say.assert_not_called()
        assert voice.until>time.monotonic()
    finally:pipeline.close()


def test_cloud_recognized_playback_prompt_is_silently_discarded():
    voice,speech,client=active_voice()
    pipeline=CommandPipeline(voice,speech,transcribe=lambda _: {'text':PROMPTS['repeat']})
    try:
        assert pipeline.submit(wav_bytes(),'没听清',.9)
        pipeline.workers.shutdown(wait=True)
        speech.say.assert_not_called();client.task_text.assert_not_called()
    finally:pipeline.close()


def test_exact_field_command_reaches_real_client_new_mode_without_hardware(monkeypatch):
    from pi.vision_client import VisionClient
    from pi.visibot import TaskInput,ControlInput
    requests=[]
    monkeypatch.setenv('VISION_WEB_TOKEN','test-only-field-command-token')
    monkeypatch.setenv('VISIBOT_SPEECH_URL','https://speech.test/device')
    monkeypatch.setenv('VISIBOT_SPEECH_TOKEN','device-test-intent-token')
    def answer(request):
        import json
        requests.append((request.method,request.url.path))
        if request.url.path=='/device/speech/intent':return httpx.Response(200,json={'intent':dict(
            description='人体',target_kind='person',quantity='all',match_mode='category',framing_version=2,execution_mode='scan_then_align')})
        if request.url.path=='/api/operator':return httpx.Response(200,json={'operator':True})
        if request.url.path=='/api/status':return httpx.Response(200,json={'execution_ready':True,'camera_active':True,'camera_fresh':True})
        if request.url.path=='/api/tasks' and request.method=='GET':return httpx.Response(200,json={'tasks':[]})
        if request.url.path=='/api/tasks':
            goal=TaskInput(**json.loads(request.content))
            assert goal.execution_mode=='scan_then_align' and goal.quantity=='all' and goal.target_kind=='person'
            return httpx.Response(200,json={'task_id':'field-command-test','state':'queued'})
        control=ControlInput(**json.loads(request.content));assert control.action=='start' and control.execution_mode=='scan_then_align'
        return httpx.Response(200,json={'task_id':'field-command-test','state':'running'})
    client=VisionClient(transport=httpx.MockTransport(answer));client.watch=lambda _: None
    speech=Mock(playing=False,guard_until=0,epoch=1)
    voice=VisualVoice(client=client,speak=speech.say);voice.until=time.monotonic()+120
    pipeline=CommandPipeline(voice,speech,transcribe=lambda _: {'text':'找到房间所有人，并居中拍照'})
    try:
        assert pipeline.submit(wav_bytes(),'找到房间所有人并居中拍照',.9)
        pipeline.workers.shutdown(wait=True)
        assert ('POST','/api/tasks') in requests and ('POST','/api/tasks/field-command-test/control') in requests
    finally:pipeline.close()


def test_delayed_old_stop_cannot_stop_a_task_from_a_new_wake():
    voice,speech,client=active_voice();calls=[]
    client.task_text.side_effect=lambda text:calls.append(text) or PROMPTS['accepted_all']
    entered=threading.Event();release=threading.Event();original=voice.handle
    def delayed(text,confidence,*args,**kwargs):
        if text=='停止':entered.set();assert release.wait(2)
        return original(text,confidence,*args,**kwargs)
    voice.handle=delayed
    pipeline=CommandPipeline(voice,speech,transcribe=lambda _: {'text':'找到房间所有人并居中拍照'})
    try:
        assert pipeline.submit(wav_bytes(),'停止',.99)
        assert entered.wait(1)
        assert pipeline.submit(wav_bytes(),'防空营长找到房间所有人并居中拍照',.99)
        pipeline.workers.shutdown(wait=True)
        release.set();pipeline.stop_workers.shutdown(wait=True)
        assert calls==['找到房间所有人并居中拍照']
    finally:release.set();pipeline.close()


def test_stop_guard_is_rechecked_before_http_and_old_stop_does_not_speak(monkeypatch):
    from pi.vision_client import VisionClient
    monkeypatch.setenv('VISION_WEB_TOKEN','test-only-stale-stop-token')
    forwarded=[]
    client=VisionClient(transport=httpx.MockTransport(lambda request:forwarded.append(request.url.path) or httpx.Response(200,json={'stopping':False})))
    entered=threading.Event();release=threading.Event();request=client.request
    def delayed(method,path,body=None):
        if path=='/api/stop':entered.set();assert release.wait(2)
        return request(method,path,body)
    client.request=delayed
    speech=Mock(playing=False,guard_until=0,epoch=1)
    voice=VisualVoice(client=client,speak=speech.say);voice.until=time.monotonic()+120
    pipeline=CommandPipeline(voice,speech,transcribe=lambda _: {'text':'防空营长'})
    try:
        assert pipeline.submit(wav_bytes(),'停止',.99)
        assert entered.wait(1)
        assert pipeline.submit(wav_bytes(),'防空营长',.99)
        pipeline.workers.shutdown(wait=True)
        release.set();pipeline.stop_workers.shutdown(wait=True)
        assert forwarded==[],'stale stop cannot use the newer client voice_epoch'
        assert [call.args[0] for call in speech.say.call_args_list]==[PROMPTS['wake']]
    finally:release.set();pipeline.close()


def test_repeated_stop_keeps_one_valid_latest_stop():
    voice,speech,client=active_voice()
    entered=threading.Event();release=threading.Event();original=voice.handle;first=[True]
    def delayed(text,confidence,*args,**kwargs):
        if text=='停止' and first[0]:
            first[0]=False;entered.set();assert release.wait(2)
        return original(text,confidence,*args,**kwargs)
    voice.handle=delayed
    pipeline=CommandPipeline(voice,speech,transcribe=Mock())
    try:
        assert pipeline.submit(wav_bytes(),'停止',.99) and entered.wait(1)
        assert pipeline.submit(wav_bytes(),'停止',.99)
        release.set();pipeline.stop_workers.shutdown(wait=True)
        client.task_text.assert_called_once_with('停止任务')
    finally:release.set();pipeline.close()
