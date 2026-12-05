"""v1.2 speech safety regressions. Audio/provider substitutes stay in tests."""
import io
import json
import threading
import wave
from unittest.mock import Mock

import httpx
import pytest


def wav_bytes(seconds=.2):
    out = io.BytesIO()
    with wave.open(out, 'wb') as stream:
        stream.setparams((1, 2, 16000, 0, 'NONE', ''))
        stream.writeframes(b'\x01\x01' * int(16000 * seconds))
    return out.getvalue()


@pytest.mark.parametrize('text', ['找红气球', '帮我找房间里的花在哪里'])
def test_new_unspecified_quantity_means_all_paired_scan(text):
    from pi.vision_client import parse_task_intent
    intent = parse_task_intent(text)
    assert intent['quantity'] == 'all'
    assert intent['execution_mode'] == 'scan_then_align'


@pytest.mark.parametrize('text', ['不要拍照，找人', '找一个或者全部人', '找那个', '找一下'])
def test_ambiguous_or_negated_commands_never_create_a_goal(text):
    from pi.vision_client import parse_task_intent
    assert parse_task_intent(text).get('clarification')


def test_cloud_missing_confidence_is_not_zero():
    from pi.visibot_voice import VisualVoice
    client = Mock(); client.poll_terminal.return_value = False
    voice = VisualVoice(client=client, speak=Mock())
    voice.until = 99999999999
    assert voice.handle('找到一个人脸', None)
    client.task_text.assert_called_once()


def test_whole_utterance_deepseek_multipart_and_nullable_confidence(monkeypatch):
    import asyncio
    from english_class.visibot_speech import VisibotSpeechAdapter
    monkeypatch.setenv('VISIBOT_ASR_API_KEY', 'server-only-test-key')
    seen = []
    def answer(request):
        seen.append(request)
        return httpx.Response(200, json={'text':'防空营长，找所有人脸', 'request_id':'asr-123', 'duration_ms':200})
    adapter = VisibotSpeechAdapter(transport=httpx.MockTransport(answer))
    result = asyncio.run(adapter.transcribe(wav_bytes()))
    assert seen[0].url.path == '/v1/tools/asr'
    assert 'multipart/form-data' in seen[0].headers['content-type']
    assert wav_bytes() in seen[0].content
    assert result == {'text':'防空营长，找所有人脸','request_id':'asr-123','duration_ms':200,'provider':'deepseek','confidence':None}


def test_playback_limit_counts_spoken_numbers_without_cutting_negation():
    from pi.visibot_prompts import speech_text, PROMPTS
    assert all(len(p) <= 16 for p in PROMPTS.values())
    for text in ['不要寻找穿红色衣服的那个高个子男人。', '已拍999999999999999个，正在返回。', '失败：' + '很长' * 30]:
        result = speech_text(text)
        assert len(result) <= 16 and not any(c.isdigit() for c in result)
        assert result != text[:16]


def test_cloud_reply_is_discarded_after_stop_and_source_switch():
    from pi.visibot_voice import CommandPipeline
    release = threading.Event(); entered = threading.Event()
    voice = Mock(until=99999999999); voice.sync_terminal.return_value = False
    speech = Mock(playing=False, guard_until=0)
    def transcribe(audio):
        entered.set(); release.wait(2)
        return {'text':'找到一个人脸','confidence':None}
    pipeline = CommandPipeline(voice, speech, transcribe=transcribe)
    pipeline.submit(wav_bytes(), '防空营长找人', .99)
    assert entered.wait(1)
    pipeline.submit(wav_bytes(), '停止任务', .99)
    pipeline.invalidate()
    release.set(); pipeline.close()
    voice.handle.assert_called_once()
    assert voice.handle.call_args.args==('停止任务', .99)
    assert voice.handle.call_args.kwargs['guard']() is False


