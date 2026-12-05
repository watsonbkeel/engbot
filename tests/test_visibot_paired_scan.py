"""Paired scanning: only these tests replace camera, hardware and provider."""
import base64
import io
import threading
import time
from types import SimpleNamespace

import pytest
from PIL import Image

from pi.visibot import TaskInput, TaskCoordinator, TaskStore, TaskError
from pi.vision_runtime import Runtime


def test_paired_scan_is_an_explicit_v2_mode_without_changing_legacy():
    payload=dict(request_id='paired-contract',description='找杯子',target_kind='bottle',quantity='all')
    assert TaskInput(**payload).execution_mode=='standard'
    assert TaskInput(**payload,framing_version=2,execution_mode='paired_scan_as_you_go').quantity=='all'
    with pytest.raises(ValueError):TaskInput(**payload,execution_mode='paired_scan_as_you_go')


@pytest.fixture
def rig(tmp_path):
    trace=[]
    class Hardware:
        x=0;y=0;web_calibrated=True;last_error=None;default_center={'x':0,'y':0}
        def execute(self,body,**kwargs):
            step=body['steps'][0];axis='x' if step['direction'] in ('left','right') else 'y'
            setattr(self,axis,getattr(self,axis)+step['angle']*(1 if step['direction'] in ('right','up') else -1))
            trace.append(('move',self.x,self.y));return 'test only'
        def set_lights(self,on):trace.append(('light',on))
    owner=TaskCoordinator(TaskStore(tmp_path/'tasks.sqlite','paired-camera'),Hardware())
    rt=Runtime(owner,tmp_path);rt.camera_active=True;rt.capabilities={'bottle':True}
    rt.calibration.save(dict(x=0,y=0,x_min=-60,x_max=60,y_min=0,y_max=20,fov_x=60,fov_y=40,x_sign=1,y_sign=-1,min_step=1,max_step=10,backlash=0,overlap=.4,measured=True))
    # Six safe poses are frozen from the confirmed start pose.
    rt.paired_positions=lambda:[[-60,10],[-40,10],[-20,10],[0,10],[20,10],[40,10]]
    class Camera:
        sequence=0;process=None;captures=0
        def call(self,body):
            action=body['action']
            if action in ('snapshot_evidence','photo_evidence'):
                return {'detections':[{**d,'signature':[1,0],'context_signature':[1,0]} for d in body['detections']], 'sharpness':100,'brightness':100}
            if action=='image_for_cloud':return {'data':base64.b64encode(open(body['path'],'rb').read()).decode()}
            self.sequence+=1
            result={'sequence':self.sequence,'captured_at':time.time(),'monotonic':time.monotonic(),'sharpness':100,'brightness':100,'motion':0}
            stream=io.BytesIO();Image.new('RGB',(640,360),'red').save(stream,format='JPEG')
            if action=='capture':
                self.captures+=1;open(body['path'],'wb').write(stream.getvalue());trace.append(('capture',self.sequence))
            else:trace.append(('frame',rt.vision.x,rt.vision.y,self.sequence));result['jpeg']=base64.b64encode(stream.getvalue()).decode()
            return result
        def close(self):pass
    rt.camera=Camera()
    active=0;peak=0;guard=threading.Lock();barrier=threading.Barrier(2)
    def perceive(data,goal,sequence,*args,**kwargs):
        nonlocal active,peak
        with guard:active+=1;peak=max(peak,active)
        try:
            trace.append(('perceive',sequence))
            frames=[entry for entry in trace if entry[0]=='frame']
            source=next((f for f in frames if f[3]==sequence),None)
            if source and len([e for e in trace if e[0]=='perceive'])<=2:barrier.wait(2)
            # Only the first pair sees the fixed target bearing -48 degrees.
            if source and source[1] in (-60,-40):
                ex=(-48-source[1])/60
                ds=[{'box':[.45+ex,.42,.1,.16],'confidence':'high'}]
            elif source:ds=[]
            else:ds=[{'box':[.45,.42,.1,.16],'confidence':'high'}]
            return {'sequence':sequence,'detections':ds,'provider':{'model':'test-only'}}
        finally:
            with guard:active-=1
    rt.perception=SimpleNamespace(perceive=perceive,reference_data=lambda *a:None)
    task=owner.create(dict(request_id='paired-create',description='找全部杯子',target_kind='bottle',quantity='all',framing_version=2,execution_mode='paired_scan_as_you_go'))
    yield rt,owner,task,trace,lambda:peak
    rt.close()


