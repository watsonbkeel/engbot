"""Visual-only microphone service. No classroom, chat, turn, tick or local vision fallback."""
from __future__ import annotations
import argparse
import io
import json
import logging
import os
from pathlib import Path
import queue
import shlex
import signal
import subprocess
import threading
import time
import wave
import selectors
from collections import deque
from contextlib import nullcontext
from concurrent.futures import ThreadPoolExecutor
import httpx
from .visibot_http import SpeechHTTP
from .visibot_capture import LiveLocalDecoder
from .visibot_metrics import Metrics
from .audio import VoiceActivity,find_usb_mic,split_vision_wake,amplify
from .vision_bluetooth import capture_device, playback_device, audio_environment, capture_command, playback_command, read_route, audio_path
from .vision import parse_vision_command
from .vision_client import VisionClient,VoiceReply,parse_task_intent,parse_explicit_manual,is_refresh_command
from .visibot_prompts import PROMPTS,REFRESH_HINT,REFRESH_READY,REFRESH_WORKING,REFRESH_FAILURES,speech_text
from .visibot_speech_cache import PromptCache
from english_class.visibot_speech import validate_wav, SpeechServiceError

LOG=logging.getLogger('visibot-voice')
ACK=PROMPTS['wake']
STOP_WORDS=('停止','结束','停止任务','停止视觉任务','结束任务')
SPOKEN_PROMPTS=frozenset(split_vision_wake(text)[1] for text in (*PROMPTS.values(),*REFRESH_HINT,REFRESH_READY,REFRESH_WORKING))
# Visual commands may contain a natural pause before the object name. Keep
# this separate from the retired classroom/default audio helper's timing.
VOICE_SILENCE_CHUNKS=10
VOICE_SESSION_SECONDS=20


def create_voice_vad(threshold=450,log=None):
    return VoiceActivity(threshold=threshold,silence_chunks=VOICE_SILENCE_CHUNKS,log=log)


class PCMChunkBuffer:
    """Turn arbitrary pipe reads into exact 100ms PCM frames for the VAD."""
    def __init__(self):self.pending=bytearray()
    def reset(self):self.pending.clear()
    def feed(self,data):
        self.pending.extend(data);frames=[]
        while len(self.pending)>=3200:
            frames.append(bytes(self.pending[:3200]));del self.pending[:3200]
        return frames


def load_env(path):
    for line in Path(path).read_text().splitlines():
        line=line.strip()
        if not line or line.startswith('#'):continue
        key,value=line.split('=',1);value=value.strip()
        os.environ[key.strip()]=shlex.split(value)[0] if value[:1] in ('"',"'") else value


