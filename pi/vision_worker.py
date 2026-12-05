"""Persistent camera/image worker without local detection models. Opening camera is explicit only."""
import base64
import contextlib
import io
import json
import sys
import time
from threading import Condition, Event, Lock, Thread
from collections import deque
from pathlib import Path

if __package__ in (None, ''):
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]))

import cv2
import numpy as np
from PIL import Image
from pi.vision_cloud import CloudPerception, ObservationChanged
from pi.vision_geometry import centered
from pi.visibot_metrics import Metrics


class Worker:
    def __init__(self):
        self.camera=None
        self.cloud=CloudPerception();cv2.setNumThreads(2)
        self.history=deque(maxlen=75);self.anchor=None
        self.sequence=0
        self.previous=None;self.marked_scene=None
        self.sensor_time=None
        self.camera_lock=None
        self.frame_condition=Condition();self.capture_lock=Lock();self.capture_stop=Event()
        self.producer=None;self.latest_frame=None;self.capture_error=None;self.delivered=-1
        self.metrics=Metrics('camera')
        self.encoded_frame=None

    def start(self):
        if self.camera is not None:
            return
        import fcntl
        import os
        self.camera_lock=(Path(os.environ.get('STATE_DIRECTORY','/var/lib/english-class-edge'))/'vision-camera.lock').open('a')
        fcntl.flock(self.camera_lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        from picamera2 import Picamera2
        camera=Picamera2()
        try:
            camera.configure(camera.create_video_configuration(
                main={'size':(1920,1080),'format':'RGB888'},
                lores={'size':(640,360),'format':'YUV420'},
                controls={'FrameRate':15},buffer_count=4))
            camera.start()
            time.sleep(.8)
        except BaseException:
            camera.close()
            raise
        self.camera=camera
        self.capture_stop.clear();self.capture_error=None
        self.producer=Thread(target=self.produce,daemon=True);self.producer.start()

    def close(self):
        self.capture_stop.set()
        if self.producer:self.producer.join(timeout=3)
        self.producer=None;self.latest_frame=None
        if self.camera:
            self.camera.stop();self.camera.close();self.camera=None
        if self.camera_lock:
            self.camera_lock.close();self.camera_lock=None
        self.previous=None;self.history.clear();self.anchor=None
        self.encoded_frame=None

    def preview_jpeg(self,frame):
        """Cache only the exact sampled sequence; task requests are consumers too."""
        if frame.get('jpeg'):
            self.metrics.add('reused');return frame['jpeg']
        if self.encoded_frame and self.encoded_frame[0]==frame['sequence']:
            self.metrics.add('reused');return self.encoded_frame[1]
        start=time.monotonic()
        ok,jpeg=cv2.imencode('.jpg',cv2.resize(frame['image'],(640,360)),[cv2.IMWRITE_JPEG_QUALITY,70])
        self.metrics.add('encoded');self.metrics.observe('encode_ms',(time.monotonic()-start)*1000)
        if not ok:raise ValueError('观察画面编码失败')
        value=base64.b64encode(jpeg).decode('ascii')
        self.encoded_frame=(frame['sequence'],value)
        return value

    def decode(self, data):
        raw=base64.b64decode(data,validate=True)
        if len(raw)>4_000_000:
            raise ValueError('参考图超过4MB')
        with Image.open(io.BytesIO(raw)) as image:
            if image.format not in ('JPEG','PNG') or image.width*image.height>10_000_000 or min(image.size)<40:
                raise ValueError('仅支持40像素以上且不超过1000万像素的JPEG或PNG')
            image.verify()
        result=cv2.imdecode(np.frombuffer(raw,np.uint8),cv2.IMREAD_COLOR)
        if result is None:
            raise ValueError('图片无法解码')
        return result

    def call(self, body):
        action=body['action']
        if action=='capabilities':return self.cloud.capabilities()
        if action in ('reference','propose'):
            image=self.decode(body['data']);mode=body.get('match_mode','semantic')
            if mode=='face':raise ValueError('不支持通过头像确认人物身份；可查找匿名人脸区域')
            subject=body.get('subject')
            if subject is None:
                ok,jpeg=cv2.imencode('.jpg',image,[cv2.IMWRITE_JPEG_QUALITY,85])
                if not ok:raise ValueError('参考图编码失败')
                subject=self.cloud.perceive(base64.b64encode(jpeg).decode(),{'target_kind':'reference','match_mode':mode},action='subject')['subject']
            if action=='propose':return {'subject':subject,'match_mode':mode}
            x,y,w,h=subject;ih,iw=image.shape[:2]
            crop=image[int(y*ih):int((y+h)*ih),int(x*iw):int((x+w)*iw)]
            if min(crop.shape[:2])<40:raise ValueError('选定主体过小')
            if not cv2.imwrite(body['path'],crop,[cv2.IMWRITE_JPEG_QUALITY,92]):raise ValueError('参考图保存失败')
            return {'width':crop.shape[1],'height':crop.shape[0],'features':0,'subject':subject,'match_mode':mode,'match':'cloud_object_appearance'}
        if action=='validate_cloud':return self.validate_cloud(body)
        if action=='snapshot_evidence':
            return self.evidence(self.decode(body['data']),body['detections'])
        if action=='photo_evidence':
            image=cv2.imread(body['path'])
            if image is None:raise ValueError('复核照片无法读取')
            return self.evidence(image,body['detections'])
        if action=='image_for_cloud':
            image=cv2.imread(body['path'])
            if image is None:raise ValueError('待复核照片无法读取')
            h,w=image.shape[:2]
            if w>1024:image=cv2.resize(image,(1024,round(h*1024/w)))
            ok,jpeg=cv2.imencode('.jpg',image,[cv2.IMWRITE_JPEG_QUALITY,85])
            if not ok:raise ValueError('复核照片编码失败')
            return {'data':base64.b64encode(jpeg).decode()}
        if action in ('mark_scene','compare_scene'):
            if self.camera is None:raise ValueError('相机未开启')
            frame=self.latest(consume=True) if self.producer else self.acquire('frame')
            gray=cv2.resize(cv2.cvtColor(frame['image'],cv2.COLOR_BGR2GRAY),(320,180)).astype(np.float32)
            if action=='mark_scene':
                self.marked_scene=gray
                return {'contrast':float(gray.std())}
            if self.marked_scene is None:raise ValueError('尚无方向校验基准帧')
            (dx,dy),response=cv2.phaseCorrelate(self.marked_scene,gray)
            return {'dx':dx,'dy':dy,'response':response}
        if action=='start':
            self.start();return {'active':True}
        if action=='stop':
            self.close();return {'active':False}
        if action not in ('frame','capture','preview') or self.camera is None:
            raise ValueError('相机未开启，请在现场明确开启预览')
        frame=self.latest(consume=action=='frame') if self.producer and action!='capture' else self.acquire(action)
        if action=='frame' or (action=='preview' and body.get('include_jpeg',True)):
            frame['jpeg']=self.preview_jpeg(frame)
        elif action=='preview':frame.pop('jpeg',None)
        image=frame.pop('image')
        if action=='preview':return frame
        if body.get('goal'):raise ValueError('目标识别必须经过线上视觉网关')
        detections=[]
        if action=='frame':
            self.anchor={'sequence':frame['sequence'],'monotonic':frame['monotonic'],'gray':cv2.resize(cv2.cvtColor(image,cv2.COLOR_BGR2GRAY),(320,180))}
        result={**frame,'detections':detections,'width':image.shape[1],'height':image.shape[0],
                'sharpness':float(cv2.Laplacian(cv2.cvtColor(image,cv2.COLOR_BGR2GRAY),cv2.CV_64F).var())}
        if action=='capture':
            result.pop('jpeg',None)
            path=Path(body['path'])
            if path.exists() or not cv2.imwrite(str(path),image,[cv2.IMWRITE_JPEG_QUALITY,94]):
                raise ValueError('照片保存失败')
            with path.open('rb') as f:
                import os
                os.fsync(f.fileno())
            result['name']=path.name
        else:
            self.metrics.add('frame_requests')
        return result

    def evidence(self,image,rows):
        h,w=image.shape[:2];result=[]
        # Descriptor points come only from cloud-authorized regions. Fixed
        # full-frame scale keeps preview/photo descriptors comparable; this is
        # pixel correspondence, not a local detector or identity model.
        small=cv2.resize(image,(640,round(h*640/w)))
        gray=cv2.cvtColor(small,cv2.COLOR_BGR2GRAY);fh,fw=gray.shape
        orb=cv2.ORB_create(nfeatures=512,edgeThreshold=8,patchSize=15,fastThreshold=12)
        for d in rows:
            x,y,bw,bh=d['box']
            def histogram(box):
                a,b,c,e=box
                crop=image[max(0,int(b*h)):min(h,int((b+e)*h)),max(0,int(a*w)):min(w,int((a+c)*w))]
                if not crop.size:return []
                hist=cv2.calcHist([cv2.cvtColor(crop,cv2.COLOR_BGR2HSV)],[0,1],None,[12,8],[0,180,0,256])
                return cv2.normalize(hist,None).flatten().round(5).tolist()
            context=[max(0,x-bw*.3),max(0,y-bh*.3),min(1,x+bw*1.3)-max(0,x-bw*.3),min(1,y+bh*1.3)-max(0,y-bh*.3)]
            mask=np.zeros_like(gray)
            mask[max(0,int(y*fh)):min(fh,int((y+bh)*fh)),max(0,int(x*fw)):min(fw,int((x+bw)*fw))]=255
            keypoints,descriptors=orb.detectAndCompute(gray,mask)
            eligible=[i for i,kp in enumerate(keypoints) if x<=kp.pt[0]/fw<=x+bw and y<=kp.pt[1]/fh<=y+bh]
            # Strong corners can all cluster on a bottle cap. Reserve points
            # across the authorized region so weaker label corners can support
            # the existing spatial-spread gate; the wire budget stays at 64.
            buckets={}
            if descriptors is not None:
                for i in sorted(eligible,key=lambda i:keypoints[i].response,reverse=True):
                    px,py=keypoints[i].pt
                    cell=(min(3,int((px/fw-x)/bw*4)),min(7,int((py/fh-y)/bh*8)))
                    buckets.setdefault(cell,deque()).append(i)
            chosen=[]
            while buckets and len(chosen)<64:
                for cell in list(buckets):
                    chosen.append(buckets[cell].popleft())
                    if not buckets[cell]:del buckets[cell]
                    if len(chosen)==64:break
            features={'count':len(chosen),'points':[[round(keypoints[i].pt[0]/fw,6),round(keypoints[i].pt[1]/fh,6)] for i in chosen],
                      'descriptors':base64.b64encode(descriptors[chosen].tobytes()).decode() if chosen else ''}
            result.append({**d,'signature':histogram(d['box']),'context_signature':histogram(context),
                           'region_features':features,'evidence':{'adapter':'cloud_multimodal','identity':'not_identified'}})
        return {'detections':result}

    @staticmethod
    def match_regions(source,sample,rows,*,max_shift=.08,scales=(.95,1.,1.05)):
        """Correlate only cloud-authorized regions; this is not a detector/model.

        A unique textured match may move by at most 8% of each image axis.
        Blinks and affine exposure changes need not freeze the whole scene.
        """
        height,width=source.shape;matched=[]
        for d in rows:
            x,y,w,h=d['box'];a,b=int(x*width),int(y*height)
            c,e=min(width,max(a+1,int((x+w)*width))),min(height,max(b+1,int((y+h)*height)))
            template=source[b:e,a:c]
            if min(template.shape)<8 or template.std()<6:return None
            rx,ry=round(width*max_shift),round(height*max_shift)
            left,top=max(0,a-rx),max(0,b-ry)
            right,bottom=min(width,c+rx),min(height,e+ry)
            search=sample[top:bottom,left:right];peaks=[]
            for scale in scales:
                tw,th=round(template.shape[1]*scale),round(template.shape[0]*scale)
                if min(tw,th)<8 or tw>search.shape[1] or th>search.shape[0]:continue
                patch=cv2.resize(template,(tw,th))
                scores=cv2.matchTemplate(search,patch,cv2.TM_CCOEFF_NORMED)
                for _ in range(2):
                    _,score,_,(px,py)=cv2.minMaxLoc(scores)
                    peaks.append((score,left+px,top+py,scale,tw,th))
                    sx,sy=max(3,round(tw*.35)),max(3,round(th*.35))
                    scores[max(0,py-sy):py+sy+1,max(0,px-sx):px+sx+1]=-1
            if not peaks:return None
            best=max(peaks);score,px,py,scale,tw,th=best
            if score<.82:
                if score<.6:return None
                # A blink may change a small local patch substantially. The
                # remaining >=85% must still match very strongly; extensive
                # occlusion/replacement cannot pass this second check.
                expected=cv2.resize(template,(tw,th)).astype(np.float32)
                actual=sample[py:py+th,px:px+tw].astype(np.float32)
                residual=np.abs((actual-np.median(actual))-(expected-np.median(expected)))
                mask=residual<=np.quantile(residual,.85)
                if expected[mask].std()<6 or actual[mask].std()<6:return None
                if np.corrcoef(expected[mask],actual[mask])[0,1]<.92:return None
            cx,cy=px+tw/2,py+th/2
            alternatives=[q[0] for q in peaks if abs(q[1]+q[4]/2-cx)>max(3,tw*.35) or abs(q[2]+q[5]/2-cy)>max(3,th*.35)]
            if alternatives and score-max(alternatives)<.04:return None
            # Bound the tracked displacement, including edge/scale effects.
            dx,dy=(cx-(a+c)/2)/width,(cy-(b+e)/2)/height
            if abs(dx)>max_shift or abs(dy)>max_shift:return None
            bw,bh=w*scale,h*scale
            bx,by=x+w/2+dx-bw/2,y+h/2+dy-bh/2
            if bx<0 or by<0 or bx+bw>1 or by+bh>1:return None
            matched.append({**d,'box':[bx,by,bw,bh],'live_match_score':round(score,4)})
        return matched

    def validate_cloud(self,body):
        tolerance=body.get('centering_tolerance',.02)
        if type(tolerance) not in (int,float) or tolerance not in (.02,.03):raise ValueError('无效的居中阈值')
        anchor=self.anchor
        if not anchor or anchor['sequence']!=body['sequence']:raise ValueError('云端结果已被更新的观测替代')
        age=time.monotonic()-anchor['monotonic']
        if not 0<=age<=40:raise ObservationChanged('云端结果超过40秒有效期，已阻止运动')
        frame=self.latest(consume=False)
        current=frame.pop('image');source=anchor['gray'];height,width=source.shape
        gray=cv2.resize(cv2.cvtColor(current,cv2.COLOR_BGR2GRAY),(width,height))
        rows=body['detections']
        def unchanged(sample):
            if float(cv2.absdiff(sample,source).mean()/255)>.035:return False
            if source.std()>8:
                (dx,dy),quality=cv2.phaseCorrelate(source.astype(np.float32),sample.astype(np.float32))
                if quality<.1 or abs(dx)>width*.009375 or abs(dy)>height/90:return False
            for d in rows:
                x,y,w,h=d['box'];a,b=max(0,int(x*width)),max(0,int(y*height));c,e=min(width,max(a+1,int((x+w)*width))),min(height,max(b+1,int((y+h)*height)))
                if float(cv2.absdiff(sample[b:e,a:c],source[b:e,a:c]).mean()/255)>.035:return False
            return True
        def match(sample):
            if rows:
                tracked=self.match_regions(source,sample,rows)
                if tracked is not None:return tracked
                # Only a wholly unchanged, textureless scene may keep an old
                # box. Ambiguous textured matches never fall back to old boxes.
                if source.std()<6 and unchanged(sample):return [dict(d) for d in rows]
                return None
            return [] if unchanged(sample) else None
        live_rows=match(gray)
        if live_rows is None:raise ObservationChanged('等待云端期间画面或目标已变化；目标区域无法唯一复核，未使用旧框运动')
        def region_brightness(sample,ds):
            values=[]
            for d in ds:
                x,y,w,h=d['box'];crop=sample[int(y*height):max(int(y*height)+1,int((y+h)*height)),int(x*width):max(int(x*width)+1,int((x+w)*width))]
                values.append(float(crop.mean()))
            return values or [float(sample.mean())]
        brightness=region_brightness(gray,live_rows)
        with self.frame_condition:history=list(self.history)
        stable=[];previous=None
        for f in reversed(history):
            if f['sequence']>frame['sequence']:continue
            if previous and (previous['sequence']<=f['sequence'] or not 0<previous['monotonic']-f['monotonic']<=.2):break
            if f['sharpness']<40 or not 5<=f['brightness']<=250:break
            # Stability needs only a narrow displacement check around the
            # already validated current region. Do not repeat a full 8%/scale
            # search on every history frame and age the current sensor frame.
            sample_rows=(self.match_regions(gray,f['gray'],live_rows,max_shift=.012,scales=(1.,))
                         if rows and gray.std()>=6 else match(f['gray']))
            if sample_rows is None:break
            good=True
            for old,live in zip(sample_rows,live_rows):
                x,y,w,h=old['box'];a,b,c,e=live['box']
                if max(abs(x+w/2-a-c/2),abs(y+h/2-b-e/2))>=.01 or not centered(x+w/2-.5,y+h/2-.5,tolerance):good=False;break
            if not good:break
            if any(abs(a-b)/max(1,b)>=.1 for a,b in zip(region_brightness(f['gray'],sample_rows),brightness)):break
            if not rows and (f['motion']>.035 or not unchanged(f['gray'])):break
            stable.append(f);previous=f
        seconds=stable[0]['monotonic']-stable[-1]['monotonic'] if len(stable)>1 else 0.
        if time.monotonic()-frame['monotonic']>.5:raise ObservationChanged('目标区域校验后的传感器帧已过期，未使用旧框运动')
        frame['jpeg']=self.preview_jpeg({**frame,'image':current})
        return {**frame,**self.evidence(current,live_rows),'scene_motion':frame['motion'],
            'motion':0. if rows and len(stable)>=2 else frame['motion'],
            'live_validation':'target_region' if rows else 'unchanged_scene',
            'cloud_evaluated_sequence':anchor['sequence'],'cloud_evaluated_monotonic':anchor['monotonic'],'cloud_result_age':round(age,3),
            'cloud_stable_seconds':round(seconds,3),'cloud_stable_frames':len(stable)}

    def acquire(self,action):
        with self.capture_lock:
            request=self.camera.capture_request()
            try:
                metadata=request.get_metadata()
                timestamp=metadata.get('SensorTimestamp')
                if timestamp is None or timestamp==self.sensor_time:
                    raise ValueError('相机未返回新的传感器帧')
                sensor_age=(time.clock_gettime_ns(time.CLOCK_BOOTTIME)-timestamp)/1e9
                if not 0<=sensor_age<=.5:
                    raise ValueError('传感器帧已过期，不执行控制')
                self.sensor_time=timestamp
                self.sequence+=1
                sequence=self.sequence
                # Keep acquisition age when converting the sensor's BOOTTIME
                # clock to the controller's MONOTONIC clock. Delivery and model
                # inference must never make an older sensor frame look new.
                t=time.monotonic()-sensor_age
                if action=='capture':
                    image=request.make_array('main')
                else:
                    image=cv2.cvtColor(request.make_array('lores'),cv2.COLOR_YUV2BGR_I420)
            finally:
                request.release()
        gray=cv2.resize(cv2.cvtColor(image,cv2.COLOR_BGR2GRAY),(160,90))
        motion=1. if self.previous is None else float(cv2.absdiff(gray,self.previous).mean()/255)
        self.previous=gray
        self.metrics.add('frames')
        return {'image':image,'sequence':sequence,'monotonic':t,'captured_at':time.time()-(time.monotonic()-t),'sensor_timestamp':timestamp,'motion':motion,'brightness':float(gray.mean()),'sharpness':float(cv2.Laplacian(gray,cv2.CV_64F).var())}

    def produce(self):
        while not self.capture_stop.is_set():
            try:frame=self.acquire('frame')
            except Exception:
                self.capture_error='连续相机采集失败，请检查相机占用与连接'
                with self.frame_condition:self.frame_condition.notify_all()
                return
            with self.frame_condition:
                self.latest_frame=frame
                self.history.append({**{k:v for k,v in frame.items() if k not in ('image','jpeg')},'gray':cv2.resize(cv2.cvtColor(frame['image'],cv2.COLOR_BGR2GRAY),(320,180))})
                self.frame_condition.notify_all()

    def latest(self,consume=False):
        deadline=time.monotonic()+1
        with self.frame_condition:
            while self.latest_frame is None or (consume and self.latest_frame['sequence']<=self.delivered):
                if self.capture_error:raise ValueError(self.capture_error)
                remaining=deadline-time.monotonic()
                if remaining<=0:raise ValueError('相机未返回新鲜画面')
                self.frame_condition.wait(remaining)
            frame=self.latest_frame.copy()
            if time.monotonic()-frame['monotonic']>.5:raise ValueError('传感器帧已过期，不执行控制')
            if consume:self.delivered=frame['sequence']
            return frame


def main():
    worker=Worker()
    try:
        for line in sys.stdin:
            try:
                with contextlib.redirect_stdout(sys.stderr):
                    result=worker.call(json.loads(line))
                response={'ok':True,'result':result}
                metrics=worker.metrics.due_snapshot()
                if metrics is not None:response['metrics']=metrics
            except Exception as exc:
                response={'ok':False,'error':str(exc) if isinstance(exc,ValueError) else '相机或线上识别失败，请检查设备依赖、网关及相机占用'}
                if isinstance(exc,ObservationChanged):response['error_code']='observation_changed'
            print(json.dumps(response,ensure_ascii=False,allow_nan=False),flush=True)
    finally:
        worker.close()


if __name__=='__main__': main()
