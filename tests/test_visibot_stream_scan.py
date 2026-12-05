"""Six-position streaming schedule; all device/provider doubles stay in tests."""
import threading
import time

import pytest

from tests.test_visibot_paired_scan import rig
from pi.visibot import TaskError


@pytest.fixture
def stream_rig(rig):
    rt,owner,old,trace,peak=rig
    owner.control(old['task_id'],dict(request_id='stream-stop-paired',action='stop'))
    rt.stream_positions=rt.paired_positions
    task=owner.create(dict(request_id='stream-create',description='找全部杯子',target_kind='bottle',quantity='all',
                           framing_version=2,execution_mode='scan_then_align'))
    yield rt,owner,task,trace,peak


def wait_done(rig,timeout=15):
    rt,owner,task,trace,peak=rig
    rt.start(task['task_id']);rt.thread.join(timeout)
    assert not rt.thread.is_alive()
    return owner.current(task['task_id'])


def test_stream_executor_exists_as_a_new_versioned_schedule():
    from pi.vision_stream_scan import MODE,ScanThenAlign
    from pi.vision_paired_scan import PairedScan
    assert MODE=='scan_then_align' and issubclass(ScanThenAlign,PairedScan)


def test_each_sample_is_submitted_immediately_and_six_capture_does_not_wait_for_first_pair(stream_rig):
    rt,owner,task,trace,peak=stream_rig
    release=threading.Event();started=threading.Event();old=rt.perception.perceive
    old_camera=rt.camera.call;thread_ids=[]
    def camera(body):
        thread_ids.append(threading.get_ident())
        result=old_camera(body)
        if body['action']=='frame' and len([e for e in trace if e[0]=='frame'])==2:
            assert started.wait(1),'first image was not submitted until a later image'
        if body['action']=='frame' and len([e for e in trace if e[0]=='frame'])==6:release.set()
        return result
    def blocked(data,goal,sequence,*args):
        trace.append(('upload_started',sequence))
        started.set();assert release.wait(4),'scheduler waited for a pair before capturing six'
        return old(data,goal,sequence,*args)
    rt.camera.call=camera;rt.perception.perceive=blocked
    saved=wait_done(stream_rig)
    assert saved['state']=='completed',saved['events'][-6:]
    frames=[i for i,e in enumerate(trace) if e[0]=='frame']
    requests=[i for i,e in enumerate(trace) if e[0]=='perceive']
    assert len(frames)==6 and len(requests)>=6
    assert next(i for i,e in enumerate(trace) if e[0]=='upload_started')<frames[1]
    assert peak()==2
    assert frames[-1]<next(i for i,e in enumerate(trace) if e[0]=='capture')
    assert len(set(thread_ids))==1,'background upload workers must never use camera hardware'
    assert saved['paired_scan']['version']==2 and saved['paired_scan']['schedule']=='scan_then_align'
    assert saved['result_summary']['returned_home'] is True and saved['result_summary']['returned_origin'] is False
    assert sum(e['kind']=='scan_complete' for e in saved['events'])==1


def test_sixth_response_blocks_all_alignment_and_early_return_even_for_single(stream_rig):
    rt,owner,task,trace,peak=stream_rig
    from pi.visibot import encode
    with owner.store.connect() as con:
        con.execute('UPDATE tasks SET payload=? WHERE id=?',(encode({**task['goal'],'quantity':'single'}),task['task_id']))
    sixth_entered=threading.Event();release=threading.Event();original=rt.perception.perceive
    def slow_sixth(data,goal,sequence,*args):
        source=next((f for f in trace if f[0]=='frame' and f[3]==sequence),None)
        if source and source[1]==40:sixth_entered.set();release.wait(5)
        return original(data,goal,sequence,*args)
    rt.perception.perceive=slow_sixth
    rt.start(task['task_id']);assert sixth_entered.wait(5)
    assert len([e for e in trace if e[0]=='frame'])==6
    assert not [e for e in trace if e[0] in ('capture','light')]
    assert (rt.vision.x,rt.vision.y)==(40,10),'must stay at sixth point pending its response'
    assert not any(e['kind']=='scan_complete' for e in owner.current(task['task_id'])['events'])
    release.set();rt.thread.join(12)
    saved=owner.current(task['task_id'])
    assert saved['state']=='completed' and rt.camera.captures==1
    assert sum(e['kind']=='returned_home' for e in saved['events'])==1