def launch(rig,timeout=12):
    rt,owner,task,trace,peak=rig
    rt.start(task['task_id']);rt.thread.join(timeout)
    assert not rt.thread.is_alive()
    return owner.current(task['task_id'])


def test_first_pair_finishes_before_third_scan_point_and_returns_once(rig):
    rt,owner,task,trace,peak=rig
    saved=launch(rig)
    assert saved['state']=='completed',saved['events'][-5:]
    assert peak()==2
    third=next(i for i,e in enumerate(trace) if e[:3]==('frame',-20,10))
    assert next(i for i,e in enumerate(trace) if e==('light',False))<third
    assert rt.camera.captures==len(saved['photos'])==1
    assert sum(e['kind']=='returned_origin' for e in saved['events'])==1
    assert (rt.vision.x,rt.vision.y)==(0,0)
    assert saved['result_summary']['returned_origin'] is True
    assert saved['paired_scan']['checked']==saved['paired_scan']['total']==6
    assert all(s['task_id']==task['task_id'] and s['round_generation']==saved['round_generation']
               and s['group_index']>=1 for s in saved['paired_scan']['observations'])
    assert saved['photos'][0]['data']['centering_error_x']<=.03
    assert saved['photos'][0]['data']['completion_basis']=='paired_verified_photo'
    # Existing galleries consume the aggregate error, while the new proof also
    # retains each axis. A verified new photo must not display as "unrecorded".
    photo = rt.media.gallery(task_id=task['task_id'])['photos'][0]
    assert photo['verification_status'] == 'verified'
    assert photo['centering_error'] == max(photo['centering_error_x'], photo['centering_error_y'])


def test_explicit_single_returns_after_first_verified_photo(rig):
    rt,owner,task,trace,peak=rig
    with owner.store.connect() as con:
        goal={**task['goal'],'quantity':'single'}
        from pi.visibot import encode
        con.execute('UPDATE tasks SET payload=? WHERE id=?',(encode(goal),task['task_id']))
    saved=launch(rig)
    assert saved['state']=='completed'
    assert len([e for e in trace if e[0]=='frame'])==2
    assert len(saved['photos'])==1


def test_stop_while_pair_inflight_discards_results_and_never_photos_or_returns(rig):
    rt,owner,task,trace,peak=rig
    entered=threading.Event();release=threading.Event();calls=[]
    def slow(data,goal,sequence,*args):
        calls.append(sequence);entered.set();release.wait(3)
        return {'sequence':sequence,'detections':[{'box':[.45,.42,.1,.16],'confidence':'high'}]}
    rt.perception.perceive=slow
    rt.start(task['task_id']);assert entered.wait(2)
    owner.halt({'request_id':'paired-stop-inflight'});release.set();rt.thread.join(3)
    saved=owner.current(task['task_id'])
    assert saved['state']=='stopped' and not saved['photos']
    assert rt.camera.captures==0 and not [e for e in trace if e[0]=='light']
    assert not any(e['kind']=='returned_origin' for e in saved['events'])


def test_unknown_pose_rejected_before_motion(rig):
    rt,owner,task,trace,peak=rig
    rt.vision.web_calibrated=False
    with pytest.raises(TaskError,match='标定|位置'):rt.start(task['task_id'])
    assert trace==[] and owner.current(task['task_id'])['paired_scan'] is None


def test_one_view_candidate_gets_one_independent_supplement(rig):
    rt,owner,task,trace,peak=rig
    original=rt.perception.perceive
    def one_view(data,goal,sequence,*args):
        result=original(data,goal,sequence,*args)
        frames=[f for f in trace if f[0]=='frame' and f[3]==sequence]
        if frames and frames[0][1]==-40:result['detections']=[]
        return result
    rt.perception.perceive=one_view
    saved=launch(rig)
    assert saved['state']=='completed',saved['events'][-4:]
    assert saved['targets'][0]['supplement_count']==1
    assert saved['targets'][0]['views']==2 and len(saved['photos'])==1
    assert len([e for e in saved['events'] if e['kind']=='paired_sample' and e['data']['purpose']=='supplement'])==1


