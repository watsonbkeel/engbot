"""Explicit replacement retains validated data goals and never replays writes."""
import copy
import json
import threading
import time
from datetime import datetime
from unittest.mock import Mock
from zoneinfo import ZoneInfo

import httpx
import pytest

from pi.visibot_prompts import PROMPTS,speech_text
from pi.visibot_voice import VisualVoice, VOICE_SESSION_SECONDS
from pi.vision_client import VisionClient

GOAL={'description':'桌上两部手机','target_kind':'other','quantity':'all','target_count':2,
      'match_mode':'category','framing_version':2,'execution_mode':'scan_then_align'}
OLD={'task_id':'old-target-task','state':'paused','generation':4,'goal':{**GOAL,'description':'房间里的润肤露','target_count':3},
     'created_at':1,'updated_at':2,'started_at':datetime(2026,11,23,13,20,tzinfo=ZoneInfo('Asia/Shanghai')).timestamp()}


def client_rig(*,post_lost=False,unknown=False,phase='started'):
    calls=[];posted=[]
    def route(req):
        body=json.loads(req.content) if req.content else None;calls.append((req.method,req.url.path,body))
        if req.url.path=='/api/status':return httpx.Response(200,json={'active_task':copy.deepcopy(OLD),'operator':{'occupied':True,'operator':False}})
        if req.url.path=='/api/operator':
            return httpx.Response(200,json={'operator':True,'occupied':True}) if body.get('renew') else httpx.Response(409,json={})
        if req.url.path=='/api/task-handoffs' and req.method=='POST':
            posted.append(body)
            if post_lost:raise httpx.ReadTimeout('test-only response loss')
            return httpx.Response(202,json={'request_id':body['request_id'],'phase':'waiting','new_task_id':None,'new_generation':None})
        if req.url.path.startswith('/api/task-handoffs/'):
            if unknown:return httpx.Response(404,json={})
            return httpx.Response(200,json={'request_id':req.url.path.rsplit('/',1)[1],'phase':phase,'new_task_id':'new-target-task','new_generation':1,'error_code':None})
        if req.url.path=='/api/stop':return httpx.Response(200,json={'stopping':False})
        raise AssertionError('unexpected IO '+str((req.method,req.url.path,body)))
    client=VisionClient(transport=httpx.MockTransport(route));client.token='test-owner-token-long';client.poll_terminal=lambda:False
    client.watch=Mock();client.handoff_poll_seconds=.001;client.handoff_wait_seconds=.025
    spoken=[];voice=VisualVoice(client=client,speak=spoken.append);voice.until=time.monotonic()+120
    return client,voice,spoken,calls,posted


def block(client,voice):
    original=client.resolve_intent
    client.resolve_intent=Mock(side_effect=lambda text:copy.deepcopy(GOAL) if text=='找到桌上两部手机' else original(text))
    assert voice.handle('找到桌上两部手机',None)


def test_blocked_new_goal_speaks_complete_trusted_old_goal_and_start_time():
    client,voice,spoken,calls,posted=client_rig();block(client,voice)
    assert '房间里的润肤露' in ''.join(spoken)
    assert '十三点二十分' in ''.join(spoken)
    assert '三' in ''.join(spoken)
    assert all(len(text)<=16 and speech_text(text)==text for text in spoken)
    assert client.pending_goal['goal']==GOAL and client.pending_goal['old_task']['generation']==4
    assert voice.until>time.monotonic()+VOICE_SESSION_SECONDS-5
    assert not posted and not any(p=='/api/stop' for _,p,_ in calls)


def test_explicit_cancel_uses_saved_snapshot_once_and_watches_receipt_goal():
    client,voice,spoken,calls,posted=client_rig();block(client,voice)
    assert voice.handle('取消之前任务，执行刚才的',None)
    assert len(posted)==1
    assert posted[0]['old_task_id']==OLD['task_id'] and posted[0]['expected_generation']==4
    assert {k:v for k,v in posted[0]['new_goal'].items() if k!='request_id'}==GOAL
    client.watch.assert_called_once_with('new-target-task')
    assert client.pending_goal is None
    assert not any(p=='/api/stop' for _,p,_ in calls)
    assert all(b=={'renew':True} for m,p,b in calls if p=='/api/operator' and len(posted) and b and b.get('renew'))


