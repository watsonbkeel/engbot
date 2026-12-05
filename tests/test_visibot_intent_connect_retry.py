"""Retry only an intent connection that failed before a request was sent."""
import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest

from english_class.visibot_speech import SpeechServiceError, VisibotSpeechAdapter
from tests.test_visibot_speech_v12 import wav_bytes


TEXT = '找到一个飞机并瞄准'


def accepted():
    goal = dict(decision='task', description='飞机', target_kind='other',
                quantity='single', target_count=1, count_text='一个飞机')
    return httpx.Response(200, json={'choices': [{'message': {
        'content': json.dumps(goal, ensure_ascii=False)}}]})


def adapter_for(handler):
    provider = SimpleNamespace(llm_base='https://intent.test/v1',
                               llm_key='private-retry-test-key', llm_model='intent-test')
    return VisibotSpeechAdapter(provider=provider, transport=httpx.MockTransport(handler))


@pytest.mark.parametrize('error', [httpx.ConnectError, httpx.ConnectTimeout])
def test_one_connection_retry_recovers_the_exact_single_target(error, caplog):
    seen = []
    def handler(request):
        seen.append(request)
        if len(seen) == 1:
            raise error('private-retry-test-key and private response', request=request)
        return accepted()
    adapter = adapter_for(handler)
    goal = asyncio.run(adapter.extract_intent(TEXT))['intent']
    assert goal['description'] == '飞机' and goal['target_count'] == 1
    assert goal['quantity'] == 'single'
    assert len(seen) == 2 and seen[0].content == seen[1].content
    assert seen[0].url == seen[1].url
    assert seen[0].headers['authorization'] == seen[1].headers['authorization']
    messages = [r.getMessage() for r in caplog.records]
    assert any('connection retry' in m and 'attempt=2' in m for m in messages)
    assert all('private-retry-test-key' not in m and TEXT not in m for m in messages)


@pytest.mark.parametrize('error', [httpx.ConnectError, httpx.ConnectTimeout])
def test_repeated_connection_failure_stops_after_two_attempts(error):
    seen = []
    def handler(request):
        seen.append(request)
        raise error('offline', request=request)
    with pytest.raises(SpeechServiceError) as exc:
        asyncio.run(adapter_for(handler).extract_intent(TEXT))
    assert exc.value.code == 'IntentUnavailable'
    assert len(seen) == 2


@pytest.mark.parametrize('error', [httpx.ReadTimeout, httpx.ReadError, httpx.WriteTimeout,
                                  httpx.WriteError, httpx.PoolTimeout, httpx.RemoteProtocolError])
def test_failures_after_connect_or_while_waiting_for_pool_do_not_retry(error):
    seen = []
    def handler(request):
        seen.append(request)
        raise error('do not replay', request=request)
    with pytest.raises(SpeechServiceError):
        asyncio.run(adapter_for(handler).extract_intent(TEXT))
    assert len(seen) == 1


@pytest.mark.parametrize('status', [400, 401, 429, 500, 503, 504])
def test_http_errors_do_not_retry(status):
    seen = []
    def handler(request):
        seen.append(request)
        return httpx.Response(status)
    with pytest.raises(SpeechServiceError):
        asyncio.run(adapter_for(handler).extract_intent(TEXT))
    assert len(seen) == 1


def test_invalid_model_json_does_not_retry():
    seen = []
    def handler(request):
        seen.append(request)
        return httpx.Response(200, content=b'not json')
    with pytest.raises(SpeechServiceError):
        asyncio.run(adapter_for(handler).extract_intent(TEXT))
    assert len(seen) == 1


def test_cancellation_between_attempts_prevents_retry():
    seen = []
    async def run():
        entered = asyncio.Event()
        def handler(request):
            seen.append(request)
            entered.set()
            raise httpx.ConnectError('offline', request=request)
        task = asyncio.create_task(adapter_for(handler).extract_intent(TEXT))
        await entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    asyncio.run(run())
    assert len(seen) == 1


def test_both_attempts_share_one_total_timeout(monkeypatch):
    import english_class.visibot_speech as module
    monkeypatch.setattr(module, 'INTENT_REQUEST_TIMEOUT', .3, raising=False)
    seen = []
    async def handler(request):
        seen.append(request)
        if len(seen) == 1:
            await asyncio.sleep(.1)
            raise httpx.ConnectTimeout('offline', request=request)
        await asyncio.sleep(.2)
        return accepted()
    with pytest.raises(SpeechServiceError) as exc:
        asyncio.run(adapter_for(handler).extract_intent(TEXT))
    assert exc.value.code == 'IntentUnavailable'
    assert len(seen) == 2


@pytest.mark.parametrize('method', ['transcribe', 'synthesize'])
def test_other_speech_calls_do_not_gain_automatic_retries(method):
    seen = []
    def handler(request):
        seen.append(request)
        raise httpx.ConnectError('offline', request=request)
    adapter = adapter_for(handler)
    adapter.asr_key = 'test-asr-key'
    adapter.backend = 'deepseek'
    adapter.tts_key = 'test-tts-key'
    with pytest.raises(SpeechServiceError):
        asyncio.run(getattr(adapter, method)(wav_bytes() if method == 'transcribe' else '请指示'))
    assert len(seen) == 1