def test_no_shared_target_never_forces_a_pair_and_supplements_are_bounded(rig):
    rt,owner,task,trace,peak=rig
    original=rt.perception.perceive
    def unrelated(data,goal,sequence,*args):
        result=original(data,goal,sequence,*args)
        frames=[f for f in trace if f[0]=='frame' and f[3]==sequence]
        if frames and (len([e for e in trace if e[0]=='frame'])>2 or frames[0][1]==-40):result['detections']=[]
        return result
    rt.perception.perceive=unrelated
    saved=launch(rig)
    assert saved['state']=='failed' and not saved['photos']
    assert saved['targets'][0]['status']=='pending_confirmation'
    assert saved['targets'][0]['supplement_count']==1
    assert rt.camera.captures==0 and not [e for e in trace if e[0]=='light']
    assert saved['result_summary']['returned_origin'] is True


def test_odd_tail_reuses_a_fresh_neighbor_without_duplicate_requests(rig):
    rt,owner,task,trace,peak=rig
    rt.paired_positions=lambda:[[-60,10],[-40,10],[-20,10]]
    rt.perception.perceive=lambda data,goal,sequence,*a: {'sequence':sequence,'detections':[]}
    saved=launch(rig)
    assert saved['paired_scan']['checked']==saved['paired_scan']['total']==3
    assert rt.model_requests==3 and saved['result_summary']['outcome']=='not_found'
    assert saved['result_summary']['returned_origin'] is True


def test_wrong_sequence_is_failure_not_empty_result(rig):
    rt,owner,task,trace,peak=rig
    rt.perception.perceive=lambda data,goal,sequence,*a: {'sequence':sequence+1,'detections':[]}
    saved=launch(rig)
    assert saved['state']=='failed'
    assert saved['paired_scan']['checked']==0 and len(saved['paired_scan']['recognition_failures'])==6
    assert saved['result_summary']['outcome']=='failed'
    assert saved['events'][-1]['data']['failure_type']=='recognition_unavailable'


def test_limited_correction_verifies_the_same_photo_thumbnail(rig):
    rt,owner,task,trace,peak=rig
    original=rt.perception.perceive;photo_requests=[]
    def correcting(data,goal,sequence,*a):
        result=original(data,goal,sequence,*a)
        if not any(e[0]=='frame' and e[3]==sequence for e in trace):
            photo_requests.append(sequence)
            if len(photo_requests)==1:result['detections'][0]['box'][0]+=.04
        return result
    rt.perception.perceive=correcting
    saved=launch(rig)
    assert saved['state']=='completed',saved['events'][-4:]
    assert rt.camera.captures==2 and len(saved['photos'])==1
    assert len(photo_requests)==2 and saved['photos'][0]['data']['source_sequence']==photo_requests[-1]
    assert saved['photos'][0]['data']['corrections']==1
    assert len(list(rt.directory.glob('task_*.jpg')))==1


def test_pause_after_saved_photo_and_lamp_cleanup_never_repeats_photo_or_blink(rig):
    rt,owner,task,trace,peak=rig
    original=rt.vision.set_lights;paused=threading.Event()
    def light(on):
        original(on)
        if not on and not paused.is_set():
            paused.set();owner.control(task['task_id'],dict(request_id='pause-after-lamp-off',action='pause'))
    rt.vision.set_lights=light
    saved=launch(rig)
    assert saved['state']=='paused' and len(saved['photos'])==1
    assert saved['paired_scan']['signal_results']['T001']['off_confirmed'] is True
    owner.control(task['task_id'],dict(request_id='resume-after-lamp-off',action='resume'))
    rt.start(task['task_id']);rt.thread.join(8)
    saved=owner.current(task['task_id'])
    assert saved['state']=='completed',saved['events'][-5:]
    assert rt.camera.captures==1 and [e for e in trace if e[0]=='light']==[('light',True),('light',False)]
    assert len(saved['photos'])==1 and saved['paired_scan']['returned_origin'] is True


