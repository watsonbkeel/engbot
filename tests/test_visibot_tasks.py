"""Task ownership regressions; hardware substitutes stay in this directory."""
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from pi.vision import Vision
from pi.vision_api import create_app


TOKEN = 'visibot-test-control-token'
HEADERS = {'Authorization': 'Bearer ' + TOKEN, 'X-Vision-Device': 'camera-a'}
TASK = {'request_id': 'create-request-001', 'description': '找到全部红气球并拍照',
        'target_kind': 'red_balloon', 'quantity': 'all', 'match_mode': 'category'}


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv('VISION_UNIFIED_CONTROL', '1')
    monkeypatch.setenv('VISION_DEVICE_ID', 'camera-a')
    monkeypatch.setenv('VISION_TASK_DB', str(tmp_path / 'tasks.sqlite3'))
    monkeypatch.setenv('VISION_HOME_FILE', str(tmp_path / 'home.json'))
    v = Vision()
    v.web_calibrated = True
    calls = []
    v._hardware = lambda action, **kwargs: calls.append((action, kwargs))
    return v, calls


def test_task_auth_device_scope_and_no_automatic_hardware(setup):
    v, calls = setup
    with TestClient(create_app(v, TOKEN)) as client:
        assert client.post('/api/tasks', json=TASK).status_code == 401
        wrong = {**HEADERS, 'X-Vision-Device': 'camera-b'}
        assert client.post('/api/tasks', headers=wrong, json=TASK).status_code == 403
        result = client.post('/api/tasks', headers=HEADERS, json=TASK)
        assert result.status_code == 201
        task = result.json()
        assert task['device_id'] == 'camera-a'
        assert task['state'] == 'queued'
        assert not task['execution_ready']
        assert task['targets'] == [] and task['events'][0]['sequence'] == 1
        assert calls == []


def test_explicit_start_without_calibration_is_rejected_without_camera_or_hardware(setup):
    v,calls=setup
    app=create_app(v,TOKEN)
    with TestClient(app) as client:
        task=client.post('/api/tasks',headers=HEADERS,json=TASK).json()
        response=client.post('/api/tasks/'+task['task_id']+'/control',headers=HEADERS,json={'request_id':'start-uncalibrated','action':'start'})
        assert response.status_code==409 and '标定' in response.text
        assert app.state.runtime.camera.process is None and calls==[]
        assert not client.get('/api/status',headers=HEADERS).json()['camera_active']


def test_task_idempotency_competition_control_and_restart(setup):
    v, calls = setup
    with TestClient(create_app(v, TOKEN)) as client:
        v.web_calibrated = True
        task = client.post('/api/tasks', headers=HEADERS, json=TASK).json()
        duplicate = client.post('/api/tasks', headers=HEADERS, json=TASK).json()
        assert duplicate['task_id'] == task['task_id']
        assert client.post('/api/tasks', headers=HEADERS,
                           json={**TASK, 'description': '不同目标'}).status_code == 409
        assert client.post('/api/tasks', headers=HEADERS,
                           json={**TASK, 'request_id': 'create-request-002'}).status_code == 409
        path = '/api/tasks/' + task['task_id'] + '/control'
        pause = {'request_id': 'control-request-001', 'action': 'pause'}
        assert client.post(path, headers=HEADERS, json=pause).json()['state'] == 'paused'
        assert client.post(path, headers=HEADERS, json={'request_id': 'control-request-002', 'action': 'resume'}).status_code==409
        # Replaying an old successful pause must not pause again.
        assert client.post(path, headers=HEADERS, json=pause).json()['state'] == 'paused'
        assert client.get('/api/tasks/' + task['task_id'], headers=HEADERS).json()['state'] == 'paused'
        assert client.post('/api/move', headers=HEADERS,
                           json={'direction': 'right', 'angle': 10}).status_code == 409
    with TestClient(create_app(v, TOKEN)) as restarted:
        saved = restarted.get('/api/tasks/' + task['task_id'], headers=HEADERS).json()
        assert saved['state'] == 'interrupted'
        assert saved['events'][-1]['kind'] == 'interrupted'
        assert restarted.post('/api/tasks/' + task['task_id'] + '/control', headers=HEADERS,
                              json={'request_id': 'resume-after-restart', 'action': 'resume'}).status_code == 409
        assert not v.web_calibrated
    assert calls == []