def test_stop_during_pending_scan_cancels_queued_requests_without_alignment_or_return(stream_rig):
    rt,owner,task,trace,peak=stream_rig
    entered=threading.Event();release=threading.Event();calls=[]
    def slow(data,goal,sequence,*a):
        calls.append(sequence);entered.set();release.wait(5)
        return dict(sequence=sequence,detections=[])
    rt.perception.perceive=slow
    rt.start(task['task_id']);assert entered.wait(2)
    deadline=time.monotonic()+4
    while owner.current(task['task_id'])['paired_scan']['cursor']<6 and time.monotonic()<deadline:time.sleep(.01)
    owner.halt(dict(request_id='stream-stop-pending'));release.set();rt.thread.join(3)
    saved=owner.current(task['task_id'])
    assert saved['state']=='stopped' and len(calls)<=2
    assert rt.camera.captures==0 and not [e for e in trace if e[0]=='light']
    assert not any(e['kind']=='returned_home' for e in saved['events'])


def test_global_three_views_of_one_target_emit_one_track_not_two(stream_rig):
    rt,owner,task,trace,peak=stream_rig
    rt.stream_positions=lambda:[[-60,10],[-40,10],[-50,10],[-20,10],[0,10],[20,10]]
    def perceive(data,goal,sequence,*args):
        source=next((e for e in trace if e[0]=='frame' and e[3]==sequence),None)
        if source and source[1] in (-60,-40,-50):
            ex=(-48-source[1])/60;ds=[dict(box=[.45+ex,.42,.1,.16],confidence='high')]
        elif source:ds=[]
        else:ds=[dict(box=[.45,.42,.1,.16],confidence='high')]
        trace.append(('perceive',sequence))
        return dict(sequence=sequence,detections=ds)
    rt.perception.perceive=perceive
    saved=wait_done(stream_rig)
    assert saved['state']=='completed',saved['events'][-5:]
    assert len(saved['targets'])==len(saved['photos'])==rt.camera.captures==1
    assert saved['targets'][0]['views']==3
    assert len(saved['targets'][0]['scan_evidence'])==3
    assert [e for e in trace if e[0]=='light']==[('light',True),('light',False)]


def test_medium_first_view_is_retained_as_uncertainty_not_dropped(stream_rig):
    rt,owner,task,trace,peak=stream_rig
    def medium(data,goal,sequence,*args):
        source=next((e for e in trace if e[0]=='frame' and e[3]==sequence),None)
        ds=[dict(box=[.45,.42,.1,.16],confidence='medium')] if source and source[1]==-60 else []
        return dict(sequence=sequence,detections=ds)
    rt.perception.perceive=medium
    saved=wait_done(stream_rig)
    assert saved['state']=='failed' and saved['result_summary']['outcome']=='failed'
    assert len(saved['targets'])==1 and saved['targets'][0]['status']=='pending_confirmation'
    assert saved['targets'][0]['confidence']=='medium' and rt.camera.captures==0
    assert not [e for e in saved['events'] if e['kind']=='paired_sample' and e['data']['purpose']=='supplement']
    assert saved['result_summary']['returned_home'] is True


def test_lone_high_view_gets_only_one_supplement_after_six_scan_results(stream_rig):
    rt,owner,task,trace,peak=stream_rig
    def one_view(data,goal,sequence,*args):
        source=next((e for e in trace if e[0]=='frame' and e[3]==sequence),None)
        ds=[dict(box=[.45,.42,.1,.16],confidence='high')] if source and source[1]==-60 else []
        if not source:ds=[dict(box=[.45,.42,.1,.16],confidence='high')]
        trace.append(('perceive',sequence))
        return dict(sequence=sequence,detections=ds)
    rt.perception.perceive=one_view
    saved=wait_done(stream_rig)
    assert saved['state']=='completed',saved['events'][-5:]
    samples=[e for e in saved['events'] if e['kind']=='paired_sample']
    assert len(samples)==7 and all(e['data']['purpose']=='scan' for e in samples[:6])
    assert samples[-1]['data']['purpose']=='supplement'
    assert saved['targets'][0]['supplement_count']==1 and len(saved['photos'])==1
    complete=next(e['sequence'] for e in saved['events'] if e['kind']=='scan_complete')
    assert complete<samples[-1]['sequence']