def test_cache_missing_does_not_read_unverified_old_ack(tmp_path, monkeypatch):
    from pi.visibot_voice import Speech, ACK
    (tmp_path / 'vision_ack.wav').write_bytes(wav_bytes())
    monkeypatch.setenv('REPLY_AUDIO_DIR', str(tmp_path))
    closed = threading.Event(); closed.set()
    speech = Speech(closed)
    with pytest.raises(RuntimeError):
        speech.render(ACK)


def make_pack(path, version='test-v1', speed=1.25):
    import hashlib
    from pi.visibot_prompts import PROMPTS, FRAGMENTS
    path.mkdir(); rows=[]
    for ident,text in {**PROMPTS,**FRAGMENTS}.items():
        audio=wav_bytes();(path/(ident+'.wav')).write_bytes(audio)
        rows.append({'id':ident,'text':text,'characters':len(text),'file':ident+'.wav',
            'source':'deepseek:tide','speed':speed,'format':{'sample_rate':16000,'channels':1,'sample_width':2,'encoding':'PCM'},
            'duration_ms':200,'version':version,'sha256':hashlib.sha256(audio).hexdigest(),'transcript_confirmed':True})
    (path/'manifest.json').write_text(json.dumps({'version':version,'prompts':rows},ensure_ascii=False))
    return path


@pytest.mark.parametrize('count', [1,10,11,20,64])
def test_count_sentences_assemble_locally_without_any_tts(tmp_path,monkeypatch,count):
    from pi.visibot_voice import Speech
    from pi.visibot_speech_cache import PromptCache
    from pi.visibot_prompts import photo_count, returning_count
    root=tmp_path/'cache';PromptCache(root).install(make_pack(tmp_path/'bundle'))
    monkeypatch.setenv('VISIBOT_PROMPT_CACHE',str(root))
    monkeypatch.setattr(httpx.Client,'post',lambda *a,**k:pytest.fail('covered local number must never call cloud'))
    closed=threading.Event();closed.set();speech=Speech(closed)
    for text in (photo_count(count),returning_count(count)):
        assert len(text)<=16
        with wave.open(io.BytesIO(speech.render(text)),'rb') as stream:
            assert stream.getnframes()>=3*3200 and stream.getframerate()==16000


def test_uncovered_short_target_uses_one_complete_cloud_sentence(tmp_path,monkeypatch):
    from pi.visibot_voice import Speech
    from pi.visibot_speech_cache import PromptCache
    root=tmp_path/'cache';PromptCache(root).install(make_pack(tmp_path/'bundle'))
    monkeypatch.setenv('VISIBOT_PROMPT_CACHE',str(root));monkeypatch.setenv('VISIBOT_SPEECH_URL','https://example.test/api/vision/devices/camera')
    monkeypatch.setenv('VISIBOT_SPEECH_TOKEN','device-only-token-test')
    seen=[]
    def synth(self,url,**kwargs):
        seen.append(kwargs['json']);return httpx.Response(200,content=wav_bytes(),request=httpx.Request('POST',url))
    monkeypatch.setattr(httpx.Client,'post',synth)
    closed=threading.Event();closed.set();speech=Speech(closed)
    assert speech.render('收到，寻找红色水杯。')==wav_bytes()
    assert seen==[{'text':'收到，寻找红色水杯。'}]


def test_deepseek_legitimate_streaming_wav_is_normalized(monkeypatch):
    import asyncio
    from english_class.visibot_speech import VisibotSpeechAdapter
    monkeypatch.setenv('VISIBOT_TTS_BACKEND','deepseek');monkeypatch.setenv('VISIBOT_TTS_API_KEY','server-only-test-key')
    raw=bytearray(wav_bytes());raw[4:8]=b'\xff'*4;raw[40:44]=b'\xff'*4
    adapter=VisibotSpeechAdapter(transport=httpx.MockTransport(lambda r:httpx.Response(200,content=bytes(raw))))
    assert asyncio.run(adapter.synthesize('到，请指示！')).startswith(b'RIFF')


@pytest.mark.parametrize('text',['别转动，向左三十度','不向左转三十度','别拍照'])
def test_negated_manual_command_does_not_execute(text):
    from pi.visibot_voice import VisualVoice
    client=Mock();client.poll_terminal.return_value=False
    voice=VisualVoice(client=client,speak=Mock());voice.until=99999999999
    voice.handle(text,None)
    client.execute.assert_not_called()


