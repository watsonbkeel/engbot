"""Task lifecycle, editing, and terminal cleanup without physical actions."""
import io,json,time,wave
from unittest.mock import Mock
import pytest
from tests.test_visibot_six_point import setup_six
from tests.test_visibot_runtime import execution
from tests.test_visibot_voice_control import owner_api,headers


def test_edit_is_versioned_archives_results_and_never_starts_hardware(owner_api):
 client,app,vision=owner_api;h=headers('manager-web-client')
 client.post('/api/operator',headers=h,json={})
 task=client.post('/api/tasks',headers=h,json={'request_id':'manager-create-face','description':'找到人脸','target_kind':'face','quantity':'single','framing_version':2}).json()
 ident=task['task_id'];body={'request_id':'manager-edit-flower','description':'房间里的花','target_kind':'other','quantity':'single','framing_version':2,'execution_mode':'find_and_return','expected_generation':task['generation'],'expected_revision':task['events'][-1]['sequence']}
 result=client.post('/api/tasks/'+ident+'/edit',headers=h,json=body)
 assert result.status_code==200,result.text
 edited=result.json();assert edited['state']=='queued' and edited['goal']['description']=='房间里的花'
 assert edited['generation']==task['generation']+1 and edited['events'][-1]['kind']=='edited'
 assert edited['events'][-1]['data']['previous_goal']==task['goal']
 assert client.post('/api/tasks/'+ident+'/edit',headers=h,json=body).json()==edited
 conflict=client.post('/api/tasks/'+ident+'/edit',headers=h,json={**body,'request_id':'manager-edit-stale'})
 assert conflict.status_code==409
 assert client.post('/api/tasks/'+ident+'/control',headers=h,json={'request_id':'manager-delete-edited','action':'delete'}).json()['state']=='deleted'


def test_edit_running_task_is_rejected_without_stopping_it(owner_api):
 client,app,vision=owner_api;h=headers('manager-web-client');client.post('/api/operator',headers=h,json={})
 task=client.post('/api/tasks',headers=h,json={'request_id':'manager-create-busy','description':'找人脸','target_kind':'face','quantity':'single'}).json()
 vision.web_calibrated=True;app.state.coordinator.begin(task['task_id'])
 body={'request_id':'manager-edit-busy','description':'花','target_kind':'other','quantity':'single','expected_generation':1,'expected_revision':1}
 assert client.post('/api/tasks/'+task['task_id']+'/edit',headers=h,json=body).status_code==409
 assert app.state.coordinator.current(task['task_id'])['state']=='running'


def test_explicit_restart_upgrades_legacy_single_and_terminal_clears_executor(execution):
 runtime,owner,old,moves,samples,calls=setup_six(execution)
 # A legacy saved payload should execute the current flow on explicit restart.
 owner.control(old['task_id'],{'request_id':'manager-stop-legacy','action':'stop'})
 with owner.lock,owner.store.connect() as con:
  con.execute('UPDATE tasks SET payload=? WHERE id=?',(json.dumps({'description':'找人脸','target_kind':'face','quantity':'single','match_mode':'category'}),old['task_id']))
 runtime.start(old['task_id'],restart=True,execution_mode='find_and_return');runtime.thread.join(8)
 saved=owner.current(old['task_id'])
 assert saved['state']=='completed' and saved['goal']['execution_mode']=='find_and_return'
 assert saved['goal']['framing_version']==2 and saved['result_summary']['returned_home']
 assert runtime.observation.get('phase')=='idle' and runtime.lease_until==0
 assert runtime.status()['active_task'] is None
 assert len(calls)==6
 # Re-running the same object starts a fresh round, never replays six old frames.
 def perceive_again(image,goal,sequence,*args):
  calls.append(sequence);return {'sequence':sequence,'detections':[{'box':[.45,.42,.1,.16],'confidence':'high'}]}
 runtime.perception.perceive=perceive_again
 runtime.start(old['task_id'],restart=True,execution_mode='find_and_return');runtime.thread.join(8)
 assert owner.current(old['task_id'])['state']=='completed'
 assert len(calls)==12