def test_per_sample_total_deadline_discards_late_provider_results_and_keeps_two_real_slots(stream_rig,monkeypatch):
    import pi.vision_stream_scan as module
    rt,owner,task,trace,peak=stream_rig
    monkeypatch.setattr(module,'REQUEST_TIMEOUT',.2)
    monkeypatch.setattr(module,'SCAN_TIMEOUT',.6)
    fast_sample_waits(rt)
    release=threading.Event();active=0;maximum=0;lock=threading.Lock();calls=[]
    def slow(data,goal,sequence,*args):
        nonlocal active,maximum
        with lock:active+=1;maximum=max(maximum,active);calls.append(sequence)
        try:release.wait(5);return dict(sequence=sequence,detections=[dict(box=[.45,.42,.1,.16],confidence='high')])
        finally:
            with lock:active-=1
    rt.perception.perceive=slow
    saved=wait_done(stream_rig,timeout=6)
    assert saved['state']=='failed' and len(saved['paired_scan']['recognition_failures'])==6
    assert len(calls)<=2 and maximum<=2 and active>=1
    assert saved['paired_scan']['checked']==0 and rt.camera.captures==0
    samples=saved['paired_scan']['samples']
    assert any(s.get('timeout_phase')=='request' for s in samples)
    assert any(s.get('timeout_phase')=='scan' for s in samples)
    before=len(trace);release.set();time.sleep(.1)
    assert len(trace)==before and not saved['photos']
    assert saved['events'][-1]['data']['failure_type']=='recognition_unavailable'


def test_pause_resume_reuses_finished_lanes_and_never_recaptures_existing_scan_images(stream_rig):
    rt,owner,task,trace,peak=stream_rig
    calls=[];paused=threading.Event();record=owner.record
    def perceive(data,goal,sequence,*args):calls.append(sequence);return dict(sequence=sequence,detections=[])
    def pause_after_one(ident,kind,data=None,**kwargs):
        result=record(ident,kind,data,**kwargs)
        if kind=='stream_analysis' and data['status']=='done' and not paused.is_set():
            paused.set();owner.control(ident,dict(request_id='stream-pause-one-lane',action='pause'))
        return result
    owner.record=pause_after_one;rt.perception.perceive=perceive
    saved=wait_done(stream_rig)
    assert saved['state']=='paused' and 0<saved['paired_scan']['cursor']<6
    done=next(s['sequence'] for s in saved['paired_scan']['samples'] if s['status']=='done')
    owner.control(task['task_id'],dict(request_id='stream-resume-one-lane',action='resume'))
    rt.start(task['task_id']);rt.thread.join(8)
    saved=owner.current(task['task_id'])
    assert saved['state']=='failed' and saved['result_summary']['outcome']=='not_found'
    assert calls.count(done)==1 and len([e for e in trace if e[0]=='frame'])==6
    assert saved['paired_scan']['checked']==6
    assert sum(e['kind']=='scan_complete' for e in saved['events'])==1


def test_camera_stream_failure_stops_sampling_without_return_or_lighting(stream_rig):
    rt,owner,task,trace,peak=stream_rig
    original=rt.camera.call
    def interrupted(body):
        if body['action']=='frame' and len([e for e in trace if e[0]=='frame'])==2:
            raise TaskError('test stream disconnected')
        return original(body)
    rt.camera.call=interrupted
    rt.perception.perceive=lambda data,goal,sequence,*a:dict(sequence=sequence,detections=[])
    saved=wait_done(stream_rig)
    assert saved['state']=='failed' and not saved['photos']
    assert not any(e['kind'] in ('scan_complete','returned_home','returning_home') for e in saved['events'])
    assert not [e for e in trace if e[0]=='light']