def test_fragment_metadata_mismatch_rejects_install_and_preserves_current(tmp_path):
    from pi.visibot_speech_cache import PromptCache
    cache=PromptCache(tmp_path/'cache');cache.install(make_pack(tmp_path/'v1'))
    bad=make_pack(tmp_path/'v2',version='test-v2');manifest=json.loads((bad/'manifest.json').read_text())
    manifest['prompts'][-1]['speed']=1.0
    (bad/'manifest.json').write_text(json.dumps(manifest))
    with pytest.raises(RuntimeError):cache.install(bad)
    assert cache.current_version()=='test-v1'


def test_prompt_pack_atomic_activation_and_rollback(tmp_path):
    from pi.visibot_speech_cache import PromptCache
    cache=PromptCache(tmp_path/'cache')
    cache.install(make_pack(tmp_path/'v1'));cache.install(make_pack(tmp_path/'v2',version='test-v2'))
    assert cache.current_version()=='test-v2'
    cache.install(tmp_path/'v2')
    cache.rollback();assert cache.current_version()=='test-v1'


def test_failed_cloud_asr_never_replays_local_complex_command():
    from pi.visibot_voice import CommandPipeline
    voice=Mock(until=99999999999);speech=Mock(playing=False,guard_until=0)
    entered=threading.Event();reported=threading.Event()
    def fail(audio):entered.set();raise httpx.ReadTimeout('offline')
    speech.say.side_effect=lambda text:reported.set()
    pipeline=CommandPipeline(voice,speech,transcribe=fail)
    pipeline.submit(wav_bytes(),'找到一个人脸',.99)
    assert entered.wait(1) and reported.wait(1)
    pipeline.close();voice.handle.assert_not_called()
    assert speech.say.call_args.args==('识别暂不可用，请稍后重试。',)


def test_same_sentence_wake_command_preserves_full_wav():
    from pi.visibot_voice import CommandPipeline
    voice=Mock(until=0);speech=Mock(playing=False,guard_until=0)
    completed=threading.Event();seen=[]
    def transcribe(audio):seen.append(audio);return {'text':'防空营长，找所有人脸','confidence':None}
    voice.handle.side_effect=lambda *a,**k:completed.set()
    pipeline=CommandPipeline(voice,speech,transcribe=transcribe)
    wav=wav_bytes();pipeline.submit(wav,'防空营长找人',.99)
    assert completed.wait(1);pipeline.close()
    assert seen==[wav]
    assert voice.handle.call_args.args==('找所有人脸',None)


def test_speech_render_from_previous_epoch_cannot_play_after_wake(monkeypatch):
    from pi.visibot_voice import Speech,ACK
    entered=threading.Event();release=threading.Event();played=[];heard=threading.Event()
    def render(self,text):
        if text!='到，请指示！':entered.set();release.wait(2)
        return text.encode()
    monkeypatch.setattr(Speech,'render',render)
    monkeypatch.setattr(Speech,'play',lambda self,data: (played.append(data),heard.set()))
    closed=threading.Event();speech=Speech(closed)
    speech.say('旧任务进度。');assert entered.wait(1)
    speech.say(ACK);release.set();assert heard.wait(1)
    closed.set();speech.thread.join(1)
    assert played==[ACK.encode()]


