"""Field regressions using actual image evidence, with hardware/provider in tests only."""
import time

import numpy as np
import pytest
from PIL import Image, ImageDraw

from pi.visibot import TaskError
from pi.vision_geometry import similarity
from pi.vision_paired_scan import PairedScan, associated, photo_matches
from pi.vision_worker import Worker
from tests.test_visibot_paired_scan import rig  # noqa: F401 - shared test-only hardware fixture


def scene(box, *, background='white', swapped=False):
    """A textured target against a background that can change with parallax.

    Horizontal bands preserve the crop's color distribution for small detector
    x jitter. The surrounding background is deliberately independent of the
    target; it is not an identity marker and changes after camera movement.
    """
    image = Image.new('RGB', (640, 360), background)
    draw = ImageDraw.Draw(image)
    x, y, w, h = box
    colors = ('navy', 'blue', 'cyan', 'teal') if swapped else ('red', 'orange', 'yellow', 'red')
    for i, color in enumerate(colors):
        draw.rectangle((round((x-.02)*640), round((y+h*i/4)*360),
                        round((x+w+.02)*640), round((y+h*(i+1)/4)*360)), fill=color)
    return image


def evidence(image, rows):
    # evidence() itself only uses pixels; avoid initializing a cloud adapter.
    worker = Worker.__new__(Worker)
    return worker.evidence(np.asarray(image)[:, :, ::-1].copy(), rows)['detections']


def row(box, pose, sequence, *, background='white', confidence='high', swapped=False):
    result = evidence(scene(box, background=background, swapped=swapped),
                      [dict(box=box, confidence=confidence)])[0]
    return {**result, 'pose':pose, 'sequence':sequence, 'captured_at':time.time(),
            'sample_id':str(sequence), 'thumbnail':'test-only.jpg'}


def engine_for(rig):
    rt, owner, task, trace, peak = rig
    owner.begin(task['task_id'])
    rt.started = time.monotonic()
    rt.lease_until = time.monotonic()+30
    return PairedScan(rt, owner.current(task['task_id']), None)


def target_for(engine, rows):
    target = {**rows[0], 'target_id':'T001', 'status':'confirmed', 'views':len(rows),
              'paired_evidence':rows, 'supplement_count':0, 'photo_status':'pending',
              'lamp_state':'pending'}
    engine.targets.append(target)
    engine.owner.save_targets(engine.ident, engine.targets, engine.generation)
    return target


def install_photo(rig, rows, *, swapped=False):
    rt, owner, task, trace, peak = rig
    original = rt.camera.call
    photo_image = scene([.45, .42, .1, .16], background='blue', swapped=swapped)

    def camera(body):
        if body['action'] == 'photo_evidence':
            with Image.open(body['path']) as image:
                detections = evidence(image.convert('RGB'), body['detections'])
            return dict(detections=detections, sharpness=100, brightness=100)
        result = original(body)
        if body['action'] == 'capture':
            photo_image.save(body['path'], format='JPEG', quality=95)
        return result

    rt.camera.call = camera
    rt.perception.perceive = lambda data, goal, sequence, *a: {
        'sequence':sequence, 'detections':rows, 'provider':{'model':'test-only'}}


def paired_target(engine):
    rows = [row([.65,.42,.1,.16], [-60,10], 100),
            row([.3166666667,.42,.1,.16], [-40,10], 101)]
    assert associated(*rows, engine.r.calibration.profile)
    return target_for(engine, rows)


def test_medium_seed_does_not_pay_for_an_inherently_unusable_supplement(rig):
    engine = engine_for(rig)
    seed = row([.65,.42,.1,.16], [-60,10], 100, confidence='medium')
    target = target_for(engine, [seed])
    target['status'] = 'pending_pair'
    engine.state['samples'] = [dict(seed, status='done', point_index=0, detections=[seed])]
    rt, owner, task, trace, peak = rig
    # A high-confidence second image still cannot upgrade the original medium
    # exposure into two high independent views. Do not spend that paid request.
    rt.perception.perceive = lambda data, goal, sequence, *a: {
        'sequence':sequence, 'detections':[dict(box=seed['box'], confidence='high')]}
    engine.supplement(target)
    assert target['status'] == 'pending_confirmation'
    assert rt.model_requests == 0
    assert not [event for event in trace if event[0] == 'frame']