def test_pause_at_global_scan_boundary_does_not_duplicate_scan_complete(stream_rig,monkeypatch):
    from pi.vision_stream_scan import ScanThenAlign
    rt,owner,task,trace,peak=stream_rig
    rt.perception.perceive=lambda data,goal,sequence,*a:dict(sequence=sequence,detections=[])
    original=ScanThenAlign.scan_complete;paused=threading.Event()
    def pause_after_commit(engine):
        result=original(engine)
        if not paused.is_set():
            paused.set();owner.control(task['task_id'],dict(request_id='stream-pause-complete',action='pause'))
        return result
    monkeypatch.setattr(ScanThenAlign,'scan_complete',pause_after_commit)
    saved=wait_done(stream_rig)
    assert saved['state']=='paused'
    assert sum(e['kind']=='scan_complete' for e in saved['events'])==1
    before=len([e for e in trace if e[0]=='frame'])
    owner.control(task['task_id'],dict(request_id='stream-resume-complete',action='resume'))
    rt.start(task['task_id']);rt.thread.join(5)
    saved=owner.current(task['task_id'])
    assert saved['state']=='failed' and saved['result_summary']['outcome']=='not_found'
    assert len([e for e in trace if e[0]=='frame'])==before==6
    assert sum(e['kind']=='scan_complete' for e in saved['events'])==1


def install_two_targets(stream_rig):
    rt,owner,task,trace,peak=stream_rig
    rt.stream_positions=lambda:[[-40,10],[-20,10],[-30,10],[-10,10],[0,10],[20,10]]
    original_camera=rt.camera.call
    def camera(body):
        if body['action'] in ('snapshot_evidence','photo_evidence'):
            return dict(detections=[{**d,'signature':[1,0] if d['marker']=='A' else [0,1],
                                    'context_signature':[1,0] if d['marker']=='A' else [0,1]} for d in body['detections']],
                        sharpness=100,brightness=100)
        return original_camera(body)
    def perceive(data,goal,sequence,*args):
        source=next((e for e in trace if e[0]=='frame' and e[3]==sequence),None)
        x=source[1] if source else rt.vision.x
        rows=[]
        for marker,bearing in [('A',-30),('B',-18)]:
            ex=(bearing-x)/60
            if -.4<=ex<=.4:rows.append(dict(box=[.45+ex,.42,.1,.16],confidence='high',marker=marker))
        return dict(sequence=sequence,detections=rows)
    rt.camera.call=camera;rt.perception.perceive=perceive


def test_multiple_targets_all_complete_before_the_only_home_return(stream_rig):
    rt,owner,task,trace,peak=stream_rig
    install_two_targets(stream_rig)
    saved=wait_done(stream_rig)
    assert saved['state']=='completed',saved['events'][-5:]
    assert len(saved['targets'])==len(saved['photos'])==rt.camera.captures==2
    kinds=[e['kind'] for e in saved['events']]
    assert kinds.count('scan_complete')==kinds.count('returned_home')==1
    assert kinds.index('scan_complete')<kinds.index('photo_verified')
    returning=kinds.index('returning_home')
    assert sum(kind=='paired_signal_settled' for kind in kinds[:returning])==2
    assert len([e for e in trace if e[0]=='frame'])==6


def test_scan_and_return_use_frozen_saved_center_instead_of_actual_start(stream_rig):
    rt,owner,task,trace,peak=stream_rig
    rt.vision.default_center=dict(x=10,y=0)
    del rt.stream_positions
    original=rt.camera.call
    def change_home(body):
        result=original(body)
        if body['action']=='frame':rt.vision.default_center=dict(x=20,y=0)
        return result
    rt.camera.call=change_home
    rt.perception.perceive=lambda data,goal,sequence,*a:dict(sequence=sequence,detections=[])
    saved=wait_done(stream_rig)
    assert [e[1] for e in trace if e[0]=='frame']==[-50,-30,-10,10,30,50]
    assert saved['paired_scan']['return_pose']==[10,0] and (rt.vision.x,rt.vision.y)==(10,0)
    assert saved['result_summary']['returned_home'] and not saved['result_summary']['returned_origin']


