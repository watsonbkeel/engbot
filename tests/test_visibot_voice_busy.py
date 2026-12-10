"""Slow intent resolution must not discard the newest authorized command."""
import array
import io
import logging
import threading
import time
import wave
from unittest.mock import Mock

import httpx
import pytest

from pi.visibot_prompts import PROMPTS, REFRESH_HINT
from pi.visibot_voice import CommandPipeline, VisualVoice, VOICE_SESSION_SECONDS
from pi.vision_client import VisionClient
from tests.test_visibot_speech_v12 import wav_bytes


GOAL={'description':'润肤露','target_kind':'other','quantity':'all','match_mode':'category',
      'framing_version':2,'execution_mode':'scan_then_align'}


def setup(resolve):
    client=VisionClient();client.poll_terminal=lambda:False;client.watching_task=False
    client.resolve_intent=resolve;client.task_text=Mock(return_value=PROMPTS['accepted'])
    speech=Mock(playing=False,guard_until=0,epoch=1)
    voice=VisualVoice(client=client,speak=speech.say);voice.until=time.monotonic()+120
    return client,speech,voice


def wait_until(predicate):
    deadline=time.monotonic()+1
    while not predicate() and time.monotonic()<deadline:time.sleep(.001)
    assert predicate()


@pytest.mark.parametrize('old_result',['success','failure','clarification','ignore'])
def test_slow_old_resolution_does_not_drop_new_command_or_change_new_session(old_result):
    entered=threading.Event();release=threading.Event();old_done=threading.Event();resolved=[]
    def resolve(text):
        resolved.append(text)
        if text=='旧片段':
            entered.set();assert release.wait(2)
            if old_result=='failure':raise httpx.ReadTimeout('test-only old request')
            if old_result=='clarification':return {'clarification':PROMPTS['intent_clarify']}
            if old_result=='ignore':return None
        return dict(GOAL)
    client,speech,voice=setup(resolve)
    texts=iter(['旧片段','寻找润肤露'])
    pipeline=CommandPipeline(voice,speech,transcribe=lambda _: {'text':next(texts)})
    try:
        assert pipeline.submit(wav_bytes(),'旧片段',.99);assert entered.wait(1)
        assert pipeline.submit(wav_bytes(),'寻找润肤露',.99)
        wait_until(lambda:pipeline.pending_epoch is None)
        client.task_text.assert_called_once_with('寻找润肤露',intent=GOAL)
        assert resolved==['旧片段','寻找润肤露']
        speech.say.assert_called_once_with(PROMPTS['accepted'])
        # A newer wake/session must survive the late old success or exception.
        current_until=time.monotonic()+73;voice.until=current_until
        release.set();pipeline.workers.shutdown(wait=True)
        assert voice.until==current_until
        speech.say.assert_called_once_with(PROMPTS['accepted'])
    finally:release.set();pipeline.close()


def test_stop_does_not_wait_for_a_slow_intent_request():
    entered=threading.Event();release=threading.Event();stopped=threading.Event()
    def resolve(text):entered.set();assert release.wait(2);return dict(GOAL)
    client,speech,voice=setup(resolve)
    client.task_text.side_effect=lambda text,**kwargs:stopped.set() or PROMPTS['stopped']
    pipeline=CommandPipeline(voice,speech,transcribe=lambda _: {'text':'寻找润肤露'})
    try:
        pipeline.submit(wav_bytes(),'寻找润肤露',.99);assert entered.wait(1)
        assert pipeline.submit(wav_bytes(),'停止任务',.99)
        assert stopped.wait(1)
        release.set();pipeline.workers.shutdown(wait=True)
        client.task_text.assert_called_once_with('停止任务')
        speech.say.assert_called_once_with(PROMPTS['stopped'])
    finally:release.set();pipeline.close()


def test_two_workers_still_bound_intent_concurrency_without_extra_queue():
    release=threading.Event();two_entered=threading.Event();lock=threading.Lock();active=[0];peak=[0]
    def resolve(text):
        with lock:
            active[0]+=1;peak[0]=max(peak[0],active[0])
            if active[0]==2:two_entered.set()
        try:assert release.wait(2);return dict(GOAL)
        finally:
            with lock:active[0]-=1
    client,speech,voice=setup(resolve);cloud=Mock(return_value={'text':'寻找润肤露'})
    pipeline=CommandPipeline(voice,speech,transcribe=cloud)
    try:
        assert pipeline.submit(wav_bytes(),'寻找润肤露',.99)
        wait_until(lambda:active[0]==1)
        assert pipeline.submit(wav_bytes(),'寻找润肤露',.99)
        assert two_entered.wait(1)
        assert pipeline.submit(wav_bytes(),'寻找润肤露',.99) is False
        assert cloud.call_count==2 and peak[0]==2
    finally:release.set();pipeline.close()


def test_actual_owner_side_effects_remain_serialized(caplog):
    entered=threading.Event();release=threading.Event()
    client,speech,voice=setup(Mock(return_value=dict(GOAL)))
    def execute(text,**kwargs):entered.set();assert release.wait(2);return PROMPTS['accepted']
    client.task_text.side_effect=execute
    first=threading.Thread(target=voice.handle,args=('寻找润肤露',None))
    try:
        first.start();assert entered.wait(1)
        with caplog.at_level('INFO',logger='visibot-voice'):
            assert voice.handle('寻找润肤露',None,epoch=9)
        assert client.task_text.call_count==1
        assert client.resolve_intent.call_count==2
        assert [call.args[0] for call in speech.say.call_args_list][-3:]==[PROMPTS['busy'],*REFRESH_HINT]
        assert 'reason=execution_inflight' in caplog.text and 'epoch=9' in caplog.text
        assert '润肤露' not in caplog.text
    finally:release.set();first.join(2)


