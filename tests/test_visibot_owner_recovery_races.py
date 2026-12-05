"""Real thread interleavings; HTTP/clock substitutes stay inside this test file.

VISIBOT_RACE_CLIENT_FILE can select the saved deployed source for RED evidence
without changing that source or replacing any production method with old code.
"""
import importlib.util
import inspect
import os
from pathlib import Path
import sys
import threading
import time
from types import SimpleNamespace

import httpx
import pytest

from pi.visibot_prompts import PROMPTS, photo_count


@pytest.fixture
def race_client(monkeypatch):
    source=Path(os.environ.get('VISIBOT_RACE_CLIENT_FILE',Path(__file__).resolve().parents[1]/'pi/vision_client.py'))
    spec=importlib.util.spec_from_file_location('pi._owner_recovery_race_source',source)
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    workers=[];errors=[];clients=[]
    class Worker(threading.Thread):
        def run(self):
            try:super().run()
            except BaseException as exc:errors.append(exc)
    def start_worker(*args,**kwargs):
        worker=Worker(*args,**kwargs);workers.append(worker);return worker
    monkeypatch.setattr(module,'Thread',start_worker)
    module.time=SimpleNamespace(monotonic=time.monotonic,time=time.time,sleep=lambda _:None)
    def make():
        client=module.VisionClient();clients.append(client);return client
    yield module,make,workers
    for client in clients:
        if hasattr(client,'_cancel_monitor'):client._cancel_monitor()
        else:client.watch_epoch+=1
    for worker in workers:worker.join(2)
    assert not any(worker.is_alive() for worker in workers),'monitor thread did not stop'
    assert not errors,errors


def join_workers(workers):
    for worker in list(workers):worker.join(2)
    assert not any(worker.is_alive() for worker in workers)


def drain(client):
    messages=[]
    while (message:=client.poll_message()) is not None:messages.append(message)
    return messages


def test_watch_initialization_serializes_epoch_capture_and_new_watch(race_client):
    module,make,workers=race_client;client=make()
    entered=threading.Event();release=threading.Event();new_done=threading.Event()
    source,start=inspect.getsourcelines(module.VisionClient.watch)
    capture_line=start+next(i for i,line in enumerate(source) if line.strip()=='epoch=self.watch_epoch')
    client.request=lambda *args:{'state':'completed','generation':1,'events':[]}
    def tracer(frame,event,arg):
        if frame.f_code is module.VisionClient.watch.__code__ and event=='line' and frame.f_lineno==capture_line:
            entered.set();assert release.wait(2)
        return tracer
    def older():
        sys.settrace(tracer)
        try:client.watch('old-task')
        finally:sys.settrace(None)
    def newer():
        try:client.watch('new-task')
        finally:new_done.set()
    old=threading.Thread(target=older);new=threading.Thread(target=newer)
    old.start();assert entered.wait(1)
    try:
        new.start()
        # The newer initializer must wait for the old initializer's short lock;
        # it must not let the old caller capture its newer epoch afterward.
        assert not new_done.wait(.2)
    finally:release.set();old.join(2);new.join(2)
    assert not old.is_alive() and not new.is_alive()
    join_workers(workers)
    assert client.watched_id=='new-task'


def test_old_poll_returning_after_new_watch_cannot_publish_or_change_flags(race_client):
    module,make,workers=race_client;client=make()
    old_entered=threading.Event();old_release=threading.Event()
    new_entered=threading.Event();new_release=threading.Event();calls=[]
    def request(method,path,body=None):
        calls.append((method,path,body))
        if path.endswith('/old-task'):
            old_entered.set();assert old_release.wait(2)
            return {'state':'completed','generation':1,'events':[{'sequence':1,'kind':'failed','data':{}}]}
        if path.endswith('/new-task'):
            new_entered.set();assert new_release.wait(2)
            return {'state':'completed','generation':1,'events':[]}
        return {'operator':True,'ok':True}
    client.request=request
    client.watch('old-task');assert old_entered.wait(1)
    try:
        client.watch('new-task');assert new_entered.wait(1)
        current_epoch=client.watch_epoch
        old_release.set();workers[0].join(1)
        assert not workers[0].is_alive()
        assert client.watch_epoch==current_epoch and client.watching_task
        assert not client.poll_terminal() and drain(client)==[]
        assert not any(method=='POST' for method,_,_ in calls)
    finally:old_release.set();new_release.set()
    join_workers(workers)


