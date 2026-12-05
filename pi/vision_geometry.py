"""Conservative geometry, freshness and task-local association."""
import math

FACE_POSITION_TOLERANCE=.03

def centering_tolerance(goal):
    return FACE_POSITION_TOLERANCE if goal and goal.get("framing_version")==2 and goal.get("target_kind")=="face" and goal.get("quantity")=="single" else .02

def centered(ex,ey,tolerance):
    # Normalized box arithmetic may put an exact boundary a few ulps above it.
    return max(abs(ex),abs(ey))<=tolerance+1e-9


class StableGate:
    def __init__(self, duration=2., tolerance=.03, max_gap=.6, max_age=.5, max_motion=.035):
        self.duration, self.tolerance, self.max_gap, self.max_age, self.max_motion = duration,tolerance,max_gap,max_age,max_motion
        self.reset()

    def reset(self):
        self.since = self.previous = self.identity = None
        self.sequence = -1

    def update(self, frame, now):
        t, seq = frame['monotonic'], frame['sequence']
        valid = (frame.get('visible') and seq > self.sequence and 0 <= now-t <= self.max_age
                 and centered(frame['error_x'],frame['error_y'],self.tolerance)
                 and frame['motion'] <= self.max_motion)
        continuous = (self.previous is not None and 0 < t-self.previous <= self.max_gap
                      and frame['identity'] == self.identity)
        if not valid:
            high_sequence=self.sequence
            self.reset()
            self.sequence = max(seq,high_sequence)
            return {'ready':False,'seconds':0.}
        if not continuous:
            self.since = t
        self.previous, self.identity, self.sequence = t,frame['identity'],seq
        elapsed = t-self.since
        return {'ready':elapsed >= self.duration,'seconds':round(min(elapsed,self.duration),3)}


def scan_positions(c):
    def axis(low, high, step):
        if not low <= high or step <= 0:
            raise ValueError('扫描范围无效')
        n = max(1,math.ceil((high-low)/step))
        return [round(low+(high-low)*i/n,3) for i in range(n+1)] if low != high else [low]
    bounded=c.get('mode')=='bounded'
    xs = axis(c['x_min'],c['x_max'], 10 if bounded else c['fov_x']*(1-c.get('overlap',.4)))
    ys = axis(c['y_min'],c['y_max'], 10 if bounded else c['fov_y']*(1-c.get('overlap',.4)))
    positions=[(x,y) for i,y in enumerate(ys) for x in (xs if i%2 == 0 else xs[::-1])]
    if bounded:
        # Include initial travel: no blind jump from the current pose to the
        # raster corner. Every waypoint is observed before the next move.
        start=(c['x'],c['y'])
        path=[start]
        for target in positions:
            target=tuple(round(v) for v in target)
            for index in (0,1):
                while path[-1][index]!=target[index]:
                    point=list(path[-1]);delta=target[index]-point[index]
                    point[index]+=max(-10,min(10,delta));path.append(tuple(point))
        positions=path
    return positions


class BoundedAlign:
    """Image feedback with per-axis reduction after approach or overshoot."""
    def __init__(self):
        self.previous={}
        self.caps={'x':5,'y':5}

    def update(self,ex,ey,x,y,c):
        result={}
        for axis,error,position in [('x',ex,x),('y',ey,y)]:
            cap=5 if abs(error)>.18 else 2 if abs(error)>.06 else 1
            previous=self.previous.get(axis)
            if previous is not None and error*previous<0:
                cap=min(cap,1 if self.caps[axis]<=2 else 2)
            # Once close, do not accelerate again when the error fluctuates.
            self.caps[axis]=min(self.caps[axis],cap)
            self.previous[axis]=error
            delta=(1 if error>0 else -1)*c[axis+'_sign']*min(self.caps[axis],c['max_step']) if abs(error)>.03 else 0
            result['d'+axis]=max(c[axis+'_min']-position,min(c[axis+'_max']-position,delta))
        result['phase']=('stabilizing' if abs(ex)<=.03 and abs(ey)<=.03 else
                         'coarse_align' if max(abs(result['dx']),abs(result['dy']))>2 else 'fine_align')
        return result


def similarity(a,b):
    if not a or len(a) != len(b):
        return 0.
    den=math.sqrt(sum(v*v for v in a)*sum(v*v for v in b))
    return sum(x*y for x,y in zip(a,b))/den if den else 0.


