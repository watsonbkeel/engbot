"""Natural intent extraction uses a real server adapter, substituted only here."""
import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest

from english_class.visibot_speech import VisibotSpeechAdapter, SpeechServiceError, INTENT_SYSTEM
from pi.vision_client import VisionClient, parse_task_intent
from tests.test_visibot_public import relay  # noqa: F401
from tests.test_visibot_speech_routes_v12 import DEVICE


def model_adapter(result):
    calls=[]
    def answer(request):
        calls.append(request)
        return httpx.Response(200,json={'choices':[{'message':{'content':json.dumps(result,ensure_ascii=False)}}]})
    provider=SimpleNamespace(llm_base='https://model.test/v1',llm_key='server-test-key',llm_model='intent-test-model')
    return VisibotSpeechAdapter(provider=provider,transport=httpx.MockTransport(answer)),calls


@pytest.mark.parametrize('text',['帮我看看桌上那两部手机','把房间里的手机都找出来'])
def test_arbitrary_natural_request_is_resolved_by_server_llm(text):
    result=dict(decision='task',description='桌上的手机',target_kind='other',quantity='all',target_count=2)
    if '都' in text:result.pop('target_count')
    else:result['count_text']='两部手机'
    adapter,calls=model_adapter(result)
    resolved=asyncio.run(adapter.extract_intent(text))
    assert resolved['intent']['description']=='桌上的手机'
    assert resolved['intent'].get('target_count')==(None if '都' in text else 2)
    assert resolved['intent']['execution_mode']=='scan_then_align'
    payload=json.loads(calls[0].content)
    assert payload['model']=='intent-test-model'
    assert payload['messages'][1]['content']==text
    assert payload['messages'][0]['content']==INTENT_SYSTEM


@pytest.mark.parametrize('text',['找到手机并居中拍照','找手机拍两张照片','找手机拍两张'])
def test_unspecified_object_count_is_all_even_if_model_assumes_one(text):
    adapter,_=model_adapter(dict(decision='task',description='手机',target_kind='other',quantity='single',target_count=1))
    goal=asyncio.run(adapter.extract_intent(text))['intent']
    assert goal['quantity']=='all' and goal.get('target_count') is None


@pytest.mark.parametrize('result',[
    dict(decision='task',description='手机',target_kind='other',quantity='all'),
    dict(decision='task',description='手机',target_kind='other',quantity='all',target_count=2),
    dict(decision='task',description='手机',target_kind='other',quantity='all',target_count=3,count_text='两部手机'),
    dict(decision='task',description='手机',target_kind='other',quantity='all',target_count=2,count_text='两台手机'),
    dict(decision='task',description='手机',target_kind='other',quantity='all',target_count=3,count_text='三张照片'),
])
def test_explicit_object_count_requires_matching_original_evidence(result):
    adapter,_=model_adapter(result)
    from pi.visibot_prompts import PROMPTS
    assert asyncio.run(adapter.extract_intent('找两部手机拍三张照片'))['intent']=={'clarification':PROMPTS['intent_clarify']}


def test_valid_count_evidence_is_checked_and_stripped_from_public_intent():
    adapter,_=model_adapter(dict(decision='task',description='手机',target_kind='other',quantity='all',target_count=2,count_text='两部手机'))
    goal=asyncio.run(adapter.extract_intent('找两部手机拍三张照片'))['intent']
    assert goal['target_count']==2 and 'count_text' not in goal


@pytest.mark.parametrize('text,evidence,count',[
    ('找两三个手机','两三个手机',3),('找一两部手机','一两部手机',2),
    ('找十来个手机',None,None),('找几部手机',None,None),('找若干部手机',None,None),
    ('找大约三个手机','三个手机',3),('找三个手机左右','三个手机',3),
    ('找约三个手机','三个手机',3),('找第二个手机','二个手机',2),
])
def test_ambiguous_object_quantities_always_clarify_instead_of_count_or_all(text,evidence,count):
    from pi.visibot_prompts import PROMPTS
    result=dict(decision='task',description='手机',target_kind='other',quantity='all')
    if count is not None:result.update(target_count=count,count_text=evidence)
    adapter,_=model_adapter(result)
    assert asyncio.run(adapter.extract_intent(text))['intent']=={'clarification':PROMPTS['intent_clarify']}


