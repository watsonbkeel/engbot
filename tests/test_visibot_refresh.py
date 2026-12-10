"""An explicit refresh clears the observed round, never bypasses safety."""
import copy
import json
import threading
import time
from unittest.mock import Mock

import httpx
import pytest

from pi.vision_client import VisionClient, parse_control_intent
from pi.visibot_voice import VisualVoice, CommandPipeline, Speech
from pi.visibot_prompts import PROMPTS
from tests.test_visibot_voice_control import owner_api, headers  # noqa: F401
from tests.test_visibot_startup import boot  # noqa: F401
from tests.test_visibot_public import relay, PARENT  # noqa: F401


@pytest.mark.parametrize('text', ['刷新任务', '刷新人物', '刷心任务', '请刷新任务', '帮我刷新任务'])
def test_complete_refresh_and_homophones_are_local_controls(text):
    assert parse_control_intent(text) == {'action': 'refresh'}


@pytest.mark.parametrize('text', ['不要刷新任务', '如果刷新任务', '解释刷新任务', '“刷新任务”',
                                  '刷新任务是什么意思', '刷新任务并找手机', '刷新', '刷新任务吗', '刷新任务？'])
def test_refresh_must_be_an_affirmative_complete_command(text):
    assert parse_control_intent(text) != {'action': 'refresh'}


def test_failed_goal_explains_problem_and_invites_refresh_without_losing_safety():
    client = VisionClient()
    client.resolve_intent = lambda _: {'clarification': PROMPTS['repeat']}
    spoken = []
    voice = VisualVoice(client, spoken.append)
    try:
        voice.handle('防空营长，找一个不清楚的东西', None)
        assert spoken[0] == PROMPTS['repeat']
        assert '如需启动新任务' in ''.join(spoken) and '刷新任务' in ''.join(spoken)
        assert voice.refresh_until > time.monotonic()
        assert voice.until == 0
    finally:
        client.close()


def test_refresh_after_guidance_runs_without_asr_provider_and_keeps_new_goal_window():
    client = VisionClient()
    client.refresh_task = Mock(return_value='刷新完成，请说新任务。')
    client.resolve_intent = lambda _: {'clarification': PROMPTS['repeat']}
    speech = Mock(playing=False, guard_until=0, epoch=1)
    speech.say = Mock()
    voice = VisualVoice(client, speech.say)
    voice.handle('防空营长，找东西', None)
    transcribe = Mock(side_effect=AssertionError('refresh must not require cloud ASR'))
    pipeline = CommandPipeline(voice, speech, transcribe=transcribe)
    try:
        assert pipeline.submit(b'local-authorized-command', '刷新人物', .99)
        deadline = time.monotonic() + 2
        while not client.refresh_task.called and time.monotonic() < deadline:
            time.sleep(.005)
        client.refresh_task.assert_called_once()
        assert voice.until > time.monotonic()
        transcribe.assert_not_called()
    finally:
        pipeline.close(); client.close()


def test_new_goal_window_starts_after_refresh_prompt_finishes_and_old_audio_cannot_reopen_it():
    client = VisionClient()
    speech = object.__new__(Speech)
    speech.epoch = 8; speech.refresh_pending_epoch = 8; speech.refresh_completed = None
    speech.clear_pending = Mock(); speech.interrupt = Mock(); speech.say = Mock()
    voice = VisualVoice(client, speech.say); voice.until = 100.
    pipeline = CommandPipeline(voice, speech, transcribe=Mock())
    try:
        # Dynamic synthesis may take longer than the input window. It must not
        # trigger idle cleanup before the user hears the invitation.
        assert pipeline.expire_idle(now=110.) is False
        assert voice.until == 100.
        speech.refresh_pending_epoch = None; speech.refresh_completed = (8, 110.)
        assert pipeline.expire_idle(now=111.) is False
        assert voice.until == 130.
        voice.until = 0.; speech.refresh_completed = (8, 115.)
        assert pipeline.expire_idle(now=116.) is False and voice.until == 0.
    finally:
        pipeline.close(); client.close()


