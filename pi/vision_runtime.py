"""Real task executor. All movement/capture passes durable coordinator fencing.

No camera, UART or provider call is made by construction, status or recovery.
"""
from __future__ import annotations
import base64
import json
import logging
import math
import os
from pathlib import Path
import select
import subprocess
from threading import BoundedSemaphore, Event, RLock, Thread
from contextlib import contextmanager
from contextvars import copy_context
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from typing import Literal

from pydantic import Field, StrictBool, model_validator
from .visibot import Input, TaskError, TaskHandoffInput, encode
from .vision_assets import Assets
from .vision_cloud import ObservationChanged
from .vision_geometry import BoundedAlign, StableGate, VisualServo, PredictiveServo, VisualStableGate, CloudStableGate, TargetMap, scan_positions, similarity, six_face_plan, centering_tolerance, centered, FACE_POSITION_TOLERANCE, snapshot_destination

HANDOFF_TIMEOUT = 25.


class CalibrationInput(Input):
    mode:Literal['measured','bounded']='measured'
    x:int=Field(strict=True,ge=-180,le=180)
    y:int=Field(strict=True,ge=-30,le=90)
    x_min:int=Field(strict=True,ge=-180,le=180)
    x_max:int=Field(strict=True,ge=-180,le=180)
    y_min:int=Field(strict=True,ge=-30,le=90)
    y_max:int=Field(strict=True,ge=-30,le=90)
    fov_x:float|None=Field(default=None,gt=5,le=140,allow_inf_nan=False)
    fov_y:float|None=Field(default=None,gt=5,le=120,allow_inf_nan=False)
    x_sign:int=Field(strict=True,ge=-1,le=1)
    y_sign:int=Field(strict=True,ge=-1,le=1)
    min_step:int=Field(strict=True,ge=1,le=5)
    max_step:int=Field(strict=True,ge=1,le=10)
    backlash:float|None=Field(default=None,ge=0,le=5,allow_inf_nan=False)
    overlap:float|None=Field(default=None,ge=.3,le=.8,allow_inf_nan=False)
    measured:StrictBool
    range_confirmed:StrictBool=False
    directions_confirmed:StrictBool=False

    @model_validator(mode='after')
    def safe(self):
        if not self.x_min<=self.x<=self.x_max or not self.y_min<=self.y<=self.y_max or self.x_sign==0 or self.y_sign==0 or self.min_step>self.max_step:
            raise ValueError('须现场测量、确认当前位置及范围，方向必须为1或-1')
        if self.mode=='bounded':
            if (not self.range_confirmed or not self.directions_confirmed or self.measured
                    or any(v is not None for v in (self.fov_x,self.fov_y,self.backlash,self.overlap))
                    or self.min_step!=1):
                raise ValueError('限定范围模式须现场确认方向及范围，不填未测视场或回差；最小步长1度')
        elif not self.measured or any(v is None for v in (self.fov_x,self.fov_y,self.backlash,self.overlap)):
            raise ValueError('完整标定须实测视场、步长及回差')
        if len(scan_positions(self.model_dump()))>200:
            raise ValueError('扫描点超过200，请缩小扫描范围')
        return self


class ReferenceInput(Input):
    data:str=Field(max_length=5_400_000)
    subject:tuple[float,float,float,float]|None=None
    match_mode:Literal['appearance','face','semantic']='appearance'


class ConfirmInput(Input):
    request_id:str=Field(pattern=r'^[A-Za-z0-9_-]{8,80}$')
    target_id:str|None=Field(default=None,pattern=r'^T[0-9]{3}$')
    accept:StrictBool|None=None
    selection:Literal['selected','all']|None=None
    target_ids:list[str]|None=Field(default=None,max_length=64)
    expected_generation:int|None=Field(default=None,strict=True,ge=1)

    @model_validator(mode='after')
    def explicit_selection(self):
        if self.selection is None:
            if not self.target_id or self.accept is None:raise ValueError('旧确认须指定target_id和accept')
        elif (self.target_id is not None or self.accept is not None or self.expected_generation is None or not self.target_ids
              or len(set(self.target_ids))!=len(self.target_ids)
              or any(not __import__('re').fullmatch(r'T[0-9]{3}',t) for t in self.target_ids)
              or (self.selection=='selected' and len(self.target_ids)!=1)):
            raise ValueError('须明确候选集合及轮次；单选只能选一个')
        return self