class VisualVoice:
    def __init__(self,client=None,speak=None):
        self.client=client or VisionClient()
        self.speak=speak or (lambda text:None)
        self.until=0.;self.busy=threading.Lock();self.session_lock=threading.RLock()
        self.refresh_until=0.
        if isinstance(self.client,VisionClient):self.client.session_lock=self.session_lock

    def sync_terminal(self):
        # Pipeline installs its epoch lock here. Polling is local, and clearing
        # the session must be atomic with a new wake opening that session.
        with self.session_lock:
            if self.client.poll_terminal() is True:
                pending=getattr(self.client,'pending_goal',None)
                if isinstance(pending,dict) and time.monotonic()<pending.get('expires_at',0):return False
                self.until=0.
                return True
            return False

    def _say_reply(self,message):
        sentences=message.sentences if isinstance(message,VoiceReply) else None
        from .vision_startup import MESSAGES
        needs_refresh=(isinstance(self.client,VisionClient) and
            (str(message) in REFRESH_FAILURES or str(message) in set(MESSAGES.values())-{
                MESSAGES['ready'],MESSAGES['checking']}))
        if needs_refresh:
            self.refresh_until=time.monotonic()+120
            sentences=(*(sentences or (speech_text(message),)),*REFRESH_HINT)
        if str(message)==REFRESH_READY:self.refresh_until=0.
        if sentences is None:self.speak(speech_text(message));return
        batch=getattr(getattr(self.speak,'__self__',None),'say_batch',None)
        if callable(batch):batch(sentences)
        else:
            for sentence in sentences:self.speak(speech_text(sentence))

    def _commit_session(self,guard,session_lock,*,close=False,renew=False,reply=None,ignore_noise=None):
        """Fence short state/queue commits, never provider or owner requests."""
        with session_lock:
            if guard is not None and not guard():return False
            if ignore_noise is not None and ignore_noise():return True
            if close:self.until=0.
            elif renew:self.until=time.monotonic()+VOICE_SESSION_SECONDS
            if reply is not None:self._say_reply(reply)
            return True

    def handle(self,text,confidence,guard=None,epoch=None,ignore_noise=None,session_lock=None):
        session_lock=session_lock if session_lock is not None else self.session_lock
        with session_lock:
            if guard is not None and not guard():return False
            self.sync_terminal()
            wake,rest=split_vision_wake(text)
            if confidence is not None and confidence < (.5 if rest else .6):return False
            compact=rest.replace(' ','')
            refresh=is_refresh_command(rest)
            watched_stop=compact in STOP_WORDS and getattr(self.client,'watching_task',False) is True
            if (not wake and time.monotonic()>=self.until and not watched_stop
                    and not (refresh and time.monotonic()<self.refresh_until)):return False
            if wake:self.until=time.monotonic()+VOICE_SESSION_SECONDS
            if not rest:self.speak(ACK);return True
        if compact in STOP_WORDS or compact in ('退出视觉模式','结束视觉模式'):
            scope=self.client.dispatch_scope(guard,epoch) if isinstance(self.client,VisionClient) else nullcontext()
            with scope:message=self.client.task_text('停止任务')
            self._commit_session(guard,session_lock,reply=speech_text(message),
                                 close=compact in ('退出视觉模式','结束视觉模式'))
            return True
        real_client=isinstance(self.client,VisionClient)
        task=None if real_client else parse_task_intent(rest)
        manual=None if real_client else parse_vision_command(rest)
        if not real_client and not task and not manual:
            LOG.info('视觉指令未受理 reason=unparsed；等待重新唤醒')
            self._commit_session(guard,session_lock,close=True,reply=PROMPTS['repeat']);return False
        if not real_client and task and task.get('clarification'):
            LOG.info('视觉指令未受理 reason=clarification；等待重新唤醒')
            self._commit_session(guard,session_lock,close=True,reply=speech_text(task['clarification']));return False
        if real_client:
            # Read-only model resolution can outlive its epoch. It must not
            # hold the execution lock and discard a newer authorized command.
            scope=self.client.dispatch_scope(guard,epoch)
            with scope:
                if guard is not None and not guard():return False
                started=time.monotonic()
                LOG.info('视觉目标解析开始 epoch=%s chars=%d',epoch,len(rest))
                try:resolved={'action':'refresh'} if refresh else self.client.resolve_intent(rest)
                except (httpx.HTTPError,RuntimeError,ValueError,KeyError,TypeError) as exc:
                    current=guard is None or guard()
                    LOG.info('视觉目标解析结束 epoch=%s elapsed_ms=%d outcome=%s type=%s',
                             epoch,round((time.monotonic()-started)*1000),
                             'unavailable' if current else 'stale',type(exc).__name__)
                    self._commit_session(guard,session_lock,close=True,reply=PROMPTS['intent_unavailable'])
                    return False
                current=guard is None or guard()
                outcome=('stale' if not current else 'ignore' if resolved is None else
                         'clarification' if resolved.get('clarification') else
                         'manual' if 'manual' in resolved else 'task')
                LOG.info('视觉目标解析结束 epoch=%s elapsed_ms=%d outcome=%s',
                         epoch,round((time.monotonic()-started)*1000),outcome)
                if not current:return False
                if resolved is None:
                    self._commit_session(guard,session_lock,close=True,ignore_noise=ignore_noise);return False
                if resolved.get('clarification'):
                    self._commit_session(guard,session_lock,close=True,reply=speech_text(resolved['clarification']));return False
                if 'manual' in resolved:
                    # Directions/angles remain grounded in the original text.
                    manual=parse_explicit_manual(rest)
                    if not manual or manual!=resolved['manual']:
                        self._commit_session(guard,session_lock,close=True,reply=PROMPTS['intent_clarify']);return False
                else:task=resolved
        if guard is not None and not guard():return False
        if not self.busy.acquire(blocking=False):
            LOG.info('视觉指令等待 reason=execution_inflight epoch=%s',epoch)
            self._commit_session(guard,session_lock,reply=PROMPTS['busy'])
            return True
        try:
            scope=self.client.dispatch_scope(guard,epoch) if real_client else nullcontext()
            with scope:
                if not self._commit_session(guard,session_lock,renew=True):return False
                if real_client and task and (task.get('action')=='replace_pending' or 'handoff_goal' in task):
                    message=self.client.task_text(rest,intent=task,
                        progress=lambda reply:self._commit_session(guard,session_lock,reply=reply))
                elif real_client and task and task.get('action')=='refresh':
                    self._commit_session(guard,session_lock,reply=REFRESH_WORKING)
                    message=self.client.task_text(rest,intent=task)
                else:
                    message=(self.client.task_text(rest,intent=task) if real_client and task else
                             self.client.task_text(rest) if task else self.client.execute(manual))
                with session_lock:
                    if guard is None or guard():
                        self._say_reply(message)
                        if isinstance(message,VoiceReply) and message.keep_session:self.until=time.monotonic()+VOICE_SESSION_SECONDS
                        elif (getattr(self.client,'watching_task',False) is True
                                or (real_client and self.client.last_error)):self.until=0.
            return True
        finally:self.busy.release()


