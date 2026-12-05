"""Six snapshot search regressions. All camera/provider substitutes stay here."""
import time
from types import SimpleNamespace
import pytest
from pi.visibot import TaskError
from tests.test_visibot_runtime import execution


def calibration():
    return dict(mode='bounded',x=-50,y=0,x_min=-100,x_max=0,y_min=-5,y_max=20,
                x_sign=1,y_sign=-1,min_step=1,max_step=10,measured=False,range_confirmed=True,directions_confirmed=True)


def test_six_points_are_relative_to_home_and_never_expand_saved_bounds():
    from pi.vision_geometry import six_face_plan
    c=calibration();p=six_face_plan(c,{'x':-50,'y':0})
    assert p['requested']==[[-110,10],[-90,10],[-70,10],[-50,10],[-30,10],[-10,10]]
    assert p['positions']==[[-100,10],[-90,10],[-70,10],[-50,10],[-30,10],[-10,10]]
    assert p['limited'] and c==calibration()
    c['x_min']=-110
    p=six_face_plan(c,{'x':-50,'y':0})
    assert not p['limited'] and p['positions']==p['requested']


def test_six_point_plan_fails_before_movement_if_home_or_distinct_positions_missing():
    from pi.vision_geometry import six_face_plan
    with pytest.raises(ValueError):six_face_plan(calibration(),None)
    with pytest.raises(ValueError,match='6|六'):six_face_plan({**calibration(),'x_min':-55,'x_max':-45},{'x':-50,'y':0})


def test_response_estimate_uses_observed_gain_and_small_corrections_near_center():
    from pi.vision_geometry import PredictiveServo
    c=calibration();s=PredictiveServo()
    first=s.update(.30,0,-70,10,c)
    assert first['dx']>=10 and first['estimate_source']['x']=='coarse_probe'
    second=s.update(.20,0,-60,10,c)
    assert 10<=second['dx']<=20 and second['estimate_source']['x']=='observed_step_response'
    assert s.update(.06,0,-44,10,c)['dx']==2
    assert abs(s.update(-.03,0,-42,10,c)['dx'])==1
    assert s.update(.01,0,-43,10,c)['dx']==0
    assert PredictiveServo().update(.4,0,0,10,c)['dx']==0, 'never cross saved limit'


def setup_six(execution,confidence='high'):
    runtime,owner,old=execution
    owner.control(old['task_id'],{'request_id':'six-stop-prior','action':'stop'})
    runtime.vision.x=-50;runtime.vision.y=0;runtime.vision.default_center={'x':-50,'y':0}
    runtime.calibration.save(calibration())
    task=owner.create(dict(request_id='six-create-face',description='寻找一个人脸并定位居中',target_kind='face',quantity='single',framing_version=2))
    original=runtime.camera.call;moves=[];samples=[];recognitions=[]
    def execute(body,**kw):
        step=body['steps'][0];moves.append((step['direction'],step['angle']))
        assert step['angle']<=20
        axis='x' if step['direction'] in ('left','right') else 'y'
        setattr(runtime.vision,axis,getattr(runtime.vision,axis)+step['angle']*(1 if step['direction'] in ('right','up') else -1))
        assert -100<=runtime.vision.x<=0 and -5<=runtime.vision.y<=20
        return 'test-only'
    runtime.vision.execute=execute
    def camera(body):
        if body['action']=='snapshot_evidence':return {'detections':[{**d,'signature':[1,0],'context_signature':[1,0]} for d in body['detections']]}
        frame=original(body);frame['brightness']=100
        if body['action']=='frame' and len(samples)<6:
            samples.append((runtime.vision.x,runtime.vision.y,frame['sequence']))
        return frame
    runtime.camera.call=camera
    def perceive(image,goal,sequence,*a,**kw):
        assert len(samples)==6, 'do not wait for models between sample moves'
        index=next(i for i,s in enumerate(samples) if s[2]==sequence)
        recognitions.append(sequence)
        errors=[.25,.15,.08,.01,.18,.30]
        return {'sequence':sequence,'detections':[{'box':[.45+errors[index],.42,.1,.16],'confidence':confidence}],'provider':{'model':'test-only'}}
    runtime.perception.perceive=perceive
    return runtime,owner,task,moves,samples,recognitions


def test_six_snapshots_precede_model_work_and_best_sample_drives_estimated_finish(execution):
    runtime,owner,task,moves,samples,calls=setup_six(execution)
    runtime.start(task['task_id']);runtime.thread.join(8)
    saved=owner.current(task['task_id'])
    assert saved['state']=='completed',saved['events'][-3:]
    assert [(x,y) for x,y,_ in samples]==[(-100,10),(-90,10),(-70,10),(-50,10),(-30,10),(-10,10)]
    assert len(calls)==6 and any(angle==20 for _,angle in moves)
    selected=next(e for e in saved['events'] if e['kind']=='six_point_selected')
    assert selected['data']['sample_index']==4
    assert saved['targets'][0]['pose']==[-50,10], 'selected near-center sample needs no estimated correction'
    assert len([e for e in saved['events'] if e['kind']=='search_sample'])==6
    assert saved['photos']==[] and runtime.camera.captures==0
    assert saved['result_summary']['completion_basis']=='snapshot_estimated' and saved['result_summary']['succeeded']==1


def test_stop_during_six_point_sampling_cancels_later_samples_and_all_provider_requests(execution):
    runtime,owner,task,moves,samples,calls=setup_six(execution)
    old=runtime.camera.call
    def camera(body):
        result=old(body)
        if body['action']=='frame' and len(samples)==2:owner.halt({'request_id':'six-stop-sampling'})
        return result
    runtime.camera.call=camera
    runtime.start(task['task_id']);runtime.thread.join(4)
    assert owner.current(task['task_id'])['state']=='stopped'
    assert len(samples)==2 and calls==[] and runtime.camera.captures==0


