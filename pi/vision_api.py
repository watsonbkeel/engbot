"""Authenticated local web control for the Pi camera and pan/tilt head.

The service deliberately exposes only a small allow-list of camera operations.
It never accepts vendor serial JSON and never exposes image analysis.
"""
from __future__ import annotations

import argparse
import hmac
import os
import re
import sqlite3
from contextlib import asynccontextmanager
from contextvars import ContextVar
from functools import wraps
from threading import RLock
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from .vision_bluetooth import BluetoothAudio, BluetoothInput, BluetoothError
from .vision_volume import OutputVolume, VolumeInput, VolumeError
from .vision import Vision
from .visibot import TaskStore, TaskCoordinator, TaskError, TaskInput, TaskEditInput, TaskHandoffInput, ControlInput, CommandInput, StopInput, LeaseInput, device_owner
from .vision_runtime import Runtime, CalibrationInput, ReferenceInput, ConfirmInput
from .vision_live import release_operator, renew_operator
from .vision_operator import valid_operator_request

ROOT = Path(__file__).resolve().parents[1]
WEB_ROOT = ROOT / "web" / "vision-control"
IMAGE_ROOT = Path(os.environ.get("VISION_IMAGE_DIR", "/home/chs/vision_images")).resolve()


class MoveInput(BaseModel):
    direction: str = Field(pattern="^(left|right|up|down)$")
    angle: int = Field(ge=1, le=180)


class LightInput(BaseModel):
    on: bool


class DefaultCenterInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    x: int = Field(strict=True, ge=-180, le=180)
    y: int = Field(strict=True, ge=-30, le=90)
    confirmed: StrictBool


def _safe_photo(name: str) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9_.-]+\.jpg", name):
        raise HTTPException(400, "照片名称无效")
    path = (IMAGE_ROOT / name).resolve()
    if path.parent != IMAGE_ROOT or not path.is_file():
        raise HTTPException(404, "未找到这张照片")
    return path


