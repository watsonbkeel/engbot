"""Slow first-hop regressions; fakes never touch camera, UART or providers."""
import asyncio
import copy
import json
from types import SimpleNamespace

import pytest
from pi.vision_live import pack_preview, unpack_preview
from tests.test_visibot_public import relay
from tests.test_visibot_voice_control import owner_api


def test_pi_credit_requires_matching_ack_and_paces_recovery():
    from pi.vision_live import PreviewFlow
    now=[0.];flow=PreviewFlow(acknowledged=True,clock=lambda:now[0])
    assert flow.ready(1)
    flow.sent(1)
    now[0]=.3
    assert not flow.ready(2)
    for seq in (True,1.0,'1',2,-1):assert not flow.ack(seq)
    assert flow.ack(1)
    assert flow.ready(1001)
    flow.sent(1001);now[0]=1.4
    assert flow.ack(1001) and flow.interval==1.
    flow.sent(1002);now[0]=1.5;flow.ack(1002)
    assert not flow.ready(1003), 'a fast acknowledgement must not cause a recovery burst'
    now[0]=2.4
    assert flow.ready(1003)


def test_credit_wrap_timeout_and_legacy_rate_are_bounded():
    from pi.vision_live import PreviewFlow
    now=[0.];flow=PreviewFlow(acknowledged=True,clock=lambda:now[0])
    flow.sent(2**32+1)
    assert flow.ack(1) and not flow.ack(1)
    now[0]=.2;flow.sent(2**32+2);now[0]=5.3
    assert flow.expired()
    assert not flow.ack(2) and flow.expired(), 'late ack cannot resurrect an expired stream'
    legacy=PreviewFlow(acknowledged=False,clock=lambda:now[0])
    legacy.sent(1);now[0]+=.3
    assert not legacy.ready(2)
    now[0]+=1
    assert legacy.ready(2) and not legacy.expired()


@pytest.mark.asyncio
async def test_pi_skips_thousand_frames_without_blocking_status_or_reading_old_details():
    from pi.vision_live import serve_live
    class Socket:
        def __init__(self):self.incoming=asyncio.Queue();self.frames=[];self.messages=[]
        async def receive_json(self):return await self.incoming.get()
        async def send_bytes(self,data):self.frames.append(unpack_preview(data)[0])
        async def send_json(self,data):self.messages.append(data)
        async def close(self,code):self.closed=code
    def forbidden(*args,**kwargs):pytest.fail('historical detail or hardware must not be read')
    import time
    runtime=SimpleNamespace(live_clients=set(),preview=b'\xff\xd8jpeg',observation={},
        preview_frame={'sequence':1,'monotonic':time.monotonic(),'captured_at':time.time()},
        status=lambda:{'active_task':None,'camera_active':True},
        operator=SimpleNamespace(view=lambda _:{}))
    history=[{'task_id':str(i),'state':'completed','generation':1,'goal':{},'updated_at':i} for i in range(50)]
    owner=SimpleNamespace(history=lambda:{'tasks':history},current=forbidden,
        store=SimpleNamespace(device_id='camera'),manual_inflight=False,inflight=None)
    vision=SimpleNamespace(x=0,y=0,web_calibrated=False,default_center={'x':0,'y':0})
    socket=Socket()
    worker=asyncio.create_task(serve_live(socket,runtime,owner,vision,'viewer-test',preview_ack=True,compact_tasks=True))
    try:
        await asyncio.sleep(.12)
        assert socket.frames==[1]
        assert len([m for m in socket.messages if m['type']=='task'])==50
        assert all(m['payload']['live_summary'] for m in socket.messages if m['type']=='task')
        runtime.preview_frame.update(sequence=1001,monotonic=time.monotonic())
        runtime.status=lambda:{'active_task':None,'camera_active':False}
        await socket.incoming.put({'type':'preview_ack','sequence':999})
        await asyncio.sleep(.45)
        assert socket.frames==[1]
        assert any(m['type']=='status' and m['payload']['camera_active'] is False for m in socket.messages)
        await socket.incoming.put({'type':'preview_ack','sequence':1})
        await asyncio.sleep(.15)
        assert socket.frames==[1,1001]
        history[0]['state']='running'
        task={**history[0],'events':[{'sequence':1,'kind':'started','data':{}}]}
        owner.current=lambda _:task
        await asyncio.sleep(.45)
        task['events'].append({'sequence':2,'kind':'motion_phase','data':{'phase':'returning_home'}})
        await asyncio.sleep(.45)
        assert any(m['type']=='task' and m.get('seq')==2 for m in socket.messages), 'progress changes even when task.updated_at does not'
    finally:
        worker.cancel();await asyncio.gather(worker,return_exceptions=True)
    assert not runtime.live_clients


def test_compact_task_keeps_ui_and_revision_without_large_evidence_or_mutation():
    from pi.vision_live import compact_live_task
    task={'task_id':'a'*32,'generation':2,'state':'running','goal':{'description':'手机'},
          'events':[{'sequence':i,'kind':'photo_verified','data':{'reason':'ok','paired_evidence':[{'features':[1.0]*10000}]}} for i in range(1,100)],
          'targets':[{'target_id':'T001','status':'completed','box':[0,0,.1,.1],'photo':'result.jpg',
              'best_effort':True,'centering_error':.03,'features':[1.0]*10000}],
          'photos':[{'name':'photo.jpg','target_id':'T001','data':{'verified':True,'paired_evidence':[1.0]*10000}}],
          'paired_scan':{'cursor':6,'checked':6,'total':6,'stage':'stream_aligning','samples':[{'features':[1]*10000}],'observations':[1]*10000},
          'result_summary':{'succeeded':1}}
    before=copy.deepcopy(task);view=compact_live_task(task)
    assert task==before
    assert view['events'][-1]['sequence']==99
    assert view['targets'][0]['box']==[0,0,.1,.1] and view['photos'][0]['data']['verified']
    assert view['targets'][0].get('photo')=='result.jpg' and view['targets'][0].get('centering_error')==.03
    assert view['targets'][0].get('best_effort') is True
    assert view['paired_scan']['checked']==6
    assert len(json.dumps(view))<12_000 and 'paired_evidence' not in json.dumps(view)