@pytest.mark.parametrize('pause_chunks',[7,9])
def test_visual_vad_keeps_mid_sentence_pause_and_emits_once_after_one_second(pause_chunks):
    from pi.visibot_voice import create_voice_vad,VOICE_SILENCE_CHUNKS
    from pi.audio import VoiceActivity
    assert VOICE_SILENCE_CHUNKS==10 and VoiceActivity().silence_chunks==6
    vad=create_voice_vad();loud=array.array('h',[1000]*1600).tobytes();silent=b'\0'*3200
    frames=[loud]*4+[silent]*pause_chunks+[loud]*4+[silent]*10
    outputs=[]
    for index,frame in enumerate(frames):
        result=vad.feed(frame)
        if result:outputs.append((index,result))
    assert len(outputs)==1 and outputs[0][0]==len(frames)-1
    with wave.open(io.BytesIO(outputs[0][1]),'rb') as stream:
        assert stream.getnframes()==1600*len(frames)
    for _ in range(12):assert vad.feed(silent) is None


@pytest.mark.parametrize('outcome',['ignore','clarification','unavailable'])
def test_new_wake_between_resolver_guard_and_session_commit_survives(outcome):
    """Pause after the old guard passed, not while the provider is pending."""
    paused=threading.Event();release=threading.Event()
    def resolve(text):
        if outcome=='unavailable':raise httpx.ReadTimeout('test-only provider error')
        return None if outcome=='ignore' else {'clarification':PROMPTS['intent_clarify']}
    client,speech,voice=setup(resolve)
    class PauseAfterGuard(logging.Handler):
        def handle(self,record):
            # Let newer worker logs pass while only the selected old log waits.
            if self.filter(record):self.emit(record)
            return True
        def emit(self,record):
            message=record.getMessage()
            if '视觉目标解析结束 epoch=1 ' in message and ('outcome='+outcome) in message:
                paused.set();assert release.wait(3)
    logger=logging.getLogger('visibot-voice');handler=PauseAfterGuard();previous=logger.level
    logger.setLevel(logging.INFO);logger.addHandler(handler)
    pipeline=CommandPipeline(voice,speech,transcribe=lambda wav: {'text':'防空营长' if wav==b'new-wake' else '寻找润肤露'})
    try:
        assert pipeline.submit(wav_bytes(),'寻找润肤露',.99);assert paused.wait(1)
        assert pipeline.submit(b'new-wake','防空营长',.99)
        wait_until(lambda:pipeline.pending_epoch is None)
        new_until=voice.until;spoken=list(speech.say.call_args_list)
        assert new_until>time.monotonic()+VOICE_SESSION_SECONDS-5
        release.set();pipeline.workers.shutdown(wait=True)
        assert voice.until==new_until,'old post-guard code closed the newer wake session'
        assert speech.say.call_args_list==spoken,'old post-guard code spoke into the new session'
        client.task_text.assert_not_called()
    finally:
        release.set();pipeline.close();logger.removeHandler(handler);logger.setLevel(previous)


@pytest.mark.parametrize('source',['normal','stop','confirmed_wake'])
def test_new_wake_cannot_interleave_with_committed_old_reply(source):
    """Every worker queues its reply before a newer wake clears old speech."""
    replying=threading.Event();release=threading.Event();wake_started=threading.Event();wake_done=threading.Event()
    client,speech,voice=setup(Mock(return_value=dict(GOAL)))
    reply=PROMPTS['stopped'] if source=='stop' else PROMPTS['accepted']
    client.task_text.return_value=reply
    def say(text):
        if text==reply:
            replying.set();assert release.wait(3)
    speech.say.side_effect=say
    def transcribe(wav):
        return {'text':'防空营长' if wav==b'new-wake' else '防空营长寻找润肤露' if source=='confirmed_wake' else '寻找润肤露'}
    pipeline=CommandPipeline(voice,speech,transcribe=transcribe)
    def wake():
        wake_started.set()
        pipeline.submit(b'new-wake','防空营长',.99)
        wake_done.set()
    waking=threading.Thread(target=wake)
    try:
        local='停止任务' if source=='stop' else '防空营长寻找润肤露' if source=='confirmed_wake' else '寻找润肤露'
        assert pipeline.submit(wav_bytes(),local,.5 if source=='confirmed_wake' else .99)
        assert replying.wait(1)
        waking.start();assert wake_started.wait(1)
        assert not wake_done.wait(.05),'new wake crossed the old guarded speech commit'
        release.set();assert wake_done.wait(1);waking.join(1)
        pipeline.workers.shutdown(wait=True);pipeline.stop_workers.shutdown(wait=True)
        assert voice.until>time.monotonic()+VOICE_SESSION_SECONDS-5
        assert speech.say.call_args_list[-1].args==(PROMPTS['wake'],)
    finally:
        release.set()
        if waking.ident is not None:waking.join(2)
        pipeline.close()