def test_missing_saved_center_rejects_before_start_or_movement(stream_rig):
    rt,owner,task,trace,peak=stream_rig
    rt.vision.default_center=None;del rt.stream_positions
    with pytest.raises(TaskError,match='中位|回正|保存'):rt.start(task['task_id'])
    assert trace==[] and owner.current(task['task_id'])['state']=='queued'


def test_expired_fast_lane_at_global_judgment_is_failure_not_not_found(stream_rig,monkeypatch):
    from pi.vision_stream_scan import ScanThenAlign
    rt,owner,task,trace,peak=stream_rig
    rt.perception.perceive=lambda data,goal,sequence,*a:dict(sequence=sequence,detections=[])
    original=ScanThenAlign._expire_settled;aged=threading.Event()
    def age_one(engine):
        if not aged.is_set():
            aged.set();engine.state['samples'][0]['captured_at']-=121
        return original(engine)
    monkeypatch.setattr(ScanThenAlign,'_expire_settled',age_one)
    saved=wait_done(stream_rig)
    assert saved['state']=='failed' and saved['result_summary']['outcome']=='failed'
    assert saved['paired_scan']['checked']==5
    assert saved['paired_scan']['recognition_failures']
    assert saved['events'][-1]['data']['failure_type']=='recognition_unavailable'


def test_pause_then_resume_while_old_provider_calls_are_alive_keeps_global_two_slots(stream_rig):
    rt,owner,task,trace,peak=stream_rig
    release=threading.Event();both_started=threading.Event();calls=[];active=0;maximum=0;guard=threading.Lock()
    def provider(data,goal,sequence,*args):
        nonlocal active,maximum
        with guard:
            calls.append(sequence);active+=1;maximum=max(maximum,active)
            if len(calls)==2:both_started.set()
            old=len(calls)<=2
        try:
            if old:release.wait(6)
            return dict(sequence=sequence,detections=[])
        finally:
            with guard:active-=1
    rt.perception.perceive=provider
    rt.start(task['task_id']);assert both_started.wait(3)
    deadline=time.monotonic()+4
    while owner.current(task['task_id'])['paired_scan']['cursor']<6 and time.monotonic()<deadline:time.sleep(.01)
    owner.control(task['task_id'],dict(request_id='stream-pause-two-live',action='pause'))
    rt.thread.join(3);assert not rt.thread.is_alive()
    owner.control(task['task_id'],dict(request_id='stream-resume-two-live',action='resume'))
    rt.start(task['task_id']);time.sleep(.2)
    assert len(calls)==active==maximum==2,'new generation must wait for actual old requests to finish'
    release.set();rt.thread.join(7)
    saved=owner.current(task['task_id'])
    assert saved['state']=='failed' and saved['result_summary']['outcome']=='not_found'
    assert maximum==2 and len([e for e in trace if e[0]=='frame'])==6
    assert saved['paired_scan']['checked']==6
    assert sum(e['kind']=='scan_complete' for e in saved['events'])==1


def test_single_success_leaves_other_global_candidates_unselected_without_partial_result(stream_rig):
    from pi.visibot import encode
    rt,owner,task,trace,peak=stream_rig
    with owner.store.connect() as con:
        con.execute('UPDATE tasks SET payload=? WHERE id=?',(encode({**task['goal'],'quantity':'single'}),task['task_id']))
    install_two_targets(stream_rig)
    saved=wait_done(stream_rig)
    assert saved['state']=='completed' and saved['result_summary']['outcome']=='success'
    assert len(saved['targets'])==2 and [t['status'] for t in saved['targets']]==['completed','rejected']
    assert saved['targets'][1]['scan_evidence'] and '未选取' in saved['targets'][1]['reason']
    assert rt.camera.captures==len(saved['photos'])==1
    assert len([e for e in trace if e[0]=='frame'])==6
    assert [e for e in trace if e[0]=='light']==[('light',True),('light',False)]
    assert saved['result_summary']['skipped']==1


