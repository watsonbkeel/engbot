"""Offline Pi performance check using synthetic pixels; no camera/model/UART calls."""
import argparse,importlib.util,json,pathlib,sys,time
p=argparse.ArgumentParser();p.add_argument('--root',default=str(pathlib.Path(__file__).resolve().parents[1]));p.add_argument('--worker');args=p.parse_args();sys.path.insert(0,args.root)
import cv2
import numpy as np
if args.worker:
 spec=importlib.util.spec_from_file_location('staged_region_worker',args.worker);module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module);Worker=module.Worker
else:
 from pi.vision_worker import Worker
worker=Worker();rng=np.random.default_rng(23);source=cv2.GaussianBlur(rng.integers(20,235,(180,320),dtype=np.uint8),(3,3),0)
current=source.copy();current[:,:100]=255;current[67:72,135:180]=15
now=time.monotonic();worker.anchor={'sequence':1,'monotonic':now-4,'gray':source}
for i in range(34):
 frame={'sequence':i+2,'monotonic':now-2.2+i/15,'motion':.2,'sharpness':100,'brightness':float(current.mean())}
 worker.history.append({**frame,'gray':current})
worker.latest_frame={**frame,'image':cv2.cvtColor(current,cv2.COLOR_GRAY2BGR),'captured_at':time.time(),'jpeg':'synthetic-test-only'}
started=time.monotonic();result=worker.validate_cloud({'sequence':1,'detections':[{'box':[.38,.28,.24,.44],'confidence':'high'}]});elapsed=time.monotonic()-started
assert result['cloud_stable_seconds']>=2 and worker.camera is None
print(json.dumps({'synthetic_only':True,'elapsed_seconds':round(elapsed,4),'stable_seconds':result['cloud_stable_seconds'],'stable_frames':result['cloud_stable_frames'],'camera_or_lamp_or_provider_calls':False}))