def create_app(vision: Vision | None = None, token: str | None = None) -> FastAPI:
    vision = vision or Vision()
    token = token if token is not None else os.environ.get("VISION_WEB_TOKEN", "")
    if len(token) < 16:
        raise ValueError("VISION_WEB_TOKEN须为至少16位随机凭证")

    unified = os.environ.get('VISION_UNIFIED_CONTROL', '0') == '1'
    device_id = os.environ.get('VISION_DEVICE_ID', 'camera')
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', device_id):
        raise ValueError('VISION_DEVICE_ID格式无效')
    database = Path(os.environ.get('VISION_TASK_DB', str(Path(os.environ.get('STATE_DIRECTORY', '/var/lib/english-class-edge')) / 'visibot.sqlite3')))

    bluetooth=BluetoothAudio(database.parent)
    output_volume=OutputVolume(lock=bluetooth.lock)

    @asynccontextmanager
    async def lifespan(app):
        if not unified:
            yield
            return
        with device_owner(database.with_name('vision-owner.lock')):
            coordinator = TaskCoordinator(TaskStore(database, device_id), vision)
            coordinator.request_guard = voice_guard
            coordinator.recover()
            vision.web_calibrated = False
            app.state.coordinator = coordinator
            runtime=Runtime(coordinator,database.parent)
            original_capture=vision.capture
            vision.capture=runtime.manual_capture
            app.state.runtime=runtime
            runtime.start_startup_check()
            runtime.start_maintenance()
            try:
                yield
            finally:
                coordinator.recover()
                runtime.close()
                vision.capture=original_capture
                app.state.runtime=None
                app.state.coordinator = None

    app = FastAPI(title="Vision camera control", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.vision = vision
    app.state.coordinator = None
    app.state.runtime = None
    operation_lock = RLock()
    voice_epoch_lock = RLock()
    voice_epochs = {}
    voice_context = ContextVar('visibot_voice_epoch', default=None)
    app.state.voice_epoch_context = voice_context

    def voice_guard():
        scope = voice_context.get()
        if scope is not None:
            client, epoch = scope
            with voice_epoch_lock:
                if epoch < voice_epochs.get(client, epoch):
                    raise TaskError('语音指令已过期或被停止撤销，未派发新动作')

    @app.exception_handler(TaskError)
    async def task_error(_request, exc):
        return JSONResponse({'detail': str(exc)}, status_code=exc.status, headers={'Cache-Control': 'no-store'})

    @app.exception_handler(sqlite3.Error)
    async def storage_error(_request, _exc):
        if app.state.coordinator:
            app.state.coordinator.storage_failed = True
            app.state.coordinator.manual_epoch += 1
        return JSONResponse({'detail': '视觉记录保存失败，禁止继续派发动作'}, status_code=503)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(_request, exc):
        # Do not echo descriptions, credentials or arbitrary submitted fields.
        return JSONResponse({'detail': [{k: item[k] for k in ('loc', 'type', 'msg')} for item in exc.errors()]}, status_code=422)

    def tasks():
        if not unified or app.state.coordinator is None:
            raise HTTPException(503, '统一任务服务尚未启用')
        return app.state.coordinator

    def runtime():
        tasks()
        return app.state.runtime

    def manual(fn):
        @wraps(fn)
        def guarded(*args, **kwargs):
            if unified:
                with tasks().manual_access():
                    return fn(*args, **kwargs)
            return fn(*args, **kwargs)
        return guarded

    def legacy(fn):
        @wraps(fn)
        def guarded(*args, **kwargs):
            if unified:
                raise TaskError('统一控制已启用，请使用带请求编号和有效期的指令接口')
            return fn(*args, **kwargs)
        return guarded

    def serialized(fn):
        @wraps(fn)
        def locked(*args, **kwargs):
            with operation_lock:
                return fn(*args, **kwargs)
        return locked

    def auth(authorization: str | None = Header(default=None), x_vision_device: str | None = Header(default=None)):
        expected = "Bearer " + token
        if authorization is None or not hmac.compare_digest(authorization, expected):
            raise HTTPException(401, "摄像头控制凭证无效")
        if x_vision_device is not None and x_vision_device != device_id:
            raise HTTPException(403, '凭证不属于请求的视觉设备')

    def operator(x_vision_client: str | None = Header(default=None)):
        return runtime().operator.require(x_vision_client) if unified else {}

    @app.websocket('/api/live')
    async def live(socket: WebSocket):
        import asyncio
        from .vision_live import serve_live
        await socket.accept()
        try:
            hello=await asyncio.wait_for(socket.receive_json(),5)
            if (hello.get('type')!='hello' or not isinstance(hello.get('token'),str)
                or not hmac.compare_digest(hello['token'],token) or hello.get('device_id',device_id)!=device_id):
                await socket.close(code=4401);return
            client_id=hello.get('client_id','')
            view=runtime().operator.claim(client_id) if hello.get('control',True) else runtime().operator.view(client_id)
            await socket.send_json({'type':'operator','payload':view})
            await serve_live(socket,runtime(),tasks(),vision,client_id,
                preview_ack=hello.get('preview_ack') is True,compact_tasks=hello.get('compact_tasks') is True)
        except (ValueError,TypeError,TaskError,TimeoutError,WebSocketDisconnect):
            try:await socket.close(code=4400)
            except RuntimeError:pass

    @app.get('/api/audio/volume',dependencies=[Depends(auth)])
    def volume_status():
        return output_volume.read()

    @app.post('/api/audio/volume',dependencies=[Depends(auth)])
    def volume_set(body:VolumeInput):
        # Speaker gain is independent of camera ownership and ongoing tasks.
        # Share the audio route lock so a Bluetooth switch cannot redirect it.
        try:return output_volume.set(body.model_dump())
        except VolumeError as exc:raise HTTPException(exc.status,str(exc)) from None

    @app.get('/api/bluetooth',dependencies=[Depends(auth)])
    def bluetooth_status():
        try:return bluetooth.status()
        except BluetoothError as exc:raise HTTPException(503,str(exc)) from None

    @app.post('/api/bluetooth',dependencies=[Depends(auth),Depends(operator)])
    def bluetooth_action(body:BluetoothInput):
        # Audio/device configuration must not interrupt an autonomous task.
        coordinator=tasks()
        with coordinator.lock:
            with coordinator.store.connect() as con:
                active=coordinator._active(con)
                blocked=coordinator.inflight or coordinator.manual_inflight or (active and not coordinator._preparable(con,active['id']))
            if blocked:raise HTTPException(409,'请先停止视觉任务并等待动作结束，再配置蓝牙')
            coordinator.manual_inflight=True
        try:return bluetooth.action(body.model_dump())
        except BluetoothError as exc:raise HTTPException(409,str(exc)) from None
        finally:
            with coordinator.lock:coordinator.manual_inflight=False

    @app.post('/api/operator',dependencies=[Depends(auth)])
    def claim_operator(body:dict,x_vision_client:str|None=Header(default=None)):
        if not valid_operator_request(body):raise HTTPException(422,'控制权请求无效')
        if body.get('release'):return release_operator(runtime(),tasks(),x_vision_client)
        if body.get('renew'):return renew_operator(runtime(),tasks(),x_vision_client)
        if body.get('idle_takeover'):
            coordinator=tasks()
            # Unlike explicit takeover, idle transfer never stops an existing
            # task. Check and hand over under the same owner state mutex.
            with coordinator.lock:
                if runtime().operator.view(x_vision_client)['operator']:
                    return runtime().operator.claim(x_vision_client)
                with coordinator.store.connect() as con:
                    active=coordinator._active(con)
                    if (coordinator.inflight or coordinator.manual_inflight
                            or (active and not coordinator._preparable(con,active['id']))):
                        raise TaskError('设备有未结束任务或在途动作，不能切换控制权',409)
                return runtime().operator.claim(x_vision_client,True)
        if body.get('takeover'):
            tasks().halt({'request_id':__import__('uuid').uuid4().hex})
            if tasks().inflight or tasks().manual_inflight:raise TaskError('正在停止旧动作，请稍候重新接管')
        return runtime().operator.claim(x_vision_client,body.get('takeover',False))

    @app.middleware('http')
    async def private_responses(request, call_next):
        if os.environ.get('VISIBOT_SAFE_MODE')=='1' and request.method not in ('GET','HEAD','DELETE') and request.url.path!='/api/stop':
            return JSONResponse({'detail':'安全维护模式：仅允许读取、停止与媒体删除'},status_code=503,headers={'Cache-Control':'no-store'})
        scope = None
        epoch = request.headers.get('X-Vision-Voice-Epoch')
        if epoch is not None:
            # Authenticate before updating any epoch; an arbitrary caller must
            # never poison the microphone client's command/stop ordering.
            authorization = request.headers.get('Authorization', '')
            if not hmac.compare_digest(authorization.encode(), ('Bearer ' + token).encode()):
                return JSONResponse({'detail':'摄像头控制凭证无效'},status_code=401)
            if request.headers.get('X-Vision-Device') != device_id:
                return JSONResponse({'detail':'凭证不属于请求的视觉设备'},status_code=403)
            client = request.headers.get('X-Vision-Client', '')
            if not re.fullmatch(r'voice-[A-Za-z0-9_-]{8,74}', client) or not re.fullmatch(r'[0-9]{1,18}', epoch):
                return JSONResponse({'detail':'视觉语音轮次无效'},status_code=422)
            epoch = int(epoch)
            with voice_epoch_lock:
                if client not in voice_epochs and len(voice_epochs) >= 4096:
                    return JSONResponse({'detail':'视觉语音会话数超过限制'},status_code=429)
                if epoch < voice_epochs.get(client, epoch) and request.url.path != '/api/stop':
                    return JSONResponse({'detail':'语音指令已被停止或新指令撤销'},status_code=409)
                voice_epochs[client] = max(epoch, voice_epochs.get(client, epoch))
            scope = (client, epoch)
        marker = voice_context.set(scope)
        try:
            response = await call_next(request)
        finally:
            voice_context.reset(marker)
        response.headers.setdefault('Cache-Control','no-store')
        response.headers['X-Content-Type-Options'] = 'nosniff'
        return response

    def media_response(path,thumbnail=False,etag=None):
        import hashlib
        try:raw=runtime().vault.read(path) if unified else path.read_bytes()
        except (OSError,ValueError,__import__('cryptography.exceptions',fromlist=['InvalidTag']).InvalidTag):raise TaskError('图像读取失败，请检查原媒体密钥和存储',503) from None
        if thumbnail:
            import io
            from PIL import Image
            cache=runtime().directory/'thumbnails'
            cache.mkdir(exist_ok=True,mode=0o700)
            key=__import__('hashlib').sha256(raw).hexdigest()
            small=cache/(key+'.jpg')
            if small.is_file():raw=runtime().vault.read(small)
            else:
                with Image.open(io.BytesIO(raw)) as image:
                    image.thumbnail((320,180));buffer=io.BytesIO();image.convert('RGB').save(buffer,format='JPEG',quality=75);raw=buffer.getvalue()
                temp=small.with_name(small.name+'.'+__import__('uuid').uuid4().hex+'.tmp')
                try:
                    fd=os.open(temp,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
                    with os.fdopen(fd,'wb') as stream:stream.write(raw)
                    runtime().vault.seal(temp);os.replace(temp,small)
                finally:temp.unlink(missing_ok=True)
        tag='"'+hashlib.sha256(raw).hexdigest()+'"'
        headers={'ETag':tag,'Cache-Control':'private, no-store'}
        if etag==tag:return Response(status_code=304,headers=headers)
        return Response(raw,media_type='image/jpeg',headers=headers)

    @app.get('/api/thumbnails/{collection}/{name}',dependencies=[Depends(auth)])
    def thumbnail(collection:str,name:str,if_none_match:str|None=Header(default=None)):
        if collection=='references':_,path=runtime().assets.get(name)
        elif collection=='photos':path=runtime().media.path(name) if unified else _safe_photo(name)
        elif collection=='assets' and re.fullmatch(r'(?:task|observation)_[a-f0-9]{32}\.jpg',name):
            path=runtime().media.path(name)
        else:raise HTTPException(404,'图像不存在')
        return media_response(path,True,if_none_match)

    @app.get('/api/gallery',dependencies=[Depends(auth)])
    def gallery(offset:int=0,task_id:str|None=None,generation:int|None=None,source:str='all'):
        return runtime().media.gallery(offset,task_id,generation,source)

    @app.get('/api/gallery/groups',dependencies=[Depends(auth)])
    def gallery_groups(offset:int=0):
        return runtime().media.groups(offset)

    @app.delete('/api/photos/{photo_id}',dependencies=[Depends(auth)])
    def delete_photo(photo_id:str):
        return runtime().media.delete(photo_id)

    @app.post('/api/photos/delete-all',dependencies=[Depends(auth)])
    def delete_all_photos(body:dict):
        return runtime().media.delete_all(body)

    @app.get('/api/tasks', dependencies=[Depends(auth)])
    def task_list():
        return tasks().history()

    @app.post('/api/task-handoffs',status_code=202,dependencies=[Depends(auth)])
    def task_handoff(body:TaskHandoffInput,x_vision_client:str|None=Header(default=None)):
        return runtime().handoff(body.model_dump(),x_vision_client,request_guard=voice_guard)

    @app.get('/api/task-handoffs/{request_id}',dependencies=[Depends(auth)])
    def task_handoff_get(request_id:str):
        return runtime().handoff_status(request_id)

    @app.post('/api/tasks', status_code=201, dependencies=[Depends(auth),Depends(operator)])
    def task_create(body: TaskInput):
        if body.target_kind=='reference':
            record,_=runtime().assets.get(body.reference_id)
            if record['subject']!=list(body.subject) or body.match_mode!=record.get('match_mode','appearance'):
                raise TaskError('参考图主体与任务不一致',422)
        result=tasks().create(body.model_dump())
        if body.target_kind=='reference':runtime().assets.save(body.reference_id)
        return result

    @app.post('/api/tasks/{task_id}/edit',dependencies=[Depends(auth),Depends(operator)])
    def task_edit(task_id:str,body:TaskEditInput):
        if body.target_kind=='reference':
            record,_=runtime().assets.get(body.reference_id)
            if record['subject']!=list(body.subject) or body.match_mode!=record.get('match_mode','appearance'):
                raise TaskError('参考图主体与任务不一致',422)
        result=tasks().edit(task_id,body.model_dump())
        if body.target_kind=='reference':runtime().assets.save(body.reference_id)
        return result

    @app.get('/api/tasks/{task_id}', dependencies=[Depends(auth)])
    def task_get(task_id: str):
        task=tasks().current(task_id)
        state=runtime().status()
        return {**task,'execution_ready':state['execution_ready'],'not_ready_reason':state['not_ready_reason']}

    @app.post('/api/tasks/{task_id}/control', dependencies=[Depends(auth)])
    def task_control(task_id: str, body: ControlInput,x_vision_client:str|None=Header(default=None)):
        if body.action not in ('stop','takeover'):runtime().operator.require(x_vision_client)
        if body.action=='cancel_unstarted':
            with tasks().lock,runtime().operator.lock:
                if not runtime().operator.require(x_vision_client)['operator']:
                    raise TaskError('其他控制端正在操作，当前仅可观看或停止',409)
                return tasks().control(task_id,body.model_dump(exclude_none=True))
        if body.action in ('start','restart'):
            # Same id never starts a second thread or replays physical actions.
            with tasks().lock,tasks().store.connect() as con:
                old=tasks().store.replay(con,body.request_id,body.action+':'+task_id,body.model_dump(exclude_none=True))
                if old is not None:return old
                before=tasks().store.view(con,task_id)
            try:
                result=runtime().start(task_id,restart=body.action=='restart',**({'execution_mode':body.execution_mode} if body.execution_mode else {}))
            except TaskError:
                # A rejected preparation check sent no action. Permit this
                # request to be tried after preparation; uncertain starts stay
                # reserved if begin/stop already changed state or generation.
                with tasks().lock,tasks().store.connect() as con:
                    current=tasks().store.view(con,task_id)
                    if (current['state'],current['generation'])==(before['state'],before['generation']):
                        con.execute('DELETE FROM requests WHERE id=? AND result IS NULL',(body.request_id,))
                raise
            with tasks().lock,tasks().store.connect() as con:
                tasks().store.finish(con,body.request_id,result)
            return result
        if body.action=='resume':
            if not runtime().calibration.ready(vision.web_calibrated):
                raise TaskError('未完成现场标定确认，禁止自动运动')
            result=tasks().control(task_id, body.model_dump())
            if result['state']=='queued':return runtime().start(task_id)
            return result
        return tasks().control(task_id, body.model_dump())

    @app.post('/api/tasks/{task_id}/lease', dependencies=[Depends(auth),Depends(operator)])
    def lease(task_id:str,body:LeaseInput|None=None,x_vision_client:str|None=Header(default=None)):
        with tasks().lock,runtime().operator.lock:
            tasks().check_request()
            if not runtime().operator.require(x_vision_client)['operator']:
                raise TaskError('其他控制端正在操作，当前仅可观看或停止',409)
            return runtime().lease(task_id,expected_generation=body.expected_generation if body else None)

    @app.post('/api/tasks/{task_id}/confirm',dependencies=[Depends(auth),Depends(operator)])
    def confirm(task_id:str,body:ConfirmInput):
        return runtime().confirm(task_id,body.model_dump())

    @app.get('/api/references',dependencies=[Depends(auth)])
    def references():
        return runtime().assets.list()

    @app.post('/api/references',status_code=201,dependencies=[Depends(auth),Depends(operator)])
    async def upload_reference(request:Request):
        # Bound the actual stream even without Content-Length, before JSON decode.
        import asyncio
        data=bytearray()
        async with asyncio.timeout(20):
            async for chunk in request.stream():
                data.extend(chunk)
                if len(data)>5_500_000:raise HTTPException(413,'参考图请求过大')
        try: body=ReferenceInput.model_validate_json(data)
        except ValueError:raise HTTPException(422,'参考图格式或主体范围无效') from None
        from starlette.concurrency import run_in_threadpool
        return await run_in_threadpool(runtime().assets.upload,body.model_dump())

    @app.post('/api/references/propose',dependencies=[Depends(auth),Depends(operator)])
    def propose(body:ReferenceInput):
        return runtime().camera.call({'action':'propose',**body.model_dump()})

    @app.get('/api/references/{reference_id}/image',dependencies=[Depends(auth)])
    def reference_image(reference_id:str):
        _,path=runtime().assets.get(reference_id)
        return media_response(path)

    @app.delete('/api/references/{reference_id}',dependencies=[Depends(auth)])
    def delete_reference(reference_id:str):
        with tasks().lock,tasks().store.connect() as con:
            for row in con.execute("SELECT payload FROM tasks WHERE state IN ('queued','running','paused','awaiting_confirmation','interrupted','stopping')"):
                import json
                if json.loads(row[0]).get('reference_id')==reference_id:raise TaskError('参考图仍被未结束任务使用，请先停止任务')
            return runtime().assets.delete(reference_id)

    @app.get('/api/observation',dependencies=[Depends(auth)])
    def observation():
        return runtime().status()

    @app.get('/api/preview.jpg',dependencies=[Depends(auth)])
    def preview():
        r=runtime()
        return Response(r.request_preview(),media_type='image/jpeg')

    @app.post('/api/camera',dependencies=[Depends(auth),Depends(operator)])
    def camera(body:LightInput):
        return runtime().camera_control(body.on)

    @app.post('/api/calibration',dependencies=[Depends(auth),Depends(operator)])
    def calibration(body:CalibrationInput):
        return runtime().calibrate(body.model_dump())

    @app.post('/api/startup-check',dependencies=[Depends(auth),Depends(operator)])
    def retry_startup_check(x_vision_client:str|None=Header(default=None)):
        return runtime().refresh_position(x_vision_client)

    @app.get('/api/assets/{name}',dependencies=[Depends(auth)])
    def asset(name:str):
        if not re.fullmatch(r'(?:task|observation)_[a-f0-9]{32}\.jpg',name):raise HTTPException(404,'图像不存在')
        return media_response(runtime().media.path(name))

    @app.delete('/api/tasks/{task_id}/artifacts',dependencies=[Depends(auth)])
    def delete_artifacts(task_id:str):
        task=tasks().current(task_id)
        if task['state'] in ('queued','running','paused','stopping','awaiting_confirmation','interrupted'):raise TaskError('请先停止任务再删除图像')
        with tasks().lock,tasks().store.connect() as con:
            runtime().media.sync(con)
            con.execute('UPDATE media SET deleted=1 WHERE task_id=?',(task_id,))
            tasks().store.event(con,task_id,'artifacts_deleted')
        result=runtime().media.cleanup()
        return {'ok':True,**result,'message':'已禁止读取图像，任务与事件记录保留'}

    @app.post('/api/commands', dependencies=[Depends(auth),Depends(operator)])
    def command(body: CommandInput):
        result = tasks().command(body.model_dump())
        if result.get('ok') and any(step.action=='move' and step.direction=='center' for step in body.steps):
            runtime().reuse_safety_profile()
        return JSONResponse(result, status_code=200 if result['ok'] else 503)

    @app.post('/api/stop', dependencies=[Depends(auth)])
    def stop(body: StopInput):
        return tasks().halt(body.model_dump())

    @app.get("/", response_class=HTMLResponse)
    def index():
        page = WEB_ROOT / "index.html"
        if not page.is_file():
            raise HTTPException(503, "控制页面尚未安装")
        return HTMLResponse(page.read_text(encoding="utf-8"), headers={"Cache-Control": "no-store"})

    @app.get("/health")
    def health():
        return {"ok": True, "service": "vision-web"}

    @app.get("/api/status", dependencies=[Depends(auth)])
    @serialized
    def status(x_vision_client:str|None=Header(default=None)):
        try:
            home = getattr(vision, "default_center", {"x": 0, "y": 0})
        except RuntimeError as exc:
            raise HTTPException(503, str(exc)) from exc
        latest = vision.latest.name if vision.latest and vision.latest.is_file() else None
        return {
            "x": vision.x,
            "y": vision.y,
            "calibrated": bool(getattr(vision, "web_calibrated", False)),
            "lights_on": getattr(vision, "lights_on", None),
            "latest": latest,
            "analysis_enabled": False,
            "operator":runtime().operator.view(x_vision_client if isinstance(x_vision_client,str) else None) if unified else {},
            "default_center": home,
            "device_id": device_id,
            "unified_control": unified,
            **(runtime().status() if unified else {'execution_ready':False}),
            "operation_in_progress": bool(app.state.coordinator and (app.state.coordinator.manual_inflight or app.state.coordinator.inflight)),
        }

    @app.post("/api/move", dependencies=[Depends(auth),Depends(operator)])
    @legacy
    @manual
    @serialized
    def move(body: MoveInput):
        if not getattr(vision, "web_calibrated", False):
            raise HTTPException(409, "请先点击“回中校准”，再进行转动")
        command = {
            "direction": body.direction,
            "angle": body.angle,
            "actions": ["move"],
        }
        result = vision.execute(command)
        if vision.last_error:
            raise HTTPException(503, vision.last_error)
        return {"ok": True, "message": result, "x": vision.x, "y": vision.y}

    @app.post("/api/center", dependencies=[Depends(auth),Depends(operator)])
    @legacy
    @manual
    @serialized
    def center():
        result = vision.execute({"direction": "center", "angle": 0, "actions": ["move"]})
        if vision.last_error:
            raise HTTPException(503, vision.last_error)
        vision.web_calibrated = True
        return {"ok": True, "message": result, "x": vision.x, "y": vision.y, "calibrated": True}

    @app.post("/api/default-center", dependencies=[Depends(auth),Depends(operator)])
    @manual
    @serialized
    def default_center(body: DefaultCenterInput):
        if not body.confirmed:
            raise HTTPException(422, "请确认当前位置对应所需默认中位")
        if not vision.web_calibrated:
            raise HTTPException(409, "当前位置未知，不能设为默认中位")
        if (body.x, body.y) != (vision.x, vision.y):
            raise HTTPException(409, "当前位置已变化，请刷新后重新确认")
        try:
            vision.save_default_center()
        except RuntimeError as exc:
            raise HTTPException(503, str(exc)) from exc
        return {"ok": True, "message": "默认中位已保存，摄像头未移动", **status()}

    @app.post("/api/lights", dependencies=[Depends(auth),Depends(operator)])
    @legacy
    @manual
    @serialized
    def lights(body: LightInput):
        try:
            vision.set_lights(body.on)
        except RuntimeError as exc:
            raise HTTPException(503, str(exc)) from exc
        return {"ok": True, "lights_on": vision.lights_on}

    @app.post("/api/capture", dependencies=[Depends(auth),Depends(operator)])
    @legacy
    @manual
    @serialized
    def capture():
        try:
            path = vision.capture()
        except RuntimeError as exc:
            raise HTTPException(503, str(exc)) from exc
        return {"ok": True, "name": path.name, "url": "/api/photos/" + path.name}

    @app.get("/api/photos/{name}", dependencies=[Depends(auth)])
    def photo(name: str):
        return media_response(runtime().media.path(name) if unified else _safe_photo(name))

    return app


def main():
    global IMAGE_ROOT
    parser = argparse.ArgumentParser()
    parser.add_argument("--env", type=Path)
    args = parser.parse_args()
    if args.env:
        from english_class.run import load_env
        load_env(args.env)
    IMAGE_ROOT=Path(os.environ.get('VISION_IMAGE_DIR','/home/chs/vision_images')).resolve()
    import uvicorn
    from .visibot_metrics import configure_logging
    configure_logging()
    host = os.environ.get("VISION_WEB_HOST", "127.0.0.1")
    port = int(os.environ.get("VISION_WEB_PORT", "8765"))
    uvicorn.run(create_app(), host=host, port=port, access_log=False)


if __name__ == "__main__":
    main()