def install_background_change_target(stream_rig):
    rt,owner,task,trace,peak=stream_rig
    rt.stream_positions=lambda:[[-40,10],[-20,10],[0,10],[10,10],[20,10],[40,10]]
    original=rt.camera.call
    def camera(body):
        if body['action'] in ('snapshot_evidence','photo_evidence'):
            return dict(detections=[{**d,'signature':[1,0],
                        'context_signature':[1,0] if d['view']==-40 else [0,1]} for d in body['detections']],
                        sharpness=100,brightness=100)
        return original(body)
    def perceive(data,goal,sequence,*args):
        source=next((e for e in trace if e[0]=='frame' and e[3]==sequence),None)
        x=source[1] if source else rt.vision.x
        rows=[]
        if not source or x in (-40,-20):
            rows=[dict(box=[.45+(-30-x)/60,.42,.1,.16],confidence='high',view=x)]
        return dict(sequence=sequence,detections=rows)
    rt.camera.call=camera;rt.perception.perceive=perceive


def test_background_change_does_not_photograph_and_signal_same_stationary_target_twice(stream_rig):
    rt,owner,task,trace,peak=stream_rig
    install_background_change_target(stream_rig)
    saved=wait_done(stream_rig)
    assert len(saved['photos'])==rt.camera.captures==1,'same completed region must not be captured/signaled twice'
    assert [t['status'] for t in saved['targets']]==['completed','pending_confirmation']
    assert '重复' in saved['targets'][1]['reason']
    assert [e for e in trace if e[0]=='light']==[('light',True),('light',False)]
    assert saved['result_summary']['succeeded']==1 and saved['result_summary']['outcome']=='partial'


def test_duplicate_guard_keeps_real_photo_evidence_across_pause_after_photo_commit(stream_rig):
    rt,owner,task,trace,peak=stream_rig
    install_background_change_target(stream_rig)
    original=owner.save_photo;paused=threading.Event()
    def pause_after_commit(ident,target,name,data,generation):
        result=original(ident,target,name,data,generation)
        if not paused.is_set():
            paused.set();owner.control(ident,dict(request_id='stream-pause-photo-commit',action='pause'))
        return result
    owner.save_photo=pause_after_commit
    saved=wait_done(stream_rig)
    assert saved['state']=='paused' and len(saved['photos'])==rt.camera.captures==1
    assert not saved['targets'][0].get('latest_evidence')
    owner.control(task['task_id'],dict(request_id='stream-resume-photo-commit',action='resume'))
    rt.start(task['task_id']);rt.thread.join(10)
    saved=owner.current(task['task_id'])
    assert len(saved['photos'])==rt.camera.captures==1
    assert [t['status'] for t in saved['targets']]==['completed','pending_confirmation']
    evidence=saved['photos'][0]['data']['photo_evidence']
    assert saved['targets'][0]['latest_evidence']==evidence
    assert evidence['pose']==[-30,10] and (rt.vision.x,rt.vision.y)==(0,0)
    assert [e for e in trace if e[0]=='light']==[('light',True),('light',False)]


def fast_sample_waits(rt):
    original=rt.closed.wait
    rt.closed.wait=lambda seconds=None: original(min(seconds,.005) if seconds is not None else seconds)


