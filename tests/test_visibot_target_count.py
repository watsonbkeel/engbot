"""Quantity contracts and real local scan execution; doubles stay under tests."""
import pytest
from pi.visibot import TaskInput, encode
from tests.test_visibot_paired_scan import rig
from tests.test_visibot_stream_scan import stream_rig, wait_done, install_two_targets

BASE=dict(request_id='count-contract',description='找杯子',target_kind='bottle',quantity='all',framing_version=2,execution_mode='scan_then_align')

@pytest.mark.parametrize('value',[1,2,64])
def test_count_accepts_strict_positive_bounded_integer(value):
    assert TaskInput(**BASE,target_count=value).target_count==value

@pytest.mark.parametrize('value',[True,False,0,-1,65,1.0,'2'])
def test_count_rejects_coercion_and_out_of_range(value):
    with pytest.raises(ValueError):TaskInput(**BASE,target_count=value)

def test_single_normalizes_new_goal_and_rejects_contradictory_count():
    single={**BASE,'quantity':'single'}
    assert TaskInput(**single).target_count==1
    assert TaskInput(**single,target_count=None).target_count==1
    with pytest.raises(ValueError):TaskInput(**single,target_count=2)
    assert TaskInput(**BASE,target_count=None).target_count is None

@pytest.mark.parametrize('mode',['standard','find_and_return','paired_scan_as_you_go'])
def test_explicit_multiple_count_is_not_silently_ignored_by_other_modes(mode):
    with pytest.raises(ValueError):TaskInput(**{**BASE,'execution_mode':mode},target_count=2)

def set_count(stream_rig,count):
    rt,owner,task,trace,peak=stream_rig
    with owner.store.connect() as con:
        con.execute('UPDATE tasks SET payload=? WHERE id=?',(encode({**task['goal'],'target_count':count}),task['task_id']))

def test_count_one_uses_nearby_search_and_stops_after_verified_success(stream_rig):
    set_count(stream_rig,1);install_two_targets(stream_rig)
    rt,owner,task,trace,peak=stream_rig
    saved=wait_done(stream_rig)
    assert saved['state']=='completed'
    assert len(saved['photos'])==rt.camera.captures==1
    assert len([e for e in trace if e[0]=='frame'])<saved['paired_scan']['total']
    assert saved['paired_scan']['version']==3
    assert sum(t['status']=='completed' for t in saved['targets'])==1
    assert not any(t['status'] in ('confirmed','pending_pair') for t in saved['targets'])
    assert saved['result_summary']['requested_count']==1
    assert saved['result_summary']['count_satisfied'] is True
    assert saved['result_summary']['remaining_count']==0

def test_fewer_than_requested_is_partial_never_success(stream_rig):
    set_count(stream_rig,3);install_two_targets(stream_rig)
    saved=wait_done(stream_rig)
    assert saved['state']=='failed'
    assert saved['result_summary']['outcome']=='partial'
    assert saved['result_summary']['count_satisfied'] is False
    assert saved['result_summary']['remaining_count']==1
    assert saved['events'][-1]['data']['failure_type']=='insufficient_targets'

def test_failed_first_candidate_continues_until_required_success(stream_rig,monkeypatch):
    from pi.vision_stream_scan import ScanThenAlign
    set_count(stream_rig,1);install_two_targets(stream_rig)
    original=ScanThenAlign.process
    def fail_first(engine,target):
        if target['target_id']=='T001':
            target.update(status='failed',reason='test target could not be verified')
            engine.owner.save_targets(engine.ident,engine.targets,engine.generation)
        else:original(engine,target)
    monkeypatch.setattr(ScanThenAlign,'process',fail_first)
    saved=wait_done(stream_rig)
    assert saved['state']=='completed'
    assert saved['targets'][0]['status']=='failed'
    assert sum(t['status']=='completed' for t in saved['targets'])==1
    assert saved['result_summary']['outcome']=='success'
    assert saved['result_summary']['failed']==1
    assert saved['result_summary']['count_satisfied'] is True