def test_centered_same_crop_survives_background_parallax_after_camera_pan(rig):
    engine = engine_for(rig)
    target = paired_target(engine)
    current = row([.45,.42,.1,.16], [-48,10], 102, background='blue')
    assert similarity(target['signature'], current['signature']) > .95
    assert similarity(target['context_signature'], current['context_signature']) < .9
    install_photo(rig, [dict(box=current['box'], confidence='high')])
    engine.verify_target(target)
    saved = engine.owner.current(engine.ident)
    assert len(saved['photos']) == 1
    assert saved['photos'][0]['data']['centering_error'] <= .03
    assert target['photo_status'] == 'verified'


@pytest.mark.parametrize('case', ['different_appearance', 'ambiguous', 'wrong_projection', 'low_confidence'])
def test_photo_association_keeps_rejection_boundaries(rig, case):
    engine = engine_for(rig)
    target = paired_target(engine)
    rows = [dict(box=[.45,.42,.1,.16], confidence='high')]
    if case == 'ambiguous':
        rows.append(dict(box=[.47,.42,.1,.16], confidence='high'))
    elif case == 'wrong_projection':
        rows[0]['box'] = [.7,.42,.1,.16]
    elif case == 'low_confidence':
        rows[0]['confidence'] = 'medium'
    install_photo(rig, rows, swapped=case == 'different_appearance')
    with pytest.raises(TaskError):
        engine.verify_target(target)
    rt, owner, task, trace, peak = rig
    assert not owner.current(task['task_id'])['photos']
    assert not [event for event in trace if event[0] == 'light']
    assert not list(rt.directory.glob('task_*.jpg'))


def test_clipped_paired_views_can_corroborate_a_full_centered_photo():
    calibration = dict(measured=True, fov_x=60, fov_y=40, x_sign=1, y_sign=-1)
    sources = [row([.8,.2,.2,.6], [-30,10], 100),
               row([.78,.2,.22,.6], [-30,10], 101)]
    current = row([.3,.2,.4,.6], [0,10], 102, background='blue')
    assert current['box'][2]/sources[0]['box'][2] == 2
    assert photo_matches(sources,[current],calibration) == [current]
    # A nearly invisible sliver cannot corroborate an arbitrary large target.
    slivers = [row([.98,.2,.02,.6], [-30,10], seq) for seq in (103,104)]
    assert photo_matches(slivers,[current],calibration) == []


def test_worker_pixel_correspondence_handles_real_same_pose_crop_jitter():
    rng = np.random.default_rng(42)
    image = np.full((360,640,3), 180, np.uint8)
    # A narrow multicolored patterned target: 4% cloud box jitter changes its
    # color mix substantially, although every scene pixel remains unchanged.
    for left, right, color in [(192,224,(30,30,220)), (224,256,(30,160,220)), (256,320,(220,40,30))]:
        noise = rng.integers(-30,31,(216,right-left,1))
        image[72:288,left:right] = np.clip(np.asarray(color)+noise,0,255)
    worker = Worker.__new__(Worker)
    detections = worker.evidence(image,[dict(box=box,confidence='high')
                                       for box in ([.3,.2,.2,.6],[.34,.2,.2,.6])])['detections']
    a, b = [{**d,'sequence':seq,'pose':[-30,10],'captured_at':time.time()}
            for d, seq in zip(detections,(105,106))]
    assert similarity(a['signature'],b['signature']) < .95
    assert associated(a,b,dict(measured=True,fov_x=60,fov_y=40,x_sign=1,y_sign=-1))
    assert a['region_features']['count'] >= 6