def test_fifo_queue_wait_does_not_consume_the_actual_request_budget(stream_rig,monkeypatch):
    import pi.vision_stream_scan as module
    rt,owner,task,trace,peak=stream_rig
    monkeypatch.setattr(module,'REQUEST_TIMEOUT',.2)
    monkeypatch.setattr(module,'SCAN_TIMEOUT',2.,raising=False)
    fast_sample_waits(rt)
    active=0;maximum=0;guard=threading.Lock()
    def provider(data,goal,sequence,*args):
        nonlocal active,maximum
        with guard:active+=1;maximum=max(maximum,active)
        try:time.sleep(.12);return dict(sequence=sequence,detections=[])
        finally:
            with guard:active-=1
    rt.perception.perceive=provider
    saved=wait_done(stream_rig,timeout=4)
    assert saved['paired_scan']['checked']==6,'queued tail images deserve their own real request window'
    assert not saved['paired_scan']['recognition_failures']
    assert maximum==2 and saved['result_summary']['outcome']=='not_found'
    samples=saved['paired_scan']['samples']
    assert all(s.get('request_started_at') and s.get('request_finished_at') for s in samples)
    # Reproduce the old submission-based timeout: queue + request exceeds the
    # budget even though every actual request fits. Sampling speed can change
    # queue time alone, so it must not be used as the regression condition.
    assert max(s['queue_wait_ms']+s['request_duration_ms'] for s in samples)>200
    assert all(s['request_duration_ms']<200 for s in samples)


def test_completed_request_is_not_discarded_when_owner_collects_after_its_deadline(stream_rig,monkeypatch):
    import pi.vision_stream_scan as module
    rt,owner,task,trace,peak=stream_rig
    monkeypatch.setattr(module,'REQUEST_TIMEOUT',.2)
    monkeypatch.setattr(module,'SCAN_TIMEOUT',2.,raising=False)
    fast_sample_waits(rt)
    original=rt.camera.call
    def delay_owner(body):
        result=original(body)
        if body['action']=='frame' and len([e for e in trace if e[0]=='frame'])==2:time.sleep(.25)
        return result
    rt.camera.call=delay_owner
    def provider(data,goal,sequence,*args):time.sleep(.01);return dict(sequence=sequence,detections=[])
    rt.perception.perceive=provider
    saved=wait_done(stream_rig,timeout=4)
    assert saved['paired_scan']['checked']==6,'finished-on-time result was merely collected later'
    assert not saved['paired_scan']['recognition_failures']
    first=saved['paired_scan']['samples'][0]
    assert first['request_duration_ms']<200
    settled=next(e for e in saved['events'] if e['kind']=='stream_analysis' and e['data']['point_index']==0)
    assert settled['created_at']-first['submitted_at']>.2


def test_actual_request_timer_starts_after_real_slot_not_after_worker_assignment(stream_rig,monkeypatch):
    import pi.vision_stream_scan as module
    rt,owner,task,trace,peak=stream_rig
    monkeypatch.setattr(module,'REQUEST_TIMEOUT',.15)
    monkeypatch.setattr(module,'SCAN_TIMEOUT',2.)
    fast_sample_waits(rt)
    rt.recognition_slots.acquire();rt.recognition_slots.acquire()
    calls=[];released=False
    rt.perception.perceive=lambda data,goal,sequence,*a:(calls.append(sequence) or dict(sequence=sequence,detections=[]))
    try:
        rt.start(task['task_id'])
        deadline=time.monotonic()+2
        while owner.current(task['task_id'])['paired_scan']['cursor']<6 and time.monotonic()<deadline:time.sleep(.01)
        time.sleep(.2)
        assert not calls and rt.model_requests==0,'workers assigned while both real slots are occupied must not consume request budget'
        rt.recognition_slots.release();rt.recognition_slots.release();released=True
        rt.thread.join(3)
        saved=owner.current(task['task_id'])
        assert saved['paired_scan']['checked']==6 and len(calls)==6
        assert max(s['queue_wait_ms'] for s in saved['paired_scan']['samples'])>=200
        assert all(s['request_duration_ms']<150 for s in saved['paired_scan']['samples'])
    finally:
        if not released:rt.recognition_slots.release();rt.recognition_slots.release()