class TargetMap:
    def __init__(self, calibration):
        self.c = calibration
        self.targets = []

    def bearing(self, d,x,y):
        bx,by,bw,bh=d['box']
        # Direction of actuator response is measured on site, not assumed.
        return (x+(bx+bw/2-.5)*self.c['fov_x']*self.c.get('x_sign',1),
                y+(by+bh/2-.5)*self.c['fov_y']*self.c.get('y_sign',-1))

    def add(self,detections,x,y, *, observation=None):
        used=set()
        for d in detections:
            bearing=self.bearing(d,x,y)
            candidates=[]
            for i,t in enumerate(self.targets):
                distance=math.hypot(bearing[0]-t['bearing'][0],bearing[1]-t['bearing'][1])
                # Appearance alone never merges adjacent, similar instances.
                context_ok=not d.get('context_signature') or similarity(d['context_signature'],t.get('context_signature'))>=.8
                if i not in used and distance < 3 and similarity(d.get('signature'),t.get('signature')) >= .85 and context_ok:
                    candidates.append((distance,i))
            ambiguous=len(candidates)>1
            if len(candidates)==1:
                _,i=candidates[0];t=self.targets[i]; used.add(i)
                t['views']+=1
                t['observations'].append(observation)
            else:
                t={**d,'bearing':list(bearing),'pose':[x,y], 'views':1,'association_evidence':'bearing+appearance+local_background+same_frame_exclusion',
                   'observations':[observation], 'ambiguous':ambiguous}
                used.add(len(self.targets)); self.targets.append(t)
            t['status']='pending_confirmation' if t.get('ambiguous') or ambiguous or d['confidence']!='high' else 'confirmed'
        return self.targets

    def freeze(self):
        return [{**t,'target_id':f'T{i+1:03d}'} for i,t in enumerate(self.targets)]


class VisualStableGate:
    """Three independent frames with settling, focus and exposure evidence."""
    def __init__(self, tolerance=.02, settling=.2):
        self.tolerance=tolerance;self.settling=settling;self.reset()

    def reset(self):
        self.frames=[]
        self.sequence=-1

    def update(self, frame, now):
        seq,t=frame['sequence'],frame['monotonic']
        valid=(frame.get('visible') and seq>self.sequence and 0<=now-t<=.5
               and centered(frame['error_x'],frame['error_y'],self.tolerance)
               and frame.get('motion',1)<=.035 and frame.get('sharpness',0)>=40
               and 5<=frame.get('brightness',0)<=250)
        old_sequence=self.sequence
        self.sequence=max(old_sequence,seq)
        if not valid:
            self.frames=[]
            return {'ready':False,'seconds':0.,'frames':0}
        if self.frames:
            old=self.frames[-1]
            continuous=(frame['identity']==old['identity'] and 0<t-old['monotonic']<=.6
                and max(abs(frame['error_x']-old['error_x']),abs(frame['error_y']-old['error_y']))<.01
                and abs(frame['brightness']-old['brightness'])/max(1,old['brightness'])<.1)
            if not continuous:self.frames=[]
        self.frames.append(frame)
        self.frames=self.frames[-3:]
        elapsed=t-self.frames[0]['monotonic']
        return {'ready':len(self.frames)==3 and elapsed>=self.settling-1e-6,'seconds':round(elapsed,3),'frames':len(self.frames)}


class CloudStableGate:
    """Cloud boxes plus two continuous seconds of fresh sensor image evidence.

    Network wait itself is never counted as stability. Worker history is sampled
    independently at 15 Hz, with image-change, sharpness and exposure checks.
    """
    def __init__(self,tolerance=.02):
        self.tolerance=tolerance;self.reset()

    def reset(self):self.sequence=-1

    def update(self,frame,now):
        seq=frame['sequence'];seconds=frame.get('cloud_stable_seconds',0);count=frame.get('cloud_stable_frames',0)
        valid=(seq>self.sequence and frame.get('visible') and 0<=now-frame['monotonic']<=.5
               and centered(frame['error_x'],frame['error_y'],self.tolerance)
               and frame.get('motion',1)<=.035 and frame.get('sharpness',0)>=40
               and 5<=frame.get('brightness',0)<=250)
        self.sequence=max(self.sequence,seq)
        return {'ready':bool(valid and seconds>=2 and count>=20),'seconds':seconds if valid else 0.,'frames':count if valid else 0}


class VisualServo:
    """Feedback-only gain; the absolute safety envelope remains mandatory."""
    def __init__(self,tolerance=.02):
        self.tolerance=tolerance;self.best=float('inf');self.stalled=0;self.previous={}

    def update(self,ex,ey,x,y,c):
        error=max(abs(ex),abs(ey))
        self.stalled=self.stalled+1 if error>=self.best-.003 else 0
        self.best=min(self.best,error)
        accepted=self.stalled>=3 and error<=.10
        result={'best_effort':accepted,'accepted_error':error if accepted else None}
        for axis,e,position in [('x',ex,x),('y',ey,y)]:
            magnitude=5 if abs(e)>.18 else 2 if abs(e)>=.05 else 1
            if self.previous.get(axis,0)*e<0:magnitude=1
            self.previous[axis]=e
            delta=0 if centered(e,0,self.tolerance) or accepted else (1 if e>0 else -1)*c[axis+'_sign']*min(magnitude,c['max_step'])
            result['d'+axis]=max(c[axis+'_min']-position,min(c[axis+'_max']-position,delta))
        result['phase']='stabilizing' if centered(ex,ey,self.tolerance) or accepted else 'coarse_align' if max(abs(result['dx']),abs(result['dy']))>2 else 'fine_align'
        return result


