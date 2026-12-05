"""Small cloud gateway client; no model weights or provider secrets on Pi."""
import json
import base64
import os
import uuid
from .vision_geometry import centering_tolerance
from urllib.error import HTTPError,URLError
from urllib.parse import urlsplit
from urllib.request import Request,build_opener,ProxyHandler


class ObservationChanged(ValueError):
    """A valid cloud answer no longer matches the live scene; never move on it."""


class CloudPerception:
    cloud=True
    def __init__(self):
        self.url=os.environ.get('VISION_CLOUD_GATEWAY_URL','').rstrip('/')
        self.token=os.environ.get('VISION_CLOUD_GATEWAY_TOKEN','')
        self.opener=build_opener(ProxyHandler({}))

    def call(self,path,body=None):
        p=urlsplit(self.url)
        if not self.url or len(self.token)<16:
            raise ValueError('线上视觉网关未配置；不会回退本地模型')
        if p.scheme not in ('https','http') or not p.hostname or p.username or p.password or p.query or p.fragment:
            raise ValueError('线上视觉网关地址无效')
        req=Request(self.url+path,data=json.dumps(body,ensure_ascii=False,allow_nan=False).encode() if body is not None else None,
            headers={'Authorization':'Bearer '+self.token,'Content-Type':'application/json'})
        try:
            with self.opener.open(req,timeout=43) as response:raw=response.read(200_001)
            if len(raw)>200_000:raise ValueError('线上视觉响应过大')
            return json.loads(raw)
        except (HTTPError,URLError,TimeoutError,OSError,json.JSONDecodeError):
            raise ValueError('线上视觉识别不可用，请检查主备模型与网关连接；已阻止后续运动') from None

    def capabilities(self):
        try:health=self.call('/health')
        except ValueError:return {k:False for k in ('person','face','bottle','red_balloon','other','reference','semantic_reference','face_reference')}|{'backend':'cloud','configured':False}
        ready=health.get('configured') is True
        return {k:ready for k in ('person','face','bottle','red_balloon','other','reference','semantic_reference')}|{'face_reference':False,**health}

    def perceive(self,image,goal,sequence=0,reference=None,action='detect'):
        if goal.get('match_mode')=='face':raise ValueError('不支持通过头像确认人物身份；可查找匿名人脸区域')
        ident=uuid.uuid4().hex
        result=self.call('/perceive',dict(request_id=ident,sequence=sequence,action=action,image=image,reference=reference,goal=goal))
        if result.get('request_id')!=ident or result.get('sequence')!=sequence:raise ValueError('线上视觉响应与当前帧不匹配')
        return result

    def reference_data(self,reference,vault):
        return base64.b64encode(vault.read(reference)).decode() if reference else None

    def observe(self,camera,frame,goal,reference,vault):
        result=self.perceive(frame['jpeg'],goal,frame['sequence'],self.reference_data(reference,vault))
        verified=camera.call({'action':'validate_cloud','sequence':frame['sequence'],'detections':result['detections'],'centering_tolerance':centering_tolerance(goal)})
        if verified['cloud_evaluated_sequence']!=frame['sequence']:raise ValueError('云端结果对应的传感器帧不一致')
        return {**verified,'provider':result['provider']}

    def verify_photo(self,camera,photo,path,goal,reference,vault):
        data=camera.call({'action':'image_for_cloud','path':str(path)})['data']
        result=self.perceive(data,goal,photo['sequence'],self.reference_data(reference,vault))
        evidence=camera.call({'action':'photo_evidence','path':str(path),'detections':result['detections']})
        return {**photo,**evidence,'provider':result['provider']}