@pytest.mark.parametrize('lost,unknown',[(True,False),(True,True),(False,True)])
def test_uncertain_handoff_only_queries_same_receipt_never_reposts(lost,unknown):
    client,voice,spoken,calls,posted=client_rig(post_lost=lost,unknown=unknown);block(client,voice)
    voice.handle('取消前面的任务，执行这次目标',None)
    assert len(posted)==1
    receipt=posted[0]['request_id']
    assert any(m=='GET' and p=='/api/task-handoffs/'+receipt for m,p,b in calls)
    if unknown:
        assert client.pending_goal is not None and client.pending_goal['handoff_request_id']==receipt
        voice.handle('取消之前任务，执行刚才的',None)
        assert len(posted)==1
        client.watch.assert_not_called()
    else:client.watch.assert_called_once_with('new-target-task')


@pytest.mark.parametrize('text',['不要取消之前任务','如果取消之前任务会怎样','解释取消之前任务','取消之前任务是什么意思','取消'])
def test_negated_quoted_and_unclear_cancel_never_stops_or_handoffs(text):
    client,voice,spoken,calls,posted=client_rig();block(client,voice)
    voice.handle(text,None)
    assert not posted and not any(p=='/api/stop' for _,p,_ in calls)


def test_plain_stop_clears_pending_and_never_starts_it():
    client,voice,spoken,calls,posted=client_rig();block(client,voice)
    voice.handle('停止任务',.99)
    assert client.pending_goal is None and not posted
    assert any(p=='/api/stop' for _,p,_ in calls)


def test_combined_cancel_resolves_only_new_goal_remainder_and_cannot_stop_on_failure(monkeypatch):
    client,voice,spoken,calls,posted=client_rig();block(client,voice)
    monkeypatch.setenv('VISIBOT_SPEECH_URL','https://speech.test');monkeypatch.setenv('VISIBOT_SPEECH_TOKEN','test-speech-token-long')
    del client.resolve_intent
    originals=client.transport
    sent=[]
    def route(req):
        if req.url.path=='/speech/intent':
            sent.append(json.loads(req.content)['text']);return httpx.Response(503,json={})
        return originals.handle_request(req)
    client.speech_http.transport=httpx.MockTransport(route)
    voice.handle('取消之前任务，找一部手机',None)
    assert sent==['找一部手机'] and not posted and not any(p=='/api/stop' for _,p,_ in calls)
    assert client.pending_goal['goal']==GOAL


def test_pending_expiry_does_not_cancel_old_task():
    client,voice,spoken,calls,posted=client_rig();block(client,voice)
    client.pending_goal['expires_at']=time.monotonic()-1
    voice.handle('取消之前任务，执行刚才的',None)
    assert not posted and client.pending_goal is None


def test_stale_guard_cannot_commit_pending_or_handoff():
    client,voice,spoken,calls,posted=client_rig();valid=[True]
    original=client.request
    def request(method,path,body=None):
        result=original(method,path,body)
        if path=='/api/status':valid[0]=False
        return result
    client.request=request
    with client.dispatch_scope(lambda:valid[0],8):client.task_text('找手机',intent=GOAL)
    assert client.pending_goal is None and not posted


@pytest.mark.parametrize('key',['old_goal','pending_saved','replace_hint','pending_expired','pending_missing','old_not_started','old_time_unknown','handoff_blocked','handoff_unknown','handoff_changed','pending_discarded'])
def test_new_prompts_are_exact_short_local_catalog(key):
    from pi.visibot_prompts import prompt_catalog
    assert key in PROMPTS and len(PROMPTS[key])<=16 and speech_text(PROMPTS[key])==PROMPTS[key]
    assert prompt_catalog()[key]==PROMPTS[key]


def test_waiting_receipt_renews_tenure_without_claim_and_speaks_stop_before_start():
    client,voice,spoken,calls,posted=client_rig();block(client,voice)
    spoken.clear();voice.handle('取消之前任务，执行刚才的',None)
    assert spoken[0]==PROMPTS['stopping'] and spoken[-1]==PROMPTS['accepted_all']
    handoff_index=next(i for i,c in enumerate(calls) if c[1]=='/api/task-handoffs')
    claims=[b for m,p,b in calls[handoff_index:] if p=='/api/operator']
    assert claims[0]=={'renew':True} and all(b in ({'renew':True},{'release':True}) for b in claims)


