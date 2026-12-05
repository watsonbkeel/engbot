"""Human-body voice contract; provider and hardware substitutes stay in tests."""
import json
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from tests.test_visibot_cloud import config, image
from tests.test_visibot_paired_scan import rig


@pytest.mark.parametrize('text,quantity', [
    ('找到房间所有人，并居中拍照', 'all'),
    ('识别房间全部人', 'all'),
    ('请识别房间里的所有人', 'all'),
    ('找出所有的人', 'all'),
    ('帮我找出房间里的人', 'all'),
    ('找人并居中拍照', 'all'),
    ('寻找人体', 'all'),
    ('找到一个人并居中拍照', 'single'),
    ('找一个特别帅的男人', 'single'),
    ('寻找一位老师', 'single'),
    ('找出全部小朋友', 'all'),
])
def test_ordinary_people_command_requests_body_without_face_requirement(text, quantity):
    from pi.vision_client import parse_task_intent
    goal = parse_task_intent(text)
    assert goal['target_kind'] == 'person'
    assert goal['description'] == '人体'
    assert goal['quantity'] == quantity
    assert goal['framing_version'] == 2
    assert goal['execution_mode'] == 'scan_then_align'


@pytest.mark.parametrize('text', ['识别全部人脸', '找到一个人脸并拍照', '寻找房间所有人脸'])
def test_explicit_face_request_keeps_face_framing(text):
    from pi.vision_client import parse_task_intent
    goal = parse_task_intent(text)
    assert goal['target_kind'] == 'face'
    assert goal['description'] == '人脸'


@pytest.mark.parametrize('kind,command,box', [
    ('person', '找到房间所有人，并居中拍照', [.3, .15, .25, .7]),
    ('face', '找到房间所有人脸，并居中拍照', [.4, .2, .1, .15]),
])
def test_voice_category_reaches_cloud_provider_with_distinct_framing(monkeypatch, kind, command, box):
    from english_class.vision_cloud import create_app
    from pi.vision_client import parse_task_intent
    config(monkeypatch)
    seen = []

    def provider(request):
        payload = json.loads(request.content)
        target = json.loads(payload['messages'][1]['content'][0]['text'])['target']
        assert target['target_kind'] == kind
        assert target['description'] == ('人体' if kind == 'person' else '人脸')
        system = payload['messages'][0]['content']
        assert 'A visible face is not required for person detection' in system
        assert 'front, side or back' in system
        assert 'visible portion' in system
        seen.append(target)
        return httpx.Response(200, json={'choices': [{'message': {'content': json.dumps({
            'detections': [{'box': box, 'confidence': 'high'}],
        })}}]})

    with TestClient(create_app(transport=httpx.MockTransport(provider))) as client:
        response = client.post('/perceive', headers={'Authorization': 'Bearer gateway-private-token-test'},
                               json=dict(request_id='human-framing-regression', sequence=1, action='detect',
                                         image=image(), goal=parse_task_intent(command)))
    assert response.status_code == 200, response.text
    assert response.json()['detections'] == [{'box': box, 'confidence': 'high'}]
    assert len(seen) == 1


def test_all_people_body_boxes_continue_through_alignment_photo_lights_and_home(rig):
    from pi.vision_client import parse_task_intent
    rt, owner, old, trace, _ = rig
    owner.control(old['task_id'], dict(request_id='body-stop-old', action='stop'))
    rt.stream_positions = rt.paired_positions
    rt.capabilities['person'] = True
    goal = parse_task_intent('找到房间所有人，并居中拍照')
    assert goal['target_kind'] == 'person'
    task = owner.create(dict(request_id='body-create-all', **goal))
    # Two simultaneous regions prove multiplicity even with this fixture's
    # identical synthetic appearance. Do not weaken real deduplication guards.
    bearings = [-54, -36]
    lights = []
    original_lights = rt.vision.set_lights

    def light(on):
        lights.append((on, time.monotonic()))
        original_lights(on)

    rt.vision.set_lights = light

    def perceive(data, requested, sequence, *args):
        assert requested['target_kind'] == 'person'
        source = next((e for e in trace if e[0] == 'frame' and e[3] == sequence), None)
        x = source[1] if source else rt.vision.x
        boxes = [dict(box=[.4 + (bearing-x)/60, .2, .2, .6], confidence='high')
                 for bearing in bearings if abs(bearing-x) <= 24]
        trace.append(('perceive', sequence))
        # Body regions only: no face landmarks, face boxes or identity fields.
        return dict(sequence=sequence, detections=boxes)

    rt.perception.perceive = perceive
    rt.start(task['task_id'])
    rt.thread.join(15)
    assert not rt.thread.is_alive()
    saved = owner.current(task['task_id'])
    assert saved['state'] == 'completed', saved['events'][-6:]
    assert len(saved['targets']) == len(saved['photos']) == rt.camera.captures == 2
    assert {tuple(t['pose']) for t in saved['targets']} == {(-54, 10), (-36, 10)}
    for photo in saved['photos']:
        assert photo['data']['box'] == [.4, .2, .2, .6]
        assert photo['data']['verified'] is True
        assert photo['data']['centering_error_x'] <= .03
        assert photo['data']['centering_error_y'] <= .03
    assert [on for on, _ in lights] == [True, False, True, False]
    assert all(lights[i+1][1]-lights[i][1] >= 1.9 for i in (0, 2))
    frame_indices = [i for i, e in enumerate(trace) if e[0] == 'frame']
    assert len(frame_indices) == 6
    assert frame_indices[-1] < next(i for i, e in enumerate(trace) if e[0] == 'capture')
    for i, entry in enumerate(trace):
        if entry == ('light', True):
            assert trace[i-1][0] == 'perceive', 'light requires the result photo check'
    assert saved['result_summary']['returned_home'] is True
    assert (rt.vision.x, rt.vision.y) == (0, 0)
    assert sum(e['kind'] == 'returned_home' for e in saved['events']) == 1


@pytest.mark.parametrize('result,expected_failure', [
    ('empty', 'not_found'), ('medium', 'uncertain'), ('unavailable', 'recognition_unavailable'),
])
def test_body_detection_keeps_uncertainty_and_service_failure_separate(rig, result, expected_failure):
    from pi.visibot import TaskError
    from pi.vision_client import parse_task_intent
    rt, owner, old, trace, _ = rig
    owner.control(old['task_id'], dict(request_id='body-stop-old', action='stop'))
    rt.stream_positions = rt.paired_positions
    rt.capabilities['person'] = True
    task = owner.create(dict(request_id='body-create-failure', **parse_task_intent('识别房间全部人')))

    def perceive(data, goal, sequence, *args):
        assert goal['target_kind'] == 'person'
        if result == 'unavailable':
            raise TaskError('线上识别服务不可用')
        detections = [] if result == 'empty' else [dict(box=[.4, .2, .2, .6], confidence='medium')]
        return dict(sequence=sequence, detections=detections)

    rt.perception.perceive = perceive
    rt.start(task['task_id'])
    rt.thread.join(12)
    assert not rt.thread.is_alive()
    saved = owner.current(task['task_id'])
    assert saved['state'] == 'failed'
    assert saved['events'][-1]['data']['failure_type'] == expected_failure
    assert saved['photos'] == [] and rt.camera.captures == 0
    assert not [e for e in trace if e[0] == 'light']
