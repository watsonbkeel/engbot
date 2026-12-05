"""Authenticated live framing protocol and one-operator lease.

Reads never grant motion permission. Preview packets: !2sBBII (12 bytes),
magic VB, version 1, JPEG kind 1, uint32 epoch-ms, uint32 sensor sequence.
"""
import asyncio
import struct
import time
from threading import RLock
from .visibot import TaskError
from .vision_operator import valid_operator_request


def release_operator(runtime,coordinator,client):
    runtime.operator.validate_client(client)
    # Identity, task state and the release commit share both ownership locks.
    with coordinator.lock,runtime.operator.lock:
        coordinator.check_request()
        if not runtime.operator.view(client)['operator']:
            return runtime.operator.view(client)
        with coordinator.store.connect() as con:
            if coordinator.inflight or coordinator.manual_inflight or coordinator._active(con):
                raise TaskError('设备有未结束任务或在途动作，不能释放控制权',409)
        return runtime.operator.release(client)


def renew_operator(runtime,coordinator,client):
    with coordinator.lock:
        coordinator.check_request()
        return runtime.operator.renew(client)


class OperatorLease:
    def __init__(self,clock=time.monotonic):
        self.clock=clock;self.client=None;self.until=0.;self.lock=RLock();self.revision=0
        self.tenure_revision=0

    def view(self,client):
        with self.lock:
            remaining=max(0,self.until-self.clock())
            return {'operator':bool(remaining and self.client==client),'occupied':bool(remaining),
                    'controller':(__import__('hashlib').sha256(self.client.encode()).hexdigest()[:6] if remaining else None),'remaining_seconds':round(remaining,1)}

    @staticmethod
    def validate_client(client):
        if not isinstance(client,str) or not __import__('re').fullmatch(r'[A-Za-z0-9_-]{8,80}',client):
            raise TaskError('控制端编号无效',422)

    def identity(self):
        with self.lock:return (self.client,self.revision)

    def control_identity(self):
        """Claim/release fencing, allowing renewal within the same tenure."""
        with self.lock:return (self.client,self.tenure_revision)

    def claim(self,client,takeover=False):
        self.validate_client(client)
        with self.lock:
            view=self.view(client)
            if view['occupied'] and not view['operator'] and not takeover:return view
            self.client=client;self.until=self.clock()+30;self.revision+=1;self.tenure_revision+=1
            return self.view(client)

    def release(self,client=None,*,expected=None):
        if client is not None:self.validate_client(client)
        with self.lock:
            if expected is not None and expected!=(self.client,self.revision):return self.view(client)
            if client is not None and not self.view(client)['operator']:return self.view(client)
            self.client=None;self.until=0.;self.revision+=1;self.tenure_revision+=1
            return self.view(client)

    def renew(self,client):
        self.validate_client(client)
        with self.lock:
            if not self.view(client)['operator']:return self.view(client)
            self.until=self.clock()+30;self.revision+=1
            return self.view(client)

    def require(self,client):
        view=self.view(client)
        if (client is not None and not view['operator']) or (view['occupied'] and not view['operator']):raise TaskError('其他控制端正在操作，当前仅可观看或停止',409)
        return view


def pack_preview(jpeg,sequence,timestamp_ms):
    return struct.pack('!2sBBII',b'VB',1,1,int(timestamp_ms)&0xffffffff,int(sequence)&0xffffffff)+jpeg


def unpack_preview(data):
    if len(data)<14:raise ValueError('预览帧过短')
    magic,version,kind,timestamp,seq=struct.unpack('!2sBBII',data[:12])
    if magic!=b'VB' or version!=1 or kind!=1 or data[12:14]!=b'\xff\xd8':raise ValueError('预览帧无效')
    return seq,timestamp,data[12:]