def test_manual_command_dedup_and_expiry(setup):
    import time
    v, calls = setup
    with TestClient(create_app(v, TOKEN)) as client:
        v.web_calibrated = True
        command = {'request_id': 'manual-command-001', 'expires_at': time.time() + 10,
                   'steps': [{'action': 'move', 'direction': 'right', 'angle': 10}]}
        path = '/api/commands'
        assert client.post(path, headers=HEADERS, json=command).status_code == 200
        assert client.post(path, headers=HEADERS, json=command).status_code == 200
        assert calls == [('move', {'x': 10, 'y': 0})]
        old = {**command, 'request_id': 'manual-command-old', 'expires_at': time.time() - 1}
        assert client.post(path, headers=HEADERS, json=old).status_code == 409
        assert len(calls) == 1


def test_stop_cancels_queued_steps_while_hardware_finishes(setup):
    """Stop is not blocked by the hardware mutex and fences the next step."""
    from pi.visibot import TaskStore, TaskCoordinator
    v, calls = setup
    store = TaskStore(__import__('os').environ['VISION_TASK_DB'], 'camera-a')
    coordinator = TaskCoordinator(store, v)
    task = coordinator.create(TASK)
    coordinator.begin(task['task_id'])  # executor boundary, never a public start bypass
    entered, release = threading.Event(), threading.Event()

    def hardware():
        calls.append('first')
        entered.set()
        assert release.wait(5)

    generation = coordinator.current(task['task_id'])['generation']
    import time
    action={'action_id':'task-action-first','expires_at':time.time()+10,'intent':{'action':'move'}}
    with ThreadPoolExecutor(max_workers=2) as pool:
        running = pool.submit(coordinator.dispatch, task['task_id'], generation, hardware, **action)
        assert entered.wait(5)
        stopped = coordinator.control(task['task_id'], {'request_id': 'stop-during-action', 'action': 'stop'})
        assert stopped['state'] == 'stopping'
        release.set()
        running.result()
    assert coordinator.current(task['task_id'])['state'] == 'stopped'
    with pytest.raises(Exception, match='失效|停止'):
        coordinator.dispatch(task['task_id'], generation, lambda: calls.append('second'),
                             **{**action,'action_id':'task-action-second'})
    assert calls == ['first']


def test_takeover_preserves_history_and_invalidates_task(setup):
    v, _ = setup
    with TestClient(create_app(v, TOKEN)) as client:
        task = client.post('/api/tasks', headers=HEADERS, json=TASK).json()
        result = client.post('/api/tasks/' + task['task_id'] + '/control', headers=HEADERS,
                             json={'request_id': 'manual-takeover-001', 'action': 'takeover'})
        assert result.json()['state'] == 'stopped'
        assert result.json()['events'][-1]['kind'] == 'takeover'
        assert client.get('/api/tasks', headers=HEADERS).json()['tasks'][0]['task_id'] == task['task_id']


def test_single_owner_lock_rejects_second_service(setup):
    v, _ = setup
    with TestClient(create_app(v, TOKEN)):
        with pytest.raises(RuntimeError, match='控制者'):
            with TestClient(create_app(Vision(), TOKEN)):
                pass


def test_unified_service_rejects_legacy_motion_without_request_id(setup):
    v, calls = setup
    with TestClient(create_app(v, TOKEN)) as client:
        v.web_calibrated = True
        for path, payload in [('/api/move', {'direction':'right','angle':10}),
                              ('/api/center', None), ('/api/lights', {'on':True}), ('/api/capture', None)]:
            assert client.post(path, headers=HEADERS, json=payload).status_code == 409
    assert calls == []


def test_failed_motion_invalidates_reference_and_does_not_repeat(setup):
    import time
    v, calls = setup
    def broken(action, **kwargs):
        calls.append(action)
        raise RuntimeError('云台控制失败')
    v._hardware = broken
    with TestClient(create_app(v, TOKEN)) as client:
        v.web_calibrated = True
        body={'request_id':'failed-movement-001','expires_at':time.time()+10,
              'steps':[{'action':'move','direction':'right','angle':10}]}
        assert client.post('/api/commands', headers=HEADERS, json=body).status_code == 503
        assert client.post('/api/commands', headers=HEADERS, json=body).status_code == 503
        assert not v.web_calibrated
    assert calls == ['move']


def test_stop_interrupts_manual_sequence_after_current_call(setup):
    import time
    v, calls = setup
    entered, release = threading.Event(), threading.Event()
    def hardware(action, **kwargs):
        calls.append((action,kwargs)); entered.set(); assert release.wait(5)
    v._hardware = hardware
    with TestClient(create_app(v, TOKEN)) as client, ThreadPoolExecutor(max_workers=2) as pool:
        v.web_calibrated = True
        body={'request_id':'compound-movement-001','expires_at':time.time()+15,
              'steps':[{'action':'move','direction':'right','angle':10},{'action':'move','direction':'up','angle':10}]}
        pending=pool.submit(client.post,'/api/commands',headers=HEADERS,json=body)
        assert entered.wait(5)
        stopped=client.post('/api/stop',headers=HEADERS,json={'request_id':'stop-compound-001'})
        assert stopped.status_code == 200 and stopped.json()['stopping']
        release.set()
        assert pending.result().status_code == 503
        assert client.get('/api/status',headers=HEADERS).json()['operation_in_progress'] is False
    assert calls == [('move', {'x':10,'y':0})]