def test_conditional_refresh_stop_cannot_stop_a_new_task_round(owner_api):
    web, app, vision = owner_api
    h = headers('voice-refresh-contract')
    web.post('/api/operator', headers=h, json={})
    task = web.post('/api/tasks', headers=h, json={
        'request_id': 'refresh-contract-create', 'description': '手机',
        'target_kind': 'other', 'quantity': 'all'}).json()
    app.state.coordinator.record(task['task_id'], 'test-new-round', state='paused')
    with app.state.coordinator.store.connect() as con:
        con.execute('UPDATE tasks SET generation=2 WHERE id=?', (task['task_id'],))
    response = web.post('/api/tasks/' + task['task_id'] + '/control', headers=h, json={
        'request_id': 'refresh-stale-stop', 'action': 'stop', 'expected_generation': 1})
    assert response.status_code == 409
    assert app.state.coordinator.current(task['task_id'])['state'] == 'paused'
    response = web.post('/api/tasks/' + task['task_id'] + '/control', headers=h, json={
        'request_id': 'refresh-current-stop', 'action': 'stop', 'expected_generation': 2})
    assert response.status_code == 200 and response.json()['state'] == 'stopped'


def test_public_conditional_stop_preserves_generation_and_does_not_publish_retry(relay):
    web, seen = relay
    path = '/api/vision/devices/camera-a/tasks/' + 'a'*32 + '/control?student_id=s001'
    body = {'request_id': 'public-refresh-stop', 'action': 'stop', 'expected_generation': 7}
    assert web.post(path, headers={'Authorization': 'Bearer Brain_A_very_long_token'}, json=body).status_code == 403
    assert not seen
    assert web.post(path, headers=PARENT, json=body).status_code == 200
    assert json.loads(seen[-1].content)['expected_generation'] == 7
    count = len(seen)
    assert web.post('/api/vision/devices/camera-a/startup-check?student_id=s001', headers=PARENT).status_code == 404
    assert len(seen) == count


def test_refresh_leaves_new_goal_unsubmitted_until_user_speaks_it():
    client, state, task, calls = refresh_client()
    spoken = []
    voice = VisualVoice(client, spoken.append)
    try:
        assert voice.handle('防空营长，刷新任务', .99)
        assert '请说新任务' in ''.join(spoken)
        assert voice.until > time.monotonic() and voice.refresh_until == 0
        assert not any(path == '/api/tasks' and method == 'POST' for method, path, _ in calls)
        goal = {'description': '手机', 'target_kind': 'other', 'quantity': 'all',
                'match_mode': 'category', 'framing_version': 2, 'execution_mode': 'scan_then_align'}
        client.resolve_intent = Mock(return_value=goal)
        client.task_text = Mock(return_value=PROMPTS['accepted_all'])
        assert voice.handle('找到桌上的手机', .99)
        client.task_text.assert_called_once_with('找到桌上的手机', intent=goal)
    finally:
        client.close()


def test_explicit_position_refresh_recovers_a_latched_boot_failure_without_motion(boot, monkeypatch):
    from pi import vision_startup
    boot.startup_check = {'state': 'failed', 'code': 'unavailable'}
    boot.operator.claim('voice-refresh-position')
    reader = Mock(return_value={'pan': -49.7, 'tilt': .1})
    monkeypatch.setattr(vision_startup, 'read_position', reader)
    result = boot.refresh_position('voice-refresh-position')
    assert result['execution_ready'] and result['startup_check']['state'] == 'ready'
    reader.assert_called_once()
    assert boot.camera_active is False and boot.thread is None
    boot.vision._hardware.assert_not_called()


def test_refresh_does_not_report_ready_when_task_storage_is_faulted(boot, monkeypatch):
    from pi.visibot import TaskError
    boot.operator.claim('voice-refresh-position'); boot.owner.storage_failed = True
    reader = Mock(return_value={'pan': -50., 'tilt': 0.})
    monkeypatch.setattr('pi.vision_startup.read_position', reader)
    with pytest.raises(TaskError, match='存储|记录'):
        boot.refresh_position('voice-refresh-position')
    reader.assert_not_called()


