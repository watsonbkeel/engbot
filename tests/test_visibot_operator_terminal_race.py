"""Terminal cleanup cannot clear a later control lease; no hardware."""
from pi.visibot import TaskCoordinator, TaskStore
from pi.vision_runtime import Runtime
import pytest


@pytest.mark.parametrize('next_client',['terminal-new-owner','terminal-old-owner',None])
def test_terminal_cleanup_does_not_release_newly_claimed_owner(tmp_path,next_client):
    class Hardware:
        x=y=0;web_calibrated=True
        def execute(self,*args,**kwargs):raise AssertionError('no hardware allowed')
    owner=TaskCoordinator(TaskStore(tmp_path/'terminal-race.sqlite','race-camera'),Hardware())
    runtime=Runtime(owner,tmp_path)
    task=owner.create(dict(request_id='terminal-race-create',description='找手机',target_kind='other',quantity='single',framing_version=2))
    owner.begin(task['task_id']);task=owner.current(task['task_id'])
    runtime.operator.claim('terminal-old-owner')
    def finish_then_new_owner(*args):
        owner.record(task['task_id'],'finished',dict(success=1),state='completed',generation=task['generation'])
        if next_client is not None:runtime.operator.claim(next_client,True)
    runtime.run_visual=finish_then_new_owner
    try:
        runtime.run(task,operator_identity=runtime.operator.identity())
        if next_client is None:assert not runtime.operator.view(None)['occupied']
        else:assert runtime.operator.view(next_client)['operator'] is True
    finally:runtime.close()


@pytest.mark.parametrize('next_client',['delayed-new-owner','delayed-old-owner'])
def test_delayed_worker_cannot_bind_or_release_successor_lease(tmp_path,monkeypatch,next_client):
    import pi.vision_runtime as module
    from pi.visibot import TaskError
    class Hardware:
        x=y=0;web_calibrated=True
        def execute(self,*args,**kwargs):raise AssertionError('no hardware allowed')
    class DelayedThread:
        def __init__(self,target,args=(),**kwargs):self.target=target;self.args=args
        def start(self):pass
        def is_alive(self):return False
        def join(self,*args,**kwargs):pass
        def dispatch(self):self.target(*self.args)
    monkeypatch.setattr(module,'Thread',DelayedThread)
    owner=TaskCoordinator(TaskStore(tmp_path/'delayed-race.sqlite','race-camera'),Hardware())
    runtime=Runtime(owner,tmp_path)
    runtime.calibration.save(dict(x=0,y=0,x_min=0,x_max=0,y_min=0,y_max=0,fov_x=60,fov_y=40,
        x_sign=1,y_sign=-1,min_step=1,max_step=5,backlash=0,overlap=.4,measured=True))
    runtime.camera_active=True;runtime.capabilities={'other':True}
    task=owner.create(dict(request_id='delayed-race-create',description='找手机',target_kind='other',quantity='single',framing_version=2))
    runtime.operator.claim('delayed-old-owner')
    def revoked_before_motion(*args):raise TaskError('任务已由后来的接管撤销')
    runtime.run_visual=revoked_before_motion
    try:
        runtime.start(task['task_id'])
        owner.halt(dict(request_id='delayed-worker-takeover'))
        runtime.operator.claim(next_client,True)
        successor_identity=runtime.operator.identity()
        runtime.thread.dispatch()
        assert runtime.operator.view(next_client)['operator'] is True
        assert runtime.operator.identity()==successor_identity
        assert owner.current(task['task_id'])['state']=='stopped'
    finally:runtime.close()