@pytest.mark.parametrize('lost_reply',[False,True])
def test_late_start_result_cannot_replace_a_new_watch(race_client,lost_reply):
    module,make,workers=race_client;client=make();calls=[]
    started=threading.Event();release_start=threading.Event();valid=threading.Event();valid.set()
    new_entered=threading.Event();release_new=threading.Event();result=[];old_reads=[]
    task={'task_id':'old-task','state':'queued','generation':1,
          'events':[{'sequence':1,'kind':'created','data':{}}]}
    def request(method,path,body=None):
        context=getattr(client.dispatch_context,'value',None)
        if context and context[0] is not None and not context[0]():raise module.VisionControlError('expired test epoch')
        calls.append((method,path,body))
        if path=='/api/operator':return {'operator':not bool(body.get('release'))}
        if path=='/api/status':return {'execution_ready':True,'camera_active':True,'camera_fresh':True}
        if path=='/api/tasks':return {'tasks':[]} if method=='GET' else dict(task)
        if path=='/api/tasks/old-task/control':
            started.set();assert release_start.wait(2)
            if lost_reply:raise httpx.ReadTimeout('old start reply lost')
            return {'task_id':'old-task','state':'running','generation':1}
        if path=='/api/tasks/old-task':
            old_reads.append(1)
            return {**task,'state':'running' if len(old_reads)==1 else 'completed'}
        if path=='/api/tasks/old-task/lease':return {'ok':True}
        if path=='/api/tasks/new-task':
            new_entered.set();assert release_new.wait(2)
            return {'state':'completed','generation':1,'events':[]}
        pytest.fail(path)
    client.request=request
    def old_command():
        with client.dispatch_scope(valid.is_set,1):result.append(client.task_text('找到手机'))
    old=threading.Thread(target=old_command);old.start();assert started.wait(1)
    try:
        valid.clear();client.watch('new-task');assert new_entered.wait(1)
        epoch=client.watch_epoch
        release_start.set();old.join(1)
        assert not old.is_alive() and result
        assert client.watch_epoch==epoch
        assert getattr(client,'watched_id','new-task')=='new-task'
        assert not any(path=='/api/tasks/old-task' for _,path,_ in calls)
        assert sum(path=='/api/tasks/old-task/control' for _,path,_ in calls)==1
    finally:valid.clear();release_start.set();release_new.set();old.join(2)
    join_workers(workers)


def test_stop_interrupts_real_backoff_without_another_poll_or_lease(race_client):
    module,make,workers=race_client;client=make();calls=[];waiting=threading.Event()
    def request(method,path,body=None):
        calls.append((method,path,body))
        if path=='/api/stop':return {'stopping':False}
        raise httpx.ReadTimeout('test-only disconnected poll')
    def wait(event,delay):waiting.set();return event.wait(2)
    client.request=request;client._watch_wait=wait
    client.watch('old-task')
    assert waiting.wait(.5),'watcher failed to enter its bounded reconnect backoff'
    client.task_text('停止任务');join_workers(workers)
    assert sum(method=='GET' for method,_,_ in calls)==1
    assert sum(path=='/api/stop' for _,path,_ in calls)==1
    assert not any(path.endswith('/lease') or body=={'renew':True} for _,path,body in calls)
    assert not client.watching_task and PROMPTS['reconnect_failed'] not in drain(client)


def test_rejected_new_goal_does_not_stop_existing_own_task_renewal(race_client):
    module,make,workers=race_client;client=make();calls=[]
    waiting=threading.Event();resume=threading.Event();normal_waits=[]
    task={'task_id':'active-task','state':'running','generation':1,'events':[]}
    def request(method,path,body=None):
        calls.append((method,path,body))
        if path=='/api/operator':
            if body=={'release':True}:raise module.VisionControlError(PROMPTS['control_busy'])
            return {'operator':True}
        if path=='/api/tasks':return {'tasks':[task]}
        if path.endswith('/lease'):return {'ok':True}
        return task
    def wait(event,delay):
        normal_waits.append(1)
        if len(normal_waits)==1:waiting.set();assert resume.wait(2);return event.is_set()
        return True
    client.request=request;client._watch_wait=wait
    client.watch('active-task');assert waiting.wait(1)
    try:
        client.task_text('找到手机')
        resume.set();join_workers(workers)
    finally:resume.set()
    assert sum(path=='/api/tasks/active-task/lease' for _,path,_ in calls)==2
    assert PROMPTS['connection_lost'] not in drain(client)