def test_unknown_lamp_off_pauses_and_resume_never_repeats_blink(rig):
    rt,owner,task,trace,peak=rig
    original=rt.vision.set_lights
    def light(on):
        original(on)
        if not on:raise RuntimeError('test off failure')
    rt.vision.set_lights=light
    saved=launch(rig)
    assert saved['state']=='paused' and len(saved['photos'])==1
    assert len([e for e in trace if e[0]=='frame'])==2
    owner.control(task['task_id'],dict(request_id='resume-unknown-lamp-off',action='resume'))
    rt.start(task['task_id']);rt.thread.join(3)
    saved=owner.current(task['task_id'])
    assert saved['state']=='paused' and rt.camera.captures==1
    assert [e for e in trace if e[0]=='light']==[('light',True),('light',False)]


def test_pause_in_capture_requires_confirmation_without_replay(rig):
    rt,owner,task,trace,peak=rig
    original=rt.camera.call;paused=threading.Event()
    def capture(body):
        result=original(body)
        if body['action']=='capture' and not paused.is_set():
            paused.set();owner.control(task['task_id'],dict(request_id='pause-photo-inflight',action='pause'))
        return result
    rt.camera.call=capture
    saved=launch(rig)
    assert saved['state']=='paused' and not saved['photos']
    owner.control(task['task_id'],dict(request_id='resume-photo-inflight',action='resume'))
    rt.start(task['task_id']);rt.thread.join(8)
    saved=owner.current(task['task_id'])
    assert saved['state']=='failed' and saved['targets'][0]['status']=='pending_confirmation'
    assert rt.camera.captures==1 and not saved['photos']
    assert not list(rt.directory.glob('task_*.jpg'))


def test_concurrency_slots_are_held_by_late_calls_across_rounds(rig):
    rt,owner,task,trace,peak=rig
    entered=threading.Barrier(3);release=threading.Event();active=0;max_active=0;guard=threading.Lock()
    def slow(data,goal,sequence,*a):
        nonlocal active,max_active
        with guard:active+=1;max_active=max(max_active,active)
        try:
            if sequence!=999:entered.wait(3);release.wait(4)
            return {'sequence':sequence,'detections':[]}
        finally:
            with guard:active-=1
    rt.perception.perceive=slow
    rt.start(task['task_id']);entered.wait(3)
    owner.halt(dict(request_id='stop-two-uncancelled'))
    rt.thread.join(2);assert not rt.thread.is_alive()
    owner.begin(task['task_id'],restart=True)
    current=owner.current(task['task_id']);rt.lease_until=time.monotonic()+30
    queued=threading.Thread(target=lambda: rt.perceive_limited(task['task_id'],current['generation'],'test',current['goal'],999))
    queued.start();time.sleep(.2)
    assert max_active==2 and active==2
    release.set();queued.join(5)
    # The third call reaches the test barrier alone after the first two release
    # and errors there; it can never overlap them as an extra in-flight request.
    assert max_active==2


def test_two_targets_finish_individually_then_adjacent_views_are_deduplicated(rig):
    rt,owner,task,trace,peak=rig
    rt.paired_positions=lambda:[[-40,10],[-20,10],[-30,10],[-10,10],[0,10],[20,10]]
    original_camera=rt.camera.call
    def camera(body):
        if body['action'] in ('snapshot_evidence','photo_evidence'):
            return {'detections':[{**d,'signature':[1,0] if d['marker']=='A' else [0,1],
                                  'context_signature':[1,0] if d['marker']=='A' else [0,1]} for d in body['detections']],
                    'sharpness':100,'brightness':100}
        return original_camera(body)
    rt.camera.call=camera
    def perceive(data,goal,sequence,*a):
        source=next((f for f in trace if f[0]=='frame' and f[3]==sequence),None)
        x=source[1] if source else rt.vision.x
        ds=[]
        for label,bearing in [('A',-30),('B',-18)]:
            ex=(bearing-x)/60
            if -.4<=ex<=.4:ds.append(dict(box=[.45+ex,.42,.1,.16],confidence='high',marker=label))
        return dict(sequence=sequence,detections=ds)
    rt.perception.perceive=perceive
    saved=launch(rig,timeout=16)
    assert saved['state']=='completed',saved['events'][-4:]
    assert len(saved['targets'])==len(saved['photos'])==rt.camera.captures==2
    assert [e for e in trace if e[0]=='light']==[('light',True),('light',False)]*2
    assert saved['paired_scan']['checked']==6
    assert sum(e['kind']=='returned_origin' for e in saved['events'])==1
    # Both first-group targets finish before the scan resumes at point three.
    point3=next(i for i,e in enumerate(trace) if e[:3]==('frame',-30,10))
    assert sum(e==('light',False) for e in trace[:point3])==2


