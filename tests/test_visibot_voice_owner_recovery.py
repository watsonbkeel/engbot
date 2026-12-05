"""Recovery may query/reconcile, but never replay a start or steal a lease."""
import copy
import json
import threading

import httpx
import pytest

from pi.vision_client import VisionClient
from pi.visibot_prompts import PROMPTS


class Inline:
    def __init__(self,target,**kwargs):self.target=target
    def start(self):self.target()


@pytest.fixture
def inline(monkeypatch):
    import pi.vision_client as module
    monkeypatch.setattr(module,'Thread',Inline)
    monkeypatch.setattr(VisionClient,'_watch_wait',lambda self,event,delay:event.is_set(),raising=False)


def created():
    return {'task_id':'voice-created-goal','state':'queued','generation':1,
            'events':[{'sequence':1,'kind':'created','data':{}}]}


def failed_start_client(monkeypatch,after='queued',cleanup_failed=False,selected=False):
    monkeypatch.setenv('VISION_WEB_TOKEN','voice-owner-recovery-test-token')
    task=created();calls=[];watches=[]
    def reply(req):
        body=json.loads(req.content) if req.content else None;path=req.url.path
        calls.append((req.method,path,body))
        if path=='/api/operator':return httpx.Response(200,json={'operator':not bool(body.get('release'))})
        if path=='/api/status':return httpx.Response(200,json={'execution_ready':True,'camera_active':True,'camera_fresh':True})
        if path=='/api/tasks':return httpx.Response(200,json={'tasks':[task] if selected else []} if req.method=='GET' else copy.deepcopy(task))
        if path.endswith('/control'):
            if body['action']=='cancel_unstarted':
                if cleanup_failed:return httpx.Response(503,json={})
                assert body['expected_generation']==1 and body['expected_revision']==1
                if task['state']=='queued':task['state']='stopped'
                else:return httpx.Response(409,json={})
                return httpx.Response(200,json=task)
            assert body['action']=='start'
            task['state']=after
            if after=='edited':task.update(state='queued',generation=2,events=task['events']+[{'sequence':2,'kind':'edited'}])
            raise httpx.ReadTimeout('start response lost')
        if path=='/api/tasks/voice-created-goal':return httpx.Response(200,json=task)
        pytest.fail(path)
    voice=VisionClient(transport=httpx.MockTransport(reply));voice.watch=lambda ident,**kw:watches.append(ident)
    return voice,task,calls,watches


def test_failed_start_cleans_only_own_untouched_created_task(monkeypatch):
    v,task,calls,_=failed_start_client(monkeypatch)
    assert v.task_text('找到润肤露')==PROMPTS['operation_error']
    assert task['state']=='stopped'
    controls=[b['action'] for _,p,b in calls if p.endswith('/control')]
    assert controls==['start','cancel_unstarted']
    assert not any(p=='/api/stop' for _,p,_ in calls)


@pytest.mark.parametrize('state',['running','completed','failed','paused','interrupted','edited'])
def test_lost_start_reply_reconciles_without_cancelling_changed_task(monkeypatch,state):
    v,task,calls,watches=failed_start_client(monkeypatch,after=state)
    v.task_text('找到润肤露')
    assert [b['action'] for _,p,b in calls if p.endswith('/control')]==['start']
    if state=='running':assert watches==['voice-created-goal']
    assert task['state']==('queued' if state=='edited' else state)


def test_selected_saved_goal_is_never_automatically_cleaned(monkeypatch):
    v,task,calls,_=failed_start_client(monkeypatch,selected=True)
    v.task_text('开始已选任务')
    assert task['state']=='queued'
    assert [b['action'] for _,p,b in calls if p.endswith('/control')]==['start']


def test_cleanup_failure_preserves_task_and_does_not_repeat_start(monkeypatch):
    v,task,calls,_=failed_start_client(monkeypatch,cleanup_failed=True)
    assert v.task_text('找到润肤露')==PROMPTS['operation_error']
    assert task['state']=='queued'
    assert [b['action'] for _,p,b in calls if p.endswith('/control')]==['start','cancel_unstarted']


def test_transient_watch_failure_recovers_terminal_and_releases(inline):
    v=VisionClient();v._lease_generation=1;v.dispatch_context.lease_generation=1
    reads=[];calls=[]
    def request(method,path,body=None):
        calls.append((method,path,body))
        if path=='/api/operator':return {'operator':False}
        if path=='/api/status':return {'operator':{'operator':True},'active_task':None,
            'operation_in_progress':False,'lights_on':False,'camera_active':False}
        reads.append(1)
        if len(reads)==1:raise httpx.ReadTimeout('temporary')
        return {'state':'completed','events':[]}
    v.request=request;v.watch('recover-task')
    assert len(reads)==2 and v.watching_task is False and v.poll_terminal()
    assert ('POST','/api/operator',{'release':True}) in calls


