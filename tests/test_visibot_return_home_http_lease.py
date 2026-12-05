"""WS loss must preserve HTTP-controlled return; lease expiry still stops motion."""
from types import SimpleNamespace
import time

import pytest

from tests.test_visibot_paired_scan import rig
from tests.test_visibot_stream_scan import stream_rig
from tests.test_visibot_voice_control import owner_api,headers


@pytest.mark.parametrize('scenario',['http_fallback','offline','hidden','foreign_owner'])
def test_return_home_after_websocket_loss_requires_valid_visible_http_owner(stream_rig,owner_api,monkeypatch,scenario):
    import pi.vision_runtime as runtime_module
    rt,owner,task,trace,peak=stream_rig
    web,app,vision=owner_api
    original_time=runtime_module.time
    class Clock:
        offset=0.
        def monotonic(self):return original_time.monotonic()+self.offset
        def __getattr__(self,key):return getattr(original_time,key)
    clock=Clock();monkeypatch.setattr(runtime_module,'time',clock)
    rt.operator.clock=clock.monotonic
    h=headers('return-http-controller');renewals=[];return_attempts=[]
    original_move=rt.move_to
    def controlled_return(ident,generation,x,y,**kwargs):
        progress=owner.current(ident).get('paired_scan') or {}
        if progress.get('stage')=='returning_home' and [x,y]==progress['return_pose']:
            return_attempts.append((rt.vision.x,rt.vision.y,len(trace)))
            if scenario=='foreign_owner':
                # The original lease expires; a new explicit ordinary claim is
                # permitted. The old controller's renew must never reclaim it.
                clock.offset+=31
                assert web.post('/api/operator',headers=headers('return-other-controller'),json={}).json()['operator']
                assert not web.post('/api/operator',headers=h,json={'renew':True}).json()['operator']
                rt.check(ident,generation)
            for _ in range(6):
                clock.offset+=10
                if scenario=='http_fallback':
                    renewed=web.post('/api/operator',headers=h,json={'renew':True})
                    assert renewed.status_code==200 and renewed.json()['operator']
                    leased=web.post('/api/tasks/'+ident+'/lease',headers=h,json={'expected_generation':generation})
                    assert leased.status_code==200 and leased.json()['ok']
                    renewals.append(generation)
                # offline/hidden send no HTTP renewal. This is the production
                # 30-second check, with only the clock controlled by this test.
                rt.check(ident,generation)
        return original_move(ident,generation,x,y,**kwargs)
    monkeypatch.setattr(rt,'move_to',controlled_return)
    with monkeypatch.context() as state_patch:
        state_patch.setattr(app.state,'coordinator',owner)
        state_patch.setattr(app.state,'runtime',rt)
        assert web.post('/api/operator',headers=h,json={}).json()['operator']
        # Establish a genuine viewer connection and close it before execution.
        # No WebSocket heartbeat exists while the target and return run.
        with web.websocket_connect('/api/live') as socket:
            socket.send_json({'type':'hello','token':'voice-test-private-control-token',
                              'client_id':'return-http-controller','control':False})
            assert socket.receive_json()['type']=='operator'
        rt.start(task['task_id']);rt.thread.join(15)
        assert not rt.thread.is_alive()
        saved=owner.current(task['task_id'])
    assert return_attempts and len(saved['photos'])==1
    assert saved['photos'][0]['data']['verified'] is True
    assert [entry for entry in trace if entry[0]=='light']==[('light',True),('light',False)]
    kinds=[event['kind'] for event in saved['events']]
    assert kinds.index('paired_signal_settled')<kinds.index('returning_home')
    if scenario=='http_fallback':
        assert len(renewals)==6 and clock.offset==60
        assert saved['state']=='completed' and saved['result_summary']['returned_home'] is True
        assert kinds.count('returned_home')==1 and 'connection_lost' not in kinds
        assert (rt.vision.x,rt.vision.y)==tuple(saved['paired_scan']['return_pose'])
    else:
        assert saved['state']=='paused' and saved['paired_scan']['stage']=='returning_home'
        assert saved['result_summary']['returned_home'] is False
        assert 'returned_home' not in kinds and 'connection_lost' in kinds
        old_x,old_y,boundary=return_attempts[0]
        assert (rt.vision.x,rt.vision.y)==(old_x,old_y)
        assert not [entry for entry in trace[boundary:] if entry[0]=='move']
        assert not renewals
