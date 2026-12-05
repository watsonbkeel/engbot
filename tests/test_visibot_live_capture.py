"""Continuous capture, incremental decoding and discontinuity fences."""
import array
import io
import json
import sys
import threading
import time
import wave
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

LOUD=array.array('h',[1000]*1600).tobytes()
QUIET=b'\0'*3200


def wait_for(predicate):
    deadline=time.monotonic()+2
    while not predicate() and time.monotonic()<deadline:time.sleep(.005)
    assert predicate()


class Decoder:
    def __init__(self):self.frames=[];self.finished=[]
    def reset(self):self.frames=[]
    def feed(self,pcm):self.frames.append(pcm)
    def finish(self):
        self.finished.append(b''.join(self.frames));self.reset()
        return '防空 营长',.98


def make_worker(decoder,**kwargs):
    from pi.visibot_capture import LiveLocalDecoder
    pipeline=Mock(lock=threading.RLock())
    worker=LiveLocalDecoder(decoder,pipeline,threshold=450,**kwargs)
    return worker,pipeline


def test_decode_starts_during_speech_and_upload_retains_complete_original_wav():
    decoder=Decoder();worker,pipeline=make_worker(decoder)
    try:
        worker.offer(QUIET);worker.offer(LOUD,echo=True)
        wait_for(lambda:len(decoder.frames)>0)
        pipeline.submit.assert_not_called()
        for frame in [LOUD]+[QUIET]*10:worker.offer(frame)
        wait_for(lambda:pipeline.submit.called)
        wav,text,confidence=pipeline.submit.call_args.args
        with wave.open(io.BytesIO(wav),'rb') as stream:pcm=stream.readframes(stream.getnframes())
        assert pcm==QUIET+LOUD*2+QUIET*10==decoder.finished[0]
        assert (text,confidence)==('防空 营长',.98)
        assert pipeline.submit.call_args.kwargs=={'echo':True}
    finally:worker.close()


@pytest.mark.parametrize('discontinuity',['source','overflow','stale'])
def test_slow_decoder_never_blocks_capture_or_submits_audio_crossing_a_gap(discontinuity):
    entered=threading.Event();release=threading.Event()
    class Slow(Decoder):
        def feed(self,pcm):
            if not entered.is_set():entered.set();assert release.wait(3)
            super().feed(pcm)
    decoder=Slow();worker,pipeline=make_worker(decoder,max_frames=20,max_lag=1.)
    try:
        worker.offer(LOUD);assert entered.wait(1)
        if discontinuity=='source':worker.invalidate()
        elif discontinuity=='overflow':
            for _ in range(22):worker.offer(LOUD)
        else:worker.offer(LOUD,captured_at=time.monotonic()-3)
        # The capture producer remains runnable while Vosk is blocked.
        for _ in range(10):worker.offer(QUIET)
        release.set();wait_for(lambda:worker.idle)
        pipeline.submit.assert_not_called()
        for frame in [LOUD]*2+[QUIET]*10:worker.offer(frame)
        wait_for(lambda:pipeline.submit.called)
        assert pipeline.submit.call_count==1
        assert decoder.finished[-1].count(LOUD)==2
    finally:release.set();worker.close()


def test_source_reset_fences_a_final_result_already_being_decoded():
    entered=threading.Event();release=threading.Event()
    class Slow(Decoder):
        def finish(self):entered.set();assert release.wait(3);return super().finish()
    worker,pipeline=make_worker(Slow())
    try:
        for frame in [LOUD]+[QUIET]*10:worker.offer(frame)
        assert entered.wait(1);worker.invalidate();release.set()
        wait_for(lambda:worker.idle)
        pipeline.submit.assert_not_called()
    finally:release.set();worker.close()


def test_incremental_vosk_retains_endpoint_and_tail_and_resets_between_utterances(monkeypatch):
    from pi.visibot_voice import ChineseRecognizer
    class Vosk:
        def SetWords(self,*args):pass
        def AcceptWaveform(self,pcm):return pcm==LOUD
        def Result(self):return json.dumps({'text':'防空','result':[{'conf':.8}]})
        def FinalResult(self):return json.dumps({'text':'营长','result':[{'conf':1.}]})
        def Reset(self):pass
    monkeypatch.setitem(sys.modules,'vosk',SimpleNamespace(KaldiRecognizer=lambda *args:Vosk()))
    decoder=ChineseRecognizer(object())
    decoder.feed(LOUD);decoder.feed(QUIET)
    assert decoder.finish()==('防空 营长',.9)
    decoder.feed(QUIET)
    assert decoder.finish()==('营长',1.)
