"""Owner recovery uses exact, short, verified local replies; no online TTS."""
import hashlib
import io
import json
import threading
import wave

import httpx
import pytest


RECOVERY_PROMPTS = {
    'pending_paused': '上个任务已暂停，请继续或停止。',
    'pending_queued': '任务尚未启动，请开始或停止。',
    'pending_interrupted': '上个任务已中断，请先停止。',
    'pending_confirmation': '目标待确认，请确认或停止。',
    'pending_stopping': '正在停止，请稍候。',
    'pending_running': '上个任务执行中，请先停止。',
    'controller_busy': '其他控制端正在操作。',
    'reconnecting': '连接中断，正在重连。',
    'reconnect_failed': '重连失败，请检查连接。',
}


@pytest.mark.parametrize('ident,text', RECOVERY_PROMPTS.items())
def test_recovery_prompt_is_exact_complete_and_within_sixteen_characters(ident, text):
    from pi.visibot_prompts import PROMPTS, prompt_catalog, speech_text
    assert PROMPTS[ident] == text
    assert prompt_catalog()[ident] == text
    assert len(text) <= 16
    assert speech_text(text) == text


def make_local_bundle(path):
    from pi.visibot_prompts import prompt_catalog
    path.mkdir()
    audio = io.BytesIO()
    with wave.open(audio, 'wb') as stream:
        stream.setparams((1, 2, 16000, 0, 'NONE', ''))
        stream.writeframes(b'\x01\x01' * 3200)
    data = audio.getvalue()
    rows = []
    for ident, text in prompt_catalog().items():
        (path / (ident + '.wav')).write_bytes(data)
        rows.append({'id': ident, 'text': text, 'characters': len(text),
                     'file': ident + '.wav', 'source': 'deepseek:tide', 'speed': 1.25,
                     'format': {'sample_rate': 16000, 'channels': 1,
                                'sample_width': 2, 'encoding': 'PCM'},
                     'duration_ms': 200, 'version': 'test-recovery-v1',
                     'sha256': hashlib.sha256(data).hexdigest(),
                     'transcript_confirmed': True})
    (path / 'manifest.json').write_text(json.dumps({'version': 'test-recovery-v1', 'prompts': rows}))
    return data


@pytest.mark.parametrize('ident,text', RECOVERY_PROMPTS.items())
def test_recovery_prompt_renders_exact_cached_audio_without_online_tts(tmp_path, monkeypatch, ident, text):
    from pi.visibot_prompts import PROMPTS
    from pi.visibot_speech_cache import PromptCache
    from pi.visibot_voice import Speech
    assert PROMPTS[ident] == text
    bundle = tmp_path / 'bundle'
    expected = make_local_bundle(bundle)
    cache = tmp_path / 'cache'
    PromptCache(cache).install(bundle)
    monkeypatch.setenv('VISIBOT_PROMPT_CACHE', str(cache))
    monkeypatch.setattr(httpx.Client, 'post', lambda *args, **kwargs: pytest.fail('fixed recovery reply must stay local'))
    closed = threading.Event()
    closed.set()
    assert Speech(closed).render(text) == expected


def test_recovery_cache_rejects_similar_but_inexact_sentence(tmp_path):
    from pi.visibot_prompts import PROMPTS
    from pi.visibot_speech_cache import PromptCache
    assert PROMPTS['pending_paused'] == RECOVERY_PROMPTS['pending_paused']
    bundle = tmp_path / 'bundle'
    make_local_bundle(bundle)
    manifest = json.loads((bundle / 'manifest.json').read_text())
    row = next(row for row in manifest['prompts'] if row['id'] == 'pending_paused')
    row['text'] = '上个任务已暂停，请开始或停止。'
    row['characters'] = len(row['text'])
    (bundle / 'manifest.json').write_text(json.dumps(manifest))
    with pytest.raises(RuntimeError, match='话术包校验失败'):
        PromptCache.validate_bundle(bundle)