@pytest.mark.parametrize('word,count',[('一',1),('两',2),('十一',11),('二十',20),('三十三',33),('六十四',64)])
def test_canonical_chinese_object_counts_are_verified(word,count):
    result=dict(decision='task',description='手机',target_kind='other',quantity='single' if count==1 else 'all',
                target_count=count,count_text=word+'部手机')
    adapter,_=model_adapter(result)
    assert asyncio.run(adapter.extract_intent('找'+word+'部手机'))['intent']['target_count']==count


def test_intent_request_disables_thinking_so_reasoning_cannot_exhaust_json_budget():
    def answer(request):
        payload=json.loads(request.content)
        if payload.get('thinking')!={'type':'disabled'}:
            return httpx.Response(200,json={'choices':[{'finish_reason':'length','message':{
                'content':'','reasoning_content':'Deciding implicit singular versus unspecified count'}}]})
        assert payload['max_tokens']>=800
        return httpx.Response(200,json={'choices':[{'finish_reason':'stop','message':{'content':json.dumps(dict(
            decision='task',description='手机',target_kind='other',quantity='all'))}}]})
    provider=SimpleNamespace(llm_base='https://model.test/v1',llm_key='test-key',llm_model='intent-test-model')
    adapter=VisibotSpeechAdapter(provider=provider,transport=httpx.MockTransport(answer))
    assert asyncio.run(adapter.extract_intent('找手机拍两张照片'))['intent']['quantity']=='all'


@pytest.mark.parametrize('text',['不要找手机','别找房间里的人'])
def test_negated_requests_never_call_a_model_or_become_search_tasks(text):
    adapter,calls=model_adapter(dict(decision='task',description='手机',target_kind='other',quantity='all'))
    result=asyncio.run(adapter.extract_intent(text))
    assert 'clarification' in result['intent'] and not calls


def test_chitchat_is_explicitly_ignored_without_a_task():
    adapter,calls=model_adapter({'decision':'ignore'})
    assert asyncio.run(adapter.extract_intent('今天天气不错'))['intent'] is None
    assert len(calls)==1


@pytest.mark.parametrize('count',[0,65,True,2.0,'2'])
def test_model_counts_must_be_strict_bounded_integers(count):
    adapter,_=model_adapter(dict(decision='task',description='手机',target_kind='other',quantity='all',target_count=count))
    with pytest.raises(SpeechServiceError):asyncio.run(adapter.extract_intent('看看两部手机'))


@pytest.mark.parametrize('result',[
    {'decision':'task','description':'手机','target_kind':'other','quantity':'all','steps':[{'angle':90}]},
    {'decision':'task','description':'手机','target_kind':'other','quantity':'single','target_count':2},
    {'decision':'task','description':'本人','target_kind':'reference','quantity':'all'},
    {'decision':'execute','action':'camera_on'},
])
def test_model_cannot_invent_control_reference_or_execution_fields(result):
    adapter,_=model_adapter(result)
    with pytest.raises(SpeechServiceError):asyncio.run(adapter.extract_intent('帮我看看手机'))


def test_taking_a_photo_is_not_mistaken_for_an_uploaded_reference():
    intent=parse_task_intent('找一个手机并拍照片')
    assert intent.get('target_kind')=='other' and 'action' not in intent


@pytest.mark.parametrize('text,action',[('打开摄像头','camera_on'),('关闭相机','camera_off'),('关闭镜头','camera_off'),
    ('停止任务','stop'),('暂停','pause'),('继续','resume'),('停止','stop'),('结束','stop')])
