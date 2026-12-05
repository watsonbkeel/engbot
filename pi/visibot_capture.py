"""Bounded local streaming recognition, independent of microphone pipe reads."""
from __future__ import annotations
import array
from collections import deque
import logging
import math
import threading
import time

from .audio import VoiceActivity, split_vision_wake
from .visibot_metrics import Metrics

LOG=logging.getLogger('visibot-voice')


class LiveLocalDecoder:
    """One Vosk owner; capture never waits for its acoustic decoding.

    A source change, overload or stale frame discards the entire partial
    utterance. Resume only after a quiet boundary, never join audio over a gap.
    This buffer has no authority to execute or to cancel an accepted command.
    """
    def __init__(self,recognizer,pipeline,threshold=450,silence_chunks=10,*,max_frames=30,max_lag=2.5):
        self.recognizer=recognizer;self.pipeline=pipeline
        self.threshold=threshold;self.silence_chunks=silence_chunks
        self.max_frames=max_frames;self.max_lag=max_lag
        self.metrics=Metrics('local_decoder')
        self._condition=threading.Condition();self._frames=deque()
        self._generation=0;self._recover=False;self._closed=False;self._busy=False
        self.thread=threading.Thread(target=self._run,name='visibot-local-asr',daemon=True)
        self.thread.start()

    @property
    def idle(self):
        with self._condition:return not self._frames and not self._busy

    def _gap(self,reason):
        self.metrics.add('gap_'+reason);self.metrics.add('discarded_queued_frames',len(self._frames))
        self._generation+=1;self._recover=True;self._frames.clear()
        if reason!='source':LOG.warning('视觉收音跳过积压 reason=%s',reason)

    def invalidate(self):
        with self._condition:self._gap('source');self._condition.notify()

    def offer(self,frame,echo=False,*,captured_at=None):
        if len(frame)!=3200:raise ValueError('Expected one 100ms PCM frame')
        now=time.monotonic();captured_at=now if captured_at is None else captured_at
        with self._condition:
            if self._closed:return
            if now-captured_at>self.max_lag:self._gap('stale');return
            if len(self._frames)>=self.max_frames:self._gap('overflow')
            self._frames.append((self._generation,frame,echo,captured_at))
            self.metrics.add('received_frames')
            self._condition.notify()

    def close(self):
        with self._condition:
            self._closed=True;self._gap('source');self._condition.notify()
        self.thread.join(timeout=15)

    def _run(self):
        generation=None
        while True:
            with self._condition:
                self._busy=False
                while not self._frames and not self._closed:self._condition.wait()
                if self._closed:return
                current,frame,echo,captured_at=self._frames.popleft();self._busy=True
                if current!=generation:
                    generation=current;recover=self._recover;reset=True
                else:reset=False
            try:
                if reset:
                    self.recognizer.reset()
                    vad=VoiceActivity(threshold=self.threshold,silence_chunks=self.silence_chunks)
                    decoding=False;utterance_echo=False;quiet=0;decode_seconds=0.
                if time.monotonic()-captured_at>self.max_lag:
                    with self._condition:
                        if generation==self._generation:self._gap('stale')
                    continue
                if recover:
                    samples=array.array('h');samples.frombytes(frame)
                    rms=math.sqrt(sum(x*x for x in samples)/len(samples))
                    quiet=quiet+1 if rms<self.threshold else 0
                    if quiet>=self.silence_chunks:recover=False
                    continue
                prefix=list(vad.before) if not decoding else []
                wav=vad.feed(frame)
                if not wav and not vad.parts:continue
                utterance_echo=utterance_echo or echo
                start=time.monotonic()
                self.recognizer.feed(b''.join(prefix)+frame if not decoding else frame)
                decode_seconds+=time.monotonic()-start;decoding=True
                if not wav:continue
                start=time.monotonic();text,confidence=self.recognizer.finish()
                decode_seconds+=time.monotonic()-start
                lag=time.monotonic()-captured_at
                self.metrics.add('completed_segments')
                self.metrics.observe('decode_ms',decode_seconds*1000)
                self.metrics.observe('decode_ratio',decode_seconds/max(.1,(len(wav)-44)/32000))
                self.metrics.observe('end_lag_ms',lag*1000)
                # Match the main loop's lock order. Source/terminal changes
                # fence even a FinalResult already in flight.
                with self.pipeline.lock:
                    with self._condition:
                        if not self._closed and generation==self._generation:
                            if lag>self.max_lag:self._gap('stale_result')
                            else:
                                LOG.info('视觉识别 chars=%d conf=%.2f wake=%s audio_ms=%d decode_ms=%d end_lag_ms=%d',
                                         len(text),confidence,split_vision_wake(text)[0],(len(wav)-44)//32,
                                         round(decode_seconds*1000),round(lag*1000))
                                self.pipeline.submit(wav,text,confidence,echo=utterance_echo)
                decoding=False;utterance_echo=False;decode_seconds=0.
            except Exception as exc:
                LOG.warning('视觉本地识别片段未受理 type=%s',type(exc).__name__)
                with self._condition:
                    if generation==self._generation:self._gap('decoder_error')
