import time

import pytest

from pi.visibot import TaskError
from pi.vision_runtime import Calibration, CalibrationInput
from tests.test_visibot_runtime import execution


def profile(**overrides):
    return dict(mode='bounded', x=-50, y=0, x_min=-110, x_max=10,
                y_min=-10, y_max=30, x_sign=1, y_sign=-1, min_step=1,
                max_step=2, measured=False, range_confirmed=True,
                directions_confirmed=True, **overrides)


def test_bounded_range_has_no_fabricated_optics_and_restart_disarms(tmp_path):
    c = Calibration(tmp_path / 'profile.json')
    c.save(profile())
    assert c.ready(True)
    assert c.profile['fov_x'] is None and c.profile['backlash'] is None
    assert not Calibration(c.path).ready(True)
    from pi.vision_geometry import scan_positions
    positions = scan_positions(c.profile)
    assert positions[0] == (-50, 0)
    assert {-110, 10}.issubset({x for x, _ in positions})
    assert {-10, 30}.issubset({y for _, y in positions})
    assert all(-110 <= x <= 10 and -10 <= y <= 30 for x, y in positions)
    assert len(positions) <= 200


@pytest.mark.parametrize('changes', [dict(range_confirmed=False), dict(directions_confirmed=False),
                                    dict(fov_x=60), dict(max_step=11), dict(x_sign=0)])
def test_bounded_rejects_unconfirmed_or_misleading_profile(changes):
    with pytest.raises(ValueError):
        CalibrationInput.model_validate({**profile(), **changes})


def test_bounded_setup_requires_current_known_pose_and_does_not_move(execution):
    runtime, owner, task = execution
    owner.vision.web_calibrated = False
    p = {**profile(), 'x': 0, 'x_min': -60, 'x_max': 60}
    with pytest.raises(TaskError, match='回中'):
        runtime.calibrate(p)
    owner.vision.web_calibrated = True
    with pytest.raises(TaskError, match='位置'):
        runtime.calibrate({**p, 'y': 1})
    assert runtime.calibrate(p)['execution_ready']
    assert owner.current(task['task_id'])['state'] == 'queued'
    with pytest.raises(TaskError, match='单个'):
        runtime.start(task['task_id'])  # fixture goal is quantity=all
    assert owner.current(task['task_id'])['state'] == 'queued'


def test_bounded_closed_loop_follows_new_frames_without_fov_and_verifies_photo(execution):
    runtime, owner, task = execution
    owner.control(task['task_id'], {'request_id': 'replace-all-goal', 'action': 'stop'})
    task = owner.create(dict(request_id='bounded-face-goal', description='一个人脸', target_kind='face', quantity='single'))
    runtime.capabilities['face'] = True
    runtime.calibrate({**profile(), 'x': 0, 'x_min': -60, 'x_max': 60})
    moves = []

    def execute(body, **kwargs):
        for step in body['steps']:
            moves.append(step)
            delta = step['angle'] * (1 if step['direction'] in ('right', 'up') else -1)
            axis = 'x' if step['direction'] in ('right', 'left') else 'y'
            setattr(owner.vision, axis, getattr(owner.vision, axis) + delta)
        return 'test-only movement'

    owner.vision.execute = execute
    original = runtime.camera.call

    def camera(body):
        data = original(body)
        # Stationary target appears at x=+.12/y=+.08 initially. Positive
        # X shifts image left; negative Y shifts image up, as observed on site.
        data['detections'][0]['box'] = [.45 + .12 - owner.vision.x * .04,
                                       .42 + .08 + owner.vision.y * .04, .1, .16]
        return data

    runtime.camera.call = camera
    runtime.start(task['task_id'])
    runtime.thread.join(10)
    saved = owner.current(task['task_id'])
    assert saved['state'] == 'completed', saved['events'][-3:]
    assert moves and all(1 <= s['angle'] <= 2 for s in moves)
    assert owner.vision.x > 0 and owner.vision.y < 0
    assert runtime.camera.captures == 1
    assert saved['photos'][0]['data']['stable_seconds'] >= 2
    assert saved['targets'][0]['association_evidence'] == 'image_continuity_no_fov'


def test_bounded_candidate_rejects_ambiguous_nearby_faces(execution):
    runtime, _, _ = execution
    runtime.calibration.save({**profile(), 'x': 0, 'x_min': -60, 'x_max': 60})
    d = dict(box=[.4, .4, .1, .2], signature=[1, 0], confidence='high')
    target = {**d, 'track_box': d['box']}
    assert runtime.candidate({'detections': [d, {**d, 'box': [.41, .4, .1, .2]}]}, target) is None
    assert runtime.candidate({'detections': [{**d, 'box': [.8, .4, .1, .2]}]}, target) is None


def test_bounded_rejects_start_after_manual_move_outside_confirmed_range(execution):
    runtime, owner, task = execution
    runtime.calibrate({**profile(), 'x': 0, 'x_min': -60, 'x_max': 60})
    owner.control(task['task_id'], {'request_id': 'stop-before-range', 'action': 'stop'})
    task = owner.create(dict(request_id='range-single-face', description='人脸', target_kind='face', quantity='single'))
    runtime.capabilities['face'] = True
    owner.vision.x = 61
    with pytest.raises(TaskError, match='范围'):
        runtime.start(task['task_id'])
    assert owner.current(task['task_id'])['state'] == 'queued'


@pytest.mark.parametrize('failure', ['repeated_frame', 'missing_target', 'stop_capture'])
def test_bounded_negative_paths_never_claim_success_or_leave_photo(execution, failure):
    from threading import Event
    runtime, owner, task = execution
    owner.control(task['task_id'], {'request_id': 'stop-before-bounded', 'action': 'stop'})
    task = owner.create(dict(request_id='negative-single-face', description='人脸', target_kind='face', quantity='single'))
    runtime.capabilities['face'] = True
    runtime.calibrate({**profile(), 'x': 0, 'x_min': 0, 'x_max': 0, 'y_min': 0, 'y_max': 0})
    original = runtime.camera.call

    def camera(body):
        data = original(body)
        if failure == 'missing_target':
            data['detections'] = []
        elif failure == 'repeated_frame':
            data['sequence'] = 1
        return data

    runtime.camera.call = camera
    if failure == 'stop_capture':
        runtime.camera.release_capture = Event()
    runtime.start(task['task_id'])
    if failure == 'stop_capture':
        assert runtime.camera.capture_entered.wait(8)
        owner.halt({'request_id': 'stop-bounded-capture'})
        runtime.camera.release_capture.set()
    runtime.thread.join(10)
    saved = owner.current(task['task_id'])
    assert saved['state'] == ('stopped' if failure == 'stop_capture' else 'failed')
    assert saved['photos'] == []
    assert not list(runtime.directory.glob('task_*.jpg'))
