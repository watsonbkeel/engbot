"""Explicit parent-to-device grants over the existing public HTTPS service.

Targets and device credentials are administrator configuration, never client
input. No redirects, environment proxies, POST retries, or /internal/ relay.
"""
from __future__ import annotations

import ipaddress
import asyncio
import json
import os
import re
import stat
import struct
import time
import hmac
from contextlib import asynccontextmanager, AsyncExitStack
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from fastapi import Depends, Header, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import Response, JSONResponse, HTMLResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator

from pi.vision_bluetooth import BluetoothInput
from pi.vision_volume import VolumeInput
from pi.visibot import TaskInput, TaskEditInput, TaskHandoffInput, ControlInput, CommandInput, StopInput, LeaseInput
from pi.vision_runtime import CalibrationInput, ReferenceInput, ConfirmInput
from pi.vision_operator import valid_operator_request

RELAY_DEADLINE_SECONDS = 65


class VisibotSpeechText(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    text: str = Field(min_length=1, max_length=16)

    @field_validator('text')
    @classmethod
    def nonempty(cls, value):
        if not value.strip():
            raise ValueError('播报文本不能为空')
        return value


class VisibotIntentText(BaseModel):
    model_config=ConfigDict(extra='forbid',strict=True)
    text:str=Field(min_length=1,max_length=1000)

    @field_validator('text')
    @classmethod
    def nonempty(cls,value):
        if not value.strip():raise ValueError('目标描述不能为空')
        return value


class LivePreviewRelay:
    """Drain upstream independently; video has one unacknowledged frame only.

    ASGI send completion only means the TCP buffer accepted bytes. It does not
    mean the browser decoded them. New clients acknowledge after drawing.
    """
    def __init__(self,socket,acknowledged=False,clock=time.monotonic,upstream_ack=None):
        self.socket=socket;self.acknowledged=acknowledged;self.clock=clock
        self.upstream_ack=upstream_ack;self.pending_ack=None
        self.latest=None;self.inflight=None;self.sent_at=0.
        self.states={};self.changed=asyncio.Event()

    def push(self,message):
        if len(message)>2_000_000:raise ValueError('实时消息超过限制')
        if isinstance(message,bytes):
            if len(message)<14 or message[:4]!=b'VB\x01\x01' or message[12:14]!=b'\xff\xd8':return
            self.latest=(message,self.clock())
        else:
            data=json.loads(message);kind=data.get('type')
            key=(kind,str(data.get('payload',{}).get('task_id',''))) if kind=='task' else (kind,'')
            self.states[key]=message
            if len(self.states)>64 or sum(len(v) for v in self.states.values())>4_000_000:
                raise ValueError('实时状态积压超过限制')
        self.changed.set()

    def ack(self,sequence):
        if type(sequence) is int and self.inflight is not None and sequence==self.inflight:
            self.pending_ack=sequence
            self.inflight=None;self.changed.set()

    async def read(self,upstream):
        async for message in upstream:self.push(message)

    async def send(self):
        while True:
            try:await asyncio.wait_for(self.changed.wait(),.5)
            except TimeoutError:pass
            self.changed.clear()
            if self.pending_ack is not None:
                sequence=self.pending_ack;self.pending_ack=None
                if self.upstream_ack:await self.upstream_ack(sequence)
            if self.inflight is not None and self.clock()-self.sent_at>10:
                # Drop this connection's TCP backlog, never send a second video
                # image behind it. HTTP stop and authorization remain separate.
                await self.socket.close(code=4504);return
            states=list(self.states.values());self.states.clear()
            for message in states:await asyncio.wait_for(self.socket.send_text(message),3)
            if self.latest and self.inflight is None:
                message,arrived=self.latest;self.latest=None
                sequence=struct.unpack_from('!I',message,8)[0]
                if self.clock()-arrived>1:
                    if self.upstream_ack:await self.upstream_ack(sequence)
                    continue
                if self.acknowledged:
                    self.inflight=struct.unpack_from('!I',message,8)[0];self.sent_at=self.clock()
                await asyncio.wait_for(self.socket.send_bytes(message),3)
                if not self.acknowledged and self.upstream_ack:await self.upstream_ack(sequence)


def load_devices():
    source = os.environ.get('VISION_DEVICES_FILE', '')
    if not source:
        return {}
    path = Path(source)
    if path.is_symlink() or not path.is_file() or stat.S_IMODE(path.stat().st_mode) & 0o077:
        raise ValueError('视觉设备授权文件须为仅服务账户可读的普通文件（0600）')
    if path.stat().st_size > 65536:
        raise ValueError('视觉设备授权文件过大')
    devices = json.loads(path.read_text())
    if not isinstance(devices, dict) or len(devices) > 32:
        raise ValueError('视觉设备授权配置无效')
    for ident, entry in devices.items():
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', ident) or not isinstance(entry, dict) or set(entry) != {'base_url', 'token_env', 'students'}:
            raise ValueError('视觉设备授权配置字段无效')
        if not isinstance(entry['students'], list) or not entry['students'] or not all(isinstance(x, str) and re.fullmatch(r'[A-Za-z0-9_-]{2,32}', x) for x in entry['students']):
            raise ValueError('视觉设备须明确授权学生范围')
        if not isinstance(entry['base_url'], str) or not isinstance(entry['token_env'], str):
            raise ValueError('视觉设备连接配置无效')
        parsed = urlsplit(entry['base_url'])
        if parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.path not in ('', '/') or not parsed.hostname or parsed.scheme not in ('http', 'https'):
            raise ValueError('视觉设备地址须为固定服务根地址')
        if parsed.scheme == 'http':
            try:
                address = ipaddress.ip_address(parsed.hostname)
            except ValueError:
                raise ValueError('HTTP视觉上游仅允许回环或Tailscale IP') from None
            if not (address.is_loopback or address in ipaddress.ip_network('100.64.0.0/10')):
                raise ValueError('HTTP视觉上游仅允许回环或Tailscale IP')
        if not re.fullmatch(r'VISION_RELAY_[A-Z0-9_]+_TOKEN', entry['token_env']):
            raise ValueError('视觉设备凭证须引用专用服务端环境变量')
        if len(os.environ.get(entry['token_env'], '')) < 16:
            raise ValueError('视觉设备服务端凭证未配置')
        entry['base_url'] = entry['base_url'].rstrip('/')
    return devices


def register_vision(app, parent, problem, transport=None, authenticate=None,credential_valid=None):
    devices = load_devices()
    prior_lifespan=app.router.lifespan_context
    def new_relay_client():
        options={'transport':transport} if transport is not None else {}
        return httpx.AsyncClient(timeout=httpx.Timeout(65,connect=5,pool=1),trust_env=False,
            follow_redirects=False,**options,
            limits=httpx.Limits(max_connections=8,max_keepalive_connections=8,keepalive_expiry=120))
    @asynccontextmanager
    async def pooled_lifespan(application):
        async with AsyncExitStack() as stack:
            pools={key:await stack.enter_async_context(new_relay_client()) for key in ('control','media','stop')}
            application.state.vision_relay_pools=pools
            try:
                async with prior_lifespan(application) as state:yield state
            finally:application.state.vision_relay_pools=None
    app.router.lifespan_context=pooled_lifespan
    @asynccontextmanager
    async def relay_connection(kind):
        pools=getattr(app.state,'vision_relay_pools',None)
        if pools is not None:yield pools[kind]
        else:
            # Tests/scripts without an application lifespan own a temporary pool.
            async with new_relay_client() as client:yield client
    from contextvars import ContextVar
    operator_client=ContextVar("vision_operator_client",default=None)
    media_auth=ContextVar("vision_media_auth",default=None)
    media_sessions={}

    @app.middleware("http")
    async def operator_header(request,call_next):
        client=request.headers.get("X-Vision-Client")
        if client is not None and not re.fullmatch(r"[A-Za-z0-9_-]{8,80}",client):
            return JSONResponse({"detail":"控制端编号无效"},status_code=422)
        marker=operator_client.set(client)
        auth_marker=media_auth.set(request.headers.get("Authorization","")[7:])
        try:return await call_next(request)
        finally:
            operator_client.reset(marker);media_auth.reset(auth_marker)


    @app.get('/vision/', response_class=HTMLResponse)
    def console():
        page = Path(__file__).resolve().parents[1] / 'web/vision-control/index.html'
        if not page.is_file():
            raise HTTPException(503, '视觉控制页面尚未安装')
        return HTMLResponse(page.read_text().replace('data-access="device"', 'data-access="parent"', 1),
                            headers={'Cache-Control':'no-store', 'X-Content-Type-Options':'nosniff'})

    def grant(device_id, who):
        entry = load_devices().get(device_id)
        if not entry or who['student_id'] not in entry['students'] or (who.get('vision_device') and who['vision_device']!=device_id):
            raise HTTPException(403, '当前凭证未获该视觉设备的授权')
        return entry

    from .vision_mp import MiniSessions
    mp=MiniSessions(os.environ.get('VISIBOT_MP_STATE_DIR',str(Path(os.environ.get('STATE_DIRECTORY','/var/lib/english-class'))/'visibot-mp')),authenticate,grant,credential_valid=credential_valid)
    app.state.vision_mp_auth=mp.authenticate

    @app.post('/api/mp/session')
    async def mp_login(request:Request,body:dict):
        allowed={'code','parent_credential','student_id','device_id','login_ticket','binding_code'}
        if set(body)-allowed or (body.get('login_ticket') and (set(body)-{'login_ticket','binding_code','device_id'} or not body.get('binding_code'))):raise HTTPException(422,'微信登录请求无效')
        if not body.get('login_ticket') and not body.get('parent_credential') and set(body)!={'code'}:raise HTTPException(422,'微信登录请求无效')
        try:return JSONResponse(await mp.login(body,request.client.host if request.client else 'unknown'),headers={'Cache-Control':'private, no-store'})
        except ValueError as exc:raise HTTPException(422,str(exc)) from None
        except httpx.HTTPError:raise HTTPException(503,'微信登录暂不可用，请稍后重试') from None

    @app.post('/api/vision/devices/{device_id}/binding-codes')
    async def binding_code(device_id:str,request:Request,who=Depends(parent)):
        try:result=mp.issue_code(device_id,who,credential=request.headers.get('Authorization','')[7:])
        except ValueError as exc:raise HTTPException(429 if '频繁' in str(exc) else 403,str(exc)) from None
        result['qr_payload']=json.dumps({'version':1,'device_id':device_id,'binding_code':result['binding_code']},separators=(',',':'))
        return JSONResponse(result,headers={'Cache-Control':'private, no-store'})

    @app.delete('/api/mp/session')
    async def mp_logout(request:Request,who=Depends(parent)):
        if not who.get('vision_session'):raise HTTPException(403,'此操作需要微信会话')
        mp.revoke(request.headers.get('Authorization','')[7:],unbind=True)
        return {'ok':True}

    async def forward(device_id, who, method, path, body=None, photo=False):
        entry = grant(device_id, who)
        headers = {'Authorization': 'Bearer ' + os.environ[entry['token_env']], 'X-Vision-Device': device_id}
        if operator_client.get():headers['X-Vision-Client']=operator_client.get()
        limit = 5_000_000 if photo else 1_000_000
        stopping=(method.upper()=='POST' and (path=='/api/stop' or
                  (path.endswith('/control') and isinstance(body,dict) and body.get('action')=='stop')))
        kind='stop' if stopping else 'media' if photo else 'control'
        try:
            async with asyncio.timeout(RELAY_DEADLINE_SECONDS), relay_connection(kind) as client:
                async with client.stream(method, entry['base_url'] + path, headers=headers, json=body) as response:
                    if not 200 <= response.status_code < 300:
                        status = response.status_code if response.status_code in (404, 409, 413, 415, 422) else 503
                        detail = '视觉设备未确认操作，请刷新状态并检查任务占用、校准或指令有效期'
                        # Only fixed, reviewed guidance can cross this boundary;
                        # arbitrary upstream errors may contain private details.
                        safe_details = {'测试音播放未确认，请检查音频设备','请先停止视觉任务并等待动作结束，再配置蓝牙','蓝牙配置参数无效','蓝牙操作正在进行，请稍候刷新','蓝牙操作未完成，请确认设备已进入配对模式且未被手机占用','蓝牙或音频服务未响应，请检查适配器及系统音频服务','所选设备未确认支持蓝牙音频，请重新扫描或选择耳机/音箱','请先连接蓝牙设备，再选择音频用途','蓝牙音频尚未就绪，请连接后稍候刷新','该设备不支持所选音频模式；音箱不支持麦克风','蓝牙音频切换尚未就绪，请稍候再选择；原配置保留','蓝牙配对未完成，请确认设备处于配对模式','蓝牙连接状态未确认，请刷新后重试','请先停止任务并等待当前动作结束，再编辑', '设备已有未结束任务，请先处理后再编辑', '任务已变化，请刷新后重新编辑', '设备有未结束任务或在途动作，不能切换控制权', '请先停止任务并等待当前动作结束，再删除', '已有执行线程，请稍候刷新', '请先在现场开启连续相机预览。',
                                        '设备由任务占用，请先停止或明确手动接管',
                                        '主体范围无效',
                                        '头像必须包含一张清楚的人脸，请重新选图',
                                        '不支持通过头像确认人物身份；可查找匿名人脸区域',
                                        '线上视觉网关未配置；不会回退本地模型',
                                        '线上视觉识别不可用，请检查主备模型与网关连接；已阻止后续运动',
                                        '等待云端期间画面或目标已变化，请重试任务；未使用旧框运动',
                                        '线上视觉模型不可用或该类别不支持；不会回退本地模型',
                                        '其他控制端正在操作，当前仅可观看或停止',
                                        '主体缺少纹理，不能可靠进行几何外观匹配；请拍清楚有图案的正面',
                                        '选定主体过小',
                                        '图片无法解码',
                                        '参考图超过4MB',
                                        '仅支持40像素以上且不超过1000万像素的JPEG或PNG',
                                        '参考图主体与任务不一致',
                                        '设备已有任务，请先停止或明确手动接管',
                                        '未完成现场标定确认，禁止自动运动',
                                        '请先在现场开启连续预览并确认画面正常'}
                        if path == '/api/audio/volume':
                            detail = '音量操作未确认，请刷新核对音箱连接和权限'
                            safe_details.update({'输出设备已变化，请刷新音量后再调节','设置后输出设备发生变化，请刷新核对',
                                '音量服务未响应，请检查音箱连接和音频工具','音量操作未确认，请检查设备连接和音频权限后刷新',
                                '播放设备尚未使用明确声卡名，请配置PLAYBACK_DEVICE后刷新',
                                '所选音箱没有可确认的播放音量控件，请检查声卡配置'})
                        error = bytearray()
                        async for chunk in response.aiter_bytes():
                            error.extend(chunk)
                            if len(error)>4096:break
                        if len(error)<=4096:
                            try:
                                value=json.loads(error).get('detail')
                                if isinstance(value,str) and value in safe_details:detail=value
                            except (ValueError,AttributeError):pass
                        raise problem(status, detail, 'VisionRejected')
                    data = bytearray()
                    async for chunk in response.aiter_bytes():
                        data.extend(chunk)
                        if len(data) > limit:
                            raise problem(503, '视觉设备返回内容过大', 'VisionInvalidResponse')
                    if photo:
                        if not data.startswith(b'\xff\xd8') or response.headers.get('content-type', '').split(';')[0] != 'image/jpeg':
                            raise problem(503, '视觉设备照片格式无效', 'VisionInvalidResponse')
                        return Response(bytes(data), media_type='image/jpeg', headers={'Cache-Control': 'private, no-store'})
                    try:
                        result = json.loads(data)
                    except (ValueError, UnicodeError):
                        raise problem(503, '视觉设备返回数据无效', 'VisionInvalidResponse') from None
                    if not isinstance(result, dict):
                        raise problem(503, '视觉设备返回数据无效', 'VisionInvalidResponse')
                    return JSONResponse(result, status_code=response.status_code, headers={'Cache-Control': 'private, no-store'})
        except (httpx.HTTPError, TimeoutError):
            raise problem(503, '视觉设备离线或结果未确认，请刷新状态；不会自动重发动作', 'VisionOffline') from None

    @app.get('/api/vision/devices')
    def list_devices(who=Depends(parent)):
        return JSONResponse({'devices': [{'device_id': ident} for ident, entry in load_devices().items() if who['student_id'] in entry['students'] and (not who.get('vision_device') or who['vision_device']==ident)]},
                            headers={'Cache-Control':'private, no-store'})

    prefix = '/api/vision/devices/{device_id}'

    # These provider operations authenticate the Pi's fixed device token,
    # independently of parent/mini-program/student permissions. They cannot
    # forward arbitrary paths or alter classroom state.
    speech_inflight = {}

    def speech_device(device_id: str, authorization: str | None = Header(default=None),
                      x_vision_device: str | None = Header(default=None)):
        if not authorization or not authorization.startswith('Bearer '):
            raise HTTPException(401, '缺少视觉设备语音凭证')
        entry = load_devices().get(device_id)
        expected = os.environ.get(entry['token_env'], '') if entry else ''
        if (not expected or x_vision_device != device_id or
                not hmac.compare_digest(authorization[7:].encode(), expected.encode())):
            raise HTTPException(403, '视觉设备语音凭证无效')
        return device_id

    async def run_speech(device_id, operation, payload):
        from .visibot_speech import VisibotSpeechAdapter, SpeechServiceError
        if speech_inflight.get(device_id, 0) >= 2 or sum(speech_inflight.values()) >= 4:
            raise HTTPException(429, '语音请求正在处理，请稍后重试')
        speech_inflight[device_id] = speech_inflight.get(device_id, 0) + 1
        try:
            adapter = getattr(app.state, 'visibot_speech', None)
            if adapter is None:
                adapter = VisibotSpeechAdapter(provider=app.state.providers)
                adapter.persistent=getattr(app.state,'visibot_speech_pool',False)
                app.state.visibot_speech = adapter
            async with asyncio.timeout(30):
                return await getattr(adapter, operation)(payload)
        except SpeechServiceError as exc:
            status = 422 if exc.code in ('InvalidAudio', 'EmptyAudio', 'NoSpeechDetected', 'SpeechTextTooLong') else 503
            detail = '未检测到有效指令，请再说一遍' if exc.code == 'NoSpeechDetected' else '视觉语音服务暂不可用，请稍后重试'
            raise problem(status, detail, exc.code) from None
        except TimeoutError:
            raise problem(503, '视觉语音服务暂不可用，请稍后重试', 'SpeechTimeout') from None
        finally:
            remaining = speech_inflight[device_id] - 1
            if remaining:
                speech_inflight[device_id] = remaining
            else:
                speech_inflight.pop(device_id, None)

    @app.post(prefix + '/speech/tts')
    async def visibot_tts(body: VisibotSpeechText, device_id=Depends(speech_device)):
        data = await run_speech(device_id, 'synthesize', body.text)
        return Response(data, media_type='audio/wav', headers={'Cache-Control': 'private, no-store'})

    @app.post(prefix + '/speech/asr')
    async def visibot_asr(request: Request, device_id=Depends(speech_device)):
        if request.headers.get('content-type', '').split(';')[0].lower() != 'audio/wav':
            raise HTTPException(415, '仅接受完整WAV指令录音')
        chunks = bytearray()
        try:
            async with asyncio.timeout(10):
                async for chunk in request.stream():
                    if len(chunks) + len(chunk) > 640_044:
                        raise HTTPException(413, '指令录音不得超过20秒')
                    chunks.extend(chunk)
        except TimeoutError:
            raise HTTPException(408, '指令录音上传超时') from None
        result = await run_speech(device_id, 'transcribe', bytes(chunks))
        return JSONResponse(result, headers={'Cache-Control': 'private, no-store'})

    @app.post(prefix + '/speech/intent')
    async def visibot_intent(body:VisibotIntentText,device_id=Depends(speech_device)):
        result=await run_speech(device_id,'extract_intent',body.text)
        return JSONResponse(result,headers={'Cache-Control':'private, no-store'})

    @app.get(prefix + '/status')
    async def status(device_id: str, who=Depends(parent)):
        return await forward(device_id, who, 'GET', '/api/status')

    @app.get(prefix + '/tasks')
    async def tasks(device_id: str, who=Depends(parent)):
        return await forward(device_id, who, 'GET', '/api/tasks')

    @app.post(prefix + '/tasks')
    async def create(device_id: str, body: TaskInput, who=Depends(parent)):
        return await forward(device_id, who, 'POST', '/api/tasks', body.model_dump())

    @app.post(prefix + '/task-handoffs')
    async def handoff_create(device_id:str, body:TaskHandoffInput, who=Depends(parent)):
        return await forward(device_id,who,'POST','/api/task-handoffs',body.model_dump())

    @app.get(prefix + '/task-handoffs/{request_id}')
    async def handoff_get(device_id:str, request_id:str, who=Depends(parent)):
        if not re.fullmatch(r'[A-Za-z0-9_-]{8,80}',request_id):
            raise HTTPException(422,'替换请求编号无效')
        return await forward(device_id,who,'GET','/api/task-handoffs/'+request_id)

    @app.get(prefix + '/tasks/{task_id}')
    async def task(device_id: str, task_id: str, who=Depends(parent)):
        if not re.fullmatch(r'[a-f0-9]{32}', task_id):
            raise HTTPException(404, '视觉任务编号无效')
        return await forward(device_id, who, 'GET', '/api/tasks/' + task_id)

    @app.post(prefix + '/tasks/{task_id}/edit')
    async def edit(device_id:str,task_id:str,body:TaskEditInput,who=Depends(parent)):
        if not re.fullmatch(r'[a-f0-9]{32}',task_id):raise HTTPException(404,'视觉任务编号无效')
        return await forward(device_id,who,'POST','/api/tasks/'+task_id+'/edit',body.model_dump())

    @app.post(prefix + '/tasks/{task_id}/control')
    async def control(device_id: str, task_id: str, body: ControlInput, who=Depends(parent)):
        if not re.fullmatch(r'[a-f0-9]{32}', task_id):
            raise HTTPException(404, '视觉任务编号无效')
        return await forward(device_id, who, 'POST', '/api/tasks/' + task_id + '/control', body.model_dump(exclude_none=True))

    @app.post(prefix + '/commands')
    async def command(device_id: str, body: CommandInput, who=Depends(parent)):
        return await forward(device_id, who, 'POST', '/api/commands', body.model_dump())

    @app.post(prefix + '/stop')
    async def stop(device_id: str, body: StopInput, who=Depends(parent)):
        return await forward(device_id, who, 'POST', '/api/stop', body.model_dump())

    @app.get(prefix + '/photos/{name}')
    async def photo(device_id: str, name: str, who=Depends(parent)):
        if not re.fullmatch(r'[A-Za-z0-9_.-]+\.jpg', name):
            raise HTTPException(404, '照片名称无效')
        return await forward(device_id, who, 'GET', '/api/photos/' + name, photo=True)

    @app.get(prefix+'/observation')
    async def observation(device_id:str,who=Depends(parent)):
        return await forward(device_id,who,'GET','/api/observation')

    @app.get(prefix+'/preview.jpg')
    async def preview(device_id:str,who=Depends(parent)):
        return await forward(device_id,who,'GET','/api/preview.jpg',photo=True)

    @app.post(prefix+'/camera')
    async def camera(device_id:str,body:dict,who=Depends(parent)):
        if set(body)!={'on'} or type(body['on']) is not bool:raise HTTPException(422,'必须明确指定相机开关')
        return await forward(device_id,who,'POST','/api/camera',body)

    @app.post(prefix+'/calibration')
    async def calibration(device_id:str,body:CalibrationInput,who=Depends(parent)):
        return await forward(device_id,who,'POST','/api/calibration',body.model_dump())

    @app.get(prefix+'/references')
    async def references(device_id:str,who=Depends(parent)):
        return await forward(device_id,who,'GET','/api/references')

    @app.post(prefix+'/references')
    async def upload(device_id:str,request:Request,who=Depends(parent)):
        grant(device_id,who)
        data=bytearray()
        async with asyncio.timeout(20):
            async for chunk in request.stream():
                data.extend(chunk)
                if len(data)>5_500_000:raise HTTPException(413,'参考图请求过大')
        try:body=ReferenceInput.model_validate_json(data)
        except ValueError:raise HTTPException(422,'参考图格式或主体范围无效') from None
        return await forward(device_id,who,'POST','/api/references',body.model_dump())

    def valid_reference(ident):
        if not re.fullmatch(r'[a-f0-9]{32}',ident):raise HTTPException(404,'参考图不存在')

    @app.get(prefix+'/references/{reference_id}/image')
    async def reference_image(device_id:str,reference_id:str,who=Depends(parent)):
        valid_reference(reference_id)
        return await forward(device_id,who,'GET','/api/references/'+reference_id+'/image',photo=True)

    @app.delete(prefix+'/references/{reference_id}')
    async def delete_reference(device_id:str,reference_id:str,who=Depends(parent)):
        valid_reference(reference_id)
        return await forward(device_id,who,'DELETE','/api/references/'+reference_id)

    def valid_task(ident):
        if not re.fullmatch(r'[a-f0-9]{32}',ident):raise HTTPException(404,'任务不存在')

    @app.post(prefix+'/tasks/{task_id}/lease')
    async def lease(device_id:str,task_id:str,body:LeaseInput|None=None,who=Depends(parent)):
        valid_task(task_id)
        return await forward(device_id,who,'POST','/api/tasks/'+task_id+'/lease',body.model_dump(exclude_none=True) if body else None)

    @app.post(prefix+'/tasks/{task_id}/confirm')
    async def confirm(device_id:str,task_id:str,body:ConfirmInput,who=Depends(parent)):
        valid_task(task_id)
        return await forward(device_id,who,'POST','/api/tasks/'+task_id+'/confirm',body.model_dump())

    @app.delete(prefix+'/tasks/{task_id}/artifacts')
    async def delete_artifacts(device_id:str,task_id:str,who=Depends(parent)):
        valid_task(task_id)
        return await forward(device_id,who,'DELETE','/api/tasks/'+task_id+'/artifacts')

    @app.get(prefix+'/assets/{name}')
    async def asset(device_id:str,name:str,who=Depends(parent)):
        if not re.fullmatch(r'(?:task|observation)_[a-f0-9]{32}\.jpg',name):raise HTTPException(404,'图像不存在')
        return await forward(device_id,who,'GET','/api/assets/'+name,photo=True)

    @app.get(prefix+'/audio/volume')
    async def volume_status(device_id:str,who=Depends(parent)):
        return await forward(device_id,who,'GET','/api/audio/volume')

    @app.post(prefix+'/audio/volume')
    async def volume_set(device_id:str,body:VolumeInput,who=Depends(parent)):
        return await forward(device_id,who,'POST','/api/audio/volume',body.model_dump())

    @app.get(prefix+'/bluetooth')
    async def bluetooth_status(device_id:str,who=Depends(parent)):
        return await forward(device_id,who,'GET','/api/bluetooth')

    @app.post(prefix+'/bluetooth')
    async def bluetooth_action(device_id:str,body:BluetoothInput,who=Depends(parent)):
        return await forward(device_id,who,'POST','/api/bluetooth',body.model_dump())

    @app.post(prefix+'/operator')
    async def operator(device_id:str,body:dict,who=Depends(parent)):
        if not valid_operator_request(body):raise HTTPException(422,'控制权请求无效')
        return await forward(device_id,who,'POST','/api/operator',body)

    @app.post(prefix+'/references/propose')
    async def propose(device_id:str,body:ReferenceInput,who=Depends(parent)):
        return await forward(device_id,who,'POST','/api/references/propose',body.model_dump())

    active_live={}
    @app.websocket('/vision/ws')
    async def live(socket:WebSocket):
        await socket.accept()
        device_id=None;counted=False
        try:
            hello=await asyncio.wait_for(socket.receive_json(),5)
            token=hello.get('token')
            who=(authenticate(token) or mp.authenticate(token)) if authenticate and isinstance(token,str) and len(token)<=256 else None
            if not who or who['role']!='parent' or who['student_id']!=hello.get('student_id'):
                await socket.close(code=4401);return
            device_id=hello.get('device_id');entry=grant(device_id,who)
            client_id=hello.get('client_id')
            if not isinstance(client_id,str) or not re.fullmatch(r'[A-Za-z0-9_-]{8,80}',client_id):
                await socket.close(code=4400);return
            if active_live.get(device_id,0)>=6:
                await socket.close(code=4429);return
            active_live[device_id]=active_live.get(device_id,0)+1;counted=True
            from websockets.asyncio.client import connect
            address=entry['base_url'].replace('https://','wss://',1).replace('http://','ws://',1)+'/api/live'
            async with connect(address,open_timeout=5,max_size=2_000_000,max_queue=1,proxy=None,ping_interval=10,ping_timeout=10) as upstream:
                upstream_lock=asyncio.Lock()
                async def upstream_send(message):
                    async with upstream_lock:
                        await asyncio.wait_for(upstream.send(json.dumps(message)),3)
                async def upstream_ack(sequence):
                    await upstream_send({'type':'preview_ack','sequence':sequence})
                await upstream.send(json.dumps({'type':'hello','token':os.environ[entry['token_env']],
                    'device_id':device_id,'client_id':client_id,'control':hello.get('control',True),
                    'preview_ack':True,'compact_tasks':hello.get('compact_tasks') is True}))
                downstream=LivePreviewRelay(socket,acknowledged=hello.get('preview_ack') is True,upstream_ack=upstream_ack)
                async def send_upstream():
                    while True:
                        message=await socket.receive_json()
                        if message.get('type')=='preview_ack':
                            downstream.ack(message.get('sequence'));continue
                        if message.get('type') in ('heartbeat','claim'):
                            if message['type']=='claim' and not valid_operator_request({k:v for k,v in message.items() if k!='type'}):
                                await socket.send_json({'type':'operator','payload':{'error':'控制权请求无效'}});continue
                            await upstream_send({k:v for k,v in message.items() if k in ('type','task_id','expected_generation','takeover','idle_takeover','release','renew')})
                async def authorization_watch():
                    while True:
                        await asyncio.sleep(1)
                        current=(authenticate(token) or mp.authenticate(token)) if authenticate else None
                        try:
                            if not current:raise ValueError()
                            grant(device_id,current)
                        except Exception:
                            await socket.close(code=4401);return
                pending=[asyncio.create_task(send_upstream()),asyncio.create_task(downstream.read(upstream)),asyncio.create_task(downstream.send()),asyncio.create_task(authorization_watch())]
                try:
                    done,_=await asyncio.wait(pending,return_when=asyncio.FIRST_COMPLETED)
                    for task in done:task.result()
                finally:
                    for task in pending:task.cancel()
                    await asyncio.gather(*pending,return_exceptions=True)
        except Exception:
            try:await socket.close(code=4503)
            except RuntimeError:pass
        finally:
            if counted:active_live[device_id]=max(0,active_live[device_id]-1)

    from .vision_media import MediaSigner
    signer=MediaSigner()

    def media_link(device_id,who,collection,name,thumbnail=False):
        grant(device_id,who)
        credential=media_auth.get()
        auth_ref=None
        if credential:
            import hashlib,time
            auth_ref=hashlib.sha256(credential.encode()).hexdigest()
            media_sessions[auth_ref]=(credential,time.time()+300)
            for key in [k for k,v in media_sessions.items() if v[1]<=time.time()]:media_sessions.pop(key,None)
        return '/vision/media?st='+signer.issue(device_id,who['student_id'],collection,name,thumbnail,auth_ref)

    @app.post(prefix+'/media-link')
    async def link(device_id:str,body:dict,who=Depends(parent)):
        if set(body)-{'collection','name','thumbnail'} or not isinstance(body.get('name'),str) or type(body.get('thumbnail',False)) is not bool:raise HTTPException(422,'媒体请求无效')
        try:url=media_link(device_id,who,body.get('collection'),body['name'],body.get('thumbnail',False))
        except ValueError:raise HTTPException(422,'媒体范围无效') from None
        return {'url':url,'expires_in':300}

    @app.get('/vision/media')
    async def signed_media(st:str):
        try:scope=signer.verify(st)
        except ValueError:raise HTTPException(403,'图像链接无效或过期，请刷新') from None
        import time
        session=media_sessions.get(scope.get('auth_ref'))
        if not session or session[1]<=time.time():raise HTTPException(403,'媒体会话已失效，请重新登录')
        who=(authenticate(session[0]) or mp.authenticate(session[0])) if authenticate else None
        if not who or who['student_id']!=scope['student_id']:raise HTTPException(403,'媒体授权已撤销')
        collection,name=scope['collection'],scope['name']
        path=('/api/thumbnails/'+collection+'/'+name if scope['thumbnail'] else
              '/api/references/'+name+'/image' if collection=='references' else '/api/'+collection+'/'+name)
        result=await forward(scope['device_id'],who,'GET',path,photo=True)
        result.headers['Referrer-Policy']='no-referrer'
        return result

    @app.get(prefix+'/gallery')
    async def gallery(device_id:str,offset:int=0,task_id:str|None=None,generation:int|None=None,source:str='all',who=Depends(parent)):
        if not 0<=offset<=100000 or source not in ('all','manual','task') or (generation is not None and generation<1):raise HTTPException(422,'分页筛选无效')
        from urllib.parse import urlencode
        query={'offset':offset,'source':source}
        if task_id:valid_task(task_id);query['task_id']=task_id
        if generation is not None:query['generation']=generation
        response=await forward(device_id,who,'GET','/api/gallery?'+urlencode(query))
        payload=json.loads(response.body)
        for photo in payload.get('photos',[]):
            if not photo.get('expired'):
                collection=photo.get('collection','assets')
                photo['url']=media_link(device_id,who,collection,photo['name'])
                photo['thumbnail_url']=media_link(device_id,who,collection,photo['name'],True)
        return JSONResponse(payload,headers={'Cache-Control':'private, no-store'})

    @app.get(prefix+'/gallery/groups')
    async def gallery_groups(device_id:str,offset:int=0,who=Depends(parent)):
        if not 0<=offset<=100000:raise HTTPException(422,'分页无效')
        return await forward(device_id,who,'GET','/api/gallery/groups?offset='+str(offset))

    @app.delete(prefix+'/photos/{photo_id}')
    async def delete_photo(device_id:str,photo_id:str,who=Depends(parent)):
        valid_reference(photo_id)
        return await forward(device_id,who,'DELETE','/api/photos/'+photo_id)

    @app.post(prefix+'/photos/delete-all')
    async def delete_all_photos(device_id:str,body:dict,who=Depends(parent)):
        if set(body)!={'request_id','confirmed'} or body.get('confirmed') is not True or not re.fullmatch(r'[A-Za-z0-9_-]{8,80}',str(body.get('request_id',''))):raise HTTPException(422,'请明确确认删除范围')
        return await forward(device_id,who,'POST','/api/photos/delete-all',body)

    @app.get('/api/mp/config')
    async def mp_config(who=Depends(parent)):
        config=mp.notification_config()
        return {'wechat_login':bool(os.environ.get('VISIBOT_WECHAT_APP_ID') and os.environ.get('VISIBOT_WECHAT_APP_SECRET')),'subscription_enabled':config['enabled'],'template_id':config['template_id']}

    @app.post('/api/mp/subscription')
    async def mp_subscription(request:Request,body:dict,who=Depends(parent)):
        if not who.get('vision_session'):raise HTTPException(403,'订阅通知需要微信登录')
        if set(body)!={'task_id','accept'} or body['accept'] is not True:raise HTTPException(422,'需要本次任务的明确订阅同意')
        try:return mp.subscribe(request.headers.get('Authorization','')[7:],body['task_id'])
        except ValueError:raise HTTPException(422,'订阅未完成，请检查模板和微信会话') from None

    async def notifications_loop():
        while True:
            if mp.notification_config()['enabled']:
                for item in mp.pending_notifications():
                    try:
                        response=await forward(item[2],{'student_id':item[1]},'GET','/api/tasks/'+item[3])
                        task=json.loads(response.body)
                        if task.get('state') in ('completed','failed','stopped','deleted'):await mp.notify(item,task)
                    except Exception:pass
            await asyncio.sleep(5)
    app.state.vision_notifications_loop=notifications_loop