@pytest.mark.parametrize('failure',['truncated','odd_stream','oversized','interrupted'])
def test_invalid_or_incomplete_tts_is_never_accepted(monkeypatch,failure):
    import asyncio
    from english_class.visibot_speech import VisibotSpeechAdapter,SpeechServiceError
    monkeypatch.setenv('VISIBOT_TTS_BACKEND','deepseek');monkeypatch.setenv('VISIBOT_TTS_API_KEY','server-only-test-key')
    class Broken(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield wav_bytes()[:100]
            raise httpx.RemoteProtocolError('incomplete response')
    def answer(request):
        if failure=='interrupted':return httpx.Response(200,stream=Broken())
        if failure=='oversized':return httpx.Response(200,content=b'x'*10_000_001)
        raw=bytearray(wav_bytes())
        if failure=='odd_stream':raw[4:8]=b'\xff'*4;raw[40:44]=b'\xff'*4
        return httpx.Response(200,content=bytes(raw[:-1]))
    adapter=VisibotSpeechAdapter(transport=httpx.MockTransport(answer))
    with pytest.raises(SpeechServiceError):asyncio.run(adapter.synthesize('到，请指示！'))


def test_existing_voice_speed_is_independent_of_grade(monkeypatch):
    import asyncio
    from unittest.mock import AsyncMock
    from english_class.visibot_speech import VisibotSpeechAdapter
    monkeypatch.setenv('VISIBOT_TTS_BACKEND','existing');monkeypatch.setenv('VISIBOT_TTS_SPEED','1.25')
    provider=Mock();provider._synthesize_segment=AsyncMock(return_value=b'real-boundary-test')
    provider._decode_audio.return_value=b'\x01\x01'*3200
    adapter=VisibotSpeechAdapter(provider=provider)
    asyncio.run(adapter.synthesize('到，请指示！'))
    provider._synthesize_segment.assert_awaited_once_with({'text':'到，请指示！','language':'zh'},25)
    provider.speak.assert_not_called()


def test_utterance_recorded_during_playback_cannot_run_after_player_ends():
    from pi.visibot_voice import CommandPipeline
    voice=Mock(until=99999999999);speech=Mock(playing=False,guard_until=0)
    transcribe=Mock()
    pipeline=CommandPipeline(voice,speech,transcribe=transcribe)
    assert pipeline.submit(wav_bytes(),'收到开始查找',.99,echo=True) is False
    pipeline.close();transcribe.assert_not_called();voice.handle.assert_not_called()


def test_owner_dispatch_guard_rechecks_after_slow_status_before_create(monkeypatch):
    from pi.vision_client import VisionClient
    monkeypatch.setenv('VISION_WEB_TOKEN','test-only-device-token')
    current=[True];seen=[]
    def answer(request):
        seen.append(request.url.path)
        if request.url.path=='/api/operator':return httpx.Response(200,json={'operator':True})
        if request.url.path=='/api/tasks':return httpx.Response(200,json={'tasks':[]})
        current[0]=False
        return httpx.Response(200,json={'execution_ready':True,'camera_active':True,'camera_fresh':True})
    client=VisionClient(transport=httpx.MockTransport(answer))
    with client.dispatch_scope(lambda:current[0],3):
        client.task_text('找一个人脸')
    assert seen==['/api/operator','/api/tasks','/api/status']


def test_watcher_announces_saved_photo_count_only_after_light_off(monkeypatch):
    import pi.vision_client as module
    class Inline:
        def __init__(self,target,**kwargs):self.target=target
        def start(self):self.target()
    monkeypatch.setattr(module,'Thread',Inline)
    reads=[0];client=module.VisionClient()
    monkeypatch.setattr(client,'_watch_wait',lambda event,delay:setattr(client,'watch_epoch',client.watch_epoch+1) or True)
    def request(method,path,body=None):
        if path=='/api/operator':return {'operator':True}
        if path.endswith('/lease'):return {'ok':True}
        reads[0]+=1
        return {'state':'running' if reads[0]==1 else 'paused','photos':[{'target_id':'a','data':{'verified':True}}],
                'events':[{'sequence':1,'kind':'photo_verified','data':{'target_id':'a'}},
                {'sequence':2,'kind':'paired_signal_settled','data':{'target_id':'a','state':'done','off_confirmed':True}},
                {'sequence':3,'kind':'returning_origin','data':{}}]}
    client.request=request;client.watch('task-a')
    assert client.poll_message()=='已拍好第一个，继续搜索。'
    assert client.poll_message()=='共拍一个，正在返回原位。'
    assert client.poll_message() is None