def test_refresh_stop_read_position_flow_works_through_real_owner_api(owner_api, monkeypatch):
    from tests.test_visibot_startup import PROFILE
    web, app, vision = owner_api
    vision.home_file.write_text('{"x":-50,"y":0}')
    app.state.runtime.calibration.save(PROFILE)
    app.state.runtime.startup_check = {'state': 'failed', 'code': 'unavailable'}
    vision.lights_on = False
    monkeypatch.setenv('VISION_STARTUP_CHECK', 'pan_tilt_feedback')
    reader = Mock(return_value={'pan': -50., 'tilt': 0.})
    monkeypatch.setattr('pi.vision_startup.read_position', reader)
    old = app.state.coordinator.create({'request_id': 'refresh-api-old', 'description': '花',
                                        'target_kind': 'other', 'quantity': 'all'})
    app.state.runtime.operator.claim('old-browser-controller')
    def forward(req):
        result = web.request(req.method, req.url.path, headers=dict(req.headers), content=req.content)
        return httpx.Response(result.status_code, json=result.json())
    client = VisionClient(transport=httpx.MockTransport(forward))
    try:
        assert '请说新任务' in client.refresh_task()
        assert app.state.coordinator.current(old['task_id'])['state'] == 'stopped'
        assert app.state.runtime.status()['execution_ready']
        reader.assert_called_once()
        assert not app.state.runtime.operator.view(client.client_id)['occupied']
    finally:
        client.close()


def test_position_refresh_endpoint_requires_auth_current_owner_and_idle(owner_api, monkeypatch):
    web, app, vision = owner_api
    reader = Mock(side_effect=AssertionError('not authorized or busy'))
    monkeypatch.setattr('pi.vision_startup.read_position', reader)
    assert web.post('/api/startup-check').status_code == 401
    h = headers('voice-refresh-contract')
    assert web.post('/api/startup-check', headers=h).status_code == 409
    web.post('/api/operator', headers=h, json={})
    app.state.coordinator.manual_inflight = True
    try:
        assert web.post('/api/startup-check', headers=h).status_code == 409
    finally:
        app.state.coordinator.manual_inflight = False
    reader.assert_not_called()


@pytest.mark.parametrize('interrupt', ['stop', 'new_voice', 'new_owner'])
def test_position_refresh_cannot_mark_ready_after_authorization_changes(boot, monkeypatch, interrupt):
    from pi import vision_startup
    entered, release = threading.Event(), threading.Event()
    def read(_):
        entered.set(); assert release.wait(2)
        return {'pan': -50., 'tilt': 0.}
    monkeypatch.setattr(vision_startup, 'read_position', read)
    boot.operator.claim('voice-refresh-position')
    valid = [True]
    def check_request():
        from pi.visibot import TaskError
        if not valid[0]: raise TaskError('旧语音已撤销')
    boot.owner.request_guard = check_request
    thread = threading.Thread(target=boot.refresh_position, args=('voice-refresh-position',))
    thread.start()
    try:
        assert entered.wait(1)
        if interrupt == 'stop': boot.owner.halt({'request_id': 'refresh-read-stop'})
        elif interrupt == 'new_voice': valid[0] = False
        else: boot.operator.claim('browser-new-controller', takeover=True)
    finally:
        release.set(); thread.join(2)
    assert not boot.status()['execution_ready'] and not boot.vision.web_calibrated
    boot.vision._hardware.assert_not_called()


@pytest.mark.parametrize('kind', ['echo', 'playing', 'guard', 'no_wake'])
def test_local_refresh_requires_authorization_and_cannot_execute_its_own_prompt(kind):
    client = VisionClient(); client.refresh_task = Mock()
    speech = Mock(playing=kind == 'playing', guard_until=time.monotonic()+10 if kind == 'guard' else 0, epoch=1)
    voice = VisualVoice(client, speech.say)
    voice.refresh_until = 0 if kind == 'no_wake' else time.monotonic()+30
    pipeline = CommandPipeline(voice, speech, transcribe=Mock(side_effect=AssertionError('no upload')))
    try:
        assert not pipeline.submit(b'test-only', '刷新任务', .99, echo=kind == 'echo')
        client.refresh_task.assert_not_called()
    finally:
        pipeline.close(); client.close()


