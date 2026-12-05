"""Optional real DINOv2 int8 appearance retrieval, entirely on the device.

Region proposals are bounded contours and multiscale windows, not an open
vocabulary detector. Similarity is not identity or a calibrated probability.
"""
import hashlib
from pathlib import Path
import cv2
import numpy as np


class SemanticMatcher:
    def __init__(self,models):
        fast=Path(models)/'mobilenetv2-embedding-int8.onnx'
        self.fast=fast.is_file()
        self.path=fast if self.fast else Path(models)/'dinov2-small-int8.onnx'
        if not self.path.is_file():raise ValueError('语义外观模型缺失，请选纹理匹配或安装DINOv2')
        try:
            import onnxruntime as ort
            options=ort.SessionOptions();options.intra_op_num_threads=2;options.inter_op_num_threads=1
            self.session=ort.InferenceSession(str(self.path),options,providers=['CPUExecutionProvider'])
        except Exception as exc:
            raise ValueError('语义外观模型无法加载，请检查ONNX Runtime和模型') from exc
        self.cache={}

    def feature(self,image):
        # Fixed 224x224 bounds device inference cost. ImageNet normalization.
        rgb=cv2.cvtColor(cv2.resize(image,(224,224)),cv2.COLOR_BGR2RGB).astype(np.float32)/255
        tensor=((rgb-np.array([.485,.456,.406],np.float32))/np.array([.229,.224,.225],np.float32)).transpose(2,0,1)[None]
        outputs=self.session.run(None,{self.session.get_inputs()[0].name:tensor})[0]
        values=(outputs[0].flatten() if self.fast else outputs[0,0]).astype(np.float32)
        return values/max(1e-9,float(np.linalg.norm(values)))

    def proposals(self,image):
        h,w=image.shape[:2];gray=cv2.cvtColor(image,cv2.COLOR_BGR2GRAY)
        edges=cv2.Canny(gray,60,160);edges=cv2.dilate(edges,np.ones((5,5),np.uint8))
        boxes=[]
        for contour in cv2.findContours(edges,cv2.RETR_EXTERNAL,cv2.CHAIN_APPROX_SIMPLE)[0]:
            x,y,bw,bh=cv2.boundingRect(contour)
            if .015<=bw*bh/(w*h)<=.75 and min(bw,bh)>=25:boxes.append((x,y,bw,bh))
        boxes.sort(key=lambda b:b[2]*b[3],reverse=True)
        boxes=boxes[:4]
        for scale in (.35,.65):
            bw,bh=round(w*scale),round(h*scale)
            for cx,cy in ((.25,.5),(.5,.5),(.75,.5)):
                boxes.append((max(0,min(w-bw,round(w*cx-bw/2))),max(0,min(h-bh,round(h*cy-bh/2))),bw,bh))
        return list(dict.fromkeys(boxes))[:8]

    def match(self,image,reference,item):
        key=hashlib.sha256(reference.tobytes()).digest()
        if key not in self.cache:
            if len(self.cache)>=8:self.cache.clear()
            self.cache[key]=self.feature(reference)
        reference_vector=self.cache[key]
        h,w=image.shape[:2];candidates=[]
        for x,y,bw,bh in self.proposals(image):
            score=float(np.dot(reference_vector,self.feature(image[y:y+bh,x:x+bw])))
            if score>=.65:candidates.append((score,[x/w,y/h,bw/w,bh/h]))
        candidates.sort(reverse=True,key=lambda c:c[0]);found=[]
        def overlap(a,b):
            ix=max(0,min(a[0]+a[2],b[0]+b[2])-max(a[0],b[0]));iy=max(0,min(a[1]+a[3],b[1]+b[3])-max(a[1],b[1]))
            intersection=ix*iy
            return intersection/max(1e-9,a[2]*a[3]+b[2]*b[3]-intersection)
        for score,box in candidates:
            if any(overlap(box,b)>.3 for _,b in found):continue
            found.append((score,box))
            if len(found)>=4:break
        ambiguous=len(found)>1 and found[0][0]-found[1][0]<.08
        return [item(image,box,'medium' if ambiguous else 'high',
            {'adapter':('mobilenetv2_int8_region_proposals' if self.fast else 'dinov2_int8_region_proposals'),'similarity':round(score,4),'threshold':.65,'ambiguous':ambiguous,
             'identity':'appearance_only','limitation':'轮廓和滑窗候选；不是开放词汇检测，相似外观不确认同一实体；阈值待现场验收'}) for score,box in found]
