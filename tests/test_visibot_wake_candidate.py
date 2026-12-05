"""Weak prefix wakes require cloud proof; probes grant no local authority."""
import threading
import time
from unittest.mock import Mock

import pytest

from english_class.visibot_speech import SpeechServiceError
from pi.visibot_voice import ACK, CommandPipeline, VOICE_SESSION_SECONDS
from tests.test_visibot_speech_v12 import wav_bytes
from tests.test_visibot_voice_busy import GOAL, setup, wait_until


def rig(result='防空营长',until=0):
    entered=threading.Event();release=threading.Event();seen=[]
    client,speech,voice=setup(Mock(return_value=dict(GOAL)));voice.until=until
    def transcribe(wav):
        seen.append(wav)
        if wav==b'new-wake':return {'text':'防空营长'}
        if wav==b'new-command':return {'text':'寻找新物品'}
        entered.set();assert release.wait(3)
        if isinstance(result,Exception):raise result
        return {'text':result}
    pipeline=CommandPipeline(voice,speech,transcribe=transcribe)
    return client,speech,voice,pipeline,entered,release,seen


@pytest.mark.parametrize('confidence',[.4,.5021235,.599999])
@pytest.mark.parametrize('cloud',['防空营长。','防空营长找到润肤露'])
def test_weak_prefix_only_authorizes_after_one_cloud_check(confidence,cloud):
    client,speech,voice,pipeline,entered,release,seen=rig(cloud)
    wav=wav_bytes()
    try:
        assert pipeline.submit(wav,'防控 营长',confidence)
        assert entered.wait(1)
        assert pipeline.epoch==0 and pipeline.pending_epoch is None and voice.until==0
        speech.say.assert_not_called();speech.interrupt.assert_not_called();speech.clear_pending.assert_not_called()
        client.resolve_intent.assert_not_called();client.task_text.assert_not_called()
        release.set();pipeline.workers.shutdown(wait=True)
        assert seen==[wav] and pipeline.epoch==1
        if '找到' in cloud:
            client.resolve_intent.assert_called_once_with('找到润肤露')
            client.task_text.assert_called_once_with('找到润肤露',intent=GOAL)
            assert ACK not in [call.args[0] for call in speech.say.call_args_list]
        else:
            assert voice.until>time.monotonic()+VOICE_SESSION_SECONDS-5
            speech.say.assert_called_once_with(ACK)
            client.resolve_intent.assert_not_called();client.task_text.assert_not_called()
    finally:release.set();pipeline.close()


@pytest.mark.parametrize('cloud',[
    '找到润肤露','我刚说防空营长','不是防空营长','',None,
    RuntimeError('test-only ASR failure'),SpeechServiceError('NoSpeechDetected'),
])
def test_unconfirmed_probe_is_silent_and_preserves_existing_session(cloud):
    original=time.monotonic()+45
    client,speech,voice,pipeline,entered,release,seen=rig(cloud,original)
    try:
        assert pipeline.submit(wav_bytes(),'防空营长找到润肤露',.5)
        assert entered.wait(1);release.set();pipeline.workers.shutdown(wait=True)
        assert voice.until==original and pipeline.epoch==0
        speech.say.assert_not_called();speech.interrupt.assert_not_called();speech.clear_pending.assert_not_called()
        client.resolve_intent.assert_not_called();client.task_text.assert_not_called()
    finally:release.set();pipeline.close()


@pytest.mark.parametrize('until_active',[False,True])
@pytest.mark.parametrize('confidence',[0,.399999,None])
def test_below_candidate_floor_never_uploads_wake(confidence,until_active):
    client,speech,voice=setup(Mock(return_value=dict(GOAL)))
    voice.until=time.monotonic()+45 if until_active else 0
    original=voice.until;cloud=Mock(return_value={'text':'防空营长'})
    pipeline=CommandPipeline(voice,speech,transcribe=cloud)
    try:
        assert pipeline.submit(wav_bytes(),'防空营长',confidence) is False
        cloud.assert_not_called();assert voice.until==original
        speech.say.assert_not_called();assert pipeline.epoch==0
    finally:pipeline.close()


@pytest.mark.parametrize('condition',['echo','playing','guard'])
def test_weak_wake_does_not_probe_any_playback_overlap(condition):
    client,speech,voice=setup(Mock(return_value=dict(GOAL)));voice.until=time.monotonic()+45
    if condition=='playing':speech.playing=True
    if condition=='guard':speech.guard_until=time.monotonic()+10
    cloud=Mock(return_value={'text':'防空营长'})
    pipeline=CommandPipeline(voice,speech,transcribe=cloud)
    try:
        assert pipeline.submit(wav_bytes(),'防空营长找到润肤露',.5,echo=condition=='echo') is False
        cloud.assert_not_called();speech.say.assert_not_called();assert pipeline.epoch==0
    finally:pipeline.close()


@pytest.mark.parametrize('text',['我在说防空营长','不是防空营长','随便聊天'])
def test_nonprefix_inactive_audio_never_probes(text):
    client,speech,voice=setup(Mock(return_value=dict(GOAL)));voice.until=0
    cloud=Mock();pipeline=CommandPipeline(voice,speech,transcribe=cloud)
    try:
        assert pipeline.submit(wav_bytes(),text,.5) is False
        cloud.assert_not_called();speech.say.assert_not_called()
    finally:pipeline.close()