def test_deterministic_local_controls_do_not_need_llm(text,action):
    assert parse_task_intent(text)['action']==action


def test_new_intent_route_requires_device_token_and_cannot_forward_to_pi(relay):
    client,forwarded=relay
    class Adapter:
        calls=[]
        async def extract_intent(self,text):
            self.calls.append(text)
            return {'intent':dict(description='手机',target_kind='other',quantity='all',target_count=2,
                                  match_mode='category',framing_version=2,execution_mode='scan_then_align')}
    service=Adapter();client.app.state.visibot_speech=service
    path='/api/vision/devices/camera-a/speech/intent'
    for headers in ({},{'Authorization':'Bearer Parent_A_very_long_token'},
                    {**DEVICE,'X-Vision-Device':'camera-b'}):
        assert client.post(path,headers=headers,json={'text':'看看两部手机'}).status_code in (401,403)
    assert not service.calls
    response=client.post(path,headers=DEVICE,json={'text':'看看两部手机'})
    assert response.status_code==200 and response.json()['intent']['target_count']==2
    assert response.headers['cache-control']=='private, no-store'
    assert forwarded==[]
    assert client.post(path,headers=DEVICE,json={'text':'看看手机','base_url':'https://evil.test'}).status_code==422


def test_device_resolver_uses_device_credentials_and_vets_goal_only(monkeypatch):
    monkeypatch.setenv('VISIBOT_SPEECH_URL','https://speech.test/device')
    monkeypatch.setenv('VISIBOT_SPEECH_TOKEN','device-test-intent-token')
    calls=[]
    goal=dict(description='桌上手机',target_kind='other',quantity='all',target_count=2,
              match_mode='category',framing_version=2,execution_mode='scan_then_align')
    def answer(request):
        calls.append(request)
        return httpx.Response(200,json={'intent':goal})
    client=VisionClient(transport=httpx.MockTransport(answer))
    assert client.resolve_intent('帮我看看桌上那两部手机')==goal
    assert calls[0].url.path=='/device/speech/intent'
    assert calls[0].headers['Authorization']=='Bearer device-test-intent-token'
    assert calls[0].headers['X-Vision-Device']==client.device_id


def test_device_intent_guard_rejects_late_reply_after_stop(monkeypatch):
    monkeypatch.setenv('VISIBOT_SPEECH_URL','https://speech.test/device')
    monkeypatch.setenv('VISIBOT_SPEECH_TOKEN','device-test-intent-token')
    active=[True]
    def answer(request):active[0]=False;return httpx.Response(200,json={'intent':None})
    client=VisionClient(transport=httpx.MockTransport(answer))
    with client.dispatch_scope(lambda:active[0],1):
        with pytest.raises(RuntimeError):client.resolve_intent('看看桌上手机')


@pytest.mark.parametrize('text',['找到两部手机并居中拍照','帮我看看桌上那两部手机并拍照片','找一个手机并拍照片'])
def test_search_plus_photo_reaches_intent_instead_of_becoming_manual_capture(monkeypatch,text):
    monkeypatch.setenv('VISIBOT_SPEECH_URL','https://speech.test/device')
    monkeypatch.setenv('VISIBOT_SPEECH_TOKEN','device-test-intent-token')
    goal=dict(description='手机',target_kind='other',quantity='all',target_count=2,
              match_mode='category',framing_version=2,execution_mode='scan_then_align')
    seen=[]
    def answer(request):seen.append(request);return httpx.Response(200,json={'intent':goal})
    client=VisionClient(transport=httpx.MockTransport(answer))
    assert client.resolve_intent(text)==goal
    assert len(seen)==1


@pytest.mark.parametrize('text',['摄像头向左转二十度','向右转20度然后拍照','拍一张照片','摄像头回中'])
def test_only_complete_explicit_manual_plan_skips_model(text):
    from pi.vision import parse_vision_command
    client=VisionClient(transport=httpx.MockTransport(lambda _:pytest.fail('explicit manual must not call intent provider')))
    assert client.resolve_intent(text)=={'manual':parse_vision_command(text)}


