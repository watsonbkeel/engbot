"""Independent review regressions for explicit voice task replacement."""
import copy
import json

import httpx
import pytest

from tests.test_visibot_voice_handoff import client_rig,block,GOAL,OLD


def test_complete_cancel_and_new_goal_does_not_require_an_earlier_rejected_goal(monkeypatch):
    client,voice,spoken,calls,posted=client_rig()
    monkeypatch.setenv('VISIBOT_SPEECH_URL','https://speech.test')
    monkeypatch.setenv('VISIBOT_SPEECH_TOKEN','test-speech-token-long')
    original=client.transport
    def route(req):
        if req.url.path=='/speech/intent':return httpx.Response(200,json={'intent':GOAL})
        return original.handle_request(req)
    client.speech_http.transport=httpx.MockTransport(route)
    assert client.pending_goal is None
    voice.handle('取消之前任务，找桌上两部手机',None)
    assert len(posted)==1,spoken
    assert posted[0]['old_task_id']==OLD['task_id']
    assert posted[0]['expected_generation']==OLD['generation']
    client.watch.assert_called_once_with('new-target-task')


@pytest.mark.parametrize('field,value',[
    ('device_id','different-camera'),('url','http://different-owner.invalid'),('token','different-owner-token-long')])
def test_retained_goal_cannot_cross_device_or_owner_connection(field,value):
    client,voice,spoken,calls,posted=client_rig();block(client,voice)
    setattr(client,field,value)
    voice.handle('取消之前任务，执行刚才的',None)
    assert posted==[],f'pending goal replayed after {field} changed'
    client.watch.assert_not_called()


def test_whitespace_in_historical_description_preserves_complete_short_batch():
    from pi.vision_client import goal_sentences
    from pi.visibot_prompts import speech_text
    description='   找桌上的手机和润肤露   '
    sentences=goal_sentences({**OLD,'goal':{**GOAL,'description':description}})
    assert sentences and all(speech_text(text)==text for text in sentences)
    assert '找桌上的手机和润肤露' in ''.join(sentences).replace('。','').replace(' ','')


@pytest.mark.parametrize('text',[
    '取消前面的任务，并立即执行我现在的任务',
    '取消之前的任务，执行现在的任务',
    '取消上一个任务，然后马上开始本次任务',
])
def test_natural_replacement_of_retained_goal_requires_no_model_guess(text):
    client,voice,spoken,calls,posted=client_rig();block(client,voice)
    voice.handle(text,None)
    assert len(posted)==1,spoken
    assert posted[0]['new_goal']['description']==GOAL['description']
    client.watch.assert_called_once_with('new-target-task')


def test_connection_change_during_blocker_read_cannot_retain_old_snapshot():
    client,voice,spoken,calls,posted=client_rig()
    original=client.request
    def request(method,path,body=None):
        result=original(method,path,body)
        if path=='/api/status':client.device_id='different-camera'
        return result
    client.request=request
    block(client,voice)
    assert client.pending_goal is None
    assert not posted


def test_connection_change_during_handoff_cannot_monitor_another_device():
    client,voice,spoken,calls,posted=client_rig();block(client,voice)
    original=client.request
    def request(method,path,body=None):
        result=original(method,path,body)
        if path=='/api/task-handoffs':client.device_id='different-camera'
        return result
    client.request=request
    voice.handle('取消之前任务，执行刚才的',None)
    assert len(posted)==1
    client.watch.assert_not_called()
    assert not any(p.startswith('/api/task-handoffs/') for _,p,_ in calls)