def test_recognizer_retains_vosk_endpoint_result_not_just_empty_tail(monkeypatch):
 import pi.visibot_voice as module
 class Decoder:
  def SetWords(self,*a):pass
  def AcceptWaveform(self,*a):return True
  def Result(self):return json.dumps({'text':'防空 营长','result':[{'conf':.98}]})
  def FinalResult(self):return json.dumps({'text':'','result':[]})
  def Reset(self):pass
 monkeypatch.setitem(__import__('sys').modules,'vosk',type('Vosk',(),{'KaldiRecognizer':lambda *a:Decoder()}))
 stream=io.BytesIO()
 with wave.open(stream,'wb') as w:w.setparams((1,2,16000,0,'NONE',''));w.writeframes(b'\0'*32000)
 text,confidence=module.ChineseRecognizer(object())(stream.getvalue())
 assert text=='防空 营长' and confidence==.98


def test_voice_terminal_discards_stale_progress_and_resets_session(monkeypatch):
    import pi.vision_client as module
    from pi.visibot_voice import VisualVoice
    class Inline:
        def __init__(self,target,**kw):self.target=target
        def start(self):self.target()
    monkeypatch.setattr(module,'Thread',Inline)
    client=module.VisionClient();client.messages.put('正在精调旧任务')
    client.request=lambda *args,**kw:{'state':'completed','events':[{'sequence':1,'kind':'finished','data':{'success':1,'failed':0}}],'result_summary':{'completion_basis':'snapshot_estimated','outcome':'success','returned_home':True}}
    client.watch('finished-task')
    voice=VisualVoice(client=client,speak=lambda _:None);voice.until=9999999999
    assert voice.sync_terminal() is True
    assert voice.until==0
    assert client.poll_message()=='估算定位结束，已回原位。'
    assert client.poll_message() is None
    assert voice.handle('防空营长',.95)


def test_edited_round_is_preparable_by_next_idle_controller(owner_api):
    web,app,vision=owner_api
    original=headers('original-edit-controller');web.post('/api/operator',headers=original,json={})
    task=web.post('/api/tasks',headers=original,json={'request_id':'edit-transfer-create','description':'找到人脸','target_kind':'face','quantity':'single'}).json()
    # Represent an ended historical round without operating hardware.
    owner=app.state.coordinator
    owner.record(task['task_id'],'started');owner.record(task['task_id'],'finished',state='completed')
    task=owner.current(task['task_id'])
    edited=web.post('/api/tasks/'+task['task_id']+'/edit',headers=original,json={'request_id':'edit-transfer-save','description':'找花','target_kind':'other','quantity':'single','expected_generation':task['generation'],'expected_revision':task['events'][-1]['sequence']})
    assert edited.status_code==200,edited.text
    result=web.post('/api/operator',headers=headers('next-edit-controller'),json={'idle_takeover':True})
    assert result.status_code==200 and result.json()['operator'],result.text
    assert owner.current(task['task_id'])['state']=='queued'


def test_bluetooth_mutations_require_operator_and_idle_task(owner_api,monkeypatch):
 from pi.vision_bluetooth import BluetoothAudio
 client,app,vision=owner_api;h=headers('bt-config-client');calls=[]
 monkeypatch.setattr(BluetoothAudio,'action',lambda self,body:calls.append(body) or {'ok':True})
 monkeypatch.setattr(BluetoothAudio,'status',lambda self:{'adapter':{'available':False}})
 assert client.get('/api/bluetooth').status_code==401
 assert client.get('/api/bluetooth',headers=h).json()['adapter']['available'] is False
 assert client.post('/api/bluetooth',headers=h,json={'action':'system'}).status_code==409
 client.post('/api/operator',headers=h,json={})
 assert client.post('/api/bluetooth',headers=h,json={'action':'system'}).status_code==200
 assert len(calls)==1
 task=client.post('/api/tasks',headers=h,json={'request_id':'bluetooth-busy-task','description':'找人脸','target_kind':'face','quantity':'single'}).json()
 vision.web_calibrated=True;app.state.coordinator.begin(task['task_id'])
 assert client.post('/api/bluetooth',headers=h,json={'action':'system'}).status_code==409
 assert len(calls)==1 and not app.state.coordinator.manual_inflight