def test_uncertain_saved_intent_never_dispatches_again(setup):
    import time
    from pi.visibot import TaskStore
    v, calls = setup
    body={'request_id':'uncertain-command-001','expires_at':time.time()+10,
          'steps':[{'action':'move','direction':'right','angle':10}]}
    from pi.visibot import CommandInput
    payload=CommandInput.model_validate(body).model_dump()
    store=TaskStore(__import__('os').environ['VISION_TASK_DB'],'camera-a')
    with store.connect() as con:
        store.replay(con,body['request_id'],'manual',payload)
    with TestClient(create_app(v,TOKEN)) as client:
        v.web_calibrated=True
        assert client.post('/api/commands',headers=HEADERS,json=body).status_code == 409
    assert calls == []


def test_executor_action_is_durable_at_most_once_and_bounded(setup):
    import time
    from pi.visibot import TaskStore, TaskCoordinator, TaskError
    v, calls = setup
    coordinator=TaskCoordinator(TaskStore(__import__('os').environ['VISION_TASK_DB'],'camera-a'),v)
    task=coordinator.create(TASK)
    coordinator.begin(task['task_id'])
    kwargs={'action_id':'executor-action-001','expires_at':time.time()+10,'intent':{'action':'capture'}}
    def capture():
        calls.append('capture')
        return {'photo':'test.jpg'}
    assert coordinator.dispatch(task['task_id'],1,capture,**kwargs) == {'photo':'test.jpg'}
    assert coordinator.dispatch(task['task_id'],1,capture,**kwargs) == {'photo':'test.jpg'}
    assert calls == ['capture']
    with pytest.raises(TaskError):
        coordinator.dispatch(task['task_id'],1,capture,**{**kwargs,'action_id':'expired-action-001','expires_at':time.time()-1})
    assert calls == ['capture']


def test_executor_failure_fences_following_work(setup):
    import time
    from pi.visibot import TaskStore, TaskCoordinator, TaskError
    v, calls=setup
    coordinator=TaskCoordinator(TaskStore(__import__('os').environ['VISION_TASK_DB'],'camera-a'),v)
    task=coordinator.create(TASK);coordinator.begin(task['task_id'])
    def broken():
        raise RuntimeError('private hardware diagnostic')
    with pytest.raises(RuntimeError):
        coordinator.dispatch(task['task_id'],1,broken,action_id='broken-action-001',expires_at=time.time()+10,intent={'action':'move'})
    assert coordinator.current(task['task_id'])['state'] == 'failed'
    assert 'private hardware diagnostic' not in str(coordinator.current(task['task_id']))
    with pytest.raises(TaskError):
        coordinator.dispatch(task['task_id'],1,lambda:calls.append('late'),action_id='following-action-001',expires_at=time.time()+10,intent={'action':'capture'})
    assert calls == []


def test_stop_invalidates_manual_commands_waiting_for_hardware_lock(setup):
    import time
    from pi.visibot import TaskStore, TaskCoordinator, TaskError
    v,calls=setup
    coordinator=TaskCoordinator(TaskStore(__import__('os').environ['VISION_TASK_DB'],'camera-a'),v)
    raw=threading.RLock();queued=threading.Event();entered=threading.Event();release=threading.Event()
    class ObservedLock:
        count=0
        def __enter__(self):
            self.count+=1
            if self.count==2: queued.set()
            raw.acquire()
        def __exit__(self,*args): raw.release()
    coordinator.hardware_lock=ObservedLock()
    def hardware(action,**kwargs):
        calls.append(kwargs);entered.set();assert release.wait(5)
    v._hardware=hardware
    body={'request_id':'queue-move-first','expires_at':time.time()+10,
          'steps':[{'action':'move','direction':'right','angle':10}]}
    with ThreadPoolExecutor(max_workers=2) as pool:
        first=pool.submit(coordinator.command,body);assert entered.wait(5)
        second=pool.submit(coordinator.command,{**body,'request_id':'queue-move-second'})
        assert queued.wait(5)
        coordinator.halt({'request_id':'stop-queued-manual'})
        release.set();first.result()
        with pytest.raises(TaskError): second.result()
    assert calls==[{'x':10,'y':0}]