class Speech:
    """Local fixed prompts and a device-scoped, grade-independent TTS endpoint."""
    def __init__(self,closed,speech_http=None):
        self.http=speech_http if speech_http is not None else SpeechHTTP()
        self._owns_http=speech_http is None
        self.closed=closed;self.messages=queue.Queue(maxsize=24);self.playing=False;self.player=None;self.guard_until=0.
        self.epoch=0;self.recent_sentences=deque(maxlen=180)
        self._ack_queued_at=0.
        self.refresh_pending_epoch=None;self.refresh_completed=None
        self.state_lock=threading.RLock();self._play_epoch=None;self._active_text=None;self._cancelled_ack_epoch=None
        self.cache=PromptCache(os.environ.get('VISIBOT_PROMPT_CACHE', '/opt/english-class/data/visibot-prompts'))
        self.thread=threading.Thread(target=self.run,daemon=True);self.thread.start()
    def close(self):
        self.closed.set();self.interrupt();self.thread.join(timeout=30)
        if self._owns_http:self.http.close()
    def clear_pending(self):
        with self.state_lock:self.epoch+=1
        while True:
            try:self.messages.get_nowait()
            except queue.Empty:break
    def say(self,text):
        text=speech_text(text)
        if text in (ACK,PROMPTS['stopping'],PROMPTS['stopped']):self.clear_pending()
        if text==ACK:self._ack_queued_at=time.monotonic()
        if text==REFRESH_READY:self.refresh_pending_epoch=self.epoch
        try:self.messages.put_nowait((self.epoch,text))
        except queue.Full:
            if text==REFRESH_READY:self.refresh_pending_epoch=None
            LOG.warning('播报队列已满，状态仍可在网页查看')
    def is_recent_prompt(self,text):
        compact=split_vision_wake(text)[1].replace(' ','')
        with self.state_lock:
            return any(time.monotonic()-started<10 and compact==spoken for started,spoken in self.recent_sentences)

    def say_batch(self,sentences):
        sentences=tuple(sentences)
        if (not sentences or len(sentences)>180 or sum(map(len,sentences))>2400
                or any(speech_text(text)!=text for text in sentences)):
            raise ValueError('播报批次无效')
        # One queue item preserves a long target without overflowing the
        # 24-item queue. The playback epoch still cancels every later sentence.
        with self.state_lock:
            if REFRESH_READY in sentences:self.refresh_pending_epoch=self.epoch
            try:self.messages.put_nowait((self.epoch,sentences))
            except queue.Full:
                if REFRESH_READY in sentences:self.refresh_pending_epoch=None
                LOG.warning('播报队列已满，状态仍可在网页查看')

    def cancel_ack(self,epoch):
        """Cancel only this wake acknowledgement, preserving task broadcasts."""
        with self.state_lock:
            if epoch!=self.epoch:return
            self._cancelled_ack_epoch=epoch
            with self.messages.mutex:
                kept=[item for item in self.messages.queue if item!=(epoch,ACK)]
                self.messages.queue.clear();self.messages.queue.extend(kept)
            if self._active_text==ACK and self._play_epoch==epoch:self.interrupt()
    def play(self,data):
        player=None
        try:
            device=playback_device(os.environ.get('PLAYBACK_DEVICE','default'))
            with self.state_lock:
                if (self.closed.is_set() or (self._play_epoch is not None and self._play_epoch!=self.epoch)
                    or (self._active_text==ACK and self._play_epoch==self._cancelled_ack_epoch)):return
                self.playing=True
                player=subprocess.Popen(playback_command(device),stdin=subprocess.PIPE,env=audio_environment());self.player=player
                if self._active_text==ACK:
                    LOG.info('视觉唤醒播报开始 queue_ms=%d',round((time.monotonic()-self._ack_queued_at)*1000))
            player.communicate(data,timeout=90)
            if player.returncode:raise RuntimeError('音频播放失败')
        finally:
            with self.state_lock:
                if player is not None and self.player is player:self.interrupt()
                self.guard_until=time.monotonic()+.5
    def interrupt(self):
        with self.state_lock:
            if self.player and self.player.poll() is None:self.player.terminate()
            self.player=None;self.playing=False
    def render(self,text):
        if speech_text(text)!=text:raise RuntimeError('播报文本超出限制')
        ident=next((ident for ident,exact in PROMPTS.items() if exact==text),None)
        if ident:return self.cache.read(ident)
        assembled=self.cache.compose(text)
        if assembled is not None:return assembled
        base=os.environ.get('VISIBOT_SPEECH_URL','').rstrip('/')
        token=os.environ.get('VISIBOT_SPEECH_TOKEN','')
        if not base or len(token)<16:raise RuntimeError('播报服务未配置')
        with self.http.connection() as client:
            response=client.post(base+'/speech/tts',headers={'Authorization':'Bearer '+token,
                'X-Vision-Device':os.environ.get('VISION_DEVICE_ID','camera')}, json={'text':text})
            response.raise_for_status()
            validate_wav(response.content)
            return response.content
    def run(self):
        while not self.closed.is_set():
            try:epoch,message=self.messages.get(timeout=.2)
            except queue.Empty:continue
            for text in (message if isinstance(message,tuple) else (message,)):
                try:
                    if self.closed.is_set() or epoch!=self.epoch:break
                    self._active_text=text
                    data=self.render(text)
                    self._play_epoch=epoch
                    if not self.closed.is_set() and epoch==self.epoch:
                        with self.state_lock:self.recent_sentences.append((time.monotonic(),split_vision_wake(text)[1].replace(' ','')))
                        self.play(data)
                        if text==REFRESH_READY:
                            with self.state_lock:
                                if epoch==self.epoch:
                                    self.refresh_pending_epoch=None
                                    self.refresh_completed=(epoch,time.monotonic())
                except Exception as exc:
                    if text==REFRESH_READY and epoch==self.epoch:self.refresh_pending_epoch=None
                    LOG.warning('视觉播报未确认 type=%s',type(exc).__name__)
                    # A verified same-pack generic prompt is the only fallback.
                    if text not in PROMPTS.values() and epoch==self.epoch:
                        try:self._play_epoch=epoch;self.play(self.cache.read('speech_error'))
                        except Exception:LOG.warning('本地通用提示不可用；请查看页面')
                    # Do not continue a fragmented target after a failed piece.
                    break