def visual_scan_positions(c):
    """Current horizontal band first, then serpentine; observe every <=10°."""
    rows=list(range(c['y_min'],c['y_max']+1,10))
    rows=sorted(set(rows+[c['y_max'],c['y']]),key=lambda y:(abs(y-c['y']),-y))
    xs=list(range(c['x_min'],c['x_max']+1,10))
    xs=sorted(set(xs+[c['x_max']]))
    waypoints=[(c['x'],c['y'])]
    for i,y in enumerate(rows):
        for x in (xs if i%2==0 else xs[::-1]):
            for axis,desired in [(1,y),(0,x)]:
                while waypoints[-1][axis]!=desired:
                    point=list(waypoints[-1]);delta=desired-point[axis]
                    point[axis]+=max(-10,min(10,delta));waypoints.append(tuple(point))
    return waypoints


def six_face_plan(c,home):
    """Six requested poses relative to saved home, clipped to confirmed limits."""
    if not home or any(type(home.get(k)) is not int for k in ('x','y')):
        raise ValueError('六点搜索需要已保存的默认中位')
    if not c['x_min']<=home['x']<=c['x_max'] or not c['y_min']<=home['y']<=c['y_max']:
        raise ValueError('默认中位不在现场确认范围内，请重新核对范围')
    requested=[[home['x']+offset,home['y']+10] for offset in (-60,-40,-20,0,20,40)]
    positions=[[max(c['x_min'],min(c['x_max'],x)),max(c['y_min'],min(c['y_max'],y))] for x,y in requested]
    if len({tuple(p) for p in positions})!=6:raise ValueError('当前安全范围不足以提供6个独立采样位置，请现场调整范围')
    return {'strategy':'six_point_face','home':dict(home),'requested':requested,'positions':positions,
            'limited':positions!=requested,'samples':6,'search_step_limit':20,'coverage_percent':None}


class PredictiveServo(VisualServo):
    """Estimate from actual pixel response; never invent an unmeasured FOV."""
    def __init__(self,tolerance=.02):
        super().__init__(tolerance);self.samples={};self.gains={}

    def update(self,ex,ey,x,y,c):
        result=super().update(ex,ey,x,y,c)
        result.update(estimate_source={},response_rejected=[])
        for axis,e,position in [('x',ex,x),('y',ey,y)]:
            old=self.samples.get(axis);self.samples[axis]=(e,position)
            if old and position!=old[1] and abs(old[0]-e)>=.005:
                gain=(old[0]-e)/(position-old[1])
                if gain*c[axis+'_sign']<0:result['response_rejected'].append(axis)
                elif .002<=abs(gain)<=.2:
                    self.gains[axis]=gain if axis not in self.gains else .65*self.gains[axis]+.35*gain
            gain=self.gains.get(axis)
            source='observed_step_response' if gain else 'measured_fov' if c.get('fov_'+axis) else 'coarse_probe'
            if gain is None and c.get('fov_'+axis):gain=c[axis+'_sign']/c['fov_'+axis]
            magnitude=(min(20,max(1,round(abs(e/gain)*.85))) if gain else (20 if abs(e)>.25 else 10)) if abs(e)>.12 else 2 if abs(e)>=.05 else 1
            if old and old[0]*e<0:magnitude=1
            delta=0 if centered(e,0,self.tolerance) or result['best_effort'] else (1 if e>0 else -1)*c[axis+'_sign']*magnitude
            result['d'+axis]=max(c[axis+'_min']-position,min(c[axis+'_max']-position,delta))
            result['estimate_source'][axis]=source
        result['phase']='stabilizing' if centered(ex,ey,self.tolerance) or result['best_effort'] else 'estimated_align' if max(abs(result['dx']),abs(result['dy']))>2 else 'fine_align'
        return result


def snapshot_destination(target,c):
    """One open-loop destination from the selected snapshot, not calibration."""
    x,y,w,h=target['box'];ex,ey=x+w/2-.5,y+h/2-.5
    # Keep nominal projection explicit. A bounded setup has no measured FOV;
    # these estimates are never persisted as optical calibration or gain.
    measured=bool(c.get('measured') and c.get('fov_x') and c.get('fov_y'))
    fx,fy=(c['fov_x'],c['fov_y']) if measured else (60.,40.)
    origin=list(target.get('snapshot_pose',target['pose']))
    delta=[0 if centered(e,0,FACE_POSITION_TOLERANCE) else round(e*fov*c[axis+'_sign'])
           for axis,e,fov in [('x',ex,fx),('y',ey,fy)]]
    destination=[origin[i]+delta[i] for i in range(2)]
    if not c['x_min']<=destination[0]<=c['x_max'] or not c['y_min']<=destination[1]<=c['y_max']:
        raise ValueError('照片估算位置超出已确认安全范围，未调整或提示成功')
    return {'source_pose':origin,'source_box':list(target['box']),'offset':delta,'destination':destination,
            'method':'measured_fov_projection' if measured else 'nominal_fov_estimate',
            'fov_measured':measured,'projection_degrees':[fx,fy],'live_verified':False}