class PreviewFlow:
    """One frame credit per connection, with conservative adaptive pacing."""
    def __init__(self,acknowledged=False,clock=time.monotonic):
        self.acknowledged=acknowledged;self.clock=clock
        self.inflight=None;self.last_sequence=None;self.sent_at=0.;self.next_send=0.
        self.interval=.2 if acknowledged else 1.
        self.fast_acks=0

    def ready(self,sequence):
        return self.inflight is None and sequence!=self.last_sequence and self.clock()>=self.next_send

    def sent(self,sequence):
        self.last_sequence=sequence;self.sent_at=self.clock()
        self.next_send=self.sent_at+self.interval
        if self.acknowledged:self.inflight=int(sequence)&0xffffffff

    def ack(self,sequence):
        if type(sequence) is not int or self.inflight is None or sequence!=self.inflight:return False
        if self.expired():return False
        elapsed=self.clock()-self.sent_at
        self.inflight=None
        if elapsed>=.4:
            self.interval=1. if elapsed>=1. else .5;self.fast_acks=0
        else:
            self.fast_acks+=1
            if self.fast_acks>=3:self.interval=max(.2,self.interval*.8);self.fast_acks=0
        self.next_send=max(self.next_send,self.sent_at+self.interval)
        return True

    def expired(self):
        return self.inflight is not None and self.clock()-self.sent_at>=5.


def compact_live_task(task):
    """UI snapshot only; descriptors and full evidence stay on the detail API."""
    def pick(source,keys):return {key:source[key] for key in keys if key in source}
    def scalars(source):return {k:v for k,v in source.items() if v is None or type(v) in (str,int,float,bool)}
    view=pick(task,('task_id','device_id','state','generation','round_generation','goal','created_at',
        'updated_at','started_at','execution_ready','not_ready_reason','result_summary'))
    view['live_compact']=True
    events=task.get('events',[])
    recent=events[-24:]
    boundary=next((event for event in reversed(events) if event['kind'] in ('restarted','edited')),None)
    if boundary and boundary not in recent:recent=[boundary,*recent]
    view['events']=[{**pick(e,('sequence','kind','created_at')),'data':scalars(e.get('data') or {})} for e in recent]
    view['revision']=events[-1]['sequence'] if events else 0
    view['targets']=[pick(t,('target_id','status','reason','completion_basis','photo_status','lamp_state',
        'lamp_result','thumbnail','photo','best_effort','centering_error','box','snapshot_captured_at',
        'source_sequence','pose','generation')) for t in task.get('targets',[])[:64]]
    view['photos']=[{**pick(p,('name','target_id','generation')),'data':scalars(p.get('data') or {})} for p in task.get('photos',[])[-64:]]
    scan=task.get('paired_scan')
    if scan:
        view['paired_scan']=pick(scan,('cursor','group_index','checked','total','stage','return_pose','returned_origin',
            'returned_home','schedule','version','recognition_failures','scan_settled','scan_deadline_at','scan_timeout_seconds'))
    return view