def install_three_targets(stream_rig):
    rt,owner,task,trace,peak=stream_rig
    rt.stream_positions=lambda:[[-40,10],[-20,10],[-30,10],[-10,10],[0,10],[20,10]]
    original=rt.camera.call
    def camera(body):
        if body['action'] in ('snapshot_evidence','photo_evidence'):
            rows=[]
            for d in body['detections']:
                signature=[int(d['marker']==marker) for marker in 'ABC']
                rows.append({**d,'signature':signature,'context_signature':signature})
            return dict(detections=rows,sharpness=100,brightness=100)
        return original(body)
    def perceive(data,goal,sequence,*args):
        source=next((e for e in trace if e[0]=='frame' and e[3]==sequence),None)
        x=source[1] if source else rt.vision.x
        rows=[]
        for marker,bearing in [('A',-30),('B',-18),('C',-6)]:
            ex=(bearing-x)/60
            if -.4<=ex<=.4:rows.append(dict(box=[.45+ex,.42,.1,.16],confidence='high',marker=marker))
        return dict(sequence=sequence,detections=rows)
    rt.camera.call=camera;rt.perception.perceive=perceive


def test_two_of_three_uses_stable_order_and_never_processes_third(stream_rig):
    set_count(stream_rig,2);install_three_targets(stream_rig)
    rt,owner,task,trace,peak=stream_rig
    saved=wait_done(stream_rig)
    assert saved['state']=='completed'
    assert [t['status'] for t in saved['targets']]==['completed','completed','rejected']
    assert len(saved['photos'])==rt.camera.captures==2
    assert [t['paired_evidence'][0]['marker'] for t in saved['targets'][:2]]==['A','B']
    assert sum(e['kind']=='returned_home' for e in saved['events'])==1
    assert saved['result_summary']['requested_count']==2


def test_edit_null_clears_count_and_single_normalizes_without_mutating_old_goal(stream_rig):
    rt,owner,task,trace,peak=stream_rig
    set_count(stream_rig,2)
    current=owner.current(task['task_id'])
    result=owner.edit(task['task_id'],{**current['goal'],'request_id':'clear-target-count',
                      'target_count':None,'expected_generation':current['generation'],
                      'expected_revision':current['events'][-1]['sequence']})
    assert result['goal']['target_count'] is None
    assert result['events'][-1]['kind']=='edited'
    assert result['events'][-1]['data']['previous_goal']['target_count']==2


@pytest.mark.parametrize('quantity',['single','all'])
def test_legacy_request_fingerprint_replays_without_migrating_old_goal(stream_rig,quantity):
    import hashlib
    rt,owner,task,trace,peak=stream_rig
    owner.control(task['task_id'],dict(request_id='count-legacy-stop',action='stop'))
    payload={**BASE,'request_id':'count-legacy-create','quantity':quantity}
    created=owner.create(payload)
    normalized=TaskInput(**payload).model_dump()
    normalized.pop('target_count')
    fingerprint=hashlib.sha256(encode(['create',normalized]).encode()).hexdigest()
    legacy_goal={k:v for k,v in created['goal'].items() if k!='target_count'}
    with owner.store.connect() as con:
        cached={**created,'goal':legacy_goal}
        con.execute('UPDATE requests SET fingerprint=?,result=? WHERE id=?',(fingerprint,encode(cached),payload['request_id']))
        con.execute('UPDATE tasks SET payload=? WHERE id=?',(encode(legacy_goal),created['task_id']))
    assert owner.create(payload)['task_id']==created['task_id']
    assert 'target_count' not in owner.current(created['task_id'])['goal']
    if quantity=='all':
        with pytest.raises(Exception,match='请求编号已用于不同'):
            owner.create({**payload,'target_count':2})


@pytest.mark.parametrize('state,success,failed,satisfied,returned,expected',[
    ('failed',1,0,False,True,'partial'),
    ('failed',0,0,False,True,'failed'),
    ('completed',2,1,True,True,'returned'),
    ('failed',2,1,True,False,'failed'),
])
def test_voice_completion_uses_count_contract_instead_of_attempt_failure_count(monkeypatch,state,success,failed,satisfied,returned,expected):
    import pi.vision_client as module
    from pi.visibot_prompts import PROMPTS
    class Inline:
        def __init__(self,target,**kwargs):self.target=target
        def start(self):self.target()
    monkeypatch.setattr(module,'Thread',Inline)
    client=module.VisionClient()
    client.request=lambda *args:{'state':state,'goal':{'execution_mode':'scan_then_align'},
        'events':[{'sequence':1,'kind':'finished','data':{'success':success,'failed':failed,
            'completion_basis':'paired_verified_photo','returned_home':returned,
            'failure_type':'insufficient_targets' if not satisfied else None,
            'requested_count':2,'count_satisfied':satisfied}}],
        'result_summary':{'completion_basis':'paired_verified_photo','requested_count':2,
                          'count_satisfied':satisfied,'returned_home':returned}}
    client.watch('count-voice-completed')
    assert client.poll_message()==PROMPTS[expected]
    assert client.poll_message() is None