def test_old_stop_completion_cannot_clear_a_new_watch_state(race_client):
    module,make,workers=race_client;client=make()
    entered=threading.Event();release=threading.Event();new_entered=threading.Event();new_release=threading.Event()
    source,start=inspect.getsourcelines(module.VisionClient.task_text)
    target=start+next(i for i,line in enumerate(source) if 'self.watching_task=False' in line)
    def request(method,path,body=None):
        if path=='/api/stop':return {'stopping':False}
        if path=='/api/tasks/new-task':
            new_entered.set();assert new_release.wait(2)
            return {'state':'completed','generation':1,'events':[]}
        return {'operator':False}
    def tracer(frame,event,arg):
        if frame.f_code is module.VisionClient.task_text.__code__ and event=='line' and frame.f_lineno==target:
            entered.set();assert release.wait(2)
        return tracer
    def old_stop():
        sys.settrace(tracer)
        try:client.task_text('停止任务')
        finally:sys.settrace(None)
    client.request=request;old=threading.Thread(target=old_stop);old.start();assert entered.wait(1)
    new=threading.Thread(target=lambda:client.watch('new-task'))
    try:
        new.start()
        # A fixed implementation can keep the initializer blocked behind the
        # stop commit's short lock; let the commit finish in either ordering.
        new_entered.wait(.1)
        release.set();old.join(1);new.join(1)
        assert new_entered.wait(1) and not old.is_alive() and not new.is_alive()
        epoch=client.watch_epoch
        assert client.watch_epoch==epoch and client.watching_task
        assert not client.poll_terminal()
    finally:release.set();new_release.set();old.join(2);new.join(2)
    join_workers(workers)


def test_reconnect_preserves_event_cursor_and_announces_each_photo_once(race_client):
    module,make,workers=race_client;client=make();reads=[];observed=[];calls=[]
    events=[{'sequence':1,'kind':'photo_verified','data':{'target_id':'T001'}},
            {'sequence':2,'kind':'paired_signal_settled','data':{'target_id':'T001','state':'done','off_confirmed':True}}]
    def request(method,path,body=None):
        calls.append((method,path,body))
        if method=='POST':return {'operator':True,'ok':True}
        if path=='/api/status':return {'operator':{'operator':True},'active_task':None,
            'operation_in_progress':False,'lights_on':False,'camera_active':False}
        reads.append(1)
        if len(reads)==2:raise httpx.ReadTimeout('one transient gap')
        if len(reads)>5:pytest.fail('monitor did not finish')
        return {'state':'completed' if len(reads)==4 else 'running','generation':1,'events':events}
    def wait(event,delay):observed.extend(drain(client));return event.is_set()
    client.request=request;client._watch_wait=wait;module.time.sleep=lambda delay:wait(threading.Event(),delay)
    client.watch('same-task');join_workers(workers);observed.extend(drain(client))
    assert len(reads)==4
    assert observed.count(photo_count(1))==1
    assert observed.count(PROMPTS['reconnecting'])==1
    assert not any(path=='/api/operator' and body=={} for _,path,body in calls)


def test_stop_monitor_reads_stopping_until_confirmed_stopped_without_renew(race_client):
    module,make,workers=race_client;client=make();calls=[];reads=[]
    client.watched_id='stop-task';client.watching_task=True
    client._lease_generation=1;client.dispatch_context.lease_generation=1
    def request(method,path,body=None):
        calls.append((method,path,body))
        if path=='/api/stop':return {'stopping':True}
        if path=='/api/operator':return {'operator':False}
        reads.append(1)
        return {'state':'stopping' if len(reads)==1 else 'stopped','generation':1,'events':[]}
    client.request=request;client._watch_wait=lambda event,delay:event.is_set()
    client.task_text('停止任务');join_workers(workers)
    assert len(reads)==2 and not client.watching_task
    assert not any(path.endswith('/lease') or body=={'renew':True} for _,path,body in calls)
    assert any(body=={'release':True} for _,path,body in calls if path=='/api/operator')


def test_malformed_events_have_one_bounded_recovery_window_on_real_worker(race_client):
    module,make,workers=race_client;client=make();reads=[];delays=[]
    def request(*args):
        reads.append(1)
        if len(reads)>5:pytest.fail('malformed response retried without a bound')
        return {'state':'running','generation':1,'events':[{'sequence':'bad','kind':'finished','data':{}}]}
    client.request=request
    client._watch_wait=lambda event,delay:delays.append(delay) or event.is_set()
    client.watch('malformed-task');join_workers(workers)
    assert len(reads)==4 and delays==[1,2,4]
    assert drain(client)==[PROMPTS['reconnecting'],PROMPTS['reconnect_failed']]