def test_blocked_receipt_keeps_goal_but_does_not_repeat_cancellation():
    client,voice,spoken,calls,posted=client_rig(phase='blocked');block(client,voice)
    voice.handle('取消之前任务，执行刚才的',None)
    assert client.pending_goal['blocked'] is True
    voice.handle('取消之前任务，执行刚才的',None)
    assert len(posted)==1 and client.pending_goal is not None
    client.watch.assert_not_called()


def test_epoch_change_after_handoff_post_cannot_start_watcher_or_clear_new_goal():
    client,voice,spoken,calls,posted=client_rig();block(client,voice)
    valid=[True];original=client.request
    def request(method,path,body=None):
        result=original(method,path,body)
        if path=='/api/task-handoffs':valid[0]=False
        return result
    client.request=request
    before=copy.deepcopy(client.pending_goal['goal']);spoken.clear()
    voice.handle('取消之前任务，执行刚才的',None,guard=lambda:valid[0],epoch=8)
    assert client.pending_goal['goal']==before and len(posted)==1
    client.watch.assert_not_called()
    assert spoken==[PROMPTS['stopping']]


def test_long_goal_batch_retains_all_words_without_queue_overflow():
    from pi.visibot_voice import Speech
    from pi.vision_client import goal_sentences
    task={**OLD,'goal':{**GOAL,'description':'桌上的润肤露不要碰旁边的瓶子'*55}}
    sentences=goal_sentences(task)
    assert len(sentences)>24 and all(len(text)<=16 for text in sentences)
    assert ''.join(sentences).replace('。','').count('桌上的润肤露不要碰旁边的瓶子')==55
    closed=threading.Event();closed.set();speaker=Speech(closed);speaker.say_batch(sentences)
    epoch,message=speaker.messages.get_nowait()
    assert message==sentences and speaker.messages.empty()


@pytest.mark.parametrize('state,started,key',[('queued',None,'old_not_started'),('paused',None,'old_time_unknown')])
def test_old_task_missing_start_time_is_not_replaced_with_creation_time(state,started,key):
    from pi.vision_client import goal_sentences
    sentences=goal_sentences({**OLD,'state':state,'started_at':started})
    assert PROMPTS[key] in sentences
    assert not any('十三点' in text for text in sentences)


def test_handoff_cancellation_is_not_inferred_from_server_action_output(monkeypatch):
    monkeypatch.setenv('VISIBOT_SPEECH_URL','https://speech.test');monkeypatch.setenv('VISIBOT_SPEECH_TOKEN','test-speech-token-long')
    client=VisionClient(transport=httpx.MockTransport(lambda req:httpx.Response(200,json={'intent':{'action':'replace_pending'}})))
    with pytest.raises(ValueError):client.resolve_intent('找手机')


def test_replacement_remainder_is_the_only_model_input_and_keeps_explicit_count(monkeypatch):
    client,voice,spoken,calls,posted=client_rig();block(client,voice)
    monkeypatch.setenv('VISIBOT_SPEECH_URL','https://speech.test');monkeypatch.setenv('VISIBOT_SPEECH_TOKEN','test-speech-token-long')
    del client.resolve_intent;original=client.transport;sent=[]
    changed={**GOAL,'description':'手机','quantity':'single','target_count':1}
    def route(req):
        if req.url.path=='/speech/intent':
            sent.append(json.loads(req.content)['text']);return httpx.Response(200,json={'intent':changed})
        return original.handle_request(req)
    client.speech_http.transport=httpx.MockTransport(route)
    voice.handle('取消之前任务，找一部手机',None)
    assert sent==['找一部手机'] and len(posted)==1
    assert posted[0]['new_goal']['target_count']==1 and posted[0]['new_goal']['description']=='手机'