def test_fresh_saved_goal_allows_explicit_manual_preparation_without_start(setup):
    import time
    v, calls = setup
    with TestClient(create_app(v, TOKEN)) as client:
        task = client.post('/api/tasks', headers=HEADERS, json=TASK).json()
        v.web_calibrated = True
        result = client.post('/api/commands', headers=HEADERS, json={
            'request_id':'manual-before-first-start', 'expires_at':time.time()+10,
            'steps':[{'action':'move','direction':'right','angle':1}]})
        assert result.status_code == 200, result.text
        saved=client.get('/api/tasks/'+task['task_id'],headers=HEADERS).json()
        assert saved['state']=='queued'
        assert not any(e['kind']=='started' for e in saved['events'])
    assert calls==[('move',{'x':1,'y':0})]


def test_start_rejects_while_manual_preparation_is_inflight(tmp_path):
    from pi.visibot import TaskCoordinator, TaskStore, TaskError
    class Hardware:
        web_calibrated=True
    owner=TaskCoordinator(TaskStore(tmp_path/'tasks.sqlite','camera'),Hardware())
    task=owner.create({**TASK,'request_id':'manual-inflight-goal'})
    owner.manual_inflight=True
    with pytest.raises(TaskError,match='手动'):
        owner.begin(task['task_id'])
    assert owner.current(task['task_id'])['state']=='queued'


def test_restart_archives_prior_results_and_fences_old_generation(setup,tmp_path):
    from pi.visibot import TaskStore,TaskCoordinator,TaskError
    v,calls=setup;owner=TaskCoordinator(TaskStore(tmp_path/'restart.sqlite','camera-a'),v)
    task=owner.create(TASK);ident=task['task_id'];owner.begin(ident)
    owner.save_targets(ident,[{'target_id':'T001','status':'completed'}],1)
    owner.save_photo(ident,'T001','old.jpg',{'verified':True},1)
    owner.control(ident,{'request_id':'stop-for-restart','action':'stop'})
    owner.begin(ident,restart=True)
    fresh=owner.current(ident)
    assert fresh['state']=='running' and fresh['generation']>1
    assert fresh['targets']==[] and fresh['photos']==[]
    archive=next(e['data'] for e in fresh['events'] if e['kind']=='restarted')
    assert archive['previous_targets'][0]['status']=='completed'
    assert archive['previous_photos'][0]['name']=='old.jpg'
    with pytest.raises(TaskError):owner.save_targets(ident,[{'target_id':'T001'}],1)
    assert calls==[]


def test_restart_cannot_steal_another_task_and_delete_is_reversible_metadata(setup,tmp_path):
    from pi.visibot import TaskStore,TaskCoordinator,TaskError
    v,calls=setup;owner=TaskCoordinator(TaskStore(tmp_path/'delete.sqlite','camera-a'),v)
    a=owner.create(TASK);owner.control(a['task_id'],{'request_id':'stop-first-task','action':'stop'})
    b=owner.create({**TASK,'request_id':'create-second-task'})
    with pytest.raises(TaskError):owner.begin(a['task_id'],restart=True)
    owner.begin(b['task_id'])
    with pytest.raises(TaskError):owner.control(b['task_id'],{'request_id':'delete-running-task','action':'delete'})
    owner.control(b['task_id'],{'request_id':'stop-second-task','action':'stop'})
    body={'request_id':'delete-second-task','action':'delete'}
    assert owner.control(b['task_id'],body)['state']=='deleted'
    assert owner.control(b['task_id'],body)['state']=='deleted'
    assert all(t['task_id']!=b['task_id'] for t in owner.history()['tasks'])
    with pytest.raises(TaskError):owner.begin(b['task_id'],restart=True)
    with owner.store.connect() as con:assert con.execute('SELECT count(*) FROM tasks').fetchone()[0]==2
    assert calls==[]


def test_rejected_restart_can_retry_same_request_after_preparation(setup,monkeypatch):
    from pi.visibot import TaskError
    v,calls=setup;app=create_app(v,TOKEN)
    with TestClient(app) as client:
        task=client.post('/api/tasks',headers=HEADERS,json=TASK).json();ident=task['task_id']
        path='/api/tasks/'+ident+'/control'
        client.post(path,headers=HEADERS,json={'request_id':'stop-before-retry','action':'stop'})
        body={'request_id':'retry-restart-same-id','action':'restart'}
        assert client.post(path,headers=HEADERS,json=body).status_code==409
        count=[]
        def start(task_id,*,restart=False):
            count.append(restart);v.web_calibrated=True;app.state.coordinator.begin(task_id,restart=restart);return app.state.coordinator.current(task_id)
        monkeypatch.setattr(app.state.runtime,'start',start)
        assert client.post(path,headers=HEADERS,json=body).status_code==200
        assert client.post(path,headers=HEADERS,json=body).status_code==200
        assert count==[True] and calls==[]