def test_medium_only_six_point_candidate_waits_for_confirmation_without_photo(execution):
    runtime,owner,task,moves,samples,calls=setup_six(execution,'medium')
    runtime.start(task['task_id']);runtime.thread.join(6)
    saved=owner.current(task['task_id'])
    assert saved['state']=='awaiting_confirmation',saved['events'][-3:]
    assert len(samples)==len(calls)==6 and not saved['photos']


def test_late_six_point_analysis_after_stop_never_saves_candidate_or_moves(execution):
    from threading import Event
    runtime,owner,task,moves,samples,calls=setup_six(execution)
    entered=Event();release=Event();old=runtime.perception.perceive
    def perceive(*a,**kw):entered.set();release.wait(5);return old(*a,**kw)
    runtime.perception.perceive=perceive
    runtime.start(task['task_id']);assert entered.wait(4)
    owner.halt({'request_id':'six-stop-analysis'});count=len(moves);release.set();runtime.thread.join(4)
    saved=owner.current(task['task_id'])
    assert saved['state']=='stopped' and not saved['targets'] and not saved['photos']
    assert len(moves)==count


def test_large_correction_associates_only_one_appearance_and_direction_consistent_face(execution):
    runtime,owner,task,moves,samples,calls=setup_six(execution)
    target={'box':[.75,.42,.1,.16],'track_box':[.75,.42,.1,.16],'signature':[1,0],
            'search_strategy':'six_point_face','pending_motion':{'from':[-70,10],'to':[-50,10],'gain':{}}}
    runtime.vision.x=-50;runtime.vision.y=10
    shifted={'box':[.47,.42,.1,.16],'signature':[1,0],'confidence':'high'}
    frame={'detections':[shifted]}
    assert runtime.candidate(frame,target)==shifted
    assert 'pending_motion' not in target
    target.update(track_box=[.75,.42,.1,.16],pending_motion={'from':[-70,10],'to':[-50,10],'gain':{}})
    assert runtime.candidate({'detections':[shifted,{**shifted,'box':[.55,.42,.1,.16]}]},target) is None
    assert runtime.candidate({'detections':[{**shifted,'box':[.85,.42,.1,.16]}]},target) is None
    assert runtime.candidate({'detections':[{**shifted,'signature':[0,1]}]},target) is None


def test_learned_gain_predicts_large_turn_without_accepting_old_position(execution):
    runtime,owner,task,moves,samples,calls=setup_six(execution)
    runtime.vision.x=-50;runtime.vision.y=10
    target={'box':[.75,.42,.1,.16],'track_box':[.75,.42,.1,.16],'signature':[1,0],
            'search_strategy':'six_point_face','pending_motion':{'from':[-70,10],'to':[-50,10],'gain':{'x':.014}}}
    shifted={'box':[.47,.42,.1,.16],'signature':[1,0],'confidence':'high'}
    assert runtime.candidate({'detections':[{**shifted,'box':[.75,.42,.1,.16]}]},target) is None
    assert runtime.candidate({'detections':[shifted]},target)==shifted


@pytest.mark.parametrize('bad', [set(range(1,7)),{1,2}])
def test_six_point_provider_failures_are_explicit_and_partial_success_can_continue(execution,bad):
    runtime,owner,task,moves,samples,calls=setup_six(execution)
    old=runtime.perception.perceive
    def perceive(image,goal,sequence):
        index=next(i+1 for i,s in enumerate(samples) if s[2]==sequence)
        if index in bad:raise ValueError('线上识别请求失败')
        return old(image,goal,sequence)
    runtime.perception.perceive=perceive
    runtime.start(task['task_id']);runtime.thread.join(8)
    saved=owner.current(task['task_id'])
    scan=next(e for e in saved['events'] if e['kind']=='scan_complete')
    assert len(scan['data']['analysis_failures'])==len(bad)
    assert saved['state']==('failed' if len(bad)==6 else 'completed')
    if len(bad)==6:assert not saved['photos'] and '识别失败' in saved['events'][-1]['data']['reason']


def test_six_point_rejects_response_for_a_different_snapshot(execution):
    runtime,owner,task,moves,samples,calls=setup_six(execution)
    old=runtime.perception.perceive
    runtime.perception.perceive=lambda *a:{**old(*a),'sequence':-1}
    runtime.start(task['task_id']);runtime.thread.join(6)
    saved=owner.current(task['task_id'])
    assert saved['state']=='failed' and not saved['photos'] and not saved['targets']


def test_six_point_estimates_one_destination_without_live_fine_correction(execution):
    runtime,owner,task,moves,samples,calls=setup_six(execution)
    old=runtime.perception.perceive
    def perceive(*args):
        result=old(*args);index=next(i for i,s in enumerate(samples) if s[2]==args[2])
        result['detections'][0]['box']=[.45+(.28 if index==3 else .4),.42,.1,.16]
        return result
    runtime.perception.perceive=perceive
    camera=runtime.camera.call
    def live(body):
        result=camera(body)
        if body['action'] in ('frame','capture') and len(samples)==6:
            error=.28-(runtime.vision.x+50)*.014
            result['detections'][0]['box']=[.45+error,.42,.1,.16]
        return result
    runtime.camera.call=live
    runtime.start(task['task_id']);runtime.thread.join(8)
    saved=owner.current(task['task_id'])
    assert saved['state']=='completed',saved['events'][-3:]
    assert saved['targets'][0]['pose']==[-33,10] and saved['photos']==[]
    assert any(e['kind']=='estimated_position_reached' and e['data']['destination']==[-33,10] for e in saved['events'])