async def serve_live(socket,runtime,coordinator,vision,client_id,*,preview_ack=False,compact_tasks=False):
    from starlette.concurrency import run_in_threadpool
    from starlette.websockets import WebSocketDisconnect
    from .visibot import encode
    runtime.live_clients.add(id(socket))
    last_status=None;last_tasks={};next_status=0.;last_history=None
    flow=PreviewFlow(acknowledged=preview_ack)
    previous_active=set()
    async def receive():
        while True:
            message=await socket.receive_json()
            if message.get('type')=='preview_ack':
                flow.ack(message.get('sequence'))
            elif message.get('type')=='heartbeat':
                with coordinator.lock:
                    with coordinator.store.connect() as con:
                        busy=bool(coordinator.inflight or coordinator.manual_inflight or coordinator._active(con))
                    if busy and runtime.operator.renew(client_id)['operator']:
                        task_id=message.get('task_id')
                        if task_id:
                            try:runtime.lease(task_id,expected_generation=message.get('expected_generation'))
                            except TaskError:pass
            elif message.get('type')=='claim':
                body={k:v for k,v in message.items() if k!='type'}
                if not valid_operator_request(body):
                    await socket.send_json({'type':'operator','payload':{**runtime.operator.view(client_id),'error':'控制权请求无效'}});continue
                if body.get('release'):
                    try:view=await run_in_threadpool(release_operator,runtime,coordinator,client_id)
                    except TaskError as exc:view={**runtime.operator.view(client_id),'error':str(exc)}
                    await socket.send_json({'type':'operator','payload':view});continue
                if body.get('renew'):
                    try:view=await run_in_threadpool(renew_operator,runtime,coordinator,client_id)
                    except TaskError as exc:view={**runtime.operator.view(client_id),'error':str(exc)}
                    await socket.send_json({'type':'operator','payload':view});continue
                if body.get('idle_takeover'):
                    # Idle transfer has always been an HTTP-only operation.
                    # Do not silently interpret it as an ordinary claim.
                    await socket.send_json({'type':'operator','payload':{**runtime.operator.view(client_id),'error':'空闲接管请使用控制权接口'}});continue
                # Takeover ends the old task first. Never transfer an active
                # task merely by opening a second viewer.
                takeover=message.get('takeover') is True
                if takeover and runtime.operator.view(client_id)['occupied']:
                    coordinator.halt({'request_id':__import__('uuid').uuid4().hex})
                    if coordinator.inflight or coordinator.manual_inflight:
                        await socket.send_json({'type':'operator','payload':{**runtime.operator.view(client_id),'error':'正在停止旧动作，请稍候重新接管'}});continue
                await socket.send_json({'type':'operator','payload':runtime.operator.claim(client_id,takeover)})
    receiver=asyncio.create_task(receive())
    try:
        while not receiver.done():
            now=time.monotonic()
            if flow.expired():
                await socket.close(code=4504);return
            if now>=next_status:
                def snapshot():
                    result=runtime.status()
                    result.update(x=vision.x,y=vision.y,calibrated=vision.web_calibrated,
                        default_center=vision.default_center,lights_on=getattr(vision,'lights_on',None),
                        unified_control=True,device_id=coordinator.store.device_id,
                        operation_in_progress=bool(coordinator.manual_inflight or coordinator.inflight),
                        operator=runtime.operator.view(client_id))
                    return result,coordinator.history()
                status,history=await run_in_threadpool(snapshot)
                encoded=encode(status)
                if encoded!=last_status:
                    await asyncio.wait_for(socket.send_json({'type':'status','payload':status}),3)
                    last_status=encoded
                active={entry['task_id'] for entry in history['tasks'] if entry['state'] in
                        ('queued','running','paused','stopping','interrupted','awaiting_confirmation')}
                for entry in history['tasks']:
                    ident=entry['task_id']
                    if compact_tasks:
                        detailed=ident in active or ident in previous_active
                        # Event/checkpoint writes do not update tasks.updated.
                        # Only historical summaries can use the row as a cache key.
                        if detailed:
                            task=compact_live_task(await run_in_threadpool(coordinator.current,ident))
                            key=encode(task)
                        else:
                            task={**entry,'live_summary':True};key=encode(task)
                        if len(encode(task).encode('utf-8'))>65536:task={**entry,'live_summary':True}
                    else:
                        task=await run_in_threadpool(coordinator.current,ident);key=encode(task)
                    if last_tasks.get(ident)!=key:
                        await asyncio.wait_for(socket.send_json({'type':'task','seq':(task.get('events') or [{}])[-1].get('sequence',0),'payload':task}),3)
                        last_tasks[ident]=key
                previous_active=active
                ids=[task['task_id'] for task in history['tasks']]
                if ids!=last_history:
                    await socket.send_json({'type':'history','payload':ids});last_history=ids
                if set(last_tasks)!=set(ids):last_tasks={k:v for k,v in last_tasks.items() if k in ids}
                next_status=now+.4
            frame=runtime.preview_frame or runtime.observation or {}
            seq=frame.get('sequence',-1)
            if (runtime.preview is not None and 0<len(runtime.preview)<=262144 and flow.ready(seq)
                    and 0<=time.monotonic()-frame.get('monotonic',0)<1):
                # Reserve credit BEFORE awaiting the transport: an immediate
                # receiver acknowledgement must not race the inflight marker.
                flow.sent(seq)
                await asyncio.wait_for(socket.send_bytes(pack_preview(runtime.preview,seq,frame.get('captured_at',time.time())*1000)),3)
            await asyncio.sleep(1/15)
        await receiver
    except (WebSocketDisconnect,TimeoutError,RuntimeError):pass
    finally:
        runtime.live_clients.discard(id(socket))
        receiver.cancel()
        try:await receiver
        except (asyncio.CancelledError,WebSocketDisconnect,RuntimeError):pass
