"""Field edge crops must not abort a scan or expand confirmed motion bounds."""
import time

import pytest

from pi.visibot import TaskError
from pi.vision_geometry import snapshot_destination
from pi.vision_paired_scan import PairedScan, bounded_destination, snapshot_projection
from tests.test_visibot_paired_scan import rig  # noqa: F401


def boundary_engine(rig):
    rt, owner, task, trace, peak = rig
    rt.calibration.save(dict(mode='bounded',x=0,y=0,x_min=-110,x_max=10,y_min=-5,y_max=20,
                             x_sign=1,y_sign=-1,min_step=1,max_step=10,measured=False,
                             range_confirmed=True,directions_confirmed=True))
    owner.begin(task['task_id'])
    rt.started = time.monotonic()
    rt.lease_until = time.monotonic()+30
    engine = PairedScan(rt,owner.current(task['task_id']),None)
    sources = [dict(box=[.833,0,.167,height],pose=[-50,10],sequence=sequence,
                    captured_at=time.time(),confidence='high',signature=[1,0],context_signature=[1,0])
               for height,sequence in ((.344,100),(.394,101))]
    target = {**sources[0],'target_id':'T001','status':'confirmed','paired_evidence':sources,
              'photo_status':'pending','lamp_state':'pending','corrections':0}
    engine.targets.append(target)
    owner.save_targets(engine.ident,engine.targets,engine.generation)
    return engine,target


def test_field_edge_estimate_approaches_confirmed_boundary_and_still_requires_verified_photo(rig):
    engine,target = boundary_engine(rig)
    # These exact field boxes are legal; their nominal requested y=22/23 is not.
    with pytest.raises(ValueError):
        snapshot_destination(target['paired_evidence'][0],engine.r.calibration.profile)
    rt,owner,task,trace,peak = rig
    rt.perception.perceive = lambda data,goal,sequence,*a: {
        'sequence':sequence,'detections':[dict(box=[.4165,.328,.167,.344],confidence='high')]}
    engine.verify_target(target)
    saved = owner.current(engine.ident)
    estimate = next(event['data'] for event in saved['events'] if event['kind']=='paired_estimate')
    assert estimate['requested_destination'] == [-25,22]
    assert estimate['destination'] == [-25,20]
    assert estimate['bounded_destination'] is True
    assert target['photo_status'] == 'verified'
    assert saved['photos'][0]['data']['centering_error'] <= .03
    assert all(-110 <= event[1] <= 10 and -5 <= event[2] <= 20 for event in trace if event[0]=='move')


def test_unreachable_center_is_target_failure_then_finishes_and_returns_origin(rig):
    engine,target = boundary_engine(rig)
    rt,owner,task,trace,peak = rig
    rt.perception.perceive = lambda data,goal,sequence,*a: {
        'sequence':sequence,'detections':[dict(box=[.4165,.228,.167,.344],confidence='high')]}
    engine.process(target)
    assert target['status'] == 'failed'
    assert '范围' in target['reason'] or '边界' in target['reason']
    assert rt.camera.captures == 1, 'do not repeat a photo when correction cannot move safely'
    assert not owner.current(engine.ident)['photos']
    assert not [event for event in trace if event[0]=='light']
    engine.finish()
    saved = owner.current(engine.ident)
    assert saved['paired_scan']['returned_origin'] is True
    assert (rt.vision.x,rt.vision.y) == (0,0)
    assert saved['result_summary']['failed'] == 1
    assert all(-110 <= event[1] <= 10 and -5 <= event[2] <= 20 for event in trace if event[0]=='move')


def test_estimate_value_error_is_a_target_failure_not_an_unhandled_round_failure(rig):
    engine,target = boundary_engine(rig)
    def invalid_estimate(_):
        raise ValueError('invalid geometric estimate')
    engine.verify_target = invalid_estimate
    engine.process(target)
    assert target['status'] == 'failed'
    assert 'invalid geometric estimate' in target['reason']
    engine.finish()
    assert engine.owner.current(engine.ident)['paired_scan']['returned_origin'] is True


def test_value_error_does_not_hide_unknown_hardware_position_or_trigger_return(rig):
    engine,target = boundary_engine(rig)
    rt,owner,task,trace,peak = rig
    def uncertain_motion(_):
        rt.vision.last_error = 'hardware position unknown'
        raise ValueError('uncertain movement')
    engine.verify_target = uncertain_motion
    with pytest.raises(TaskError,match='运动状态未确认'):
        engine.process(target)
    assert not owner.current(engine.ident)['paired_scan']['returned_origin']
    assert not [event for event in trace if event[0] in ('move','light')]


@pytest.mark.parametrize('box', [[-.01,0,.1,.2], [.9,.2,.2,.3], [0,0,0,.2], [0,0,.2,float('nan')]])
def test_invalid_source_boxes_are_rejected_before_any_bounded_motion(rig, box):
    engine,target = boundary_engine(rig)
    source = {**target['paired_evidence'][0],'box':box}
    with pytest.raises(ValueError):
        snapshot_projection(source,engine.r.calibration.profile)
    assert not [event for event in rig[3] if event[0]=='move']


def test_clamping_all_axes_does_not_mutate_confirmed_calibration(rig):
    engine,target = boundary_engine(rig)
    calibration = dict(engine.r.calibration.profile)
    assert bounded_destination([-120,23],calibration) == [-110,20]
    assert bounded_destination([20,-15],calibration) == [10,-5]
    assert calibration == engine.r.calibration.profile