def test_long_description_and_time_short_segments_never_drop_negations_or_quantity():
    from pi.vision_client import goal_sentences
    description='桌上那个贴着白色标签的透明瓶子不要找旁边红色瓶子'
    chunks=goal_sentences({**OLD,'goal':{**GOAL,'description':description,'target_count':64}})
    assert description in ''.join(chunks).replace('。','')
    assert '六十四' in ''.join(chunks) and all(len(text)<=16 for text in chunks)


def test_stop_invalidates_pending_while_late_handoff_receipt_waits():
    client,voice,spoken,calls,posted=client_rig();block(client,voice)
    entered=threading.Event();release=threading.Event();original=client.request
    def request(method,path,body=None):
        result=original(method,path,body)
        if path.startswith('/api/task-handoffs/'):
            entered.set();assert release.wait(2)
        return result
    client.request=request
    worker=threading.Thread(target=voice.handle,args=('取消之前任务，执行刚才的',None))
    try:
        worker.start();assert entered.wait(1)
        assert voice.handle('停止任务',.99)
        release.set();worker.join(2)
        assert not worker.is_alive() and client.pending_goal is None
        client.watch.assert_not_called();assert len(posted)==1
    finally:release.set();worker.join(2)


def test_waiting_handoff_does_not_hold_session_lock_across_network():
    client,voice,spoken,calls,posted=client_rig();block(client,voice)
    entered=threading.Event();release=threading.Event();original=client.request
    def request(method,path,body=None):
        result=original(method,path,body)
        if path.startswith('/api/task-handoffs/'):
            entered.set();assert release.wait(2)
        return result
    client.request=request
    worker=threading.Thread(target=voice.handle,args=('取消之前任务，执行刚才的',None))
    try:
        worker.start();assert entered.wait(1)
        assert voice.session_lock.acquire(timeout=.2)
        voice.session_lock.release()
    finally:release.set();worker.join(2)


def test_new_fixed_handoff_prompts_render_from_verified_local_cache(tmp_path,monkeypatch):
    from tests.test_visibot_owner_recovery_prompts import make_local_bundle
    from pi.visibot_speech_cache import PromptCache
    from pi.visibot_voice import Speech
    expected=make_local_bundle(tmp_path/'bundle');PromptCache(tmp_path/'cache').install(tmp_path/'bundle')
    monkeypatch.setenv('VISIBOT_PROMPT_CACHE',str(tmp_path/'cache'))
    monkeypatch.setattr(httpx.Client,'post',lambda *a,**k:pytest.fail('fixed handoff prompt used online TTS'))
    closed=threading.Event();closed.set();speaker=Speech(closed)
    for key in ('old_goal','pending_saved','replace_hint','pending_missing','handoff_unknown','handoff_blocked'):
        assert speaker.render(PROMPTS[key])==expected


def test_explicit_cancel_with_complete_new_goal_can_capture_current_old_snapshot(monkeypatch):
    client,voice,spoken,calls,posted=client_rig()
    monkeypatch.setenv('VISIBOT_SPEECH_URL','https://speech.test');monkeypatch.setenv('VISIBOT_SPEECH_TOKEN','test-speech-token-long')
    original=client.transport
    def route(req):
        if req.url.path=='/speech/intent':return httpx.Response(200,json={'intent':GOAL})
        return original.handle_request(req)
    client.speech_http.transport=httpx.MockTransport(route)
    voice.handle('取消之前任务，找两部手机',None)
    assert len(posted)==1 and posted[0]['expected_generation']==OLD['generation']
    assert posted[0]['new_goal']['target_count']==2


def test_recent_dynamic_target_echo_is_ignored_before_cloud_upload():
    from pi.visibot_voice import Speech,CommandPipeline
    closed=threading.Event();closed.set();speech=Speech(closed)
    client=VisionClient();client.poll_terminal=lambda:False
    voice=VisualVoice(client=client,speak=speech.say);voice.until=time.monotonic()+120
    speech.recent_sentences.append((time.monotonic(),'寻找桌上润肤露'))
    cloud=Mock();pipeline=CommandPipeline(voice,speech,transcribe=cloud)
    try:
        assert pipeline.submit(b'echo','寻找桌上润肤露',.99) is False
        cloud.assert_not_called()
    finally:pipeline.close()