class Calibration:
    def __init__(self,path):
        self.path=Path(path)
        self.profile=None
        self.confirmed_this_process=False
        if self.path.is_file():
            try: self.profile=CalibrationInput.model_validate_json(self.path.read_text()).model_dump()
            except (ValueError,OSError): pass

    def ready(self,position_known):
        return bool(self.profile and self.confirmed_this_process and position_known)

    def save(self,profile):
        profile=CalibrationInput.model_validate(profile).model_dump()
        self.path.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
        temp=self.path.with_name(self.path.name+'.'+uuid.uuid4().hex+'.tmp')
        try:
            fd=os.open(temp,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
            with os.fdopen(fd,'w') as f:
                f.write(encode(profile));f.flush();os.fsync(f.fileno())
            os.replace(temp,self.path)
        finally: temp.unlink(missing_ok=True)
        self.profile=profile;self.confirmed_this_process=True


class CameraWorker:
    def __init__(self,python=None):
        self.python=python or os.environ.get('VISION_PYTHON','/usr/bin/python3')
        self.process=None
        self.lock=RLock()
        self.metrics_reported=0.

    def call(self,body):
        with self.lock:
            if self.process is None:
                self.process=subprocess.Popen([self.python,'-u',str(Path(__file__).with_name('vision_worker.py'))],
                    stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,bufsize=0)
            try:
                self.process.stdin.write((encode(body)+'\n').encode());self.process.stdin.flush()
                deadline=time.monotonic()+45
                chunks=bytearray()
                while time.monotonic()<deadline:
                    ready,_,_=select.select([self.process.stdout],[],[],max(0,deadline-time.monotonic()))
                    if not ready: break
                    part=os.read(self.process.stdout.fileno(),65536)
                    if not part: break
                    chunks.extend(part)
                    if len(chunks)>8_000_000: raise ValueError('视觉响应超过限制')
                    if chunks.endswith(b'\n'):
                        result=json.loads(chunks)
                        if 'metrics' in result and time.monotonic()-self.metrics_reported>=60:
                            self.metrics_reported=time.monotonic()
                            logging.getLogger('visibot-metrics').info('metrics %s',encode(result['metrics']))
                        if not result['ok']:
                            if result.get('error_code')=='observation_changed':raise ObservationChanged(result['error'])
                            raise TaskError(result['error'],422)
                        return result['result']
                raise RuntimeError('视觉进程超时或断开；不会重发原动作')
            except (TaskError,ObservationChanged): raise
            except Exception:
                self.close()
                raise TaskError('相机进程异常，已阻止后续动作，请停止并检查相机及依赖',503) from None

    def close(self):
        with self.lock:
            if self.process:
                self.process.terminate()
                try: self.process.wait(timeout=3)
                except subprocess.TimeoutExpired: self.process.kill();self.process.wait(timeout=3)
                self.process=None


class Runtime:
    def __init__(self,owner,directory):
        self.owner=owner;self.vision=owner.vision
        self.directory=Path(directory)/'visibot-assets'
        self.directory.mkdir(parents=True,exist_ok=True,mode=0o700)
        self.camera=CameraWorker()
        from .vision_cloud import CloudPerception
        self.perception=CloudPerception()
        self.assets=Assets(self.directory,self.camera)
        self.vault=self.assets.vault
        from .vision_inventory import MediaInventory
        self.media=MediaInventory(self)
        self.owner.media=self.media
        self.calibration=Calibration(Path(directory)/'vision-calibration.json')
        self.lock=RLock();self.closed=Event()
        self.thread=None;self.preview_thread=None;self.maintenance_thread=None
        self.handoff_threads={}
        self.camera_active=False;self.observation=None;self.preview=None;self.preview_frame=None;self.observed_jpeg=None;self.error=None
        from .vision_live import OperatorLease
        self.operator=OperatorLease()
        self.live_clients=set()
        self.camera_generation=0;self.http_preview_until=0.;self.preview_ready=Event()
        self.lease_until=0.;self.started=0.
        self.axis_direction={}
        self.model_requests=0;self.stats_round=None
        # Shared by every phase and retained while late, uncancellable provider
        # calls finish after stop. A new round cannot open two extra slots.
        self.recognition_slots=BoundedSemaphore(2)
        self.startup_thread=None
        self.startup_check={'state':'disabled','code':None,'message':None}
        self.self_check={'state':'pending','direction_source':'persisted_on_site'}
        self.capabilities={k:False for k in ('red_balloon','reference','bottle','face','person')}

    def start_startup_check(self):
        """Explicit lifespan hook; constructor/status/recovery remain passive."""
        from .vision_startup import MESSAGES
        mode=os.environ.get('VISION_STARTUP_CHECK','disabled')
        with self.lock,self.owner.lock:
            if self.startup_thread or self.closed.is_set() or mode=='disabled':return
            if mode!='pan_tilt_feedback':
                self.startup_check={'state':'failed','code':'configuration','message':MESSAGES['configuration']}
                return
            self.startup_check={'state':'checking','code':'checking','message':MESSAGES['checking']}
            epoch=self.owner.manual_epoch
            self.startup_thread=Thread(target=self._startup_feedback,args=(epoch,),daemon=True)
            self.startup_thread.start()

    def refresh_position(self,client):
        """Explicit idle-owner retry; status reads never trigger hardware IO."""
        with self.lock,self.owner.hardware_lock:
            with self.owner.lock,self.operator.lock,self.owner.store.connect() as con:
                self.owner.check_request()
                self.owner.writable()
                if not self.operator.view(client)['operator']:
                    raise TaskError('请先取得空闲控制权',409)
                if self.owner._active(con) or self.owner.inflight or self.owner.manual_inflight:
                    raise TaskError('请先等待任务与动作结束',409)
                if os.environ.get('VISION_STARTUP_CHECK')!='pan_tilt_feedback':
                    raise TaskError('该设备未启用真实位置反馈，请现场确认位置',409)
                identity=self.operator.control_identity()
                self.owner.manual_epoch+=1;epoch=self.owner.manual_epoch
                self.vision.web_calibrated=False;self.calibration.confirmed_this_process=False
                self.startup_check={'state':'checking','code':'checking','message':'正在开机自检，请稍候。'}
            def guard():
                self.owner.check_request()
                if identity!=self.operator.control_identity() or not self.operator.view(client)['operator']:
                    from .vision_startup import StartupError
                    raise StartupError('cancelled')
            self._startup_feedback(epoch,guard=guard)
            return self.status()

    def _startup_feedback(self,epoch,*,guard=None):
        from .vision_startup import MESSAGES,StartupError,read_position,position
        # Use the same locks as manual/task actions. Do not resume or cancel
        # recovered tasks: reading encoders is independent of task ownership.
        with self.lock,self.owner.hardware_lock:
            claimed=False
            try:
                with self.owner.lock:
                    if guard:guard()
                    if self.closed.is_set() or self.owner.manual_epoch!=epoch:raise StartupError('cancelled')
                    if self.owner.inflight or self.owner.manual_inflight:raise StartupError('unavailable')
                    self.owner.manual_inflight=True;claimed=True
                if os.environ.get('VISIBOT_SAFE_MODE')=='1':raise StartupError('maintenance')
                c=self.calibration.profile
                if not c:raise StartupError('no_profile')
                try:
                    c=CalibrationInput.model_validate(c).model_dump()
                except ValueError:raise StartupError('no_profile') from None
                try:home=self.vision.default_center
                except (RuntimeError,ValueError,OSError):raise StartupError('no_home') from None
                if (not home or not c['x_min']<=home['x']<=c['x_max']
                        or not c['y_min']<=home['y']<=c['y_max']):raise StartupError('no_home')
                # UART/firmware may not yet answer the first cold-boot probe.
                # Retry only fresh read-only feedback, never an actuator action.
                for attempt in range(3):
                    with self.owner.lock:
                        if guard:guard()
                        if self.closed.is_set() or self.owner.manual_epoch!=epoch:raise StartupError('cancelled')
                    try:
                        measured=position(read_position(self.calibration.path.parent))
                        break
                    except StartupError as exc:
                        if exc.code not in ('unavailable','unstable') or attempt==2:raise
                        logging.getLogger('uvicorn.error').warning(
                            'startup_feedback attempt=%d outcome=retry code=%s',attempt+1,exc.code)
                        self.closed.wait(.5*(2**attempt))
                if (not c['x_min']<=measured['pan']<=c['x_max']
                        or not c['y_min']<=measured['tilt']<=c['y_max']):raise StartupError('outside_range')
                with self.owner.lock:
                    if guard:guard()
                    if self.closed.is_set() or self.owner.manual_epoch!=epoch:raise StartupError('cancelled')
                    self.vision.x,self.vision.y=round(measured['pan']),round(measured['tilt'])
                    self.vision.web_calibrated=True
                    self.calibration.confirmed_this_process=True
                    self.startup_check={'state':'ready','code':'ready','message':MESSAGES['ready'],
                                        'position_source':'servo_feedback','position':measured}
                    logging.getLogger('uvicorn.error').info('startup_feedback attempt=%d outcome=ready',attempt+1)
            except Exception as exc:
                code=exc.code if isinstance(exc,StartupError) else 'unavailable'
                self.startup_check={'state':'failed','code':code,'message':MESSAGES[code]}
                logging.getLogger('uvicorn.error').warning('startup_feedback outcome=failed code=%s',code)
            finally:
                if claimed:
                    with self.owner.lock:self.owner.manual_inflight=False

    def status(self):
        ready=self.calibration.ready(self.vision.web_calibrated)
        observation={k:v for k,v in (self.observation or {}).items() if k!='jpeg'}
        age=time.monotonic()-(self.preview_frame or observation).get('monotonic',0)
        try:face_plan=six_face_plan(self.calibration.profile,getattr(self.vision,'default_center',None)) if self.calibration.profile else {'reason':'尚未确认安全范围'}
        except ValueError as exc:face_plan={'reason':str(exc)}
        return {'execution_ready':ready,'not_ready_reason':None if ready else self.startup_check.get('message') or '未完成本次开机的现场标定确认，已阻止自动运动',
                'startup_check':dict(self.startup_check),
                'face_search_plan':face_plan,
                'camera_active':self.camera_active,'camera_fresh':bool(self.camera_active and age<1),
                'observation':observation,'camera_error':self.error,
                'calibration':self.calibration.profile,'calibration_confirmed':ready,'capabilities':self.capabilities,
                'self_check':self.self_check,'viewer_count':len(self.live_clients),'media_cleanup':self.media.cleanup_status(),
                'model_requests':self.model_requests,'model_requests_task_id':self.stats_round[0] if self.stats_round else None,
                'model_requests_round':self.stats_round[1] if self.stats_round else None,'task_timeout_seconds':900,
                'safe_mode':os.environ.get('VISIBOT_SAFE_MODE')=='1','active_task':next(({k:t[k] for k in ('task_id','state','generation','goal','created_at','started_at','updated_at')} for t in self.owner.history()['tasks'] if t['state'] in ('queued','running','paused','stopping','interrupted','awaiting_confirmation')),None),
                'lease_seconds':max(0,round(self.lease_until-time.monotonic(),1))}

    def handoff_status(self,request_id):
        with self.owner.lock,self.owner.store.connect() as con:
            row=con.execute('SELECT data FROM task_handoffs WHERE request_id=?',(request_id,)).fetchone()
            if row is None:raise TaskError('未找到替换收据；不会重新发送或开始任务',404)
            return json.loads(row[0])

    def _write_handoff(self,receipt):
        receipt={**receipt,'updated_at':time.time()}
        with self.owner.lock,self.owner.store.connect() as con:
            con.execute('UPDATE task_handoffs SET data=? WHERE request_id=?',(encode(receipt),receipt['request_id']))
        return receipt

    def handoff(self,payload,client,*,request_guard=None):
        """Explicitly cancel exactly one observed round and reserve its result.

        The receipt is durable; permission to start remains boot-local and
        bound to this voice command and control tenure. Replays only read it.
        """
        payload=TaskHandoffInput.model_validate(payload).model_dump()
        self.operator.validate_client(client)
        guard=request_guard or self.owner.check_request
        with self.lock,self.owner.lock,self.operator.lock:
            self.owner.writable();guard()
            with self.owner.store.connect() as con:
                cached=self.owner.store.replay(con,payload['request_id'],'handoff',payload)
                if cached is not None:
                    row=con.execute('SELECT data FROM task_handoffs WHERE request_id=?',(payload['request_id'],)).fetchone()
                    if row is None:raise TaskError('替换收据不可用，请读取任务状态',503)
                    return json.loads(row[0])
                old=self.owner.store.view(con,payload['old_task_id'])
                active=self.owner._active(con)
                if old['generation']!=payload['expected_generation'] or (active and active['id']!=old['task_id']):
                    raise TaskError('旧任务或轮次已变化，未取消任何后来的任务')
                if old['state']=='deleted' or self.owner.manual_inflight or (self.owner.inflight and self.owner.inflight!=old['task_id']):
                    raise TaskError('手动操作或旧任务状态已变化，未替换任务')
                pending=any(json.loads(r[0])['phase']=='waiting' for r in con.execute('SELECT data FROM task_handoffs'))
                if pending:raise TaskError('已有替换正在等待收尾，请查询原收据')
                # Do not broadly halt: only this task and observed generation
                # lose their dispatch authority. Terminal same-round tasks are
                # a safe no-op cancellation, not a restart of the old goal.
                stopped_generation=old['generation']
                if old['state'] in ('queued','running','paused','stopping','interrupted','awaiting_confirmation'):
                    stopped_generation+=1
                    state='stopping' if self.owner.inflight==old['task_id'] else 'stopped'
                    con.execute('UPDATE tasks SET state=?,generation=?,updated=? WHERE id=?',
                                (state,stopped_generation,time.time(),old['task_id']))
                    self.owner.store.event(con,old['task_id'],'handoff_cancelled',
                        dict(request_id=payload['request_id'],expected_generation=old['generation']))
                now=time.time()
                receipt=dict(request_id=payload['request_id'],phase='waiting',old_task_id=old['task_id'],
                             old_generation=old['generation'],stopped_generation=stopped_generation,
                             new_task_id=None,new_generation=None,error_code=None,detail='等待旧任务和关灯安全收尾',
                             created_at=now,updated_at=now)
                con.execute('INSERT INTO task_handoffs VALUES (?,?)',(payload['request_id'],encode(receipt)))
                self.owner.store.finish(con,payload['request_id'],receipt)
            # This explicitly authorized transfer happens once at acceptance;
            # no delayed worker is permitted to claim again after another user.
            self.operator.claim(client,True)
            identity=self.operator.control_identity()
            self.owner.manual_epoch+=1
            manual_epoch=self.owner.manual_epoch
            old_worker=self.thread
            context=copy_context()
            worker=Thread(target=context.run,
                          args=(self._complete_handoff,payload,client,identity,manual_epoch,old_worker,guard),daemon=True)
            self.handoff_threads[payload['request_id']]=worker
            try:worker.start()
            except Exception:
                self.handoff_threads.pop(payload['request_id'],None)
                self._write_handoff({**receipt,'phase':'blocked','error_code':'worker_unavailable',
                    'detail':'替换线程未能启动，旧任务已停止，新目标未开始'})
                raise TaskError('替换线程未能启动，请查询替换收据',503) from None
            return receipt

    def _handoff_check(self,payload,client,identity,manual_epoch,guard):
        guard()
        if self.closed.is_set():raise TaskError('服务关闭，替换授权已撤销')
        if os.environ.get('VISIBOT_SAFE_MODE')=='1':raise TaskError('安全维护模式，未开始替换目标')
        receipt=self.handoff_status(payload['request_id'])
        if receipt['phase']!='waiting':raise TaskError('替换收据已结束')
        if self.operator.control_identity()!=identity or not self.operator.view(client)['operator']:
            raise TaskError('控制权已变更或到期，未自动接管后来的操作端')
        old=self.owner.current(receipt['old_task_id'])
        if old['generation']!=receipt['stopped_generation'] or old['state'] not in ('stopping','stopped','completed','failed'):
            raise TaskError('旧任务停止后的轮次已变化')
        with self.owner.store.connect() as con:
            active=self.owner._active(con)
        if active and active['id']!=old['task_id']:raise TaskError('已有后来的任务，未自动替换')
        if self.owner.manual_epoch!=manual_epoch:raise TaskError('替换已被停止命令撤销')
        return receipt

    @contextmanager
    def _handoff_hardware_slot(self,payload,client,identity,manual_epoch,guard,deadline):
        while not self.owner.hardware_lock.acquire(timeout=.05):
            with self.owner.lock,self.operator.lock:
                self._handoff_check(payload,client,identity,manual_epoch,guard)
            if time.monotonic()>=deadline:raise TaskError('等待硬件安全收尾超时，未开始新目标')
        try:
            if time.monotonic()>=deadline:raise TaskError('替换授权等待超时，未开始新目标')
            yield
        finally:self.owner.hardware_lock.release()

    def _handoff_ready(self,payload):
        """Recheck live safety while holding runtime, owner and operator locks."""
        if self.owner.inflight or self.owner.manual_inflight:raise TaskError('仍有在途动作')
        progress=self.owner.current(payload['old_task_id']).get('paired_scan') or {}
        result=progress.get('signal_results',{}).get(progress.get('signal_target'))
        if (getattr(self.vision,'lights_on',None) is not False
                or (progress.get('signal_token') and (not result or result.get('off_confirmed') is not True))):
            raise TaskError('关灯未确认，请现场处理；未开始新目标')
        if not self.calibration.ready(self.vision.web_calibrated) or getattr(self.vision,'last_error',None):
            raise TaskError('未完成现场标定确认，禁止自动运动')
        c=self.calibration.profile
        if not (c['x_min']<=self.vision.x<=c['x_max'] and c['y_min']<=self.vision.y<=c['y_max']):
            raise TaskError('当前位置超出已确认范围，请在现场回中并重新确认')
        return (self.vision.x,self.vision.y,encode(c))

    def _complete_handoff(self,payload,client,identity,manual_epoch,old_worker,guard):
        deadline=time.monotonic()+HANDOFF_TIMEOUT
        error_code='handoff_changed'
        try:
            while True:
                with self.owner.lock,self.operator.lock:
                    self._handoff_check(payload,client,identity,manual_epoch,guard)
                    busy=bool(self.owner.inflight or self.owner.manual_inflight)
                if not busy and not (old_worker and old_worker.is_alive()):break
                if time.monotonic()>=deadline:
                    error_code='settlement_timeout';raise TaskError('旧动作或线程尚未安全结束，未开始新目标')
                self.closed.wait(.05)
            # Camera preparation is serialized, but the fresh-frame wait must
            # release BOTH locks: the preview pump needs self.lock, and taking
            # it while another camera command waits on hardware would deadlock.
            with self.lock,self._handoff_hardware_slot(payload,client,identity,manual_epoch,guard,deadline):
                with self.owner.lock,self.operator.lock:
                    self._handoff_check(payload,client,identity,manual_epoch,guard)
                    error_code='light_off_unconfirmed'
                    if getattr(self.vision,'lights_on',None) is not False:
                        raise TaskError('关灯未确认，请现场处理；未开始新目标')
                    progress=self.owner.current(payload['old_task_id']).get('paired_scan') or {}
                    if progress.get('signal_token'):
                        result=progress.get('signal_results',{}).get(progress.get('signal_target'))
                        if not result or result.get('off_confirmed') is not True:
                            raise TaskError('旧提示灯收尾未确认，未开始新目标')
                    error_code='preparation_failed'
                    prepared_pose=self._handoff_ready(payload)
                if not self.camera_active:
                    def preparation_guard():
                        with self.owner.lock,self.operator.lock:
                            self._handoff_check(payload,client,identity,manual_epoch,guard)
                            if time.monotonic()>=deadline:raise TaskError('替换准备超时，未开始新目标')
                    self.camera_control(True,request_guard=preparation_guard)
            fresh_deadline=min(deadline,time.monotonic()+6)
            while not self.status()['camera_fresh']:
                with self.owner.lock,self.operator.lock:
                    self._handoff_check(payload,client,identity,manual_epoch,guard)
                if time.monotonic()>=fresh_deadline:raise TaskError('相机没有新鲜画面，未开始新目标')
                self.closed.wait(.05)
            # Other explicitly authorized controls may run during the wait.
            # Revalidate the reservation and the exact prepared safety state,
            # then keep create/start atomic; never restart from a stale pose.
            with self.lock,self._handoff_hardware_slot(payload,client,identity,manual_epoch,guard,deadline):
                with self.owner.lock,self.operator.lock:
                    receipt=self._handoff_check(payload,client,identity,manual_epoch,guard)
                    if time.monotonic()>=deadline:raise TaskError('替换准备超时，未开始新目标')
                    if prepared_pose!=self._handoff_ready(payload):raise TaskError('等待画面期间位置或安全范围已变化，未开始新目标')
                    if not self.status()['camera_fresh']:raise TaskError('相机画面已失效，未开始新目标')
                    created=self.owner.create(payload['new_goal'])
                    receipt=self._write_handoff({**receipt,'new_task_id':created['task_id'],
                        'new_generation':created['generation']})
                    try:started=self.start(created['task_id'])
                    except Exception:
                        current=self.owner.current(created['task_id'])
                        if (current['state'],current['generation'],len(current['events']))==('queued',1,1):
                            self.owner.control(created['task_id'],dict(request_id=uuid.uuid4().hex,action='cancel_unstarted',
                                expected_generation=created['generation'],expected_revision=created['events'][-1]['sequence']))
                        raise
                    self._write_handoff({**receipt,'phase':'started','new_task_id':started['task_id'],
                        'new_generation':started['generation'],'error_code':None,'detail':'新目标已开始'})
        except Exception as exc:
            try:
                receipt=self.handoff_status(payload['request_id'])
                if receipt['phase']=='waiting':
                    self._write_handoff({**receipt,'phase':'blocked','error_code':error_code,
                        'detail':str(exc) if isinstance(exc,TaskError) else '准备或执行结果未确认，请读取设备状态'})
            except Exception:self.owner.storage_failed=True
        finally:
            self.handoff_threads.pop(payload['request_id'],None)

    def calibrate(self,body):
        with self.lock,self.owner.manual_access(allow_queued_preparation=True):
            if body.get('mode')=='bounded':
                if not self.vision.web_calibrated:
                    raise TaskError('当前位置未知，请先在现场回中确认')
                if (body['x'],body['y'])!=(self.vision.x,self.vision.y):
                    raise TaskError('位置已变化，请刷新后重新确认')
            self.calibration.save(body)
            self.vision.x,self.vision.y=body['x'],body['y']
            self.vision.web_calibrated=True
        return self.status()

    def reuse_safety_profile(self):
        c=self.calibration.profile
        if not c or not self.vision.web_calibrated:return False
        if not c['x_min']<=self.vision.x<=c['x_max'] or not c['y_min']<=self.vision.y<=c['y_max']:return False
        # These signs and limits were explicitly confirmed on this device.
        # Reuse them only after an explicit on-site recovery of known pose.
        self.calibration.confirmed_this_process=True
        return True

    def camera_control(self,active,*,request_guard=None):
        with self.lock,self.owner.manual_access(allow_queued_preparation=True):
            check=request_guard or self.owner.check_request
            check()
            self.camera_generation+=1
            if active:
                self.capabilities=self.camera.call({'action':'capabilities'})
                check()
                self.camera.call({'action':'start'})
                self.camera_active=True;self.error=None
                check()
                initial=self.camera.call({'action':'preview'})
                check()
                if initial.get('jpeg'):
                    self.preview=base64.b64decode(initial.pop('jpeg'));self.preview_frame=initial;self.observation=initial
                if not self.preview_thread or not self.preview_thread.is_alive():
                    self.preview_thread=Thread(target=self.preview_loop,daemon=True);self.preview_thread.start()
            else:
                self.camera_active=False
                self.camera.call({'action':'stop'})
                self.preview=None;self.preview_frame=None;self.observation=None
                self.preview_ready.set()
        return self.status()

    def request_preview(self):
        # Three nominal 1Hz polls tolerate jitter without repeatedly switching.
        with self.lock:
            self.http_preview_until=time.monotonic()+3.
            frame=self.preview_frame or {}
            if self.camera_active and self.preview is not None and 0<=time.monotonic()-frame.get('monotonic',0)<1:
                return self.preview
            if not self.camera_active:raise TaskError('相机画面已断流或未开启',503)
            self.preview_ready.clear()
        self.preview_ready.wait(.8)
        with self.lock:
            frame=self.preview_frame or {}
            if self.camera_active and self.preview is not None and 0<=time.monotonic()-frame.get('monotonic',0)<1:
                return self.preview
        raise TaskError('相机画面已断流或未开启',503)

    def manual_capture(self):
        if not self.camera_active:
            raise TaskError('请先在现场开启连续相机预览')
        directory=Path(os.environ.get('VISION_IMAGE_DIR','/home/chs/vision_images'))
        directory.mkdir(parents=True,exist_ok=True)
        path=directory/('capture_'+uuid.uuid4().hex+'.jpg')
        result=self.camera.call({'action':'capture','path':str(path)})
        path.chmod(0o600)
        self.vault.seal(path)
        captured=result.get('captured_at',time.time())
        try:
            with self.owner.lock,self.owner.store.connect() as con:
                self.media.add(con,path.name,path,'manual',data={'captured_at':captured,'retain_until':captured+7*86400,'encrypted':True})
        except Exception:
            path.unlink(missing_ok=True);raise
        self.vision.latest=path
        return path

    def preview_loop(self):
        while not self.closed.wait(1/15):
            with self.lock:
                if not self.camera_active: return
                generation=self.camera_generation
                include_jpeg=bool(self.live_clients) or time.monotonic()<self.http_preview_until
            try:
                frame=self.camera.call({'action':'preview','include_jpeg':include_jpeg})
                jpeg=base64.b64decode(frame.pop('jpeg')) if frame.get('jpeg') else None
                if time.monotonic()-frame['monotonic']>.5:raise TaskError('相机预览过期')
                with self.lock:
                    if self.closed.is_set() or not self.camera_active or generation!=self.camera_generation:continue
                    if self.preview_frame and frame['sequence']<self.preview_frame.get('sequence',-1):continue
                    self.preview_frame=frame;self.preview=jpeg
                    if jpeg:self.preview_ready.set()
                    if not self.thread or not self.thread.is_alive():self.observation=frame
            except Exception as exc:
                with self.lock:
                    if self.closed.is_set() or not self.camera_active or generation!=self.camera_generation:continue
                    self.error=str(exc);self.camera_active=False;return

    def observe(self,goal=None,reference=None):
        active_task=next((t for t in self.owner.history()['tasks'] if t['state']=='running'),None) if goal else None
        if active_task:active_task=self.owner.current(active_task['task_id'])
        pose=(self.vision.x,self.vision.y)
        previous_sequence=None
        for attempt in range(1,4):
            if active_task:self.check(active_task['task_id'],active_task['generation'])
            if pose!=(self.vision.x,self.vision.y):raise TaskError('线上识别期间云台位置发生变化，未使用旧结果',503)
            frame=self.camera.call({'action':'frame'})
            if time.monotonic()-frame['monotonic']>.5:raise TaskError('传感器帧过期，未发送线上识别',503)
            if previous_sequence is not None and frame['sequence']<=previous_sequence:raise TaskError('重新观察未取得新的传感器帧，已阻止运动',503)
            previous_sequence=frame['sequence']
            if not goal:break
            if active_task:self.observation={**frame,'task_id':active_task['task_id'],'generation':active_task['generation'],'phase':'recognizing','recognition_attempt':attempt,'recognition_attempt_limit':3}
            self.model_requests+=1
            try:
                with self.recognition_slot(active_task['task_id'] if active_task else None,active_task['generation'] if active_task else None):
                    frame=self.perception.observe(self.camera,frame,goal,reference,self.vault)
            except ObservationChanged as exc:
                if active_task:self.check(active_task['task_id'],active_task['generation'])
                if pose!=(self.vision.x,self.vision.y):raise TaskError('线上识别期间云台位置发生变化，未使用旧结果',503) from None
                if not active_task:raise TaskError(str(exc),503) from None
                if attempt==3:raise TaskError('连续3次识别期间画面变化或结果过期，未使用旧框运动；请让目标短暂停留后重新开始',503) from None
                self.owner.record(active_task['task_id'],'observation_retry',{'attempt':attempt+1,'limit':3,'reason':str(exc),'motion':False},generation=active_task['generation'])
                self.observation={**frame,'task_id':active_task['task_id'],'generation':active_task['generation'],'phase':'reobserving','recognition_attempt':attempt+1,'recognition_attempt_limit':3}
                self.closed.wait(.2)
                continue
            except ValueError as exc:raise TaskError(str(exc),503) from None
            if active_task:self.check(active_task['task_id'],active_task['generation'])
            if pose!=(self.vision.x,self.vision.y):raise TaskError('线上识别期间云台位置发生变化，未使用旧结果',503)
            break
        if time.monotonic()-frame['monotonic']>.5:
            raise TaskError('相机帧过期，禁止使用旧画面控制',503)
        jpeg=base64.b64decode(frame.pop('jpeg'))
        self.observed_jpeg=(frame['sequence'],jpeg)
        if not self.preview_frame or frame['sequence']>=self.preview_frame.get('sequence',-1):
            self.preview=jpeg;self.preview_frame=frame
        active_task=next((t for t in self.owner.history()['tasks'] if t['state']=='running'),None)
        if active_task:frame={**frame,'task_id':active_task['task_id'],'generation':self.owner.current(active_task['task_id'])['generation']}
        self.observation=frame
        self.error=None
        return frame

    def lease(self,task_id,*,expected_generation=None):
        if expected_generation is not None and (type(expected_generation) is not int or expected_generation<1):
            raise TaskError('任务续约代次无效',422)
        with self.owner.lock:
            self.owner.check_request()
            task=self.owner.current(task_id)
            if expected_generation is not None and (task['generation']!=expected_generation or task['state']!='running'):
                raise TaskError('任务代次或状态已变化，未续约',409)
            if task['state'] in ('running','awaiting_confirmation'):
                self.lease_until=time.monotonic()+30
            return {'ok':True,'lease_seconds':max(0,self.lease_until-time.monotonic())}

    def start(self,task_id,*,restart=False,execution_mode=None):
        with self.lock:
            if not self.calibration.ready(self.vision.web_calibrated):
                raise TaskError('未完成现场标定确认，禁止自动运动')
            if not self.camera_active:
                raise TaskError('请先在现场开启连续预览并确认画面正常')
            if self.thread and self.thread.is_alive():
                raise TaskError('已有执行线程，请稍候刷新')
            task=self.owner.current(task_id)
            goal=task['goal']
            upgraded=None
            if execution_mode is not None:
                if execution_mode not in ('find_and_return','paired_scan_as_you_go','scan_then_align') or (execution_mode=='find_and_return' and goal['quantity']!='single'):raise TaskError('执行流程无效；快速查找回正仅用于单目标',422)
                upgraded={**goal,'framing_version':2,'execution_mode':execution_mode};goal=upgraded
            if goal.get('framing_version',1)==1 and self.calibration.profile.get('mode')=='bounded' and goal['quantity']!='single':
                raise TaskError('限定范围模式仅用于寻找单个目标；全部目标需要完整视场标定',422)
            c=self.calibration.profile
            if goal.get('execution_mode')=='paired_scan_as_you_go':
                try:self.paired_positions()
                except ValueError as exc:raise TaskError(str(exc),422) from None
            if goal.get('execution_mode')=='scan_then_align':
                try:self.stream_positions()
                except ValueError as exc:raise TaskError(str(exc),422) from None
            if goal.get('execution_mode')=='find_and_return' or (goal.get('execution_mode') not in ('paired_scan_as_you_go','scan_then_align') and goal.get('framing_version',1)==2 and goal['target_kind']=='face' and goal['quantity']=='single'):
                try:six_face_plan(c,getattr(self.vision,'default_center',None))
                except ValueError as exc:raise TaskError(str(exc),422) from None
            if not (c['x_min']<=self.vision.x<=c['x_max'] and c['y_min']<=self.vision.y<=c['y_max']):
                raise TaskError('当前位置超出已确认范围，请在现场回中并重新确认')
            if not self.capabilities.get(goal['target_kind']):
                raise TaskError('线上视觉模型不可用或该类别不支持；不会回退本地模型',422)
            if goal['target_kind']=='reference':
                required={'face':'face_reference','semantic':'semantic_reference'}.get(goal['match_mode'])
                if required and not self.capabilities.get(required):raise TaskError('参考图匹配不可用；不支持通过头像确认人物身份',422)
                record,_=self.assets.get(goal['reference_id'])
                if list(goal['subject'])!=record['subject'] or goal['match_mode']!=record.get('match_mode','appearance'):
                    raise TaskError('任务主体与已上传参考图不一致',422)
            # Bind the task and lease before the worker can be delayed. An old
            # worker must never adopt a successor lease when it finally runs.
            with self.owner.lock,self.operator.lock:
                self.owner.begin(task_id,restart=restart,goal=upgraded)
                operator_identity=self.operator.identity()
                task=self.owner.current(task_id)
            self.lease_until=time.monotonic()+30
            self.started=time.monotonic()
            key=(task_id,task.get('round_generation'))
            if self.stats_round!=key:self.model_requests=0;self.stats_round=key
            self.thread=Thread(target=self.run,args=(task,operator_identity),daemon=True)
            self.thread.start()
        return self.owner.current(task_id)

    def paired_positions(self):
        # The return pose is the confirmed actual starting pose, distinct from
        # default_center. Freeze the same six safe planned scan positions.
        return six_face_plan(self.calibration.profile,{'x':self.vision.x,'y':self.vision.y})['positions']

    def stream_positions(self):
        # The new schedule scans and returns relative to the saved center.
        return six_face_plan(self.calibration.profile,getattr(self.vision,'default_center',None))['positions']

    @contextmanager
    def recognition_slot(self,ident=None,generation=None,*,deadline=None):
        while True:
            remaining=deadline-time.monotonic() if deadline is not None else .1
            if remaining<=0:raise TimeoutError('识别排队超过本张总时限')
            if self.recognition_slots.acquire(timeout=min(.1,remaining)):break
            if ident is not None:self.check(ident,generation)
            elif self.closed.is_set():raise TaskError('服务正在关闭')
        try:
            if deadline is not None and time.monotonic()>=deadline:raise TimeoutError('识别排队超过本张总时限')
            if ident is not None:self.check(ident,generation)
            yield
        finally:self.recognition_slots.release()

    def perceive_limited(self,ident,generation,image,goal,sequence,reference=None,*,deadline=None,on_start=None):
        with self.recognition_slot(ident,generation,deadline=deadline):
            self.check(ident,generation)
            args=(image,goal,sequence)+((reference,) if reference is not None else ())
            with self.lock:
                if deadline is not None and time.monotonic()>=deadline:
                    raise TimeoutError('识别排队超过本张总时限')
                self.model_requests+=1
            if on_start is not None:on_start(time.monotonic())
            result=self.perception.perceive(*args)
            self.check(ident,generation)
            return result

    def check(self,ident,generation):
        if self.closed.is_set(): raise TaskError('服务正在关闭')
        task=self.owner.current(ident)
        if task['generation']!=generation or task['state']!='running': raise TaskError('任务已暂停、停止或撤销')
        if time.monotonic()>self.lease_until:
            self.owner.control(ident,{'request_id':uuid.uuid4().hex,'action':'pause'})
            self.owner.record(ident,'connection_lost',{'reason':'30秒未收到控制端续约，已暂停'})
            raise TaskError('控制连接租约到期，已暂停')
        if time.monotonic()-self.started>900: raise TaskError('任务超过15分钟总时限')
        if not self.calibration.ready(self.vision.web_calibrated): raise TaskError('标定状态失效')

    def dispatch(self,ident,generation,intent,operation):
        self.check(ident,generation)
        return self.owner.dispatch(ident,generation,operation,action_id=uuid.uuid4().hex,expires_at=time.time()+25,intent=intent)

    def move_to(self,ident,generation,x,y,*,step_limit=None,face_search=False,deadline=None):
        c=self.calibration.profile
        if face_search:
            goal=self.owner.current(ident)['goal']
            if not (goal.get('execution_mode') in ('find_and_return','paired_scan_as_you_go','scan_then_align') or (goal.get('framing_version',1)==2 and goal['target_kind']=='face' and goal['quantity']=='single')):raise TaskError('20度快移只用于已授权的六点或双图搜索、估算定位及返回')
            limit=min(20,step_limit or 20)
        else:limit=min(c['max_step'],step_limit) if step_limit is not None else c['max_step']
        if not 1<=limit<=(20 if face_search else 10):raise TaskError('移动步长上限无效')
        x,y=round(x),round(y)
        if not c['x_min']<=x<=c['x_max'] or not c['y_min']<=y<=c['y_max']:
            raise TaskError('需要的朝向超出现场标定范围')
        # Bound every physical step, including travel between scan positions.
        for axis,desired in [('x',x),('y',y)]:
            for _ in range(400):
                if deadline is not None and time.monotonic()>=deadline:
                    raise TaskError('目标复核超时，未亮灯')
                current=getattr(self.vision,axis)
                if current==desired: break
                delta=max(-limit,min(limit,desired-current))
                direction=('right' if delta>0 else 'left') if axis=='x' else ('up' if delta>0 else 'down')
                step={'action':'move','direction':direction,'angle':abs(delta)}
                def operation(step=step):
                    result=self.vision.execute({'steps':[step],'actions':['move']})
                    if self.vision.last_error: raise TaskError(self.vision.last_error,503)
                    return {'message':result,'x':self.vision.x,'y':self.vision.y}
                self.dispatch(ident,generation,step,operation)
        self.owner.record(ident,'moved',{'x':x,'y':y},generation=generation)

    def record_observation(self,ident,frame,pose):
        name='observation_'+uuid.uuid4().hex+'.jpg'
        path=self.directory/name
        if not self.observed_jpeg or self.observed_jpeg[0]!=frame['sequence']:raise TaskError('候选快照与识别源帧不匹配，已阻止使用旧图')
        snapshot=self.observed_jpeg[1]
        fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
        with os.fdopen(fd,'wb') as f:
            f.write(snapshot);f.flush();os.fsync(f.fileno())
        try:self.vault.seal(path)
        except Exception:
            path.unlink(missing_ok=True)
            raise
        data={**frame,'pose':pose,'thumbnail':name,'generation':self.owner.current(ident).get('round_generation') or self.owner.current(ident)['generation'],'saved_at':time.time(),'retain_until':time.time()+7*86400,'encrypted':True}
        with self.owner.lock,self.owner.store.connect() as con:
            con.execute('INSERT INTO observations VALUES (?,?,?)',(ident,name,encode(data)))
            self.media.add(con,name,path,'observation',ident,data['generation'],data)
        return name

    def capture_all(self,task):
        start=max((e['sequence'] for e in task['events'] if e['kind'] in ('restarted','edited')),default=0)
        decision=next((e for e in reversed(task['events']) if e['sequence']>start and e['kind']=='candidates_confirmed'),None)
        return decision['data']['selection']=='all' if decision else task['goal']['quantity']=='all'

    def run(self,task,operator_identity=None):
        ident,generation,goal=task['task_id'],task['generation'],task['goal']
        reference=str(self.assets.get(goal['reference_id'])[1]) if goal.get('reference_id') else None
        try:
            c=self.calibration.profile
            if goal.get('execution_mode')=='scan_then_align':
                from .vision_stream_scan import ScanThenAlign
                from .vision_single_scan import SingleTargetScan
                progress=task.get('paired_scan')
                early=(progress.get('version')==3 if progress is not None else goal.get('target_count')==1)
                (SingleTargetScan if early else ScanThenAlign)(self,task,reference).run()
                return
            if goal.get('execution_mode')=='paired_scan_as_you_go':
                from .vision_paired_scan import PairedScan
                PairedScan(self,task,reference).run()
                return
            if goal.get('framing_version',1)==2:
                self.run_visual(task,reference)
                return
            if c.get('mode')=='bounded':
                self.run_bounded(task,reference)
                return
            targets=task['targets']
            run_start=max((e['sequence'] for e in task['events'] if e['kind'] in ('restarted','edited')),default=0)
            scanned=any(e['kind']=='scan_complete' and e['sequence']>run_start for e in task['events'])
            if not scanned:
                mapping=TargetMap(c)
                positions=scan_positions(c)
                covered=0
                for x,y in positions:
                    self.check(ident,generation)
                    self.move_to(ident,generation,x,y)
                    # Reject transitional frames; confirm across 3 new frames.
                    self.closed.wait(.5)
                    for _ in range(3):
                        self.check(ident,generation)
                        frame=self.observe(goal,reference)
                        name=self.record_observation(ident,frame,[x,y])
                        mapping.add(frame['detections'],x,y,observation=name)
                        if len(mapping.targets)>64:raise TaskError('候选超过64个，扫描未完成；请缩小范围或减少干扰')
                        self.closed.wait(.15)
                    covered+=1
                    self.owner.record(ident,'scan_progress',{'covered':covered,'total':len(positions),'candidates':len(mapping.targets)},generation=generation)
                    if goal['quantity']=='single' and any(t['views']>=3 and t['status']=='confirmed' for t in mapping.targets): break
                targets=mapping.freeze()
                for t in targets:
                    t['thumbnail']=next((n for n in reversed(t['observations']) if n),None)
                    if t['views']<3: t['status']='pending_confirmation';t['reason']='不足3帧连续证据'
                self.owner.save_targets(ident,targets,generation)
                self.owner.record(ident,'scan_complete',{'covered':covered,'total':len(positions),'scope':'仅标定范围内可见目标','early_exit':covered<len(positions)},generation=generation)
            if any(t['status']=='pending_confirmation' for t in targets):
                self.owner.record(ident,'confirmation_required',{'count':sum(t['status']=='pending_confirmation' for t in targets)},state='awaiting_confirmation',generation=generation)
                return
            if not targets:
                self.owner.record(ident,'finished',{'reason':'扫描范围未找到可信目标','success':0,'not_covered':'遮挡及视野盲区'},state='failed',generation=generation)
                return
            for t in targets:
                if t['status'] in ('rejected','completed','failed','lost'): continue
                self.check(ident,generation)
                try:
                    self.move_to(ident,generation,*t['pose'])
                    self.align(ident,generation,goal,reference,t)
                    t['status']='completed'
                except TaskError as exc:
                    self.check(ident,generation)
                    t['status']='failed';t['reason']=str(exc)
                    self.owner.record(ident,'target_failed',{'target_id':t['target_id'],'reason':str(exc)},generation=generation)
                self.owner.save_targets(ident,targets,generation)
                if not self.capture_all(task) and t['status']=='completed': break
            success=sum(t['status']=='completed' for t in targets)
            failed=sum(t['status'] in ('failed','lost') for t in targets)
            self.owner.record(ident,'finished',{'success':success,'failed':failed,'rejected':sum(t['status']=='rejected' for t in targets),
                'scope':'仅已标定扫描范围内可见目标；不保证遮挡区域','not_covered':'遮挡区域和视野盲区'},
                state='completed' if success and not failed else 'failed',generation=generation)
        except Exception as exc:
            try:
                current=self.owner.current(ident)
                if current['state']=='running' and current['generation']==generation:
                    self.owner.record(ident,'failed',{'reason':str(exc) if isinstance(exc,TaskError) else '执行器异常，请检查设备日志'},state='failed',generation=generation)
            except Exception:
                self.owner.storage_failed=True

        finally:
            # A terminal task no longer owns status or either control lease.
            # Keep preview alive; never send a reset/center hardware command.
            with self.owner.lock, self.owner.store.connect() as con:
                current=self.owner.store.view(con,ident)
                if current['state'] not in ('running','awaiting_confirmation'):
                    self.lease_until=0.
                    frame=self.preview_frame or {}
                    self.observation={**frame,'phase':'idle'}
                    if operator_identity is not None and not self.owner.inflight and not self.owner.manual_inflight and not self.owner._active(con):
                        self.operator.release(expected=operator_identity)

    def self_check_visual(self,ident,generation):
        if self.self_check['state'] in ('verified','cached'):return
        self.self_check={'state':'checking','direction_source':'persisted_on_site'}
        self.owner.record(ident,'motion_phase',{'phase':'self_check'},generation=generation)
        c=dict(self.calibration.profile);verified=[]
        for axis in ('x','y'):
            self.check(ident,generation)
            mark=self.camera.call({'action':'mark_scene'})
            if mark.get('contrast',0)<8:continue
            origin=(self.vision.x,self.vision.y);position=getattr(self.vision,axis)
            delta=2 if position+2<=c[axis+'_max'] else -2 if position-2>=c[axis+'_min'] else 0
            if not delta:continue
            desired=list(origin);desired[0 if axis=='x' else 1]+=delta
            self.move_to(ident,generation,*desired,step_limit=2)
            self.closed.wait(.2);self.check(ident,generation)
            comparison=self.camera.call({'action':'compare_scene'})
            shift=comparison.get('dx' if axis=='x' else 'dy',0)
            # Weak texture or a moving scene cannot establish motor direction.
            if comparison.get('response',0)>.25 and abs(shift)>=.75 and abs(comparison.get('dy' if axis=='x' else 'dx',0))<max(2,abs(shift)*.4):
                c[axis+'_sign']=-1 if shift/delta>0 else 1;verified.append(axis)
            self.move_to(ident,generation,*origin,step_limit=2)
            self.closed.wait(.2)
        if verified:self.calibration.save(c)
        self.self_check={'state':'verified' if len(verified)==2 else 'cached','verified_axes':verified,
            'direction_source':'visual_pulse' if len(verified)==2 else 'persisted_on_site','note':'特征不足的轴沿用现场确认方向；未使用猜测的出厂方向'}
        self.owner.record(ident,'self_check',self.self_check,generation=generation)

    def run_visual(self,task,reference):
        """Local v2 scan. Unknown optical coverage is never called complete."""
        ident,generation,goal=task['task_id'],task['generation'],task['goal']
        if goal.get('execution_mode')=='find_and_return' or (goal['target_kind']=='face' and goal['quantity']=='single'):
            self.run_six_face(task,reference)
            return
        self.self_check_visual(ident,generation)
        if goal['target_kind']=='reference':
            scene=self.observe()
            if scene.get('brightness',128)<45 and not getattr(self.vision,'lights_on',False):
                self.dispatch(ident,generation,{'action':'lights','on':True},lambda:(self.vision.set_lights(True) or {'lights_on':True}))
                self.owner.record(ident,'auto_light',{'on':True,'reason':'低光参考图搜索；结束后可手动关灯'},generation=generation)
                self.closed.wait(.3)
        c=self.calibration.profile
        targets=task['targets']
        run_start=max((e['sequence'] for e in task['events'] if e['kind'] in ('restarted','edited')),default=0)
        scanned=any(e['kind']=='scan_complete' and e['sequence']>run_start for e in task['events'])
        if not scanned:
            from .vision_geometry import visual_scan_positions
            positions=visual_scan_positions({**c,'x':self.vision.x,'y':self.vision.y})
            targets=[];covered=0
            self.owner.record(ident,'motion_phase',{'phase':'searching','step_limit':10},generation=generation)
            for x,y in positions:
                self.check(ident,generation)
                self.move_to(ident,generation,x,y,step_limit=10)
                self.closed.wait(.2)
                first=self.observe(goal,reference)
                self.closed.wait(.1)
                frame=self.observe(goal,reference)
                self.observation={**frame,'phase':'searching','scan_index':covered+1,'scan_total':len(positions)}
                if frame['sequence']<=first['sequence']:raise TaskError('重复相机帧，已停止扫描')
                candidates=[]
                for d in frame['detections']:
                    bx,by,bw,bh=d['box']
                    consistent=[a for a in first['detections'] if math.hypot(a['box'][0]+a['box'][2]/2-bx-bw/2,a['box'][1]+a['box'][3]/2-by-bh/2)<.05 and similarity(a.get('signature'),d.get('signature'))>=.85]
                    if not consistent:continue
                    if goal['target_kind']=='person' and bw*bh<.01:
                        self.owner.record(ident,'small_target',{'reason':'疑似人体过小；转向不能缩短距离，请现场靠近后重试'},generation=generation)
                        continue
                    candidates.append(d)
                name=self.record_observation(ident,frame,[x,y]) if candidates else None
                used=set()
                for d in candidates:
                    # Cross-pose merging requires position, appearance and local
                    # background agreement. Ambiguous neighbours stay separate.
                    matches=[]
                    for i,t in enumerate(targets):
                        if i in used:continue
                        dx,dy=x-t['pose'][0],y-t['pose'][1]
                        old=t.get('track_box',t['box']);new=d['box']
                        continuity=abs((new[0]+new[2]/2)-(old[0]+old[2]/2))<.4 and abs((new[1]+new[3]/2)-(old[1]+old[3]/2))<.4
                        if abs(dx)<=10 and abs(dy)<=10 and continuity and similarity(t.get('signature'),d.get('signature'))>.97 and similarity(t.get('context_signature'),d.get('context_signature'))>.96:
                            matches.append(i)
                    if len(matches)==1:
                        i=matches[0];t=targets[i];used.add(i)
                        t.update(pose=[x,y],track_box=list(d['box']),thumbnail=name,snapshot_captured_at=frame['captured_at'],source_sequence=frame['sequence'])
                        t['views']+=2
                        continue
                    t={**d,'target_id':f'T{len(targets)+1:03d}','track_box':list(d['box']),'pose':[x,y],
                       'views':2,'status':'confirmed' if d['confidence']=='high' and not matches else 'pending_confirmation',
                       'thumbnail':name,'snapshot_captured_at':frame['captured_at'],'source_sequence':frame['sequence'],'association_evidence':'sampled_pose+appearance+local_background; heuristic, moving or similar targets may duplicate'}
                    if matches:t['reason']='相邻目标关联不确定，请选择候选'
                    targets.append(t);used.add(len(targets)-1)
                    if len(targets)>64:raise TaskError('候选超过64个，请缩小范围')
                covered+=1
                self.owner.save_targets(ident,targets,generation)
                self.owner.record(ident,'scan_progress',{'covered':covered,'total':len(positions),'candidates':len(targets)},generation=generation)
                if goal['quantity']=='single' and targets:break
            self.owner.record(ident,'scan_complete',{'covered':covered,'total':len(positions),'coverage_percent':None,
                'sampled_percent':round(100*covered/len(positions),1),'early_exit':covered<len(positions),
                'scope':'已采样姿态比例不是空间覆盖率；未测视场时不能量化覆盖，遮挡与采样间隙可能遗漏'},generation=generation)
        if any(t['status']=='pending_confirmation' for t in targets):
            self.owner.record(ident,'confirmation_required',{'count':sum(t['status']=='pending_confirmation' for t in targets)},state='awaiting_confirmation',generation=generation)
            return
        if not targets:
            self.owner.record(ident,'finished',{'success':0,'reason':'采样范围内未发现连续可信目标；遮挡及采样间隙可能遗漏'},state='failed',generation=generation)
            return
        for t in targets:
            if t['status'] in ('completed','failed','rejected'):continue
            self.check(ident,generation)
            try:
                if self.capture_all(task):self.move_to(ident,generation,*t['pose'])
                self.align(ident,generation,goal,reference,t)
                t['status']='completed'
            except TaskError as exc:
                self.check(ident,generation);t['status']='failed';t['reason']=str(exc)
                self.owner.record(ident,'target_failed',{'target_id':t['target_id'],'reason':str(exc)},generation=generation)
            self.owner.save_targets(ident,targets,generation)
            if not self.capture_all(task) and t['status']=='completed':break
        success=sum(t['status']=='completed' for t in targets)
        failed=sum(t['status']=='failed' for t in targets)
        self.owner.record(ident,'finished',{'success':success,'failed':failed,'elapsed_seconds':round(time.monotonic()-self.started,2),
            'scope':'仅本次采样可见范围；目标编号为本任务局部编号，不是人物身份'},state='completed' if success and not failed else 'failed',generation=generation)

    def run_six_face(self,task,reference=None):
        """Six samples, one explicit open-loop estimate, then the completion lamp."""
        ident,generation,goal=task['task_id'],task['generation'],task['goal']
        plan=six_face_plan(self.calibration.profile,getattr(self.vision,'default_center',None))
        fast=goal.get('execution_mode')=='find_and_return'
        reference_data=self.perception.reference_data(reference,self.vault) if reference else None
        def finish(data,state):
            if fast:
                if data.get('failure_type'):self.owner.record(ident,'search_failed',data,generation=generation)
                self.return_home(task,plan['home'])
                data={**data,'returned_home':True}
            self.owner.record(ident,'finished',data,state=state,generation=generation)
        start=max((e['sequence'] for e in task['events'] if e['kind'] in ('restarted','edited')),default=0)
        selected=any(e['kind']=='six_point_selected' and e['sequence']>start for e in task['events'])
        targets=task['targets']
        if not selected:
            samples=[];last_sequence=-1
            self.owner.record(ident,'six_point_plan',plan,generation=generation)
            for index,(x,y) in enumerate(plan['positions'],1):
                self.check(ident,generation)
                self.move_to(ident,generation,x,y,step_limit=20,face_search=True)
                self.closed.wait(.3);self.check(ident,generation)
                frame=self.observe()
                self.check(ident,generation)
                if frame['sequence']<=last_sequence:raise TaskError('六点采样未取得新的传感器帧，已停止')
                last_sequence=frame['sequence']
                jpeg=self.observed_jpeg[1]
                name=self.record_observation(ident,frame,[x,y])
                samples.append({'sample_index':index,'pose':[x,y],'thumbnail':name,'frame':frame,'data':base64.b64encode(jpeg).decode()})
                self.observation={**frame,'task_id':ident,'generation':generation,'phase':'six_point_sampling','scan_index':index,'scan_total':6}
                self.owner.record(ident,'search_sample',{'sample_index':index,'pose':[x,y],'thumbnail':name,'source_sequence':frame['sequence'],'captured_at':frame['captured_at']},generation=generation)
            # At most two provider requests in flight; stop never queues more.
            executor=ThreadPoolExecutor(max_workers=2,thread_name_prefix='six-face-cloud')
            pending={};remaining=iter(samples);candidates=[];failures=[];analyzed=0
            def submit():
                sample=next(remaining,None)
                if sample is None:return
                self.check(ident,generation)
                args=(sample['data'],goal,sample['frame']['sequence'])+((reference_data,) if reference_data is not None else ())
                pending[executor.submit(self.perceive_limited,ident,generation,*args)]=sample
            try:
                submit();submit()
                while pending:
                    self.check(ident,generation)
                    self.observation={'task_id':ident,'generation':generation,'phase':'six_point_analyzing','scan_index':analyzed,'scan_total':6,'captured_at':time.time()}
                    done,_=wait(pending,timeout=.15,return_when=FIRST_COMPLETED)
                    for future in done:
                        self.check(ident,generation);sample=pending.pop(future)
                        try:result=future.result()
                        except ValueError as exc:
                            failures.append({'sample_index':sample['sample_index'],'reason':str(exc)})
                        else:
                            if result['sequence']!=sample['frame']['sequence']:raise TaskError('六点识别结果与采样帧不匹配')
                            rows=self.camera.call({'action':'snapshot_evidence','data':sample['data'],'detections':result['detections']})['detections']
                            self.check(ident,generation)
                            if sample['frame'].get('sharpness',0)>=40 and 5<=sample['frame'].get('brightness',0)<=250:
                                for d in rows:
                                    bx,by,bw,bh=d['box']
                                    candidates.append({**d,'pose':sample['pose'],'sample_index':sample['sample_index'],'thumbnail':sample['thumbnail'],
                                        'source_sequence':sample['frame']['sequence'],'snapshot_captured_at':sample['frame']['captured_at'],
                                        'center_distance':math.hypot(bx+bw/2-.5,by+bh/2-.5),'provider':result.get('provider')})
                        analyzed+=1
                        self.owner.record(ident,'sample_analyzed',{'sample_index':sample['sample_index'],'analyzed':analyzed,'total':6},generation=generation)
                        submit()
            finally:
                for future in pending:future.cancel()
                executor.shutdown(wait=False,cancel_futures=True)
            self.check(ident,generation)
            self.owner.record(ident,'scan_complete',{'covered':6,'total':6,'strategy':'six_point_face','analysis_failures':failures,'no_target':not candidates,'coverage_percent':None,'scope':'六个采样姿态，不代表整个空间覆盖或人脸身份'},generation=generation)
            if not candidates:
                reason=('线上识别未全部成功，无法确认是否存在设定对象' if failures else '无法找到设定对象，任务结束') if fast else ('六张采样中部分线上识别失败，不能判断是否没有人脸' if failures else '六张采样中未发现清晰可信人脸；遮挡及采样间隙可能遗漏')
                finish({'success':0,'reason':reason,'failure_type':'recognition_unavailable' if failures else 'not_found'},'failed');return
            chosen=min(candidates,key=lambda d:(d['confidence']!='high',d['center_distance'],d['sample_index']))
            target={**chosen,'target_id':'T001','track_box':list(chosen['box']),'views':1,'search_strategy':'six_point_face',
                'snapshot_pose':list(chosen['pose']),'status':'confirmed' if chosen['confidence']=='high' else 'pending_confirmation',
                'association_evidence':'best_centered_snapshot; open_loop_estimate_without_live_recheck'}
            targets=[target];self.owner.save_targets(ident,targets,generation)
            self.owner.record(ident,'six_point_selected',{'sample_index':chosen['sample_index'],'pose':chosen['pose'],'center_distance':chosen['center_distance'],
                'thumbnail':chosen['thumbnail'],'analysis_failures':failures,'requires_fresh_reobservation':False,'completion_basis':'snapshot_estimated'},generation=generation)
        target=next((t for t in targets if t['status'] in ('confirmed','pending_confirmation')),None)
        if target is None:
            finish({'success':0,'reason':'六点候选已排除或不可用，请重新开始'},'failed');return
        if target['status']=='pending_confirmation':
            if fast:
                finish({'success':0,'reason':'无法确认设定对象，任务结束','failure_type':'uncertain'},'failed');return
            self.owner.record(ident,'confirmation_required',{'count':1,'reason':'采样仅有中可信人脸，需要确认'},state='awaiting_confirmation',generation=generation);return
        self.check(ident,generation)
        try:
            age=time.time()-target['snapshot_captured_at']
            if not 0<=age<=120:raise TaskError('六点照片超过2分钟估算有效期，请重新开始')
            try:estimate=snapshot_destination(target,self.calibration.profile)
            except ValueError as exc:raise TaskError(str(exc)) from None
            proof={**estimate,'target_id':target['target_id'],'sample_index':target['sample_index'],
                   'source_sequence':target['source_sequence'],'snapshot_captured_at':target['snapshot_captured_at'],
                   'snapshot_age':round(age,3)}
            self.owner.record(ident,'snapshot_estimate',proof,generation=generation)
            self.observation={'task_id':ident,'generation':generation,'phase':'estimated_move','estimated_pose':estimate['destination'],'captured_at':time.time()}
            self.move_to(ident,generation,*estimate['destination'],step_limit=20,face_search=True)
            self.check(ident,generation)
            target.update(pose=[self.vision.x,self.vision.y],completion_basis='snapshot_estimated',
                          estimate_verification=proof,photo_status='not_requested')
            self.owner.record(ident,'estimated_position_reached',proof,generation=generation)
            self.signal_success(ident,generation,target)
            self.check(ident,generation)
            target['status']='completed'
        except TaskError as exc:
            self.check(ident,generation);target['status']='failed';target['reason']=str(exc)
            self.owner.record(ident,'target_failed',{'target_id':target['target_id'],'reason':str(exc)},generation=generation)
        self.owner.save_targets(ident,[target],generation)
        success=int(target['status']=='completed')
        finish({'success':success,'failed':1-success,'strategy':'six_point_face','elapsed_seconds':round(time.monotonic()-self.started,2)},'completed' if success else 'failed')

    def return_home(self,task,home):
        # Still running, same generation and both leases valid. A manual stop,
        # lost position, service shutdown or hardware error must not add motion.
        ident,generation=task['task_id'],task['generation']
        self.check(ident,generation)
        if self.vision.last_error:raise TaskError('运动状态未确认，未自动回正，请现场检查')
        self.observation={'task_id':ident,'generation':generation,'phase':'returning_home','captured_at':time.time()}
        self.owner.record(ident,'returning_home',{'destination':[home['x'],home['y']]},generation=generation)
        self.move_to(ident,generation,home['x'],home['y'],step_limit=20,face_search=True)
        self.check(ident,generation)
        self.owner.record(ident,'returned_home',{'pose':[self.vision.x,self.vision.y]},generation=generation)

    def run_bounded(self,task,reference):
        """Fixed-angle sampling and local visual tracking, without optical claims."""
        ident,generation,goal=task['task_id'],task['generation'],task['goal']
        c=self.calibration.profile
        self.owner.record(ident,'motion_phase',{'phase':'searching','step_limit':min(10,c['max_step'])},generation=generation)
        targets=task['targets']
        target=next((t for t in targets if t['status']=='confirmed'),None)
        if target is None:
            positions=scan_positions({**c,'x':self.vision.x,'y':self.vision.y})
            covered=0
            for x,y in positions:
                self.check(ident,generation)
                self.move_to(ident,generation,x,y,step_limit=10)
                self.closed.wait(.5)
                candidate=None
                last_sequence=-1
                for _ in range(3):
                    self.check(ident,generation)
                    frame=self.observe(goal,reference)
                    self.observation={**frame,'phase':'searching','step_limit':min(10,c['max_step'])}
                    name=self.record_observation(ident,frame,[x,y])
                    if frame['sequence']<=last_sequence:
                        candidate=None
                        continue
                    last_sequence=frame['sequence']
                    if candidate is None:
                        # A single goal may select any high-confidence instance;
                        # subsequent frames must follow this same image region.
                        found=[d for d in frame['detections'] if d['confidence']=='high']
                        found.sort(key=lambda d:math.hypot(d['box'][0]+d['box'][2]/2-.5,d['box'][1]+d['box'][3]/2-.5))
                        if found:
                            d=found[0]
                            candidate={**d,'target_id':'T001','track_box':list(d['box']),
                                       'pose':[x,y],'views':1,'status':'confirmed',
                                       'association_evidence':'image_continuity_no_fov',
                                       'observations':[name],'thumbnail':name}
                    else:
                        d=self.candidate(frame,candidate)
                        if d and d['confidence']=='high':
                            candidate['views']+=1;candidate['observations'].append(name)
                        else:
                            candidate=None
                    self.closed.wait(.15)
                covered+=1
                self.owner.record(ident,'scan_progress',{'covered':covered,'total':len(positions),
                    'candidates':int(candidate is not None),'mode':'bounded'},generation=generation)
                if candidate and candidate['views']>=3:
                    target=candidate;break
            self.owner.record(ident,'scan_complete',{'covered':covered,'total':len(positions),
                'early_exit':covered<len(positions),'mode':'bounded',
                'scope':'固定10度采样；未测视场，不能保证覆盖全部区域'},generation=generation)
            if target is None:
                self.owner.record(ident,'finished',{'success':0,'reason':'采样位置未找到连续可信目标',
                    'not_covered':'采样间隙、遮挡及视野盲区'},state='failed',generation=generation)
                return
            targets=[target]
            self.owner.save_targets(ident,targets,generation)
        # Pause/resume never jumps back to an old pose and silently reacquires
        # a different instance. Reuse the most recent local tracking region.
        try:
            self.align(ident,generation,goal,reference,target)
        except TaskError as exc:
            self.check(ident,generation)
            target['status']='failed';target['reason']=str(exc)
            self.owner.save_targets(ident,targets,generation)
            self.owner.record(ident,'target_failed',{'target_id':target['target_id'],'reason':str(exc)},generation=generation)
            raise
        target['status']='completed'
        self.owner.save_targets(ident,targets,generation)
        self.owner.record(ident,'finished',{'success':1,'failed':0,'mode':'bounded',
            'scope':'单个目标；限定范围固定角度采样，未作完整覆盖保证'},state='completed',generation=generation)

    def candidate(self,frame,target):
        c=self.calibration.profile
        if c.get('mode')=='bounded' or 'track_box' in target:
            old=target.get('track_box',target['box'])
            ox,oy=old[0]+old[2]/2,old[1]+old[3]/2
            motion=target.get('pending_motion') if target.get('search_strategy')=='six_point_face' else None
            if motion and motion['to']!=[self.vision.x,self.vision.y]:return None
            matches=[]
            for d in frame['detections']:
                x,y,w,h=d['box'];distance=math.hypot(x+w/2-ox,y+h/2-oy)
                area=w*h/(old[2]*old[3]) if old[2]*old[3]>0 else 0
                consistent=distance<.18
                if motion:
                    # Only one axis moves between observations. Unknown gain
                    # permits a directional corridor, never a nearest-face jump.
                    consistent=True
                    for i,axis in enumerate(('x','y')):
                        delta=motion['to'][i]-motion['from'][i]
                        shift=(x+w/2-ox) if i==0 else (y+h/2-oy)
                        gain=motion['gain'].get(axis)
                        if not delta:consistent &= abs(shift)<.08
                        elif gain:consistent &= abs(shift+gain*delta)<.12
                        else:consistent &= -.45<=shift*c[axis+'_sign']*(1 if delta>0 else -1)<=.025
                if (d['confidence']=='high' and consistent and (.6<=area<=1.7 if motion else .4<=area<=2.5)
                        and similarity(d.get('signature'),target.get('signature'))>=(.95 if motion else .85)):
                    matches.append((distance,d))
            matches.sort(key=lambda item:item[0])
            if not matches or (len(matches)>1 and (motion or matches[1][0]-matches[0][0]<.05)):
                return None
            target['track_box']=list(matches[0][1]['box'])
            target.pop('pending_motion',None)
            return matches[0][1]
        candidates=[]
        for d in frame['detections']:
            bearing=TargetMap(c).bearing(d,self.vision.x,self.vision.y)
            distance=math.hypot(bearing[0]-target['bearing'][0],bearing[1]-target['bearing'][1])
            if distance<=6 and similarity(d.get('signature'),target.get('signature'))>=.75:
                candidates.append((distance,d))
        candidates.sort(key=lambda item:item[0])
        if not candidates or (len(candidates)>1 and candidates[1][0]-candidates[0][0]<2): return None
        return candidates[0][1]

    def signal_success(self,ident,generation,target):
        """One fenced two-second pulse, with off cleanup even after stop.

        Lamp errors are separate from the already confirmed target result.
        Keep the hardware owner until off finishes, so a newer manual on
        request cannot be turned off by this older operation.
        """
        def pulse():
            result={'state':'done','target_id':target['target_id'],'seconds':2}
            try:
                self.check(ident,generation)
                self.vision.set_lights(True)
                deadline=time.monotonic()+2
                while time.monotonic()<deadline:
                    self.closed.wait(min(.05,max(0,deadline-time.monotonic())))
                    current=self.owner.current(ident)
                    if self.closed.is_set() or current['state']!='running' or current['generation']!=generation:
                        result['state']='cancelled';break
            except Exception:
                result.update(state='failed',reason='目标已确认，但完成提示灯未能正常开启')
            finally:
                try:self.vision.set_lights(False)
                except Exception:result.update(state='failed',reason='目标已确认，但提示灯关闭未确认，请手动关灯')
            return result
        self.observation={**(self.observation or {}),'task_id':ident,'generation':generation,'phase':'completion_signal'}
        result=self.dispatch(ident,generation,{'action':'completion_signal','target_id':target['target_id'],'seconds':2},pulse)
        self.check(ident,generation)
        self.owner.record(ident,'completion_signal',result,generation=generation)

    def complete_face_position(self,ident,generation,frame,d,stable,target):
        """Position success is proved live; a saved photo is an auxiliary result."""
        x,y,w,h=d['box']
        proof={'target_id':target['target_id'],'source_sequence':frame['sequence'],
            'cloud_evaluated_sequence':frame.get('cloud_evaluated_sequence'),
            'captured_at':frame['captured_at'],'frame_age':round(time.monotonic()-frame['monotonic'],4),
            'stable_seconds':stable['seconds'],'stable_frames':stable['frames'],
            'centering_error':max(abs(x+w/2-.5),abs(y+h/2-.5)),'confidence':d['confidence']}
        if not (0<=proof['frame_age']<=.5 and proof['stable_seconds']>=2 and proof['stable_frames']>=20
                and centered(proof['centering_error'],0,FACE_POSITION_TOLERANCE) and proof['confidence']=='high'):
            raise TaskError('实景定位证据不足，未计入完成')
        self.owner.record(ident,'position_confirmed',proof,generation=generation)
        target.update(completion_basis='live_centered_2s',position_verification=proof,photo_status='pending')
        self.signal_success(ident,generation,target)
        self.check(ident,generation)
        name='task_'+uuid.uuid4().hex+'.jpg';path=self.directory/name
        def capture_optional():
            try:return {'captured':True,'photo':self.camera.call({'action':'capture','path':str(path)})}
            except Exception:return {'captured':False}
        self.observation={**frame,'task_id':ident,'generation':generation,'phase':'position_photo'}
        result=self.dispatch(ident,generation,{'action':'capture','target_id':target['target_id'],'optional':True},capture_optional)
        try:self.check(ident,generation)
        except Exception:path.unlink(missing_ok=True);raise
        saved=False
        if result['captured'] and path.is_file() and path.stat().st_size>100:
            photo=result['photo']
            try:path.chmod(0o600);self.vault.seal(path)
            except Exception:path.unlink(missing_ok=True)
            else:
                try:
                    self.owner.save_photo(ident,target['target_id'],name,{'generation':generation,
                        'retain_until':photo.get('captured_at',time.time())+7*86400,'encrypted':True,
                        'verified':False,'verification_status':'not_reviewed','completion_basis':'live_centered_2s',
                        'sharpness':photo.get('sharpness'),'captured_at':photo.get('captured_at',time.time()),
                        'stable_seconds':stable['seconds'],'stable_frames':stable['frames'],
                        'position_box':d['box'],'position_centering_error':proof['centering_error']},generation)
                except Exception:path.unlink(missing_ok=True);raise
                target.update(photo=name,photo_status='saved_unreviewed');saved=True
        if not saved:
            path.unlink(missing_ok=True);target['photo_status']='failed'
            self.owner.record(ident,'photo_capture_failed',{'target_id':target['target_id'],
                'reason':'人脸定位已确认，附加照片未保存；定位结果不受影响'},generation=generation)

    def align(self,ident,generation,goal,reference,target):
        v2=goal.get('framing_version',1)==2
        position_only=v2 and goal['target_kind']=='face' and goal['quantity']=='single'
        cloud=self.perception.cloud
        center_limit=centering_tolerance(goal)
        gate=CloudStableGate(tolerance=center_limit) if cloud else StableGate(tolerance=center_limit) if position_only else VisualStableGate() if v2 else StableGate();c=self.calibration.profile
        bounded=c.get('mode')=='bounded' or v2
        predictive=target.get('search_strategy')=='six_point_face'
        feedback=PredictiveServo(tolerance=center_limit) if predictive else VisualServo(tolerance=center_limit) if v2 else BoundedAlign();previous_phase=None
        accepted_error=None
        deadline=time.monotonic()+(120 if bounded else 90)
        moves=0;missing=0;retries=0;position_frames=0
        self.owner.record(ident,'aligning',{'target_id':target['target_id']},generation=generation)
        limit=80 if bounded else 40
        while time.monotonic()<deadline and moves<=limit:
            self.check(ident,generation)
            frame=self.observe(goal,reference)
            d=self.candidate(frame,target)
            if not d:
                gate.reset();missing+=1
                if missing>=15: raise TaskError('目标丢失或关联不确定，未拍照')
                self.closed.wait(.15);continue
            missing=0
            if bounded:
                target['pose']=[self.vision.x,self.vision.y]
                current_targets=self.owner.current(ident)['targets']
                self.owner.save_targets(ident,[target if t['target_id']==target['target_id'] else t for t in current_targets],generation)
            bx,by,bw,bh=d['box'];ex,ey=bx+bw/2-.5,by+bh/2-.5
            visible=not position_only or (frame.get('sharpness',0)>=40 and 5<=frame.get('brightness',0)<=250)
            stable=gate.update({**frame,'identity':target['target_id'],'visible':visible,'error_x':ex,'error_y':ey},time.monotonic())
            position_frames=position_frames+1 if stable['seconds']>0 else 1
            if position_only and 'frames' not in stable:stable['frames']=position_frames
            if position_only:stable['ready']=stable['ready'] and stable['frames']>=20
            adjustment=feedback.update(ex,ey,self.vision.x,self.vision.y,c) if bounded else None
            if predictive and adjustment['response_rejected']:raise TaskError('实测画面响应与已确认方向不符或目标正在移动，已停止估算定位；请现场核对')
            if v2 and adjustment['best_effort'] and not centered(ex,ey,center_limit):
                if cloud or position_only:raise TaskError('小角度修正仍未达到居中要求，已停止；不会把近似对准算作完成')
                accepted_error=adjustment['accepted_error'];gate.tolerance=accepted_error+.005
                target['best_effort']=True;target['centering_error']=accepted_error
            if v2 and feedback.stalled>=3 and accepted_error is None and max(abs(ex),abs(ey))>.1:
                raise TaskError('连续修正没有改善，已停止；目标未居中，请检查方向与机械响应')
            if bounded and adjustment['dx'] and adjustment['dy']:
                # Reobserve between axes. Combining two coarse turns can move
                # the target outside the conservative image association gate.
                adjustment['dy' if abs(ex)>=abs(ey) else 'dx']=0
            self.observation={**frame,'target_id':target['target_id'],'error_x':ex,'error_y':ey,'stable_seconds':stable['seconds'],
                              **({'phase':adjustment['phase'],'step_x':adjustment['dx'],'step_y':adjustment['dy']} if bounded else {})}
            if bounded and previous_phase!=adjustment['phase']:
                self.owner.record(ident,'motion_phase',adjustment,generation=generation)
                previous_phase=adjustment['phase']
            tolerance=(accepted_error+.005 if accepted_error is not None else center_limit) if v2 else .03
            if not centered(ex,ey,tolerance):
                gate.reset()
                if bounded:
                    dx,dy=adjustment['dx'],adjustment['dy']
                    if dx==0 and dy==0:raise TaskError('已到安全范围边界，无法继续居中')
                    if predictive:
                        target['pending_motion']={'from':[self.vision.x,self.vision.y],
                            'to':[self.vision.x+dx,self.vision.y+dy],'gain':dict(feedback.gains)}
                    self.move_to(ident,generation,self.vision.x+dx,self.vision.y+dy,face_search=predictive)
                    moves+=1;self.closed.wait(.2 if v2 else .35)
                    continue
                dx=ex*c['fov_x']*c['x_sign']*.65
                dy=ey*c['fov_y']*c['y_sign']*.65
                def step(v,error,axis):
                    if abs(error)<=.03: return 0
                    sign=1 if v>0 else -1
                    minimum=c['min_step']+(math.ceil(c['backlash']) if self.axis_direction.get(axis,sign)!=sign else 0)
                    self.axis_direction[axis]=sign
                    return int(math.copysign(min(c['max_step'],max(minimum,round(abs(v)))),v))
                x,y=self.vision.x+step(dx,ex,'x'),self.vision.y+step(dy,ey,'y')
                self.move_to(ident,generation,x,y);moves+=1
                self.closed.wait(.35)
                continue
            if stable['ready']:
                if position_only:
                    self.complete_face_position(ident,generation,frame,d,stable,target)
                    return
                name='task_'+uuid.uuid4().hex+'.jpg';path=self.directory/name
                self.observation={**frame,'task_id':ident,'generation':generation,'phase':'capturing'}
                photo=self.dispatch(ident,generation,{'action':'capture','target_id':target['target_id']},
                    lambda:self.camera.call({'action':'capture','path':str(path)}))
                try:
                    self.observation={**frame,'task_id':ident,'generation':generation,'phase':'verifying'}
                    self.model_requests+=1
                    with self.recognition_slot(ident,generation):
                        photo=self.perception.verify_photo(self.camera,photo,path,goal,reference,self.vault)
                    self.check(ident,generation)
                except Exception:
                    path.unlink(missing_ok=True)
                    raise
                check=self.candidate(photo,target)
                verified=check is not None and photo['sharpness']>=40 and path.is_file() and path.stat().st_size>100
                if check:
                    x,y,w,h=check['box'];verified=verified and abs(x+w/2-.5)<=tolerance and abs(y+h/2-.5)<=tolerance
                if verified:
                    path.chmod(0o600)
                    self.vault.seal(path)
                    try:
                        self.owner.save_photo(ident,target['target_id'],name,{'generation':generation,'retain_until':photo.get('captured_at',time.time())+7*86400,'encrypted':True,'verified':True,'sharpness':photo['sharpness'],'box':check['box'],'captured_at':photo['captured_at'],'stable_seconds':stable['seconds'],'provider':photo.get('provider'),**({'stable_frames':stable['frames'],'encrypted':True,'brightness':photo.get('brightness'),'best_effort':accepted_error is not None,'centering_error':max(abs(x+w/2-.5),abs(y+h/2-.5))} if v2 else {})},generation)
                    except Exception:
                        path.unlink(missing_ok=True)
                        raise
                    target['photo']=name
                    self.signal_success(ident,generation,target)
                    return
                path.unlink(missing_ok=True)
                retries+=1;gate.reset()
                self.owner.record(ident,'photo_rejected',{'target_id':target['target_id'],'attempt':retries},generation=generation)
                if retries>=3: raise TaskError('照片目标、中心或清晰度复核未通过')
            self.closed.wait(.1)
        raise TaskError(f'居中超时或达到{limit}次调整上限')

    def confirm(self,ident,body):
        with self.owner.lock,self.owner.store.connect() as con:
            self.owner.check_request()
            old=self.owner.store.replay(con,body['request_id'],'confirm:'+ident,body)
            if old is not None:return old
            task=self.owner.store.view(con,ident)
            if task['state']!='awaiting_confirmation':raise TaskError('任务当前不在等待确认')
            if body.get('selection'):
                if task['generation']!=body['expected_generation']:raise TaskError('候选轮次已变化，请刷新后重新选择')
                available={t['target_id'] for t in task['targets'] if t['status'] not in ('rejected','completed','failed','lost')}
                chosen=set(body['target_ids'])
                if not chosen<=available or (body['selection']=='all' and chosen!=available):raise TaskError('候选集合已变化，请刷新后重新选择')
                for target in task['targets']:
                    if target['target_id'] in available:
                        target.update(status='confirmed' if target['target_id'] in chosen else 'rejected',user_confirmed=True)
                        con.execute('UPDATE targets SET data=? WHERE task_id=? AND id=?',(encode(target),ident,target['target_id']))
                self.owner.store.event(con,ident,'candidates_confirmed',{'selection':body['selection'],'target_ids':body['target_ids'],'generation':task['generation']})
                con.execute("UPDATE tasks SET state='paused',generation=generation+1,updated=? WHERE id=?",(time.time(),ident))
                result=self.owner.store.view(con,ident);self.owner.store.finish(con,body['request_id'],result)
                return result
            target=next((t for t in task['targets'] if t['target_id']==body['target_id']),None)
            if not target or target['status']!='pending_confirmation':raise TaskError('候选已处理或不存在')
            target['status']='confirmed' if body['accept'] else 'rejected'
            target['user_confirmed']=True
            con.execute('UPDATE targets SET data=? WHERE task_id=? AND id=?',(encode(target),ident,target['target_id']))
            self.owner.store.event(con,ident,'candidate_confirmed',{'target_id':target['target_id'],'accept':body['accept']})
            remaining=[t for t in task['targets'] if t['target_id']!=target['target_id'] and t['status']=='pending_confirmation']
            if not remaining:con.execute("UPDATE tasks SET state='paused',generation=generation+1,updated=? WHERE id=?",(time.time(),ident))
            result=self.owner.store.view(con,ident)
            self.owner.store.finish(con,body['request_id'],result)
            return result

    def start_maintenance(self):
        def maintain():
            while not self.closed.wait(60):
                try:self.expire_media()
                except Exception:self.error='照片保留策略执行失败，请检查设备存储'
        self.maintenance_thread=Thread(target=maintain,daemon=True);self.maintenance_thread.start()

    def expire_media(self):
        result=self.media.cleanup()
        self.assets.expire_drafts()
        return result

    def close(self):
        with self.owner.lock:self.closed.set()
        if self.startup_thread:self.startup_thread.join(timeout=7)
        for worker in list(self.handoff_threads.values()):worker.join(timeout=2)
        if self.thread:self.thread.join(timeout=25)
        if self.preview_thread:self.preview_thread.join(timeout=22)
        if self.maintenance_thread:self.maintenance_thread.join(timeout=2)
        self.camera.close()