class DeviceASR:
    """Upload one authorized complete utterance; never holds a provider key."""
    def __init__(self,speech_http=None):
        self.http=speech_http if speech_http is not None else SpeechHTTP()
        self._owns_http=speech_http is None
    def close(self):
        if self._owns_http:self.http.close()
    def __call__(self,wav,guard=None):
        validate_wav(wav,speech=True)
        base=os.environ.get('VISIBOT_SPEECH_URL','').rstrip('/')
        token=os.environ.get('VISIBOT_SPEECH_TOKEN','')
        if not base or len(token)<16:raise RuntimeError('视觉识别服务未配置')
        with self.http.connection() as client:
            for attempt in (1,2):
                if guard is not None and not guard():raise RuntimeError('视觉识别指令已撤销，未上传音频')
                try:
                    response=client.post(base+'/speech/asr', content=wav, headers={
                        'Authorization':'Bearer '+token,'X-Vision-Device':os.environ.get('VISION_DEVICE_ID','camera'),
                        'Content-Type':'audio/wav'})
                except (httpx.ConnectTimeout,httpx.ConnectError) as exc:
                    # No audio body was sent. Share the existing two-attempt
                    # budget with upload-408 recovery; never retry uncertain I/O.
                    if attempt!=1:raise
                    LOG.warning('视觉识别连接重试 attempt=2 type=%s',type(exc).__name__)
                    continue
                # The gateway's 408 means its upload body deadline elapsed
                # before ASR invocation. Retry that exact full WAV once, on
                # this same worker; other errors never trigger retransmission.
                if response.status_code==408 and attempt==1:
                    if guard is not None and not guard():raise RuntimeError('视觉识别指令已撤销，未重传音频')
                    LOG.warning('视觉识别上传重试 status=408 attempt=%d',attempt)
                    continue
                break
            if response.status_code==422:
                try:code=response.json().get('error_code')
                except (ValueError,AttributeError):code=None
                if code in ('NoSpeechDetected','EmptyAudio'):raise SpeechServiceError('NoSpeechDetected')
            response.raise_for_status();result=response.json()
            if not isinstance(result,dict) or not isinstance(result.get('text'),str) or not result['text'].strip():
                raise RuntimeError('视觉识别响应无效')
            return result


