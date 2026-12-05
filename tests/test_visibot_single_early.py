"""Single-goal scheduling with the real owner; device doubles stay in tests."""
import threading
import time

import pytest

from tests.test_visibot_paired_scan import rig
from tests.test_visibot_stream_scan import stream_rig, wait_done


@pytest.fixture
def single_rig(stream_rig):
    rt,owner,task,trace,peak=stream_rig
    owner.control(task['task_id'],dict(request_id='single-stop-old',action='stop'))
    task=owner.create(dict(request_id='single-fast-create',description='一个杯子',target_kind='bottle',
                           quantity='single',framing_version=2,execution_mode='scan_then_align'))
    rt.vision.x=-60;rt.vision.y=10
    # Remove the fixture's artificial two-call barrier: real responses can
    # finish before another camera exposure exists.
    def perceive(data,goal,sequence,*args):
        trace.append(('perceive',sequence))
        source=next((e for e in trace if e[0]=='frame' and e[3]==sequence),None)
        if source and source[1] in (-60,-40):
            ex=(-48-source[1])/60
            detections=[dict(box=[.45+ex,.42,.1,.16],confidence='high')]
        elif source:detections=[]
        else:detections=[dict(box=[.45,.42,.1,.16],confidence='high')]
        return dict(sequence=sequence,detections=detections)
    rt.perception.perceive=perceive
    return rt,owner,task,trace,peak


def test_explicit_single_finishes_after_near_pair_with_full_photo_light_home_proof(single_rig):
    rt,owner,task,trace,peak=single_rig
    saved=wait_done(single_rig)
    assert saved['state']=='completed',saved['events'][-5:]
    assert len([e for e in trace if e[0]=='frame'])==2
    assert saved['paired_scan']['version']==3
    assert saved['photos'][0]['data']['centering_error_x']<=.03
    assert saved['photos'][0]['data']['centering_error_y']<=.03
    signals=[e for e in saved['events'] if e['kind']=='paired_signal_settled']
    assert len(signals)==1 and signals[0]['data']['seconds']==2 and signals[0]['data']['off_confirmed']
    assert [e for e in trace if e[0]=='light']==[('light',True),('light',False)]
    assert (rt.vision.x,rt.vision.y)==(0,0)
    assert saved['result_summary']['returned_home']
    scan=next(e['data'] for e in saved['events'] if e['kind']=='scan_complete')
    assert scan['early_exit'] and scan['covered']==2 and scan['total']==6


def test_single_samples_actual_current_pose_before_any_scan_motion(single_rig):
    rt,owner,task,trace,peak=single_rig
    rt.vision.x=-50;rt.vision.y=5
    rt.perception.perceive=lambda data,goal,sequence,*a:dict(sequence=sequence,detections=[])
    saved=wait_done(single_rig)
    assert trace[0][:3]==('frame',-50,5)
    assert len([e for e in trace if e[0]=='frame'])==7
    assert saved['state']=='failed' and not saved['photos']
    assert saved['paired_scan']['checked']==saved['paired_scan']['total']==7
    assert not next(e['data'] for e in saved['events'] if e['kind']=='scan_complete')['early_exit']


def test_uncertain_single_candidate_continues_search_without_lighting(single_rig):
    rt,owner,task,trace,peak=single_rig
    original=rt.perception.perceive
    def medium(*args):
        result=original(*args)
        for row in result['detections']:row['confidence']='medium'
        return result
    rt.perception.perceive=medium
    saved=wait_done(single_rig)
    assert len([e for e in trace if e[0]=='frame'])==6
    assert saved['state']=='failed' and not saved['photos']
    assert not any(e[0]=='light' for e in trace)


def test_stop_while_single_pair_pending_never_aligns_or_returns(single_rig):
    rt,owner,task,trace,peak=single_rig
    entered=threading.Event();release=threading.Event();original=rt.perception.perceive
    def blocked(*args):
        entered.set();assert release.wait(4)
        return original(*args)
    rt.perception.perceive=blocked
    rt.start(task['task_id'])
    try:
        assert entered.wait(2)
        owner.halt(dict(request_id='stop-fast-pair'))
    finally:release.set();rt.thread.join(5)
    saved=owner.current(task['task_id'])
    assert saved['state']=='stopped'
    assert not saved['photos'] and not any(e[0]=='light' for e in trace)
    assert not any(e['kind']=='returned_home' for e in saved['events'])


def test_pause_after_first_pair_settles_resumes_without_new_scan_or_duplicate_photo(single_rig):
    rt,owner,task,trace,peak=single_rig
    original=owner.record;paused=threading.Event()
    def record(ident,kind,data=None,**kwargs):
        result=original(ident,kind,data,**kwargs)
        if kind=='stream_analysis' and data['checked']==2 and not paused.is_set():
            paused.set();owner.control(ident,dict(request_id='single-pause-pair',action='pause'))
        return result
    owner.record=record
    saved=wait_done(single_rig)
    assert saved['state']=='paused' and len([e for e in trace if e[0]=='frame'])==2
    owner.control(task['task_id'],dict(request_id='single-resume-pair',action='resume'))
    saved=wait_done(single_rig)
    assert saved['state']=='completed' and len([e for e in trace if e[0]=='frame'])==2
    assert rt.camera.captures==1 and sum(e['kind']=='paired_signal_settled' for e in saved['events'])==1