def test_reconnected_running_task_uses_only_conditional_renew(inline):
    v=VisionClient();seen=[];reads=[]
    def request(method,path,body=None):
        seen.append((method,path,body))
        if path=='/api/operator':return {'operator':body=={'renew':True}}
        if path.endswith('/lease'):return {'ok':True}
        reads.append(1)
        if len(reads)==1:raise httpx.ReadTimeout('temporary')
        return {'state':'running' if len(reads)==2 else 'completed','events':[],'generation':1}
    v.request=request;v.watch('recover-task')
    assert ('POST','/api/operator',{'renew':True}) in seen
    assert not any(p=='/api/operator' and b=={} for _,p,b in seen)
    assert seen.index(('POST','/api/operator',{'renew':True}))<seen.index(('POST','/api/tasks/recover-task/lease',{'expected_generation':1}))
    assert not v.watching_task


def test_watch_retry_is_bounded_and_stop_remains_available(inline):
    v=VisionClient();calls=[]
    def request(*args):calls.append(args);raise httpx.ReadTimeout('offline')
    v.request=request;v.watch('recover-task')
    assert len(calls)==4  # initial failure plus three reconnect attempts
    assert v.watching_task and not v.poll_terminal()
    messages=[]
    while (message:=v.poll_message()) is not None:messages.append(message)
    assert messages==[PROMPTS['reconnecting'],PROMPTS['reconnect_failed']]


@pytest.mark.parametrize('state,key',[('paused','pending_paused'),('queued','pending_queued'),('interrupted','pending_interrupted'),('stopping','pending_stopping'),('awaiting_confirmation','pending_confirmation')])
def test_watch_recovery_explains_unfinished_state_without_releasing(inline,state,key):
    v=VisionClient();calls=[]
    def request(method,path,body=None):
        calls.append((method,path,body));return {'state':state,'events':[]}
    v.request=request;v.watch('recover-task')
    assert v.poll_message()==PROMPTS[key]
    assert not any(method=='POST' for method,_,_ in calls)


def test_lost_operator_does_not_claim_or_renew_task(inline):
    v=VisionClient();calls=[]
    def request(method,path,body=None):
        calls.append((method,path,body))
        if path=='/api/operator':return {'operator':False,'occupied':True}
        return {'state':'running','events':[]}
    v.request=request;v.watch('recover-task')
    assert calls==[('GET','/api/tasks/recover-task',None),('POST','/api/operator',{'renew':True})]
    assert not any(path.endswith('/lease') for _,path,_ in calls)


def test_stop_during_reconnect_wait_cancels_old_monitor(inline,monkeypatch):
    v=VisionClient();calls=[]
    def request(method,path,body=None):
        calls.append((method,path,body))
        if path=='/api/stop':return {'stopping':False}
        raise httpx.ReadTimeout('offline')
    v.request=request
    def stop(event,delay):
        with v.dispatch_scope(lambda:True,2):v.task_text('停止任务')
        return event.is_set()
    monkeypatch.setattr(v,'_watch_wait',stop)
    v.watch('recover-task')
    assert sum(p=='/api/tasks/recover-task' for _,p,_ in calls)==1
    assert not v.watching_task


def test_monitor_reads_have_short_timeout(monkeypatch,inline):
    monkeypatch.setenv('VISION_WEB_TOKEN','voice-owner-recovery-test-token');timeouts=[]
    def reply(request):
        timeouts.append(request.extensions['timeout'])
        return httpx.Response(200,json={'state':'completed','events':[]})
    v=VisionClient(transport=httpx.MockTransport(reply));v.watch('recover-task')
    assert timeouts and all(t['read']<=3 for t in timeouts)


def test_stale_start_response_never_replaces_new_monitor(monkeypatch):
    v,task,calls,watches=failed_start_client(monkeypatch)
    original=v.request
    def request(method,path,body=None):
        if path.endswith('/control') and body['action']=='start':
            v.watch_epoch+=1;v.watched_id='new-task'
            raise httpx.ReadTimeout('late start')
        return original(method,path,body)
    v.request=request
    v.task_text('找到润肤露')
    assert not watches and v.watched_id=='new-task'
    assert not any(p.endswith('/control') and b['action']=='cancel_unstarted' for _,p,b in calls)


def test_expired_dispatch_guard_never_starts_recovery_watch(monkeypatch):
    v,task,calls,watches=failed_start_client(monkeypatch);valid=[True];original=v.request
    def request(method,path,body=None):
        if path.endswith('/control') and body['action']=='start':
            valid[0]=False
            raise httpx.ReadTimeout('late start')
        return original(method,path,body)
    v.request=request
    with v.dispatch_scope(lambda:valid[0],1):v.task_text('找到润肤露')
    assert not watches