def test_failed_lane_keeps_successful_lane_and_never_reports_absence(rig):
    rt,owner,task,trace,peak=rig
    rt.paired_positions=lambda:[[-60,10],[-40,10]]
    calls=[]
    def perceive(data,goal,sequence,*a):
        calls.append(sequence)
        source=next(f for f in trace if f[0]=='frame' and f[3]==sequence)
        if source[1]==-40:raise ValueError('test provider timeout')
        return dict(sequence=sequence,detections=[])
    rt.perception.perceive=perceive
    saved=launch(rig)
    assert len(calls)==2 and len(set(calls))==2
    assert saved['paired_scan']['checked']==1 and len(saved['paired_scan']['recognition_failures'])==1
    assert saved['result_summary']['outcome']=='failed'
    assert saved['events'][-1]['data']['failure_type']=='recognition_unavailable'


def test_photo_success_survives_light_on_failure_and_remaining_scan_continues(rig):
    rt,owner,task,trace,peak=rig
    original=rt.vision.set_lights
    def light(on):
        original(on)
        if on:raise RuntimeError('test light on failure')
    rt.vision.set_lights=light
    saved=launch(rig)
    assert saved['state']=='completed' and saved['result_summary']['succeeded']==1
    assert len(saved['photos'])==1 and saved['photos'][0]['data']['verified'] is True
    assert saved['targets'][0]['lamp_state']=='failed'
    assert saved['targets'][0]['lamp_result']['off_confirmed'] is True
    assert saved['paired_scan']['checked']==6 and saved['paired_scan']['returned_origin']


def test_pause_after_first_lane_keeps_its_result_and_only_reissues_unsettled_lane(rig):
    rt,owner,task,trace,peak=rig
    rt.paired_positions=lambda:[[-60,10],[-40,10]]
    release=threading.Event();lane2=threading.Event();paused=threading.Event();calls=[]
    def perceive(data,goal,sequence,*a):
        calls.append(sequence)
        source=next(f for f in trace if f[0]=='frame' and f[3]==sequence)
        if source[1]==-40 and calls.count(sequence)==1:lane2.set();release.wait(4)
        return dict(sequence=sequence,detections=[])
    rt.perception.perceive=perceive
    original_record=owner.record
    def record(ident,kind,data=None,**kwargs):
        result=original_record(ident,kind,data,**kwargs)
        if kind=='paired_analysis' and not paused.is_set():
            assert lane2.wait(2);paused.set()
            owner.control(ident,dict(request_id='pause-one-lane',action='pause'))
        return result
    owner.record=record
    saved=launch(rig)
    assert saved['state']=='paused' and saved['paired_scan']['checked']==1
    done_sequence=next(s['sequence'] for s in saved['paired_scan']['samples'] if s['status']=='done')
    release.set()
    owner.control(task['task_id'],dict(request_id='resume-one-lane',action='resume'))
    rt.start(task['task_id']);rt.thread.join(5)
    saved=owner.current(task['task_id'])
    assert saved['state']=='failed' and saved['result_summary']['outcome']=='not_found'
    assert calls.count(done_sequence)==1 and len(calls)==3
    assert saved['paired_scan']['checked']==2