@pytest.mark.parametrize('text',[
    '参考图是什么意思','我觉得参考图有点模糊','照片里有两部手机',
    '如果找参考图里的手机会怎么样','他说“开始参考图任务”','例如找参考图里的手机',
    '找参考图里的手机这句话是什么意思','请解释“找和照片相似的物品”',
    '找参考图里的手机怎么操作','找照片里的手机吗','找照片里的手机是他刚才说的','找参考图这个词的翻译',
])
def test_reference_mentions_quotes_and_hypotheticals_cannot_start_selected_task(monkeypatch,text):
    from pi.vision_client import parse_control_intent,non_command_context
    monkeypatch.setenv('VISIBOT_SPEECH_URL','https://speech.test/device')
    monkeypatch.setenv('VISIBOT_SPEECH_TOKEN','device-test-intent-token')
    seen=[]
    def answer(request):seen.append(request);return httpx.Response(200,json={'intent':None})
    client=VisionClient(transport=httpx.MockTransport(answer))
    assert parse_control_intent(text) is None
    assert client.resolve_intent(text) is None
    assert len(seen)==(0 if non_command_context(text) else 1)


@pytest.mark.parametrize('text',['他说“找到手机”','如果找手机会怎么样','请解释“打开摄像头”','例如找到手机','“找到手机”'])
def test_noncommands_are_ignored_before_a_model_can_violate_its_contract(text):
    adapter,calls=model_adapter(dict(decision='task',description='手机',target_kind='other',quantity='all'))
    assert asyncio.run(adapter.extract_intent(text))['intent'] is None
    assert not calls


@pytest.mark.parametrize('text,description,count,evidence',[
    ('找到“手机”','手机',None,None),
    ('帮我找刚才放桌上的两部手机','桌上的手机',2,'两部手机'),
])
def test_quoted_object_and_recent_location_are_legitimate_search_descriptions(text,description,count,evidence):
    from pi.vision_client import non_command_context
    assert not non_command_context(text)
    result=dict(decision='task',description=description,target_kind='other',quantity='all')
    if count is not None:result.update(target_count=count,count_text=evidence)
    adapter,calls=model_adapter(result)
    goal=asyncio.run(adapter.extract_intent(text))['intent']
    assert goal['description']==description and goal.get('target_count')==count
    assert len(calls)==1


@pytest.mark.parametrize('text',[
    '开始参考图任务','帮我找和照片相似的物品','找照片里的手机','根据参考图寻找目标',
    '按参考图找手机','请找参考图里的红色杯子',
])
def test_explicit_reference_search_still_uses_selected_reference_without_model(text):
    client=VisionClient(transport=httpx.MockTransport(lambda _:pytest.fail('reference command must stay deterministic')))
    assert client.resolve_intent(text)=={'action':'start_selected','reference_only':True}


@pytest.mark.parametrize('intent',[{'action':'camera_on'},{'action':'stop'},{'manual':{'actions':['move'],'angle':90}}])
def test_server_response_cannot_create_local_controls(monkeypatch,intent):
    monkeypatch.setenv('VISIBOT_SPEECH_URL','https://speech.test/device')
    monkeypatch.setenv('VISIBOT_SPEECH_TOKEN','device-test-intent-token')
    client=VisionClient(transport=httpx.MockTransport(lambda _:httpx.Response(200,json={'intent':intent})))
    with pytest.raises(ValueError):client.resolve_intent('帮我看看手机')