def refresh_client():
    client = VisionClient()
    client.token = 'refresh-test-only-private-token'
    calls = []
    state = {'active_task': {'task_id': 'old-refresh-task', 'generation': 4, 'state': 'paused'},
             'operator': {'operator': True, 'occupied': True}, 'operation_in_progress': False,
             'lights_on': False, 'execution_ready': False, 'calibrated': False,
             'startup_check': {'state': 'failed', 'code': 'unavailable'},
             'camera_active': True, 'x': 0, 'y': 0, 'default_center': {'x': -50, 'y': 0},
             'calibration': {'x_min': -100, 'x_max': 10, 'y_min': -5, 'y_max': 20}}
    task = {'task_id': 'old-refresh-task', 'generation': 4, 'state': 'paused', 'paired_scan': {}}
    def request(method, path, body=None):
        calls.append((method, path, body))
        if path == '/api/status': return copy.deepcopy(state)
        if path == '/api/tasks/old-refresh-task': return copy.deepcopy(task)
        if path == '/api/tasks/old-refresh-task/control':
            assert body['action'] == 'stop' and body['expected_generation'] == 4
            task.update(state='stopped', generation=5); state['active_task'] = None
            return copy.deepcopy(task)
        if path == '/api/operator': return {'operator': not body.get('release', False)}
        if path == '/api/startup-check':
            state.update(execution_ready=True, calibrated=True, x=-40, y=0,
                         startup_check={'state': 'ready', 'code': 'ready'})
            return copy.deepcopy(state)
        if path == '/api/commands':
            assert body['steps'] == [{'action': 'move', 'direction': 'center', 'angle': 0}]
            state.update(x=-50, y=0)
            return {'ok': True}
        if path == '/api/camera':
            assert body == {'on': False}; state['camera_active'] = False
            return copy.deepcopy(state)
        raise AssertionError((method, path, body))
    client.request = request
    return client, state, task, calls


def test_refresh_cancels_exact_old_round_rechecks_position_and_centers_before_next_goal():
    client, state, task, calls = refresh_client()
    client.pending_goal = {'stale': 'must be discarded'}
    try:
        result = client.refresh_task()
        assert '请说新任务' in result
        assert task['state'] == 'stopped' and client.pending_goal is None
        assert state['x'] == -50 and state['camera_active'] is False
        assert not client.watching_task
        assert not any(p == '/api/tasks' and m == 'POST' for m, p, b in calls)
        assert next(i for i, c in enumerate(calls) if c[1] == '/api/startup-check') < next(
            i for i, c in enumerate(calls) if c[1] == '/api/commands')
    finally:
        client.close()


@pytest.mark.parametrize('fault', ['unsettled', 'position_failed', 'foreign_owner', 'new_round'])
def test_failed_refresh_never_moves_or_reports_ready(fault):
    client, state, task, calls = refresh_client()
    original = client.request
    client.refresh_settle_seconds = 0
    def request(method, path, body=None):
        if fault == 'new_round' and path.endswith('/control'):
            from pi.vision_client import VisionControlError
            raise VisionControlError(PROMPTS['control_busy'])
        result = original(method, path, body)
        if fault == 'unsettled' and path.endswith('/control'):
            task['state'] = 'stopping'; state['operation_in_progress'] = True
        if fault == 'position_failed' and path == '/api/startup-check':
            state.update(execution_ready=False, calibrated=False,
                         startup_check={'state': 'failed', 'code': 'unavailable'})
        if fault == 'foreign_owner' and path == '/api/operator' and body == {'idle_takeover': True}:
            from pi.vision_client import VisionControlError
            raise VisionControlError(PROMPTS['controller_busy'])
        return result
    client.request = request
    try:
        result = client.refresh_task()
        assert '请说新任务' not in result
        assert not any(path == '/api/commands' for _, path, _ in calls)
    finally:
        client.close()