def test_resume_cannot_reset_original_scan_budget_or_dispatch_new_work_after_it(stream_rig,monkeypatch):
    import pi.vision_stream_scan as module
    rt,owner,task,trace,peak=stream_rig
    monkeypatch.setattr(module,'REQUEST_TIMEOUT',.1)
    monkeypatch.setattr(module,'SCAN_TIMEOUT',.2)
    fast_sample_waits(rt)
    calls=[];paused=threading.Event();record=owner.record
    rt.perception.perceive=lambda data,goal,sequence,*a:(calls.append(sequence) or dict(sequence=sequence,detections=[]))
    def pause_one(ident,kind,data=None,**kwargs):
        result=record(ident,kind,data,**kwargs)
        if kind=='stream_analysis' and data['status']=='done' and not paused.is_set():
            paused.set();owner.control(ident,dict(request_id='budget-pause-first',action='pause'))
        return result
    owner.record=pause_one
    saved=wait_done(stream_rig,timeout=3)
    assert saved['state']=='paused'
    original_deadline=saved['paired_scan']['scan_deadline_at']
    before_frames=len([e for e in trace if e[0]=='frame']);before_calls=len(calls)
    time.sleep(.25)
    owner.control(task['task_id'],dict(request_id='budget-resume-expired',action='resume'))
    rt.start(task['task_id']);rt.thread.join(3)
    saved=owner.current(task['task_id'])
    assert saved['state']=='failed' and saved['paired_scan']['scan_deadline_at']==original_deadline
    assert len([e for e in trace if e[0]=='frame'])==before_frames and len(calls)==before_calls
    assert not any(e['kind']=='returning_home' for e in saved['events'])


def test_provider_timing_callbacks_never_write_progress_from_background_threads(stream_rig,monkeypatch):
    import pi.vision_stream_scan as module
    rt,owner,task,trace,peak=stream_rig
    monkeypatch.setattr(module,'SCAN_TIMEOUT',2.)
    fast_sample_waits(rt)
    owner_threads=[];provider_threads=[];save=owner.save_paired_progress
    def progress(*args):owner_threads.append(threading.get_ident());return save(*args)
    def provider(data,goal,sequence,*a):
        provider_threads.append(threading.get_ident());time.sleep(.01)
        return dict(sequence=sequence,detections=[])
    owner.save_paired_progress=progress;rt.perception.perceive=provider
    saved=wait_done(stream_rig,timeout=3)
    assert saved['paired_scan']['checked']==6
    assert set(owner_threads)=={rt.thread.ident} and not(set(provider_threads)&set(owner_threads))


def test_collection_resnapshots_completion_before_accepting_response():
    """Worker completion between timing read and done() must retain deadline proof."""
    from types import SimpleNamespace
    from pi.vision_stream_scan import ScanThenAlign
    sample={};timing={'submitted_mono':0}
    deadline=time.monotonic()+10
    class CompletingFuture:
        def done(self):
            timing.update(request_started_mono=deadline-60,request_deadline_mono=deadline-10,
                          request_started_at=1,request_finished_at=2,
                          request_finished_mono=deadline-5,worker_finished_mono=deadline-5)
            return True
        def cancel(self):return False
    future=CompletingFuture();accepted=[];failures=[]
    engine=SimpleNamespace(check=lambda:None,_timing_lock=threading.RLock(),save=lambda:None,
                           _settle=lambda *a:accepted.append(True),
                           _failure=lambda s,reason:failures.append(reason))
    engine._sync_timing=lambda s,t:ScanThenAlign._sync_timing(engine,s,t)
    pending={future:(sample,deadline,timing)}
    ScanThenAlign._collect(engine,pending)
    assert not accepted,'response finishing beyond its actual request deadline was accepted'
    assert failures and sample['timeout_phase']=='request'
    assert sample['request_duration_ms']==55000


def test_collection_never_accepts_completed_response_without_request_timing():
    from types import SimpleNamespace
    from concurrent.futures import Future
    from pi.vision_stream_scan import ScanThenAlign
    future=Future();future.set_result(dict(sequence=1,detections=[]))
    accepted=[];failures=[];sample={}
    engine=SimpleNamespace(check=lambda:None,_sync_timing=lambda *a:{},
                           _settle=lambda *a:accepted.append(True),
                           _failure=lambda s,reason:failures.append(reason))
    pending={future:(sample,time.monotonic()+10,{})}
    ScanThenAlign._collect(engine,pending)
    assert not accepted and failures
    assert not pending