def test_paired_face_does_not_require_a_saved_default_center_and_freezes_actual_origin(rig):
    rt,owner,task,trace,peak=rig
    rt.vision.default_center=None
    rt.capabilities['face']=True
    from pi.visibot import encode
    with owner.store.connect() as con:
        con.execute('UPDATE tasks SET payload=? WHERE id=?',(encode({**task['goal'],'target_kind':'face','quantity':'single'}),task['task_id']))
    # Use the actual plan implementation as well as the actual start guard.
    del rt.paired_positions
    saved=launch(rig)
    assert saved['state']=='completed',saved['events'][-3:]
    assert saved['paired_scan']['return_pose']==[0,0] and (rt.vision.x,rt.vision.y)==(0,0)
    assert saved['result_summary']['returned_origin'] is True and saved['result_summary']['returned_home'] is False


def test_two_corrections_are_a_hard_limit_without_best_effort_success(rig):
    rt,owner,task,trace,peak=rig
    original=rt.perception.perceive
    def always_offcenter(data,goal,sequence,*a):
        result=original(data,goal,sequence,*a)
        if not any(e[0]=='frame' and e[3]==sequence for e in trace):
            # 3.1% is just outside acceptance. Associate only while geometrically
            # plausible; at most three candidate photos may be attempted.
            result['detections'][0]['box'][0]+=.031
        return result
    rt.perception.perceive=always_offcenter
    saved=launch(rig)
    assert saved['state']=='failed' and not saved['photos']
    assert rt.camera.captures<=3 and saved['targets'][0]['status']=='failed'
    assert not [e for e in trace if e[0]=='light']
    assert not list(rt.directory.glob('task_*.jpg'))


def test_pause_during_return_does_not_replay_uncertain_return(rig):
    rt,owner,task,trace,peak=rig
    rt.perception.perceive=lambda data,goal,sequence,*a:dict(sequence=sequence,detections=[])
    original=rt.vision.execute;paused=threading.Event()
    def execute(body,**kw):
        result=original(body,**kw)
        state=owner.current(task['task_id']).get('paired_scan') or {}
        if state.get('stage')=='returning_origin' and not paused.is_set():
            paused.set();owner.control(task['task_id'],dict(request_id='pause-return-inflight',action='pause'))
        return result
    rt.vision.execute=execute
    saved=launch(rig)
    assert saved['state']=='paused' and not saved['paired_scan']['returned_origin']
    before=len([e for e in trace if e[0]=='move'])
    owner.control(task['task_id'],dict(request_id='resume-return-inflight',action='resume'))
    rt.start(task['task_id']);rt.thread.join(4)
    saved=owner.current(task['task_id'])
    assert saved['state']=='awaiting_confirmation'
    assert len([e for e in trace if e[0]=='move'])==before
    assert not saved['paired_scan']['returned_origin']


def test_association_requires_independent_source_geometry_and_local_background():
    from pi.vision_paired_scan import associated
    c=dict(measured=True,fov_x=60,fov_y=40,x_sign=1,y_sign=-1)
    a=dict(box=[.65,.42,.1,.16],pose=[-60,10],sequence=1,captured_at=time.time(),confidence='high',signature=[1,0],context_signature=[1,0])
    b={**a,'box':[.3166666667,.42,.1,.16],'pose':[-40,10],'sequence':2}
    assert associated(a,b,c)
    assert not associated(a,{**b,'sequence':1},c),'same exposure cannot count twice'
    assert not associated(a,{**b,'pose':[0,10]},c),'same color cannot override inconsistent geometry'
    assert not associated(a,{**b,'context_signature':[0,1]},c),'same clothing/color is insufficient'
    assert not associated(a,{**b,'captured_at':time.time()-121},c),'stale views cannot localize'


def test_bounded_pair_uses_declared_nominal_direction_estimates_without_claiming_depth(rig):
    rt,owner,task,trace,peak=rig
    c=dict(mode='bounded',x=0,y=0,x_min=-60,x_max=60,y_min=0,y_max=20,x_sign=1,y_sign=-1,
           min_step=1,max_step=10,measured=False,range_confirmed=True,directions_confirmed=True)
    rt.calibration.save(c)
    saved=launch(rig)
    assert saved['state']=='completed',saved['events'][-4:]
    estimate=next(e['data'] for e in saved['events'] if e['kind']=='paired_estimate')
    assert estimate['methods']==['nominal_fov_estimate']*2 and estimate['depth_estimated'] is False
    assert saved['photos'][0]['data']['verified'] is True
    assert rt.calibration.profile['fov_x'] is None