def intent_pipeline(monkeypatch,intent):
    import time
    from unittest.mock import Mock
    from pi.visibot_voice import VisualVoice,CommandPipeline
    monkeypatch.setenv('VISIBOT_SPEECH_URL','https://speech.test/device')
    monkeypatch.setenv('VISIBOT_SPEECH_TOKEN','device-test-intent-token')
    calls=[]
    def answer(request):
        calls.append(request)
        return httpx.Response(200,json={'intent':intent})
    client=VisionClient(transport=httpx.MockTransport(answer));client.task_text=Mock(return_value='已开始。')
    client.execute=Mock();speech=Mock(playing=False,guard_until=0,epoch=1)
    voice=VisualVoice(client=client,speak=speech.say);voice.until=time.monotonic()+120
    pipeline=CommandPipeline(voice,speech,transcribe=lambda _:{'text':'帮我看看桌上那两部手机'})
    return pipeline,client,voice,speech,calls


def test_weak_local_asr_natural_request_is_resolved_once_and_passes_count(monkeypatch):
    from tests.test_visibot_speech_v12 import wav_bytes
    goal=dict(description='桌上手机',target_kind='other',quantity='all',target_count=2,
              match_mode='category',framing_version=2,execution_mode='scan_then_align')
    pipeline,client,voice,speech,calls=intent_pipeline(monkeypatch,goal)
    try:
        assert pipeline.submit(wav_bytes(),'',0)
        pipeline.workers.shutdown(wait=True)
        assert len(calls)==1 and calls[0].url.path=='/device/speech/intent'
        client.task_text.assert_called_once_with('帮我看看桌上那两部手机',intent=goal)
        client.execute.assert_not_called()
    finally:pipeline.close()


def test_model_ignored_weak_noise_preserves_bounded_wake_opportunity(monkeypatch):
    import time
    from tests.test_visibot_speech_v12 import wav_bytes
    pipeline,client,voice,speech,calls=intent_pipeline(monkeypatch,None)
    try:
        assert pipeline.submit(wav_bytes(),'',0)
        pipeline.workers.shutdown(wait=True)
        assert len(calls)==1 and pipeline.noise_attempts==1
        assert voice.until>time.monotonic()
        client.task_text.assert_not_called();client.execute.assert_not_called();speech.say.assert_not_called()
    finally:pipeline.close()


def test_unavailable_intent_has_one_fixed_prompt_and_never_local_fallback(monkeypatch):
    import time
    from pi.visibot_prompts import PROMPTS, REFRESH_HINT
    pipeline,client,voice,speech,calls=intent_pipeline(monkeypatch,None)
    monkeypatch.delenv('VISIBOT_SPEECH_TOKEN')
    try:
        assert not voice.handle('防空营长找手机',None)
        assert voice.until==0 and not calls
        assert [call.args[0] for call in speech.say.call_args_list] == [PROMPTS['intent_unavailable'],*REFRESH_HINT]
        assert voice.refresh_until>time.monotonic()
        client.task_text.assert_not_called();client.execute.assert_not_called()
    finally:pipeline.close()


def test_stop_during_intent_response_prevents_late_task_and_speech(monkeypatch):
    import threading
    from tests.test_visibot_speech_v12 import wav_bytes
    from pi.visibot_prompts import PROMPTS
    goal=dict(description='手机',target_kind='other',quantity='all',target_count=2,
              match_mode='category',framing_version=2,execution_mode='scan_then_align')
    pipeline,client,voice,speech,calls=intent_pipeline(monkeypatch,goal)
    entered=threading.Event();release=threading.Event()
    def answer(request):
        entered.set();assert release.wait(2)
        return httpx.Response(200,json={'intent':goal})
    client.speech_http.transport=httpx.MockTransport(answer)
    try:
        assert pipeline.submit(wav_bytes(),'',0) and entered.wait(1)
        assert pipeline.submit(wav_bytes(),'停止',.99)
        pipeline.stop_workers.shutdown(wait=True)
        release.set();pipeline.workers.shutdown(wait=True)
        client.task_text.assert_called_once_with('停止任务')
        assert speech.say.call_count==1
        client.execute.assert_not_called()
    finally:release.set();pipeline.close()
