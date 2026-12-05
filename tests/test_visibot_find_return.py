"""Find one target, signal, return; all device/provider doubles live here."""
import time
import pytest
from tests.test_visibot_runtime import execution
from tests.test_visibot_six_point import setup_six

@pytest.mark.parametrize('text,kind,label',[
 ('你能否找到一个很帅的男人','person','人体'),
 ('帮我找到房间的花在哪里','other','花'),
 ('找一下水杯','other','水杯'),
 ('帮我找红气球并拍照','red_balloon','红气球'),
 ('请定位桌上的遥控器','other','遥控器'),
])
def test_flexible_target_instruction_uses_new_paired_mode_and_explicit_quantity(text,kind,label):
 from pi.vision_client import parse_task_intent
 goal=parse_task_intent(text)
 assert goal and not goal.get('clarification'),goal
 assert goal['target_kind']==kind and goal['quantity']==('single' if '一个' in text else 'all')
 assert goal['execution_mode']=='scan_then_align' and label in goal['description']

@pytest.mark.parametrize('kind',['face','other','bottle'])
def test_fast_target_uses_six_samples_then_signal_then_home(execution,kind):
 runtime,owner,old,moves,samples,calls=setup_six(execution)
 owner.control(old['task_id'],{'request_id':'replace-fast-goal','action':'stop'})
 runtime.capabilities[kind]=True
 task=owner.create(dict(request_id='new-fast-target',description='寻找花' if kind=='other' else '找一个目标',target_kind=kind,quantity='single',framing_version=2,execution_mode='find_and_return'))
 lights=[];runtime.vision.set_lights=lambda on:lights.append(on)
 runtime.start(task['task_id']);runtime.thread.join(8)
 saved=owner.current(task['task_id'])
 assert saved['state']=='completed',saved['events'][-4:]
 assert len(samples)==len(calls)==6 and runtime.camera.captures==0
 assert lights==[True,False] and (runtime.vision.x,runtime.vision.y)==(-50,0)
 kinds=[e['kind'] for e in saved['events']]
 assert kinds.index('completion_signal')<kinds.index('returned_home')<kinds.index('finished')
 assert saved['result_summary']['succeeded']==1 and saved['result_summary']['returned_home'] is True
 assert saved['targets'][0]['pose']==[-50,10], 'keep target pose distinct from final home'


def test_missing_target_returns_home_without_success_light(execution):
 runtime,owner,old,moves,samples,calls=setup_six(execution)
 owner.control(old['task_id'],{'request_id':'replace-missing-goal','action':'stop'})
 task=owner.create(dict(request_id='new-missing-target',description='找花',target_kind='other',quantity='single',framing_version=2,execution_mode='find_and_return'))
 runtime.capabilities['other']=True
 def perceive(image,goal,sequence,*a,**kw):calls.append(sequence);return {'sequence':sequence,'detections':[]}
 runtime.perception.perceive=perceive;lights=[];runtime.vision.set_lights=lambda on:lights.append(on)
 runtime.start(task['task_id']);runtime.thread.join(6)
 saved=owner.current(task['task_id'])
 assert saved['state']=='failed' and saved['events'][-1]['data']['failure_type']=='not_found'
 assert saved['events'][-1]['data']['reason']=='无法找到设定对象，任务结束'
 assert not lights and len(calls)==6 and (runtime.vision.x,runtime.vision.y)==(-50,0)


def test_unavailable_provider_is_not_reported_as_object_absent(execution):
 runtime,owner,old,moves,samples,calls=setup_six(execution)
 owner.control(old['task_id'],{'request_id':'replace-offline-goal','action':'stop'})
 task=owner.create(dict(request_id='new-offline-target',description='找花',target_kind='other',quantity='single',framing_version=2,execution_mode='find_and_return'))
 runtime.capabilities['other']=True
 def perceive(*a,**kw):raise ValueError('线上视觉不可用')
 runtime.perception.perceive=perceive
 runtime.start(task['task_id']);runtime.thread.join(6)
 saved=owner.current(task['task_id'])
 assert saved['state']=='failed' and saved['events'][-1]['data']['failure_type']=='recognition_unavailable'
 assert saved['result_summary']['returned_home'] is True
 assert saved['result_summary']['outcome']=='failed'


def test_stop_in_new_flow_never_returns_or_lights(execution):
 runtime,owner,old,moves,samples,calls=setup_six(execution)
 owner.control(old['task_id'],{'request_id':'replace-stopping-goal','action':'stop'})
 task=owner.create(dict(request_id='new-stopping-target',description='找人脸',target_kind='face',quantity='single',framing_version=2,execution_mode='find_and_return'))
 original=runtime.camera.call
 def camera(body):
  result=original(body)
  if len(samples)==2:owner.halt({'request_id':'stop-fast-target'})
  return result
 runtime.camera.call=camera
 runtime.start(task['task_id']);runtime.thread.join(5)
 saved=owner.current(task['task_id'])
 assert saved['state']=='stopped' and not any(e['kind']=='returned_home' for e in saved['events'])
 assert calls==[]


def test_reference_image_is_sent_in_each_of_six_requests(execution):
 from pathlib import Path
 runtime,owner,old,moves,samples,calls=setup_six(execution)
 owner.control(old['task_id'],{'request_id':'replace-reference-goal','action':'stop'})
 runtime.capabilities['reference']=True;runtime.capabilities['semantic_reference']=True
 record={'subject':[0,0,1,1],'match_mode':'semantic'}
 runtime.assets.get=lambda ident:(record,Path('/not-a-real-reference'))
 runtime.perception.reference_data=lambda path,vault:'test-only-reference'
 task=owner.create(dict(request_id='new-reference-target',description='按图找花',target_kind='reference',quantity='single',framing_version=2,execution_mode='find_and_return',reference_id='reference-test-id',subject=[0,0,1,1],match_mode='semantic'))
 original=runtime.perception.perceive
 def perceive(image,goal,sequence,reference):
  assert reference=='test-only-reference'
  return original(image,goal,sequence)
 runtime.perception.perceive=perceive
 runtime.start(task['task_id']);runtime.thread.join(8)
 assert owner.current(task['task_id'])['state']=='completed'
 assert len(calls)==6 and (runtime.vision.x,runtime.vision.y)==(-50,0)


def test_low_confidence_fast_target_returns_instead_of_waiting_for_other_operations(execution):
 runtime,owner,old,moves,samples,calls=setup_six(execution,'medium')
 owner.control(old['task_id'],{'request_id':'replace-uncertain-goal','action':'stop'})
 task=owner.create(dict(request_id='new-uncertain-target',description='找人脸',target_kind='face',quantity='single',framing_version=2,execution_mode='find_and_return'))
 runtime.start(task['task_id']);runtime.thread.join(6)
 saved=owner.current(task['task_id'])
 assert saved['state']=='failed' and saved['result_summary']['returned_home']
 assert saved['events'][-1]['data']['failure_type']=='uncertain'