def test_frozen_started_generation_cannot_adopt_new_task_round(inline):
    v=VisionClient();calls=[]
    v.dispatch_context.watch_generation=1
    def request(method,path,body=None):
        calls.append((method,path,body));return {'state':'running','generation':2,'events':[]}
    v.request=request;v.watch('same-task')
    assert not any(method=='POST' for method,_,_ in calls)


def test_stopping_monitor_waits_read_only_for_confirmed_stop(inline):
    v=VisionClient();calls=[];reads=[]
    v.watched_id='stop-task';v.watching_task=True;v._lease_generation=1
    def request(method,path,body=None):
        calls.append((method,path,body))
        if path=='/api/stop':return {'stopping':True}
        if path=='/api/operator':return {'operator':False}
        if path=='/api/status':return {'operator':{'operator':True},'active_task':None,
            'operation_in_progress':False,'lights_on':False,'camera_active':False}
        reads.append(1)
        return {'state':'stopping' if len(reads)==1 else 'stopped','events':[]}
    v.request=request;v.task_text('停止任务')
    assert len(reads)==2 and not v.watching_task
    assert ('POST','/api/operator',{'release':True}) in calls
    assert not any(p.endswith('/lease') or b=={'renew':True} for _,p,b in calls)


def test_malformed_monitor_response_cannot_reset_retry_budget(inline):
    v=VisionClient();reads=[]
    def request(*args):
        reads.append(1)
        if len(reads)>6:pytest.fail('unbounded retries')
        return {'state':'completed','events':[{'sequence':'bad','kind':'finished'}]}
    v.request=request;v.watch('malformed-task')
    assert len(reads)==4 and v.watching_task and not v.poll_terminal()


def test_new_voice_epoch_discards_old_poll_without_network_failure(inline,monkeypatch):
    v=VisionClient();calls=[];reads=[]
    def request(method,path,body=None):
        calls.append((method,path,body))
        reads.append(1)
        if len(reads)==1:
            v.voice_epoch+=1
            return {'state':'running','generation':1,'events':[]}
        return {'state':'completed','generation':1,'events':[]}
    v.request=request;v.watch('same-task')
    assert len(reads)==2 and not any(m=='POST' for m,_,_ in calls)
    assert v.poll_message() is None


def test_selected_start_lost_reply_is_observed_without_cleanup(monkeypatch):
    v,task,calls,watches=failed_start_client(monkeypatch,selected=True,after='running')
    v.task_text('开始已选任务')
    assert watches==['voice-created-goal']
    assert [b['action'] for _,p,b in calls if p.endswith('/control')]==['start']


from tests.test_visibot_voice_control import owner_api  # noqa: E402,F401


@pytest.mark.parametrize('executed',[False,True])
def test_lost_start_response_against_real_owner_routes(owner_api,monkeypatch,executed):
    from pi.visibot import TaskError
    from tests.test_visibot_voice_idle_release import real_voice
    web,app,vision=owner_api;vision.web_calibrated=True
    app.state.runtime.status=lambda:{'execution_ready':True,'not_ready_reason':None,'camera_active':True,'camera_fresh':True}
    def start(ident,**kwargs):
        if not executed:raise TaskError('provider not ready',422)
        app.state.coordinator.begin(ident)
        return app.state.coordinator.current(ident)
    app.state.runtime.start=start
    v,calls=real_voice(owner_api);original=v.request;watches=[]
    v.watch=lambda ident,**kw:watches.append(ident)
    def request(method,path,body=None):
        result=original(method,path,body)
        if path.endswith('/control') and body.get('action')=='start':raise httpx.ReadTimeout('lost response')
        return result
    v.request=request;v.task_text('找到润肤露')
    task=app.state.coordinator.history()['tasks'][0]
    assert task['state']==('running' if executed else 'stopped'), json.dumps([calls,app.state.coordinator.current(task['task_id']),v.last_error,watches],ensure_ascii=False)
    assert watches==([task['task_id']] if executed else [])
    controls=[b['action'] for _,p,b in calls if p.endswith('/control')]
    assert controls==(['start'] if executed else ['start','cancel_unstarted'])
    if not executed:assert not app.state.runtime.operator.view(v.client_id)['occupied']


@pytest.mark.parametrize('state,key',[('queued','pending_queued'),('paused','pending_paused'),('interrupted','pending_interrupted'),('stopping','pending_stopping'),('running','pending_running'),('awaiting_confirmation','pending_confirmation')])
def test_busy_reason_uses_trusted_state_only(monkeypatch,state,key):
    monkeypatch.setenv('VISION_WEB_TOKEN','owner-recovery-safe-guidance-token')
    def reply(req):
        if req.url.path=='/api/operator':return httpx.Response(200,json={'operator':False})
        assert req.method=='GET' and req.url.path=='/api/status'
        return httpx.Response(200,json={'active_task':{'state':state},'detail':'secret-do-not-speak'})
    v=VisionClient(transport=httpx.MockTransport(reply))
    assert v.task_text('找到润肤露')==PROMPTS[key]
