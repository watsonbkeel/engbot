"""Local, explicit perception adapters. Scores are evidence, not probabilities.

Requires distro OpenCV in the camera worker. Never calls a cloud provider.
"""
from pathlib import Path
import os
import cv2
import numpy as np


def signature(image, box):
    h, w = image.shape[:2]
    x, y, bw, bh = box
    crop = image[max(0, int(y*h)):min(h, int((y+bh)*h)), max(0, int(x*w)):min(w, int((x+bw)*w))]
    if not crop.size:
        return []
    hist = cv2.calcHist([cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)], [0, 1], None, [12, 8], [0, 180, 0, 256])
    return cv2.normalize(hist, None).flatten().round(5).tolist()


class Perception:
    def __init__(self, models=None):
        self.models = Path(models or os.environ.get('VISION_MODEL_DIR', '/opt/english-class/models/vision'))
        self.net = self.cascade = self.face_net = self.recognizer = None
        self.face_features = {}

    def capabilities(self):
        return {'red_balloon': True, 'reference': True,
                'semantic_reference': (self.models/'mobilenetv2-embedding-int8.onnx').is_file() and __import__('importlib.util',fromlist=['find_spec']).find_spec('onnxruntime') is not None,
                'face_reference': (self.models/'face_recognition_sface_2021dec.onnx').is_file() and (self.models/'face_detection_yunet_2023mar.onnx').is_file() and callable(getattr(cv2,'FaceRecognizerSF_create',None)),
                'person': callable(getattr(cv2.dnn,'readNetFromCaffe',None)) and all((self.models/n).is_file() for n in ('deploy.prototxt','mobilenet_iter_73000.caffemodel')),
                'bottle': callable(getattr(cv2.dnn,'readNetFromCaffe',None)) and all((self.models/n).is_file() for n in ('deploy.prototxt', 'mobilenet_iter_73000.caffemodel')),
                'face': ((self.models/'face_detection_yunet_2023mar.onnx').is_file() and callable(getattr(cv2,'FaceDetectorYN_create',None))) or (self.models/'haarcascade_frontalface_default.xml').is_file()}

    def item(self, image, box, confidence, evidence):
        x,y,w,h=box
        context=[max(0,x-w*.3),max(0,y-h*.3),min(1,x+w*1.3)-max(0,x-w*.3),min(1,y+h*1.3)-max(0,y-h*.3)]
        return {'box': [float(v) for v in box], 'confidence': confidence,
                'signature': signature(image, box), 'context_signature':signature(image,context),'evidence': evidence}

    def detect(self, image, goal, reference=None):
        kind = goal['target_kind']
        if kind == 'reference':
            if reference is None:
                raise ValueError('参考图不可用')
            return self.face_reference(image,reference) if goal.get('match_mode')=='face' else self.semantic_reference(image,reference) if goal.get('match_mode')=='semantic' else self.reference(image, reference)
        h, w = image.shape[:2]
        found = []
        if kind == 'red_balloon':
            hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
            mask = cv2.inRange(hsv, (0, 100, 70), (12, 255, 255)) | cv2.inRange(hsv, (168, 100, 70), (180, 255, 255))
            mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
            for c in cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]:
                area, perimeter = cv2.contourArea(c), cv2.arcLength(c, True)
                if area < w*h*.002 or area > w*h*.65 or not perimeter:
                    continue
                circularity = 4*np.pi*area/perimeter**2
                x, y, bw, bh = cv2.boundingRect(c)
                fill = area/(bw*bh)
                if circularity < .77 or not .55 <= bw/bh <= 1.45 or fill > .88:
                    continue
                found.append(self.item(image, [x/w, y/h, bw/w, bh/h], 'high',
                                       {'adapter': 'red_shape', 'circularity': round(circularity, 3), 'limitation': '颜色与形状候选，需多帧及照片复核'}))
        elif kind == 'face':
            model=self.models/'face_detection_yunet_2023mar.onnx'
            if model.is_file():
                # Fixed small input bounds inference latency; coordinates are
                # normalized against this same resized image, including photos.
                size=(320,max(32,round(320*h/w)))
                if self.face_net is None:
                    self.face_net=cv2.FaceDetectorYN_create(str(model),'',size,.85,.3,5000)
                self.face_net.setInputSize(size)
                _,rows=self.face_net.detect(cv2.resize(image,size))
                for row in ([] if rows is None else rows):
                    x,y,bw,bh=map(float,row[:4]);score=float(row[-1])
                    x1,y1=max(0,x/size[0]),max(0,y/size[1])
                    x2,y2=min(1,(x+bw)/size[0]),min(1,(y+bh)/size[1])
                    if score>=.85 and x2>x1 and y2>y1:
                        found.append(self.item(image,[x1,y1,x2-x1,y2-y1],'high',{'adapter':'yunet_face_region','score':score,'identity':'not_identified'}))
                return sorted(found,key=lambda d:(d['box'][0],d['box'][1]))
            if self.cascade is None:
                self.cascade = cv2.CascadeClassifier(str(self.models/'haarcascade_frontalface_default.xml'))
            if self.cascade.empty():
                raise ValueError('人脸区域检测模型缺失')
            for x, y, bw, bh in self.cascade.detectMultiScale(cv2.cvtColor(image, cv2.COLOR_BGR2GRAY), 1.1, 5, minSize=(30, 30)):
                found.append(self.item(image, [x/w, y/h, bw/w, bh/h], 'high', {'adapter': 'haar_face_region', 'identity': 'not_identified'}))
        elif kind in ('bottle','person'):
            if self.net is None:
                self.net = cv2.dnn.readNetFromCaffe(str(self.models/'deploy.prototxt'), str(self.models/'mobilenet_iter_73000.caffemodel'))
            self.net.setInput(cv2.dnn.blobFromImage(image, .007843, (300, 300), 127.5))
            for row in self.net.forward().reshape(-1, 7):
                if int(row[1]) != (15 if kind=='person' else 5) or row[2] < (.5 if kind=='person' else .45):
                    continue
                x1, y1, x2, y2 = np.clip(row[3:7], 0, 1)
                if x2 <= x1 or y2 <= y1:
                    continue
                found.append(self.item(image, [x1, y1, x2-x1, y2-y1], 'high' if row[2] >= (.5 if kind=='person' else .7) and (kind!='person' or (x2-x1)*(y2-y1)>=.01) else 'medium',
                                       {'adapter': 'mobilenet_ssd_voc_'+kind, 'score': float(row[2]), 'limitation': '人体区域，不确认身份；框过小需现场靠近' if kind=='person' else '瓶类，不能确认内装水'}))
        else:
            raise ValueError('不支持的类别，请选择红气球、瓶类、人脸区域或有纹理的参考物品')
        return sorted(found, key=lambda d: (d['box'][0], d['box'][1]))

    def reference(self, image, reference):
        """ORB + RANSAC geometry, repeated for distinct spatial instances.

        Featureless objects explicitly return no match. No color fallback and
        no claim of physical identity, arbitrary viewpoint or face recognition.
        """
        orb = cv2.ORB_create(nfeatures=1800, edgeThreshold=12, fastThreshold=12)
        rk, rd = orb.detectAndCompute(cv2.cvtColor(reference, cv2.COLOR_BGR2GRAY), None)
        if rd is None or len(rk) < 12:
            return []
        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        mask = np.full(gray.shape, 255, np.uint8)
        result = []
        rh, rw = reference.shape[:2]
        h, w = gray.shape
        for _ in range(12):
            ik, desc = orb.detectAndCompute(gray, mask)
            if desc is None or len(desc) < 12:
                break
            pairs = cv2.BFMatcher(cv2.NORM_HAMMING).knnMatch(rd, desc, k=2)
            good = [p[0] for p in pairs if len(p) == 2 and p[0].distance < .72*p[1].distance]
            if len(good) < 10:
                break
            src = np.float32([rk[m.queryIdx].pt for m in good]).reshape(-1, 1, 2)
            dst = np.float32([ik[m.trainIdx].pt for m in good]).reshape(-1, 1, 2)
            matrix, inlier = cv2.findHomography(src, dst, cv2.RANSAC, 3)
            if matrix is None or inlier is None:
                break
            count, ratio = int(inlier.sum()), float(inlier.mean())
            corners = cv2.perspectiveTransform(np.float32([[0, 0], [rw, 0], [rw, rh], [0, rh]]).reshape(-1, 1, 2), matrix)
            polygon = np.int32(corners)
            area = abs(cv2.contourArea(corners))
            if count < 10 or ratio < .45 or not cv2.isContourConvex(polygon) or not w*h*.001 < area < w*h*.9:
                break
            x, y, bw, bh = cv2.boundingRect(polygon)
            if x < -w*.02 or y < -h*.02 or x+bw > w*1.02 or y+bh > h*1.02:
                break
            x1, y1, x2, y2 = max(0,x), max(0,y), min(w,x+bw), min(h,y+bh)
            result.append(self.item(image, [x1/w, y1/h, (x2-x1)/w, (y2-y1)/h],
                                    'high' if count >= 18 and ratio >= .65 else 'medium',
                                    {'adapter': 'orb_ransac', 'inliers': count, 'inlier_ratio': round(ratio,3), 'identity': 'appearance_only'}))
            cv2.fillConvexPoly(mask, polygon, 0)
        return result

    def face_rows(self,image):
        model=self.models/'face_detection_yunet_2023mar.onnx'
        if not model.is_file() or not callable(getattr(cv2,'FaceDetectorYN_create',None)):
            raise ValueError('人脸比对模型缺失，请安装YuNet和SFace')
        h,w=image.shape[:2];size=(320,max(32,round(320*h/w)))
        if self.face_net is None:self.face_net=cv2.FaceDetectorYN_create(str(model),'',size,.85,.3,5000)
        self.face_net.setInputSize(size)
        _,rows=self.face_net.detect(cv2.resize(image,size))
        result=[]
        for row in ([] if rows is None else rows):
            row=row.copy();row[:14:2]*=w/size[0];row[1:14:2]*=h/size[1]
            if row[-1]>=.85:result.append(row)
        return result

    def face_feature(self,image,row):
        model=self.models/'face_recognition_sface_2021dec.onnx'
        if not model.is_file() or not callable(getattr(cv2,'FaceRecognizerSF_create',None)):
            raise ValueError('人脸比对模型缺失，请安装YuNet和SFace')
        if self.recognizer is None:self.recognizer=cv2.FaceRecognizerSF_create(str(model),'')
        return self.recognizer.feature(self.recognizer.alignCrop(image,row)).flatten()

    def face_reference(self,image,reference):
        import hashlib
        if not self.capabilities()['face_reference']:
            raise ValueError('人脸比对模型缺失，请安装YuNet和SFace')
        key=hashlib.sha256(reference.tobytes()).digest()
        feature=self.face_features.get(key)
        if feature is None:
            rows=self.face_rows(reference)
            if len(rows)!=1:raise ValueError('头像必须包含一张清楚的人脸，请重新选图')
            feature=self.face_feature(reference,rows[0])
            if len(self.face_features)>=8:self.face_features.clear()
            self.face_features[key]=feature
        h,w=image.shape[:2];found=[]
        for row in self.face_rows(image):
            vector=self.face_feature(image,row)
            score=float(np.dot(vector,feature)/max(1e-9,np.linalg.norm(vector)*np.linalg.norm(feature)))
            if score<.5:continue
            x,y,bw,bh=map(float,row[:4]);x1,y1=max(0,x/w),max(0,y/h);x2,y2=min(1,(x+bw)/w),min(1,(y+bh)/h)
            if min(bw,bh)<24 or x2<=x1 or y2<=y1:continue
            found.append(self.item(image,[x1,y1,x2-x1,y2-y1],'high',
                {'adapter':'sface_reference','similarity':round(score,4),'threshold':.5,'identity':'reference_face_candidate','limitation':'参考人脸相似度，不是身份凭证；遮挡、侧脸与低清晰度可能失败'}))
        found.sort(key=lambda d:d['evidence']['similarity'],reverse=True)
        if len(found)>1 and found[0]['evidence']['similarity']-found[1]['evidence']['similarity']<.08:
            for d in found:d['confidence']='medium';d['evidence']['ambiguous']=True
        return found

    def auto_subject(self,image,mode='appearance'):
        h,w=image.shape[:2]
        if mode=='face':
            rows=self.face_rows(image)
            if len(rows)!=1:raise ValueError('头像必须包含一张清楚的人脸，请重新选图')
            x,y,bw,bh=map(float,rows[0][:4]);pad=.45
            x1,y1=max(0,(x-bw*pad)/w),max(0,(y-bh*pad)/h)
            x2,y2=min(1,(x+bw*(1+pad))/w),min(1,(y+bh*(1+pad))/h)
            return [x1,y1,x2-x1,y2-y1]
        # Spectral residual saliency: a genuine local proposal, not an object
        # identity claim. Low contrast/no dominant region returns the full image.
        gray=cv2.resize(cv2.cvtColor(image,cv2.COLOR_BGR2GRAY),(128,128)).astype(np.float32)
        spectrum=np.fft.fft2(gray);amplitude=np.log(np.abs(spectrum)+1e-8)
        residual=amplitude-cv2.blur(amplitude,(3,3))
        saliency=np.abs(np.fft.ifft2(np.exp(residual+1j*np.angle(spectrum))))**2
        saliency=cv2.GaussianBlur(saliency.astype(np.float32),(9,9),2.5)
        if float(saliency.max()-saliency.min())<1e-8:return [0,0,1,1]
        saliency=cv2.normalize(saliency,None,0,255,cv2.NORM_MINMAX).astype(np.uint8)
        mask=cv2.threshold(saliency,0,255,cv2.THRESH_BINARY+cv2.THRESH_OTSU)[1]
        mask=cv2.morphologyEx(mask,cv2.MORPH_CLOSE,np.ones((9,9),np.uint8))
        contours=cv2.findContours(mask,cv2.RETR_EXTERNAL,cv2.CHAIN_APPROX_SIMPLE)[0]
        if not contours:return [0,0,1,1]
        x,y,bw,bh=cv2.boundingRect(max(contours,key=cv2.contourArea))
        if bw*bh<128*128*.08:return [0,0,1,1]
        x1,y1=max(0,x-5)/128,max(0,y-5)/128;x2,y2=min(128,x+bw+5)/128,min(128,y+bh+5)/128
        return [x1,y1,x2-x1,y2-y1]

    def semantic_reference(self,image,reference):
        from .vision_embedding import SemanticMatcher
        if not hasattr(self,'semantic'):self.semantic=SemanticMatcher(self.models)
        return self.semantic.match(image,reference,self.item)