class CommandPipeline:
    """Local wake/stop remain independent of at most two cloud ASR requests.

    Epoch changes fence responses after a new wake, stop, terminal state, audio
    source change or disconnection. The original WAV includes wake+command.
    """
    def __init__(self,voice,speech,transcribe=None):
        self.voice=voice;self.speech=speech;self.transcribe=transcribe or DeviceASR()
        self._owns_transcribe=transcribe is None
        self.epoch=0;self.lock=threading.RLock();self.slots=threading.BoundedSemaphore(2)
        if isinstance(voice,VisualVoice):
            voice.session_lock=self.lock
            if isinstance(voice.client,VisionClient):voice.client.session_lock=self.lock
        self.workers=ThreadPoolExecutor(max_workers=2,thread_name_prefix='visibot-asr')
        self.stop_workers=ThreadPoolExecutor(max_workers=1,thread_name_prefix='visibot-stop')
        self.stop_future=None;self.timeout_future=None;self.closed=False;self.pending_epoch=None;self.wake_probe=None
        self.noise_attempts=0;self.noise_deadline=min(self.voice.until,time.monotonic()+8)
        self.metrics=Metrics('voice_admission')
        self._refresh_completion=None

    def invalidate(self,reset_session=True):
        with self.lock:
            self.epoch+=1;self.pending_epoch=None;self.wake_probe=None
            self.noise_attempts=0;self.noise_deadline=0.
            if isinstance(getattr(self.voice,'client',None),VisionClient):self.voice.client.voice_epoch=self.epoch
            if reset_session:self.voice.until=0.
            self.speech.clear_pending();self.speech.interrupt()

    def ignore_noise(self,epoch,reason):
        """A weak local fragment cannot consume the first real wake command.

        This grants no new authorization and never extends the session. Two
        ignored fragments within eight seconds is the complete noise budget.
        """
        with self.lock:
            now=time.monotonic()
            if (self.closed or epoch!=self.epoch or now>=self.voice.until
                    or now>=self.noise_deadline or self.noise_attempts>=2):return False
            self.noise_attempts+=1
            LOG.info('视觉语音片段忽略 reason=%s epoch=%d noise_attempt=%d',reason,epoch,self.noise_attempts)
            return True

    def expire_idle(self,now=None):
        """Fence one expired command window and run bounded safe cleanup.

        A segment admitted before the deadline owns ``pending_epoch`` until its
        ASR, intent resolution and command commit finish, so provider latency is
        never mistaken for user silence. While cleanup is running, a new wake is
        held until stop/light/home settlement completes instead of racing an old
        timeout into a new voice epoch.
        """
        with self.lock:
            current=time.monotonic() if now is None else now
            if isinstance(self.speech,Speech):
                completed=getattr(self.speech,'refresh_completed',None)
                if completed and completed[0]==self.speech.epoch and completed!=self._refresh_completion:
                    self._refresh_completion=completed
                    if self.voice.until>0:self.voice.until=completed[1]+VOICE_SESSION_SECONDS
                if getattr(self.speech,'refresh_pending_epoch',None)==self.speech.epoch:return False
            if (self.closed or (self.timeout_future is not None and not self.timeout_future.done())
                    or self.voice.until<=0 or current<self.voice.until
                    or self.pending_epoch is not None or self.wake_probe is not None
                    or self.voice.busy.locked()):
                return False
            self.epoch+=1;timeout_epoch=self.epoch
            self.pending_epoch=None;self.wake_probe=None;self.noise_attempts=0;self.noise_deadline=0.
            self.voice.until=0.
            if isinstance(getattr(self.voice,'client',None),VisionClient):
                self.voice.client.voice_epoch=timeout_epoch
            self.speech.clear_pending();self.speech.interrupt()

            def recover():
                self.speech.say(PROMPTS['stopping'])
                try:
                    client=getattr(self.voice,'client',None)
                    if not callable(getattr(client,'idle_timeout_recover',None)):
                        reply=PROMPTS['stopped']
                    elif isinstance(client,VisionClient):
                        def valid():
                            with self.lock:return not self.closed and self.epoch==timeout_epoch
                        with client.dispatch_scope(valid,timeout_epoch):
                            reply=client.idle_timeout_recover()
                    else:
                        reply=client.idle_timeout_recover()
                    with self.lock:
                        if not self.closed and self.epoch==timeout_epoch:self.speech.say(reply)
                except Exception as exc:
                    LOG.warning('视觉空闲超时收尾未确认 type=%s',type(exc).__name__)
                    with self.lock:
                        if not self.closed and self.epoch==timeout_epoch:self.speech.say(PROMPTS['operation_error'])

            self.timeout_future=self.stop_workers.submit(recover)
            LOG.info('视觉语音等待超时 epoch=%d seconds=%d',timeout_epoch,VOICE_SESSION_SECONDS)
            return True

    def _confirm_wake(self,wav):
        """Cloud-check a weak prefix without granting local authorization.

        A probe shares the two ASR slots but never cancels an authorized
        request. Only a still-current, cloud-confirmed prefix opens a session;
        rejected/error/stale probes remain silent and preserve existing state.
        """
        with self.lock:
            if self.closed or self.wake_probe is not None:return False
            if not self.slots.acquire(blocking=False):return False
            token=object();self.wake_probe=token;base_epoch=self.epoch
        LOG.info('视觉唤醒云核对开始 epoch=%d bytes=%d',base_epoch,len(wav))
        def recognize():
            committed_epoch=None
            def probe_current():
                with self.lock:
                    return not self.closed and self.epoch==base_epoch and self.wake_probe is token
            def current():
                with self.lock:return not self.closed and self.epoch==committed_epoch
            try:
                result=(self.transcribe(wav,guard=probe_current) if isinstance(self.transcribe,DeviceASR)
                        else self.transcribe(wav))
                cloud_wake,command=split_vision_wake(result['text'])
                if not cloud_wake:return
                with self.lock:
                    if self.closed or self.epoch!=base_epoch or self.wake_probe is not token:return
                    self.epoch+=1;committed_epoch=self.epoch;self.pending_epoch=committed_epoch
                    self.wake_probe=None;self.noise_attempts=0
                    self.voice.until=time.monotonic()+VOICE_SESSION_SECONDS;self.noise_deadline=time.monotonic()+8
                    if isinstance(getattr(self.voice,'client',None),VisionClient):
                        self.voice.client.voice_epoch=committed_epoch
                    self.speech.clear_pending();self.speech.interrupt()
                    if not command:self.speech.say(ACK)
                LOG.info('视觉唤醒云核对完成 epoch=%d chars=%d',committed_epoch,len(command))
                if command:self.voice.handle(command,None,guard=current,epoch=committed_epoch,session_lock=self.lock)
            except Exception as exc:
                # Before confirmation, even provider/no-speech errors convey
                # no permission to speak or close an existing session.
                if committed_epoch is not None:
                    with self.lock:
                        if not self.closed and self.epoch==committed_epoch:
                            self.voice.until=0.;self.speech.say(PROMPTS['asr_error'])
                LOG.info('视觉唤醒云核对未受理 epoch=%d type=%s',base_epoch,type(exc).__name__)
            finally:
                with self.lock:
                    if self.wake_probe is token:self.wake_probe=None
                    if committed_epoch is not None and self.pending_epoch==committed_epoch:self.pending_epoch=None
                self.slots.release()
        self.workers.submit(recognize)
        return True

    def submit(self,wav,local_text,local_confidence,echo=False):
        # Local admission, epoch changes, clear/ACK and session opening are one
        # short transition; workers never hold this lock during cloud/owner IO.
        self.metrics.add('segments')
        if local_text.strip():self.metrics.add('nonempty_segments')
        with self.lock:return self._submit(wav,local_text,local_confidence,echo)

    def _submit(self,wav,local_text,local_confidence,echo=False):
        if self.closed:return False
        if self.timeout_future is not None and not self.timeout_future.done():
            LOG.info('视觉语音片段忽略 reason=idle_cleanup')
            self.metrics.add('drop_idle_cleanup')
            return False
        wake,rest=split_vision_wake(local_text)
        confident=local_confidence is not None and local_confidence >= .6
        active=time.monotonic()<self.voice.until
        watched=getattr(getattr(self.voice,'client',None),'watching_task',False) is True
        compact=rest.replace(' ','')
        # Stop never waits for ASR, the busy command lock or playback completion.
        if confident and compact in STOP_WORDS and (wake or active or watched):
            self.metrics.add('local_stop')
            self.invalidate(reset_session=False)
            with self.lock:stop_epoch=self.epoch
            def current_stop():
                with self.lock:return not self.closed and stop_epoch==self.epoch
            # Retain at most one queued latest stop behind a running old one.
            # Coalescing without replacing would cancel the only valid stop
            # when a repeated stop advances the voice epoch.
            if self.stop_future is not None:self.stop_future.cancel()
            self.stop_future=self.stop_workers.submit(self.voice.handle,local_text,local_confidence,
                                                       guard=current_stop,epoch=stop_epoch,session_lock=self.lock)
            return True
        # Delayed playback can be decoded after the player's time guard ends.
        # Exact local prompts never represent a new command or cancel one.
        if not wake and (compact in SPOKEN_PROMPTS or
                (isinstance(self.speech,Speech) and self.speech.is_recent_prompt(local_text))):
            LOG.info('视觉语音片段忽略 reason=known_prompt')
            self.metrics.add('drop_known_prompt')
            return False
        # The recovery command remains usable when cloud ASR/intent failed.
        # Only a confident complete local command within a prior authorization
        # may run; playback, quoted prompts and ambient speech grant none.
        if is_refresh_command(rest) and (echo or self.speech.playing or time.monotonic()<self.speech.guard_until):
            self.metrics.add('drop_refresh_echo');return False
        if (confident and is_refresh_command(rest)
                and (wake or active or time.monotonic()<self.voice.refresh_until)):
            self.invalidate(reset_session=False)
            self.voice.until=time.monotonic()+VOICE_SESSION_SECONDS
            refresh_epoch=self.epoch
            def current_refresh():
                with self.lock:return not self.closed and self.epoch==refresh_epoch
            self.workers.submit(self.voice.handle,local_text,local_confidence,
                guard=current_refresh,epoch=refresh_epoch,session_lock=self.lock)
            return True
        if wake and not confident:
            # This does not lower the .6 local authorization threshold. Only
            # the shared strict wake prefix at .4-.6 may request cloud proof.
            if (local_confidence is None or not .4<=local_confidence<.6 or echo or self.speech.playing
                    or time.monotonic()<self.speech.guard_until):
                self.metrics.add('drop_weak_wake');return False
            self.metrics.add('wake_probe_attempt')
            return self._confirm_wake(wav)
        if not (wake and confident):
            if self.speech.playing or time.monotonic()<self.speech.guard_until:
                LOG.info('视觉语音片段忽略 reason=active_playback_guard')
                self.metrics.add('drop_active_playback_guard')
                return False
            if echo:
                # ACK audio may start the same VAD segment as a following user
                # command. Once playback/guard have ended, only a confident,
                # complete local command may be uploaded for CLOUD confirmation.
                intent=parse_task_intent(rest) if confident else None
                manual=parse_vision_command(rest) if confident else None
                if not ((intent and not intent.get('clarification')) or manual):
                    LOG.info('视觉语音片段忽略 reason=unproven_echo')
                    self.metrics.add('drop_unproven_echo')
                    return False
                LOG.info('视觉语音重叠片段交云端复核 reason=completed_local_command')
        ack_epoch=None
        if wake and confident:
            self.invalidate(reset_session=False);self.voice.until=time.monotonic()+VOICE_SESSION_SECONDS
            with self.lock:self.noise_deadline=time.monotonic()+8
            if not rest:
                self.speech.say(ACK);ack_epoch=self.speech.epoch
        elif not active:
            self.metrics.add('drop_unauthorized');return False
        with self.lock:
            if (not wake and self.pending_epoch==self.epoch and (len(compact)<=1 or not confident)):
                # Keep the full first utterance in flight. Vosk need not decode
                # every command: when no request is pending even empty local
                # text is still passed to cloud ASR, never used as a fallback.
                LOG.info('视觉语音片段忽略 reason=pending_noise epoch=%d',self.epoch)
                self.metrics.add('drop_pending_noise')
                return False
        if not self.slots.acquire(blocking=False):
            LOG.info('视觉指令等待 reason=asr_capacity epoch=%d',self.epoch)
            self.metrics.add('drop_asr_capacity')
            self.speech.say(PROMPTS['busy']);return False
        with self.lock:self.epoch+=1;epoch=self.epoch;self.pending_epoch=epoch
        LOG.info('视觉语音提交 epoch=%d local_chars=%d wake=%s bytes=%d',epoch,len(rest),wake,len(wav))
        self.metrics.add('submitted')
        if isinstance(getattr(self.voice,'client',None),VisionClient):self.voice.client.voice_epoch=epoch
        noise_candidate=not rest or not confident
        def recognize():
            def current():
                with self.lock:return not self.closed and epoch==self.epoch
            try:
                result=(self.transcribe(wav,guard=current) if isinstance(self.transcribe,DeviceASR)
                        else self.transcribe(wav))
                valid=current()
                if valid and time.monotonic()<self.voice.until:
                    text=result['text'];cloud_wake,command=split_vision_wake(text)
                    # A wake alone is already acknowledged locally; the cloud
                    # cannot open another session or cause a second ACK.
                    if not command:return
                    if not cloud_wake and (command in SPOKEN_PROMPTS or
                            (isinstance(self.speech,Speech) and self.speech.is_recent_prompt(command))):
                        LOG.info('视觉云识别忽略 epoch=%d reason=known_prompt',epoch)
                        return
                    intent=parse_task_intent(command)
                    category=('clarification' if intent and intent.get('clarification') else
                              'task' if intent else 'manual' if parse_vision_command(command) else 'unparsed')
                    LOG.info('视觉云识别完成 epoch=%d chars=%d intent=%s',epoch,len(command),category)
                    real_client=isinstance(getattr(self.voice,'client',None),VisionClient)
                    if not real_client and category=='unparsed' and noise_candidate and self.ignore_noise(epoch,'unparsed_noise'):return
                    if ack_epoch is not None:self.speech.cancel_ack(ack_epoch)
                    # Cloud recognition cannot invent a new authorization.
                    options={'guard':current,'epoch':epoch,'session_lock':self.lock}
                    if real_client and noise_candidate:options['ignore_noise']=lambda:self.ignore_noise(epoch,'ignored_intent_noise')
                    self.voice.handle(command if cloud_wake else text,None,**options)
            except Exception as exc:
                no_speech=isinstance(exc,SpeechServiceError) and exc.code in ('NoSpeechDetected','EmptyAudio')
                if no_speech and ack_epoch is None and noise_candidate and self.ignore_noise(epoch,'no_speech_noise'):return
                with self.lock:
                    valid=not self.closed and epoch==self.epoch
                    if valid and not (no_speech and ack_epoch is not None):
                        # One failed command gets one response. Do not upload
                        # background/our own repeat prompt for another window.
                        self.voice.until=0.
                        message=PROMPTS['repeat'] if no_speech else PROMPTS['asr_error']
                        if isinstance(self.voice,VisualVoice):self.voice._say_reply(message)
                        else:self.speech.say(message)
                if valid:LOG.info('视觉云识别未受理 epoch=%d reason=%s',epoch,'no_speech' if no_speech else 'provider_error')
                if not no_speech:
                    LOG.warning('视觉云识别未确认 type=%s status=%s',type(exc).__name__,
                                exc.response.status_code if isinstance(exc,httpx.HTTPStatusError) else None)
            finally:
                with self.lock:
                    if self.pending_epoch==epoch:self.pending_epoch=None
                self.slots.release()
        self.workers.submit(recognize)
        return True

    def close(self):
        with self.lock:
            self.closed=True;self.invalidate()
        self.workers.shutdown(wait=True,cancel_futures=True)
        self.stop_workers.shutdown(wait=True,cancel_futures=True)
        if self._owns_transcribe:self.transcribe.close()