def test_pause_immediately_after_photo_commit_recovers_photo_without_duplicate_capture(rig):
    rt,owner,task,trace,peak=rig
    original=owner.save_photo;paused=threading.Event()
    def save_photo(ident,target,name,data,generation):
        result=original(ident,target,name,data,generation)
        if not paused.is_set():
            paused.set();owner.control(ident,dict(request_id='pause-photo-committed',action='pause'))
        return result
    owner.save_photo=save_photo
    saved=launch(rig)
    assert saved['state']=='paused' and len(saved['photos'])==1 and rt.camera.captures==1
    assert not [e for e in trace if e[0]=='light']
    owner.control(task['task_id'],dict(request_id='resume-photo-committed',action='resume'))
    rt.start(task['task_id']);rt.thread.join(9)
    saved=owner.current(task['task_id'])
    assert saved['state']=='completed',saved['events'][-5:]
    assert len(saved['photos'])==rt.camera.captures==1
    assert [e for e in trace if e[0]=='light']==[('light',True),('light',False)]


def test_similar_moved_or_stale_historical_target_is_uncertain_not_a_new_success(rig):
    from pi.vision_paired_scan import PairedScan
    rt,owner,task,trace,peak=rig
    owner.begin(task['task_id']);rt.started=time.monotonic();rt.lease_until=time.monotonic()+30
    old=dict(target_id='T001',status='completed',photo_status='verified',paired_evidence=[
        dict(box=[.65,.42,.1,.16],pose=[-60,10],sequence=1,captured_at=time.time()-121,
             confidence='high',signature=[1,0],context_signature=[1,0])])
    owner.save_targets(task['task_id'],[old],task['generation'])
    engine=PairedScan(rt,owner.current(task['task_id']),None)
    engine.state['samples']=[dict(sample_id=str(seq),point_index=i,pose=[x,10],sequence=seq,
        captured_at=time.time(),thumbnail='test-only.jpg',status='done',detections=[dict(
        box=[.45+(-5-x)/60,.42,.1,.16],confidence='high',signature=[1,0],context_signature=[1,0])])
        for i,(x,seq) in enumerate([(-10,2),(10,3)])]
    engine.build_targets()
    assert len(engine.targets)==2 and engine.targets[1]['status']=='pending_confirmation'
    assert '可能重复' in engine.targets[1]['reason']
    assert owner.current(task['task_id'])['photos']==[] and rt.camera.captures==0


def test_stop_during_success_pulse_closes_lamp_and_keeps_only_already_saved_photo(rig):
    rt,owner,task,trace,peak=rig
    original=rt.vision.set_lights
    def light(on):
        original(on)
        if on:owner.halt(dict(request_id='stop-paired-light-on'))
    rt.vision.set_lights=light
    saved=launch(rig)
    assert saved['state']=='stopped' and len(saved['photos'])==1
    assert [e for e in trace if e[0]=='light']==[('light',True),('light',False)]
    assert len([e for e in trace if e[0]=='frame'])==2
    assert saved['paired_scan']['signal_results']['T001']['state']=='cancelled'
    assert not saved['paired_scan']['returned_origin']


def test_stop_during_final_photo_verification_discards_photo_and_no_light(rig):
    rt,owner,task,trace,peak=rig
    original=rt.perception.perceive
    def stop_on_photo(data,goal,sequence,*a):
        result=original(data,goal,sequence,*a)
        if not any(e[0]=='frame' and e[3]==sequence for e in trace):
            owner.halt(dict(request_id='stop-paired-photo-verify'))
        return result
    rt.perception.perceive=stop_on_photo
    saved=launch(rig)
    assert saved['state']=='stopped' and saved['photos']==[]
    assert not [e for e in trace if e[0]=='light']
    assert not list(rt.directory.glob('task_*.jpg'))