@pytest.mark.asyncio
async def test_public_releases_upstream_only_after_matching_consumer_ack():
    from english_class.vision_relay import LivePreviewRelay
    class Socket:
        async def send_bytes(self,data):pass
        async def send_text(self,data):pass
    acknowledged=[]
    async def upstream_ack(seq):acknowledged.append(seq)
    relay=LivePreviewRelay(Socket(),acknowledged=True,upstream_ack=upstream_ack)
    worker=asyncio.create_task(relay.send())
    try:
        relay.push(pack_preview(b'\xff\xd8jpeg',7,123));await asyncio.sleep(.01)
        assert acknowledged==[]
        relay.ack(True);relay.ack(8);await asyncio.sleep(.01)
        assert acknowledged==[]
        relay.ack(7);await asyncio.sleep(.01)
        assert acknowledged==[7]
        relay.ack(7);await asyncio.sleep(.01)
        assert acknowledged==[7]
    finally:worker.cancel();await asyncio.gather(worker,return_exceptions=True)


@pytest.mark.asyncio
async def test_public_discarded_frame_releases_upstream_credit():
    from english_class.vision_relay import LivePreviewRelay
    class Socket:
        async def send_bytes(self,data):pytest.fail('stale frame forwarded')
        async def send_text(self,data):pass
    now=[0.];acks=[]
    async def ack(seq):acks.append(seq)
    relay=LivePreviewRelay(Socket(),acknowledged=True,clock=lambda:now[0],upstream_ack=ack)
    relay.push(pack_preview(b'\xff\xd8jpeg',7,123));now[0]=2
    worker=asyncio.create_task(relay.send())
    try:
        await asyncio.sleep(.01)
        assert acks==[7]
    finally:worker.cancel();await asyncio.gather(worker,return_exceptions=True)


def test_authenticated_public_socket_negotiates_and_forwards_only_valid_ack(relay,monkeypatch):
    import queue
    import websockets.asyncio.client
    client,_=relay;sent=queue.Queue()
    class Upstream:
        def __init__(self):self.done=asyncio.Event()
        async def send(self,message):
            body=json.loads(message);sent.put(body)
            if body.get('type')=='preview_ack':self.done.set()
        def __aiter__(self):return self.frames()
        async def frames(self):
            yield pack_preview(b'\xff\xd8jpeg',42,123)
            await self.done.wait()
            raise OSError('test-only upstream disconnect after acknowledgement')
    class Connection:
        async def __aenter__(self):return Upstream()
        async def __aexit__(self,*args):pass
    monkeypatch.setattr(websockets.asyncio.client,'connect',lambda *a,**k:Connection())
    with client.websocket_connect('/vision/ws') as socket:
        socket.send_json({'type':'hello','token':'Parent_A_very_long_token','student_id':'s001',
            'device_id':'camera-a','client_id':'readonly-viewer','control':False,'preview_ack':True,'compact_tasks':True})
        assert unpack_preview(socket.receive_bytes())[0]==42
        hello=sent.get(timeout=2)
        assert hello['preview_ack'] is True and hello['compact_tasks'] is True and hello['control'] is False
        socket.send_json({'type':'preview_ack','sequence':41})
        socket.send_json({'type':'preview_ack','sequence':True})
        socket.send_json({'type':'preview_ack','sequence':42})
        assert sent.get(timeout=2)=={'type':'preview_ack','sequence':42}
        assert sent.empty(), 'acks must not become a claim, heartbeat or motion'
        assert socket.receive()['type']=='websocket.close'


@pytest.mark.parametrize('flag,expected',[(True,True),('true',False),(1,False),(False,False)])
def test_owner_negotiation_is_strict_and_preview_does_not_claim_control(owner_api,monkeypatch,flag,expected):
    web,app,vision=owner_api
    async def serve(socket,*args,**kwargs):
        await socket.send_json(kwargs)
    monkeypatch.setattr('pi.vision_live.serve_live',serve)
    before=app.state.runtime.operator.until
    with web.websocket_connect('/api/live') as socket:
        socket.send_json({'type':'hello','token':'voice-test-private-control-token','client_id':'readonly-viewer',
            'control':False,'preview_ack':flag,'compact_tasks':flag})
        assert not socket.receive_json()['payload']['operator']
        assert socket.receive_json()=={'preview_ack':expected,'compact_tasks':expected}
    assert app.state.runtime.operator.until==before
    assert app.state.runtime.camera.process is None


@pytest.mark.asyncio
async def test_legacy_consumer_releases_pi_only_after_downstream_transport_returns():
    from english_class.vision_relay import LivePreviewRelay
    started=asyncio.Event();finish=asyncio.Event();acks=[]
    class Socket:
        async def send_bytes(self,data):started.set();await finish.wait()
        async def send_text(self,data):pass
    async def ack(seq):acks.append(seq)
    relay=LivePreviewRelay(Socket(),acknowledged=False,upstream_ack=ack)
    relay.push(pack_preview(b'\xff\xd8jpeg',7,123));worker=asyncio.create_task(relay.send())
    try:
        await asyncio.wait_for(started.wait(),1)
        assert acks==[]
        finish.set();await asyncio.sleep(.01)
        assert acks==[7]
    finally:worker.cancel();await asyncio.gather(worker,return_exceptions=True)
