import pytest

from pi.visibot import TaskError
from pi.vision_runtime import CalibrationInput
from tests.test_visibot_bounded import profile
from tests.test_visibot_runtime import execution


def test_scan_path_observes_at_each_ten_degree_stop_including_initial_travel():
    from pi.vision_geometry import scan_positions
    c=profile();c['max_step']=10
    points=scan_positions(c)
    assert points[0]==(-50,0)
    assert all(abs(x2-x1)<=10 and abs(y2-y1)<=10 for (x1,y1),(x2,y2) in zip(points,points[1:]))
    assert (-110,-10) in points and (10,30) in points


def test_alignment_adapts_coarse_fine_and_overshoot_independently_of_optics():
    from pi.vision_geometry import BoundedAlign
    c=CalibrationInput.model_validate({**profile(),'max_step':10}).model_dump()
    control=BoundedAlign()
    move=control.update(.30,.10,-50,0,c)
    assert (move['phase'],move['dx'],move['dy'])==('coarse_align',5,-2)
    move=control.update(.12,.05,-45,-2,c)
    assert (move['phase'],move['dx'],move['dy'])==('fine_align',2,-1)
    move=control.update(-.08,.01,-43,-3,c)
    assert move['dx']==-1 and move['dy']==0
    assert control.update(.04,0,-44,-3,c)['dx']==1
    assert control.update(.02,.02,-43,-3,c)['phase']=='stabilizing'


def test_alignment_never_exceeds_safety_range_or_legacy_step_cap():
    from pi.vision_geometry import BoundedAlign
    c=profile()
    move=BoundedAlign().update(.4,-.4,9,29,c)
    assert (move['dx'],move['dy'])==(1,1)
    move=BoundedAlign().update(.4,-.4,10,30,c)
    assert (move['dx'],move['dy'])==(0,0)
    move=BoundedAlign().update(.4,.4,-50,0,c)
    assert abs(move['dx'])<=2 and abs(move['dy'])<=2


def test_search_uses_ten_degree_commands_and_stop_cancels_remaining_travel(execution):
    runtime,owner,task=execution
    runtime.calibration.save({**profile(),'x':0,'x_min':-60,'x_max':60,'max_step':10})
    owner.begin(task['task_id']);task=owner.current(task['task_id'])
    runtime.lease_until=__import__('time').monotonic()+30
    runtime.started=__import__('time').monotonic()
    moves=[]
    def execute(body,**kwargs):
        step=body['steps'][0];moves.append(step)
        owner.vision.x+=step['angle']
        owner.halt({'request_id':'stop-phase-travel'})
        return 'test-only'
    owner.vision.execute=execute
    with pytest.raises(TaskError):
        runtime.move_to(task['task_id'],task['generation'],30,0,step_limit=10)
    assert [m['angle'] for m in moves]==[10]


@pytest.mark.parametrize('both_axes',[False,True])
def test_runtime_selects_coarse_then_fine_and_still_waits_for_stable_photo(execution,both_axes):
    runtime,owner,task=execution
    owner.control(task['task_id'],{'request_id':'phase-stop-old','action':'stop'})
    task=owner.create(dict(request_id='phase-face-create',description='人脸',target_kind='face',quantity='single'))
    runtime.capabilities['face']=True
    runtime.calibrate({**profile(),'x':0,'x_min':-60,'x_max':60,'y_min':-20 if both_axes else 0,'y_max':20 if both_axes else 0,'max_step':10})
    moves=[]
    def execute(body,**kwargs):
        step=body['steps'][0];moves.append(step['angle'])
        axis='x' if step['direction'] in ('right','left') else 'y'
        delta=step['angle']*(1 if step['direction'] in ('right','up') else -1)
        setattr(owner.vision,axis,getattr(owner.vision,axis)+delta)
        return 'test-only'
    owner.vision.execute=execute
    original=runtime.camera.call
    def camera(body):
        frame=original(body)
        frame['detections'][0]['box']=[.45+.32-owner.vision.x*.03,.42+(.32+owner.vision.y*.03 if both_axes else 0),.1,.16]
        return frame
    runtime.camera.call=camera
    runtime.start(task['task_id']);runtime.thread.join(15)
    saved=owner.current(task['task_id'])
    assert saved['state']=='completed',saved['events'][-3:]
    assert moves[0]==5 and 2 in moves and 1 in moves
    phases={e['data']['phase'] for e in saved['events'] if e['kind']=='motion_phase'}
    assert {'searching','coarse_align','fine_align','stabilizing'}<=phases
    assert saved['photos'][0]['data']['stable_seconds']>=2
