"""Field speech regressions; no microphone, player or supplier is accessed."""
import array
import io
import threading
import wave
from unittest.mock import Mock


def audio():
    output=io.BytesIO()
    with wave.open(output,'wb') as stream:
        stream.setparams((1,2,16000,0,'NONE',''));stream.writeframes(b'\x01\x01'*32000)
    return output.getvalue()


def test_short_pipe_reads_keep_six_hundred_milliseconds_of_silence():
    from pi.audio import VoiceActivity
    from pi.visibot_voice import PCMChunkBuffer
    chunks=PCMChunkBuffer();vad=VoiceActivity();outputs=[]
    pcm=array.array('h',[1000]*1600).tobytes()+b'\0'*19200
    for offset in range(0,len(pcm),640):
        for frame in chunks.feed(pcm[offset:offset+640]):
            utterance=vad.feed(frame)
            if utterance:outputs.append(utterance)
    assert len(outputs)==1
    with wave.open(io.BytesIO(outputs[0]),'rb') as stream:
        assert stream.getnframes()/16000==.7


def test_capture_buffer_discards_old_source_partial_frames():
    from pi.visibot_voice import PCMChunkBuffer
    chunks=PCMChunkBuffer()
    assert chunks.feed(b'a'*3100)==[]
    chunks.reset()
    assert chunks.feed(b'b'*100)==[]
    assert chunks.feed(b'b'*3100)==[b'b'*3200]


def test_local_wake_only_still_transcribes_full_same_sentence_audio():
    from pi.visibot_voice import CommandPipeline,ACK
    voice=Mock(until=0);voice.client.watching_task=False
    speech=Mock(playing=False,guard_until=0,epoch=7)
    done=threading.Event();seen=[]
    def transcribe(wav):seen.append(wav);return {'text':'防空营长，识别房间全部人','confidence':None}
    voice.handle.side_effect=lambda *a,**k:done.set()
    pipeline=CommandPipeline(voice,speech,transcribe=transcribe)
    wav=audio();pipeline.submit(wav,'防空营长',.99)
    assert done.wait(1)
    pipeline.close()
    assert seen==[wav]
    speech.say.assert_called_once_with(ACK)
    assert voice.handle.call_args.args==('识别房间全部人',None)
    speech.cancel_ack.assert_called_once_with(7)


def test_cloud_wake_only_does_not_repeat_ack_or_authorize_an_action():
    from pi.visibot_voice import CommandPipeline,ACK
    voice=Mock(until=0);voice.client.watching_task=False
    speech=Mock(playing=False,guard_until=0,epoch=7)
    returned=threading.Event()
    def transcribe(wav):returned.set();return {'text':'防空营长','confidence':None}
    pipeline=CommandPipeline(voice,speech,transcribe=transcribe)
    pipeline.submit(audio(),'防空营长',.99)
    assert returned.wait(1)
    pipeline.workers.shutdown(wait=True)
    assert voice.handle.call_count==0
    speech.say.assert_called_once_with(ACK)
    pipeline.close()


def test_task_acceptance_closes_regular_session_but_retains_local_stop():
    from pi.visibot_voice import VisualVoice
    client=Mock();client.poll_terminal.return_value=False;client.watching_task=True
    client.task_text.return_value='收到，开始全范围查找。'
    voice=VisualVoice(client=client,speak=Mock());voice.until=99999999999
    assert voice.handle('找全部人脸',None)
    assert voice.until==0
    client.task_text.reset_mock();client.task_text.return_value='已停止。'
    assert voice.handle('停止任务',.99)
    client.task_text.assert_called_once_with('停止任务')


def test_running_task_does_not_upload_environment_but_local_stop_still_runs():
    from pi.visibot_voice import CommandPipeline
    voice=Mock(until=0);voice.client.watching_task=True
    speech=Mock(playing=False,guard_until=0)
    transcribe=Mock();stopped=threading.Event()
    voice.handle.side_effect=lambda *a,**k:stopped.set()
    pipeline=CommandPipeline(voice,speech,transcribe=transcribe)
    assert pipeline.submit(audio(),'找出',.9) is False
    assert pipeline.submit(audio(),'停止任务',.99) is True
    assert stopped.wait(1);pipeline.close()
    transcribe.assert_not_called()


def test_plain_mock_attribute_is_not_task_stop_authorization():
    from pi.visibot_voice import CommandPipeline,VisualVoice
    voice=Mock(until=0);speech=Mock(playing=False,guard_until=0)
    pipeline=CommandPipeline(voice,speech,transcribe=Mock())
    assert pipeline.submit(audio(),'停止任务',.99) is False
    pipeline.close()
    client=Mock();client.poll_terminal.return_value=False
    visual=VisualVoice(client=client,speak=Mock())
    assert visual.handle('停止任务',.99) is False


def test_cancel_ack_preserves_queued_terminal_message_and_new_wake():
    from pi.visibot_voice import Speech,ACK
    closed=threading.Event();closed.set();speech=Speech(closed);speech.thread.join(1)
    speech.say(ACK);epoch=speech.epoch
    speech.say('已回到原位，任务结束。')
    speech.cancel_ack(epoch)
    assert list(speech.messages.queue)==[(epoch,'已回到原位，任务结束。')]
    speech.say(ACK);new_epoch=speech.epoch
    speech.cancel_ack(epoch)
    assert list(speech.messages.queue)==[(new_epoch,ACK)]


def test_cancelled_ack_cannot_start_playing_after_slow_render(monkeypatch):
    import pi.visibot_voice as module
    closed=threading.Event();closed.set();speech=module.Speech(closed);speech.thread.join(1)
    closed.clear();speech.say(module.ACK);epoch=speech.epoch
    speech._active_text=module.ACK;speech._play_epoch=epoch
    speech.cancel_ack(epoch)
    monkeypatch.setattr(module,'playback_device',lambda _: 'test-only')
    monkeypatch.setattr(module,'playback_command',lambda _: ['must-not-run'])
    player=Mock(side_effect=AssertionError('cancelled ACK started a hardware player'))
    monkeypatch.setattr(module.subprocess,'Popen',player)
    speech.play(audio());player.assert_not_called()


def test_explicit_new_wake_can_control_a_running_task():
    from pi.visibot_voice import CommandPipeline
    voice=Mock(until=0);voice.client.watching_task=True
    speech=Mock(playing=False,guard_until=0,epoch=7);completed=threading.Event()
    voice.handle.side_effect=lambda *a,**k:completed.set()
    pipeline=CommandPipeline(voice,speech,transcribe=lambda _: {'text':'暂停任务'})
    assert pipeline.submit(audio(),'防空营长暂停任务',.99)
    assert completed.wait(1);pipeline.close()
    assert voice.handle.call_args.args==('暂停任务',None)