def test_pause_after_photo_commit_does_not_retake_or_duplicate_light(single_rig):
    rt,owner,task,trace,peak=single_rig
    original=owner.save_photo;paused=threading.Event()
    def photo(*args):
        result=original(*args)
        if not paused.is_set():
            paused.set();owner.control(task['task_id'],dict(request_id='single-pause-photo',action='pause'))
        return result
    owner.save_photo=photo
    saved=wait_done(single_rig)
    assert saved['state']=='paused' and rt.camera.captures==1
    owner.control(task['task_id'],dict(request_id='single-resume-photo',action='resume'))
    saved=wait_done(single_rig)
    assert saved['state']=='completed' and rt.camera.captures==1
    assert [e for e in trace if e[0]=='light']==[('light',True),('light',False)]


def test_existing_version_two_single_checkpoint_keeps_six_position_strategy(single_rig):
    from pi.vision_stream_scan import ScanThenAlign
    rt,owner,task,trace,peak=single_rig
    owner.begin(task['task_id']);rt.started=time.monotonic();rt.lease_until=time.monotonic()+30
    ScanThenAlign(rt,owner.current(task['task_id']),None)
    owner.control(task['task_id'],dict(request_id='single-old-pause',action='pause'))
    owner.control(task['task_id'],dict(request_id='single-old-resume',action='resume'))
    saved=wait_done(single_rig)
    assert saved['state']=='completed' and saved['paired_scan']['version']==2
    assert len([e for e in trace if e[0]=='frame'])==6


def test_result_photo_with_wrong_target_never_lights_and_continues_plan(single_rig):
    rt,owner,task,trace,peak=single_rig
    original=rt.perception.perceive
    def reject_photo(data,goal,sequence,*args):
        result=original(data,goal,sequence,*args)
        if not any(e[0]=='frame' and e[3]==sequence for e in trace):result['detections']=[]
        return result
    rt.perception.perceive=reject_photo
    saved=wait_done(single_rig)
    assert saved['state']=='failed' and not saved['photos']
    assert len([e for e in trace if e[0]=='frame'])==6
    assert not any(e[0]=='light' for e in trace)
    assert saved['result_summary']['returned_home']


def test_single_failed_supplement_is_not_replayed_by_later_empty_batches(single_rig):
    rt,owner,task,trace,peak=single_rig
    seen_first=False
    def first_only(data,goal,sequence,*args):
        nonlocal seen_first
        source=next((e for e in trace if e[0]=='frame' and e[3]==sequence),None)
        first=source and source[1]==-60 and not seen_first
        if first:seen_first=True
        return dict(sequence=sequence,detections=[dict(box=[.45,.42,.1,.16],confidence='high')] if first else [])
    rt.perception.perceive=first_only
    saved=wait_done(single_rig)
    supplements=[e for e in saved['events'] if e['kind']=='paired_sample' and e['data']['purpose']=='supplement']
    assert len(supplements)==1,'later batches reset the same candidate supplement budget'
    assert saved['state']=='failed' and saved['events'][-1]['data']['failure_type']=='uncertain'
    assert len(saved['targets'])==1 and saved['targets'][0]['target_id']=='T001'
    assert not saved['photos'] and not any(e[0]=='light' for e in trace)


def test_resume_with_expired_settled_scan_is_not_reported_as_no_target(single_rig):
    from pi.visibot import encode
    rt,owner,task,trace,peak=single_rig
    rt.perception.perceive=lambda data,goal,sequence,*args:dict(sequence=sequence,detections=[])
    original=owner.record;paused=threading.Event()
    def record(ident,kind,data=None,**kwargs):
        result=original(ident,kind,data,**kwargs)
        if kind=='stream_analysis' and data['checked']==6 and not paused.is_set():
            paused.set();owner.control(ident,dict(request_id='single-pause-last-pair',action='pause'))
        return result
    owner.record=record
    saved=wait_done(single_rig)
    assert saved['state']=='paused'
    progress=saved['paired_scan']
    for sample in progress['samples']:sample['captured_at']-=121
    with owner.store.connect() as con:
        con.execute('UPDATE task_progress SET data=? WHERE task_id=?',(encode(progress),task['task_id']))
    owner.control(task['task_id'],dict(request_id='single-resume-stale',action='resume'))
    saved=wait_done(single_rig)
    assert saved['state']=='failed' and saved['events'][-1]['data']['failure_type']=='recognition_unavailable'
    assert saved['paired_scan']['checked']==0
    assert len([e for e in trace if e[0]=='frame'])==6
    assert not saved['photos'] and not any(e[0]=='light' for e in trace)