@pytest.mark.parametrize('change',['invalidate','stop','wake','command'])
def test_late_confirmation_cannot_modify_newer_request_or_session(change):
    client,speech,voice,pipeline,entered,release,seen=rig('防空营长找到旧物品')
    try:
        assert pipeline.submit(wav_bytes(),'防空营长',.5);assert entered.wait(1)
        if change=='invalidate':pipeline.invalidate()
        elif change=='stop':
            client.watching_task=True
            assert pipeline.submit(wav_bytes(),'停止任务',.99)
            pipeline.stop_workers.shutdown(wait=True)
        elif change=='wake':assert pipeline.submit(b'new-wake','防空营长',.99)
        else:
            voice.until=time.monotonic()+45
            assert pipeline.submit(b'new-command','寻找新物品',.99)
        if change in ('wake','command'):wait_until(lambda:pipeline.pending_epoch is None)
        original=time.monotonic()+72;voice.until=original
        spoken=list(speech.say.call_args_list)
        effects=list(client.task_text.call_args_list)
        resolutions=list(client.resolve_intent.call_args_list)
        release.set();pipeline.workers.shutdown(wait=True)
        assert voice.until==original
        assert speech.say.call_args_list==spoken
        assert client.task_text.call_args_list==effects
        assert client.resolve_intent.call_args_list==resolutions
        if change=='command':client.resolve_intent.assert_called_once_with('寻找新物品')
    finally:release.set();pipeline.close()


def test_duplicate_probe_does_not_upload_or_cancel_first_probe():
    client,speech,voice,pipeline,entered,release,seen=rig()
    try:
        assert pipeline.submit(wav_bytes(),'防空营长',.5);assert entered.wait(1)
        assert pipeline.submit(wav_bytes(),'防空营长',.5) is False
        assert len(seen)==1 and pipeline.epoch==0
        release.set();pipeline.workers.shutdown(wait=True)
        speech.say.assert_called_once_with(ACK)
    finally:release.set();pipeline.close()


def test_probe_shares_two_cloud_slots_and_rejects_capacity_silently():
    release=threading.Event();count=[0];lock=threading.Lock()
    client,speech,voice=setup(Mock(return_value=dict(GOAL)))
    def transcribe(wav):
        with lock:count[0]+=1
        assert release.wait(3);return {'text':'寻找润肤露'}
    pipeline=CommandPipeline(voice,speech,transcribe=transcribe)
    try:
        assert pipeline.submit(wav_bytes(),'寻找润肤露',.99)
        assert pipeline.submit(wav_bytes(),'寻找润肤露',.99)
        wait_until(lambda:count[0]==2)
        original=voice.until;epoch=pipeline.epoch;speech.say.reset_mock()
        assert pipeline.submit(wav_bytes(),'防空营长',.5) is False
        assert count[0]==2 and pipeline.epoch==epoch and voice.until==original
        speech.say.assert_not_called()
    finally:release.set();pipeline.close()


def test_probe_does_not_cancel_authorized_inflight_command():
    old_entered=threading.Event();old_release=threading.Event();probe_entered=threading.Event();probe_release=threading.Event()
    client,speech,voice=setup(Mock(return_value=dict(GOAL)))
    def transcribe(wav):
        if wav==b'authorized':old_entered.set();assert old_release.wait(3);return {'text':'寻找润肤露'}
        probe_entered.set();assert probe_release.wait(3);return {'text':'普通聊天'}
    pipeline=CommandPipeline(voice,speech,transcribe=transcribe)
    try:
        assert pipeline.submit(b'authorized','寻找润肤露',.99);assert old_entered.wait(1)
        epoch=pipeline.epoch;original=voice.until
        assert pipeline.submit(b'probe','防空营长',.5);assert probe_entered.wait(1)
        assert pipeline.epoch==epoch and voice.until==original
        old_release.set();wait_until(lambda:client.task_text.call_count==1)
        probe_release.set();pipeline.workers.shutdown(wait=True)
        client.task_text.assert_called_once_with('寻找润肤露',intent=GOAL)
    finally:old_release.set();probe_release.set();pipeline.close()


def test_confident_wake_still_acknowledges_before_cloud_finishes():
    client,speech,voice,pipeline,entered,release,seen=rig()
    speech.playing=True;speech.guard_until=time.monotonic()+10
    try:
        assert pipeline.submit(wav_bytes(),'防空营长',.6,echo=True);assert entered.wait(1)
        speech.say.assert_called_once_with(ACK)
        assert voice.until>time.monotonic()+VOICE_SESSION_SECONDS-5
        speech.interrupt.assert_called_once()
    finally:release.set();pipeline.close()


@pytest.mark.parametrize('local,cloud',[
    ('反恐营长','防空营长'),('防空营长','反恐营长'),('凡控银脏','反孔银咱'),
])
def test_weak_approved_pronunciations_use_shared_prefix_for_local_and_cloud(local,cloud):
    client,speech,voice,pipeline,entered,release,seen=rig(cloud)
    try:
        assert pipeline.submit(wav_bytes(),local,.5);assert entered.wait(1)
        speech.say.assert_not_called();assert voice.until==0
        release.set();pipeline.workers.shutdown(wait=True)
        speech.say.assert_called_once_with(ACK)
        assert voice.until>time.monotonic()+VOICE_SESSION_SECONDS-5
    finally:release.set();pipeline.close()


def test_close_invalidates_pending_confirmation_before_waiting_for_worker():
    client,speech,voice,pipeline,entered,release,seen=rig()
    closing=threading.Thread(target=pipeline.close)
    try:
        assert pipeline.submit(wav_bytes(),'防空营长',.5);assert entered.wait(1)
        closing.start();wait_until(lambda:pipeline.closed)
        release.set();closing.join(2);assert not closing.is_alive()
        assert voice.until==0;speech.say.assert_not_called();client.task_text.assert_not_called()
    finally:release.set();closing.join(2);pipeline.close()
