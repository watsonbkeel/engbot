"""Voice-client defaults and saved-center completion, without device actions."""
import pytest
from pi.visibot_prompts import PROMPTS, returning_count


@pytest.mark.parametrize('text,quantity', [('识别房间全部人','all'),('找一个红气球','single'),('寻找桌上的杯子','all')])
def test_new_voice_goals_use_scan_then_align(text, quantity):
    from pi.vision_client import parse_task_intent
    goal=parse_task_intent(text)
    assert goal['execution_mode']=='scan_then_align'
    assert goal['quantity']==quantity


@pytest.mark.parametrize('returned_home,success,failed,expected', [
    (True,2,0,'returned'),(False,2,0,'failed'),(True,1,1,'partial'),(True,0,1,'failed')])
def test_scan_completion_requires_confirmed_saved_center_return(monkeypatch, returned_home, success, failed, expected):
    import pi.vision_client as module
    class Inline:
        def __init__(self,target,**kwargs):self.target=target
        def start(self):self.target()
    monkeypatch.setattr(module,'Thread',Inline)
    client=module.VisionClient()
    client.request=lambda *args:{'state':'completed' if not failed else 'failed',
        'goal':{'execution_mode':'scan_then_align'},
        'events':[{'sequence':1,'kind':'finished','data':{'success':success,'failed':failed,
            'completion_basis':'paired_verified_photo','returned_home':returned_home}}],
        'result_summary':{'completion_basis':'paired_verified_photo','returned_home':returned_home}}
    client.watch('scan-task')
    assert client.poll_message()==PROMPTS[expected]


def test_scan_completion_cannot_substitute_old_origin_return(monkeypatch):
    import pi.vision_client as module
    class Inline:
        def __init__(self,target,**kwargs):self.target=target
        def start(self):self.target()
    monkeypatch.setattr(module,'Thread',Inline)
    client=module.VisionClient()
    client.request=lambda *args:{'state':'completed','goal':{'execution_mode':'scan_then_align'},
        'events':[{'sequence':1,'kind':'finished','data':{'success':1,'failed':0,
            'completion_basis':'paired_verified_photo','returned_origin':True,'returned_home':False}}],
        'result_summary':{'completion_basis':'paired_verified_photo','returned_origin':True,'returned_home':False}}
    client.watch('scan-task')
    assert client.poll_message()==PROMPTS['failed']


def test_saved_center_return_progress_reuses_local_count_text(monkeypatch):
    import pi.vision_client as module
    class Inline:
        def __init__(self,target,**kwargs):self.target=target
        def start(self):self.target()
    monkeypatch.setattr(module,'Thread',Inline)
    client=module.VisionClient()
    def request(method,path,body=None):
        if path=='/api/operator':return {'operator':True}
        if path.endswith('/lease'):return {'ok':True}
        return {'state':'running','photos':[{'target_id':'one','data':{'verified':True}},
            {'target_id':'two','data':{'verified':True}}],
            'events':[{'sequence':1,'kind':'returning_home','data':{}}]}
    client.request=request
    monkeypatch.setattr(client,'_watch_wait',lambda event,delay:setattr(client,'watch_epoch',client.watch_epoch+1) or True)
    client.watch('scan-task')
    assert client.poll_message()==returning_count(2)


@pytest.mark.parametrize('state,action,mode', [('queued','start','scan_then_align'),
    ('interrupted','restart','scan_then_align'),('paused','resume',None)])
def test_voice_selected_task_start_upgrades_but_resume_preserves_mode(state, action, mode):
    from pi.vision_client import VisionClient
    client=VisionClient()
    calls=[]
    def request(method,path,body=None):
        calls.append((method,path,body))
        if path=='/api/tasks':return {'tasks':[{'task_id':'selected','state':state,
            'goal':{'execution_mode':'paired_scan_as_you_go'}}]}
        if path=='/api/operator':return {'operator':True}
        if path=='/api/status':return {'execution_ready':True,'camera_active':True,'camera_fresh':True}
        return {'task_id':'selected','state':'running'}
    client.request=request
    client.watch=lambda ident:None
    client.task_text('开始已选任务')
    control=next(body for _,path,body in calls if path.endswith('/control'))
    assert control['action']==action
    assert control.get('execution_mode')==mode