class ChineseRecognizer:
    """Reuse the installed ASR decoder, without installing any visual model."""
    def __init__(self,model):
        import vosk
        self.decoder=vosk.KaldiRecognizer(model,16000);self.decoder.SetWords(True)
        self.decoder.AcceptWaveform(b'\0'*32000);self.decoder.FinalResult();self.reset()
    def reset(self):
        self.decoder.Reset();self.results=[]
    def feed(self,pcm):
        if self.decoder.AcceptWaveform(pcm):self.results.append(json.loads(self.decoder.Result()))
    def finish(self):
        try:
            parts=self.results+[json.loads(self.decoder.FinalResult())]
            words=[word for part in parts for word in part.get('result',[])]
            return (' '.join(part['text'] for part in parts if part.get('text')),
                    sum(w.get('conf',0) for w in words)/len(words) if words else 0)
        finally:self.reset()
    def __call__(self,wav):
        try:
            with wave.open(io.BytesIO(wav),'rb') as stream:pcm=stream.readframes(stream.getnframes())
            self.feed(pcm);return self.finish()
        finally:self.reset()


def voice_loop(closed):
    import vosk
    path=Path(os.environ.get('VOSK_ZH_PATH','models/vosk-model-small-cn-0.22'))
    if not path.is_dir():raise RuntimeError('现有中文语音识别资源不可用')
    vosk.SetLogLevel(-1);model=vosk.Model(str(path));recognize=ChineseRecognizer(model)
    speech_http=SpeechHTTP()
    speech=Speech(closed,speech_http);voice=VisualVoice(client=VisionClient(speech_http=speech_http),speak=speech.say)
    pipeline=CommandPipeline(voice,speech,transcribe=DeviceASR(speech_http))
    capture=os.environ.get('CAPTURE_DEVICE','auto')
    # Resolve USB only while it is the selected microphone; a Bluetooth headset
    # must work even after the USB headset has been removed.
    gain=float(os.environ.get('MIC_GAIN','1'));threshold=float(os.environ.get('VAD_THRESHOLD','450'))
    if not .25<=gain<=8 or not 50<=threshold<=10000:raise ValueError('麦克风参数无效')
    local=LiveLocalDecoder(recognize,pipeline,threshold=threshold,silence_chunks=VOICE_SILENCE_CHUNKS)
    pcm_chunks=PCMChunkBuffer()
    proc=None;selector=selectors.DefaultSelector();capture_revision=None;next_retry=0.;last_audio_error=None
    def close_capture():
        nonlocal proc
        pcm_chunks.reset()
        if proc:
            try:selector.unregister(proc.stdout)
            except (KeyError,ValueError):pass
            proc.terminate()
            try:proc.wait(timeout=2)
            except subprocess.TimeoutExpired:proc.kill();proc.wait()
            proc.stdout.close();proc=None
    LOG.info('视觉语音已就绪；仅响应防空营长，不加载英语课堂或聊天')
    try:
        while not closed.is_set():
            pipeline.metrics.report();local.metrics.report()
            revision=(audio_path().stat().st_mtime_ns if audio_path().is_file() else 0)
            if revision!=capture_revision:
                close_capture();capture_revision=revision
                with pipeline.lock:local.invalidate();pipeline.invalidate()
                next_retry=0.
            if proc is None and time.monotonic()>=next_retry:
                try:
                    route=read_route()
                    base_capture=find_usb_mic() if capture=='auto' and not route.get('microphone') else capture
                    device=capture_device(base_capture)
                    proc=subprocess.Popen(capture_command(device),stdout=subprocess.PIPE,env=audio_environment())
                    selector.register(proc.stdout,selectors.EVENT_READ);last_audio_error=None
                    LOG.info('视觉麦克风流已连接 type=%s','bluetooth' if device.startswith('pulse:') else 'configured')
                except (OSError,RuntimeError) as exc:
                    if proc:close_capture()
                    if last_audio_error!=type(exc).__name__:LOG.warning('视觉麦克风不可用；在网页重连蓝牙或恢复原音频 type=%s',type(exc).__name__)
                    last_audio_error=type(exc).__name__;next_retry=time.monotonic()+2
            events=selector.select(timeout=.2) if proc else []
            if not proc:closed.wait(.2)
            chunk=os.read(proc.stdout.fileno(),3200) if events else b''
            if events and not chunk:
                close_capture()
                with pipeline.lock:local.invalidate();pipeline.invalidate()
                next_retry=time.monotonic()+2

            with pipeline.lock:
                if voice.sync_terminal():pipeline.invalidate();local.invalidate();pcm_chunks.reset()
                else:pipeline.expire_idle()
            message=voice.client.poll_message()
            if message:voice._say_reply(message)
            if not chunk:continue
            echo=speech.playing or time.monotonic()<speech.guard_until
            for frame in pcm_chunks.feed(chunk):
                local.offer(amplify(frame,gain),echo=echo)
    finally:
        # Fence local and cloud results before waiting for any process/thread.
        with pipeline.lock:
            pipeline.closed=True;pipeline.invalidate();local.invalidate()
        close_capture();local.close();pipeline.close();speech.close();voice.client.close();speech_http.close();selector.close()


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--env',type=Path,default=Path('/opt/english-class/.env'))
    args=parser.parse_args();logging.basicConfig(level=logging.INFO,format='%(asctime)s %(levelname)s %(message)s')
    logging.getLogger('httpx').setLevel(logging.WARNING)
    if args.env.is_file():load_env(args.env)
    closed=threading.Event();signal.signal(signal.SIGTERM,lambda *_:closed.set())
    try:voice_loop(closed)
    except KeyboardInterrupt:closed.set()

if __name__=='__main__':main()
