"""Versioned, bounded paired scanning. No provider substitutes or hidden depth.

Only metadata is checkpointed in SQLite. Source images use the existing encrypted
observation vault. Hardware remains serialized by the device coordinator.
"""
from __future__ import annotations

import base64
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
import math
import time
import uuid

from .visibot import TaskError
from .vision_geometry import centered, similarity, snapshot_destination
from .vision_region import region_correspondence

MODE = 'paired_scan_as_you_go'
MAX_EVIDENCE_AGE = 120
FINAL_VERIFY_SECONDS = 45.
FINAL_PHOTO_ATTEMPTS = 3
FINAL_REASONS = {
    'not_detected':'最终照片未识别到目标，未亮灯',
    'association':'无法确认与扫描目标为同一物体，未亮灯',
    'ambiguous':'多个候选无法唯一确认目标，未亮灯',
    'quality':'最终照片清晰度或亮度不合格，未亮灯',
    'off_center':'目标未通过横纵3%居中校验，未亮灯',
    'service':'目标复核服务不可用，未亮灯',
    'timeout':'目标复核超时，未亮灯',
}


def fresh(sample):
    return 0 <= time.time() - sample['captured_at'] <= MAX_EVIDENCE_AGE


def center(box):
    return box[0] + box[2]/2, box[1] + box[3]/2


def snapshot_projection(target, calibration):
    """Project a legal source box without authorizing its requested motion.

    Edge crops can project beyond the confirmed range. Keep that requested
    estimate for diagnostics; only bounded_destination() may supply a move.
    The shared geometry helper's legacy reject-outside-range contract remains.
    """
    box = target['box']
    if (len(box) != 4 or any(type(v) not in (int, float) or not math.isfinite(v) for v in box)
            or min(box) < 0 or box[2] <= 0 or box[3] <= 0
            or box[0]+box[2] > 1.000001 or box[1]+box[3] > 1.000001):
        raise ValueError('目标框不是有效的归一化图像区域')
    projection_bounds = {**calibration, 'x_min':-math.inf, 'x_max':math.inf,
                          'y_min':-math.inf, 'y_max':math.inf}
    return snapshot_destination(target, projection_bounds)


def bounded_destination(requested, calibration):
    """Clamp only the estimate; never enlarge or persist calibration bounds."""
    return [max(calibration[axis+'_min'], min(calibration[axis+'_max'], round(requested[i])))
            for i, axis in enumerate(('x', 'y'))]


def associated(a, b, calibration):
    """Task-local region association, requiring geometry AND local appearance.

    Unmeasured optics permit only a conservative directional corridor. Nothing
    here estimates depth or establishes a person's identity.
    """
    if not fresh(a) or not fresh(b) or a.get('sequence') == b.get('sequence'):
        return False
    if a.get('confidence') != 'high' or b.get('confidence') != 'high':
        return False
    pixels=region_correspondence(a.get('region_features'),b.get('region_features'),a['box'],b['box'])
    if (pixels['matched'] and photo_geometry(a,b,calibration)
            and (calibration.get('measured') or max(abs(a['pose'][i]-b['pose'][i]) for i in (0,1))<=20)):
        return True
    if (similarity(a.get('signature'), b.get('signature')) < .95
            or similarity(a.get('context_signature'), b.get('context_signature')) < .9):
        return False
    ac, bc = center(a['box']), center(b['box'])
    area = b['box'][2]*b['box'][3] / max(1e-9, a['box'][2]*a['box'][3])
    if not .7 <= area <= 1.45:
        return False
    if calibration.get('measured'):
        bearings=[]
        for d, c in ((a, ac), (b, bc)):
            bearings.append([d['pose'][i] + (c[i]-.5)*calibration['fov_'+axis]*calibration[axis+'_sign']
                             for i, axis in enumerate(('x', 'y'))])
        return math.dist(*bearings) < 3
    for i, axis in enumerate(('x', 'y')):
        delta = b['pose'][i]-a['pose'][i]
        shift = bc[i]-ac[i]
        if abs(delta) > 20:
            return False
        if delta:
            if not -.45 <= shift*calibration[axis+'_sign']*(1 if delta > 0 else -1) <= .015:
                return False
        elif abs(shift) > .04:
            return False
    return True


def photo_geometry(source, current, calibration):
    """A photograph follows a controlled turn; its background can change.

    This corroborates a cloud-detected region, never a person identity. Both
    original views must predict it. Unmeasured optics retain an explicit,
    bounded projection allowance rather than pretending nominal FOV is exact.
    """
    if (not fresh(source) or not fresh(current) or source['sequence']==current['sequence']
            or source.get('confidence')!='high' or current.get('confidence')!='high'):
        return False
    old, new = center(source['box']), center(current['box'])
    errors=[]
    for i, axis in enumerate(('x','y')):
        turn=current['pose'][i]-source['pose'][i]
        if abs(turn)>40:return False
        fov=calibration.get('fov_'+axis) if calibration.get('measured') else (60 if i==0 else 40)
        predicted=old[i]-turn/(fov*calibration[axis+'_sign'])
        # A frame-edge crop changes the visible bounding-box center and area
        # even when the same region is exposed fully after centering.
        clipped=any(box[i]<=.005 or box[i]+box[i+2]>=.995 for box in (source['box'],current['box']))
        crop_allowance=min(.08,abs(source['box'][i+2]-current['box'][i+2])/2) if clipped else 0
        ratio=current['box'][i+2]/max(1e-9,source['box'][i+2])
        if not clipped and not .65<=ratio<=1.6:return False
        if clipped and not .3<=ratio<=1/.3:return False
        error=abs(new[i]-predicted)
        if calibration.get('measured'):
            errors.append(max(0,error-crop_allowance)*fov)
        elif error>min(.12,.04+.6*abs(turn/fov))+crop_allowance:
            return False
    return math.hypot(*errors)<3 if errors else True


def photo_matches(evidence, rows, calibration):
    matches=[]
    for row in rows:
        if not all(photo_geometry(source,row,calibration) for source in evidence):continue
        scores=[similarity(source.get('signature'),row.get('signature')) for source in evidence]
        # Require actual target appearance from the paired evidence. Background
        # is diagnostic after pan, since parallax is expected at the new pose.
        pixels=any(region_correspondence(source.get('region_features'),row.get('region_features'),source['box'],row['box'])['matched'] for source in evidence)
        if pixels or (max(scores,default=0)>=.85 and min(scores,default=0)>=.65):matches.append(row)
    return matches


class PairedScan:
    def __init__(self, runtime, task, reference):
        self.r = runtime
        self.owner = runtime.owner
        self.ident = task['task_id']
        self.generation = task['generation']
        self.goal = task['goal']
        self.reference = reference
        self.reference_data = runtime.perception.reference_data(reference, runtime.vault) if reference else None
        self.targets = task['targets']
        self.state = task.get('paired_scan')
        if self.state is None:
            positions = runtime.paired_positions()
            self.state = dict(version=1, round_generation=task.get('round_generation') or self.generation,
                              generation=self.generation, positions=positions, total=len(positions),
                              return_pose=[runtime.vision.x, runtime.vision.y], returned_origin=False,
                              cursor=0, checked=0, group_index=1, stage='paired_sampling',
                              samples=[], observations=[], group_targets=None, recognition_failures=[],
                              last_sequence=-1)
        self.state['generation'] = self.generation
        self.save()

    def check(self):
        self.r.check(self.ident, self.generation)
        if self.r.vision.last_error:
            raise TaskError('运动状态未确认，停止后请现场检查')

    def save(self):
        self.owner.save_paired_progress(self.ident, self.state, self.generation)

    def stage(self, phase):
        self.check()
        self.state['stage'] = phase
        self.save()
        self.r.observation = dict(task_id=self.ident, generation=self.generation, phase=phase,
                                  scan_index=self.state['checked'], scan_total=self.state['total'],
                                  group_index=self.state['group_index'], captured_at=time.time())

    def move(self, pose, *, correction=False, deadline=None):
        self.check()
        # Reuse the existing bounded 20-degree transit used by the previous
        # six-point scan. Fine corrections retain the calibrated <=10 limit.
        self.r.move_to(self.ident, self.generation, *pose,
                       step_limit=10 if correction else 20, face_search=not correction,deadline=deadline)
        self._move_finished=time.monotonic()

    def sample(self, pose, point_index=None, purpose='scan'):
        self.move(pose)
        # A consumed camera frame must be fresh after the final move. Actual
        # settling also requires the sensor's focus/exposure evidence below.
        self.r.closed.wait(.3)
        self.check()
        frame = self.r.observe()
        self.check()
        if (frame['sequence'] <= self.state['last_sequence'] or frame.get('monotonic',0) < self.move_finished
                or time.monotonic()-frame['monotonic'] > .5):
            raise TaskError('未取得运动停止后的独立新帧，已阻止识别')
        if frame.get('sharpness',0) < 40 or not 5 <= frame.get('brightness',0) <= 250:
            raise TaskError('采样图不清晰或曝光不可用，请检查画面')
        name = self.r.record_observation(self.ident, frame, list(pose))
        self.state['last_sequence'] = frame['sequence']
        sample = dict(sample_id=uuid.uuid4().hex, task_id=self.ident,
                      generation=self.generation, round_generation=self.state['round_generation'],
                      group_index=self.state['group_index'], point_index=point_index, pose=list(pose),
                      sequence=frame['sequence'], captured_at=frame['captured_at'],
                      thumbnail=name, status='sampled', purpose=purpose, detections=[])
        self.owner.record(self.ident, 'paired_sample', {**sample, 'group_index':self.state['group_index']}, generation=self.generation)
        return sample

    @property
    def move_finished(self):
        return self._move_finished

    def analyze(self, samples):
        pending_samples=[s for s in samples if s['status'] not in ('done','failed')]
        if not pending_samples:
            return
        self.stage('paired_analyzing')
        executor=ThreadPoolExecutor(max_workers=2, thread_name_prefix='paired-cloud')
        pending={}
        try:
            for sample in pending_samples:
                self.check()
                sample['status']='inflight'
                self.save()
                data=base64.b64encode(self.r.vault.read(self.r.directory/sample['thumbnail'])).decode()
                future=executor.submit(self.r.perceive_limited, self.ident, self.generation, data,
                                       self.goal, sample['sequence'], self.reference_data)
                pending[future]=(sample,data,time.monotonic()+50)
            while pending:
                self.check()
                done,_=wait(pending,timeout=.1,return_when=FIRST_COMPLETED)
                for future in done:
                    self.check()
                    sample,data,_=pending.pop(future)
                    try:
                        result=future.result()
                        if result['sequence'] != sample['sequence']:
                            raise ValueError('识别响应不属于采样源帧')
                        if not fresh(sample):
                            raise ValueError('采样证据已过期')
                        rows=self.r.camera.call(dict(action='snapshot_evidence',data=data,detections=result['detections']))['detections']
                        self.check()
                        sample.update(status='done', detections=rows, provider=result.get('provider'))
                        if sample['point_index'] is not None:
                            self.state['checked']+=1
                    except (ValueError,TaskError) as exc:
                        self.check()
                        sample.update(status='failed', error=str(exc))
                        self.state['recognition_failures'].append(dict(point_index=sample['point_index'],reason=str(exc)))
                    self.save()
                    self.owner.record(self.ident,'paired_analysis',dict(sample_id=sample['sample_id'],status=sample['status'],
                                      checked=self.state['checked'],total=self.state['total']),generation=self.generation)
                for future,(sample,_,deadline) in list(pending.items()):
                    if time.monotonic()>deadline:
                        future.cancel();pending.pop(future)
                        sample.update(status='failed',error='识别请求超时；迟到响应将丢弃')
                        self.state['recognition_failures'].append(dict(point_index=sample['point_index'],reason=sample['error']))
                        self.save()
        finally:
            for future in pending:
                future.cancel()
            executor.shutdown(wait=False,cancel_futures=True)

    def rows(self, samples):
        return [{**d,'pose':s['pose'],'sequence':s['sequence'],'captured_at':s['captured_at'],
                 'thumbnail':s['thumbnail'],'sample_id':s['sample_id'],
                 **{k:s.get(k) for k in ('task_id','generation','round_generation','group_index','point_index')}}
                for s in samples if s['status']=='done' and fresh(s) for d in s['detections']]

    def match(self, row, rows):
        choices=[d for d in rows if associated(row,d,self.r.calibration.profile)]
        return choices[0] if len(choices)==1 else None

    def build_targets(self):
        rows=self.rows(self.state['samples'])
        remaining=list(rows)
        ids=[]
        used_previous=set()
        while remaining:
            seed=remaining.pop(0)
            match=self.match(seed,remaining)
            if match is not None:
                # Mutual uniqueness also prevents a crowded frame from sharing
                # a single region as evidence for two different people/items.
                reverse=self.match(match,rows)
                if reverse is None or reverse['sample_id']!=seed['sample_id'] or reverse['box']!=seed['box']:
                    match=None
            if match is not None:
                remaining.remove(match)
            evidence=[seed]+([match] if match else [])
            old_matches=[]
            uncertain_duplicate=False
            for target in self.targets:
                prior=list(target.get('paired_evidence',[]))
                if target.get('latest_evidence'):prior.append(target['latest_evidence'])
                if any(associated(seed,old,self.r.calibration.profile) for old in prior):
                    old_matches.append(target)
                elif (not any(seed['sequence']==old['sequence'] for old in prior)
                      and any(similarity(seed.get('signature'),old.get('signature'))>=.95
                              and similarity(seed.get('context_signature'),old.get('context_signature'))>=.9 for old in prior)):
                    # Similar appearance with incompatible/stale geometry may
                    # be a moved old target. It does not prove a new instance.
                    uncertain_duplicate=True
            if len(old_matches)==1:
                old=old_matches[0]
                # One-to-one exclusion: an old match cannot consume two regions
                # visible in the same new frame.
                used=old['target_id'] in used_previous
                if not used:
                    used_previous.add(old['target_id'])
                    if old['status'] in ('completed','failed','rejected','pending_confirmation'):
                        continue
                    ids.append(old['target_id']);continue
            if len(self.targets)>=64:
                raise TaskError('候选超过64个，请缩小范围')
            target={**seed,'target_id':f'T{len(self.targets)+1:03d}', 'status':'confirmed' if match else 'pending_pair',
                    'views':len(evidence),'paired_evidence':evidence,'supplement_count':0,
                    'association_evidence':'known_pose+direction_or_measured_bearing+appearance+background+mutual_uniqueness',
                    'completion_basis':'paired_verified_photo','photo_status':'pending','lamp_state':'pending'}
            if uncertain_duplicate or len(old_matches)>1 or (old_matches and old_matches[0]['target_id'] in used_previous):
                target.update(status='pending_confirmation',reason='与历史目标可能重复或关联不唯一，未自动合并')
            self.targets.append(target);ids.append(target['target_id'])
        self.state['group_targets']=ids
        self.owner.save_targets(self.ident,self.targets,self.generation)
        self.save()

    def supplement(self,target):
        evidence=target['paired_evidence']
        seed=evidence[0]
        if seed.get('confidence')!='high':
            target.update(status='pending_confirmation',reason='首图置信度不足，保留待确认；不做必败补拍')
            return
        # Existing fresh neighboring observations may avoid another paid call.
        reuse=self.match(seed,self.rows(self.state['observations']))
        if reuse and self.match(reuse,self.rows(self.state['samples']))==seed:
            target.update(paired_evidence=[seed,reuse],views=2,status='confirmed')
            return
        if target['supplement_count']>=1 or not fresh(seed):
            target.update(status='pending_confirmation',reason='缺少两张可可靠关联的新鲜图像')
            return
        target['supplement_count']=1
        self.owner.save_targets(self.ident,self.targets,self.generation)
        self.stage('paired_supplement')
        # Revisit the reliable known pose; this is an independent exposure, not
        # duplicate bytes, and cannot silently enlarge the scan boundary.
        supplement=self.take_sample(seed['pose'],purpose='supplement')
        self.state['observations'].append(supplement)
        self.save()
        self.analyze([supplement])
        candidates=self.rows([supplement])
        match=self.match(seed,candidates)
        if match and self.match(match,self.rows(self.state['samples']))==seed:
            target.update(paired_evidence=[seed,match],views=2,status='confirmed')
        else:
            target.update(status='pending_confirmation',reason='补图未取得唯一同目标证据，已跳过')

    def take_sample(self,*args,**kwargs):
        return self.sample(*args,**kwargs)

    def verification_check(self, deadline):
        self.check()
        if time.monotonic() >= deadline:
            raise TaskError(FINAL_REASONS['timeout'])

    def photo_request(self, photo, data, deadline):
        # The provider worker owns no camera or durable result commit. A late
        # call retains its real recognition slot until it actually exits.
        self.verification_check(deadline)
        executor=ThreadPoolExecutor(max_workers=1,thread_name_prefix='photo-review')
        future=executor.submit(self.r.perceive_limited,self.ident,self.generation,
                               data,self.goal,photo['sequence'],self.reference_data,deadline=deadline)
        try:
            while True:
                self.verification_check(deadline)
                done,_=wait([future],timeout=min(.05,max(0,deadline-time.monotonic())))
                if done:
                    self.verification_check(deadline)
                    return future.result()
        finally:
            future.cancel()
            executor.shutdown(wait=False,cancel_futures=True)

    def reject_photo(self,target,reason,attempt):
        target.update(photo_status='rejected',verification_reason=reason,verification_attempt=attempt)
        self.owner.save_targets(self.ident,self.targets,self.generation)
        self.stage('photo_recheck_'+reason)
        self.r.observation.update(recognition_attempt=min(attempt+1,FINAL_PHOTO_ATTEMPTS),recognition_attempt_limit=FINAL_PHOTO_ATTEMPTS)
        self.owner.record(self.ident,'photo_recheck',dict(target_id=target['target_id'],
            reason=FINAL_REASONS[reason],reason_code=reason,attempt=attempt,
            attempt_limit=FINAL_PHOTO_ATTEMPTS,retrying=attempt<FINAL_PHOTO_ATTEMPTS),generation=self.generation)
        if attempt>=FINAL_PHOTO_ATTEMPTS:
            raise TaskError(FINAL_REASONS[reason])

    def verify_target(self,target):
        self.check()
        # Resume must not perform even the estimated move when the persisted
        # verification budget has already been spent while paused.
        if ('verification_started_at' in target and
                time.time()-target['verification_started_at']>=FINAL_VERIFY_SECONDS):
            raise TaskError(FINAL_REASONS['timeout'])
        if target.get('verification_attempt',0)>=FINAL_PHOTO_ATTEMPTS:
            raise TaskError(FINAL_REASONS.get(target.get('verification_reason'),FINAL_REASONS['association']))
        self.stage('paired_aligning')
        # Average two independent direction estimates. In bounded mode the
        # nominal projection remains explicitly labeled as an estimate.
        estimates=[snapshot_projection(d,self.r.calibration.profile) for d in target['paired_evidence']]
        requested=[round(sum(e['destination'][i] for e in estimates)/len(estimates)) for i in (0,1)]
        destination=bounded_destination(requested,self.r.calibration.profile)
        self.owner.record(self.ident,'paired_estimate',dict(target_id=target['target_id'],destination=destination,
                          requested_destination=requested,bounded_destination=destination!=requested,
                          methods=[e['method'] for e in estimates],depth_estimated=False),generation=self.generation)
        self.move(destination)
        started=target.setdefault('verification_started_at',time.time())
        deadline=time.monotonic()+max(0,FINAL_VERIFY_SECONDS-max(0,time.time()-started))
        attempts=target.get('verification_attempt',0)
        corrections=target.get('corrections',0)
        while True:
            self.verification_check(deadline)
            if attempts>=FINAL_PHOTO_ATTEMPTS:
                raise TaskError(FINAL_REASONS.get(target.get('verification_reason'),FINAL_REASONS['association']))
            attempts+=1
            target['verification_attempt']=attempts
            self.stage('photo_recheck_'+target['verification_reason'] if attempts>1 and target.get('verification_reason') else 'paired_verifying')
            self.r.observation.update(recognition_attempt=attempts,recognition_attempt_limit=FINAL_PHOTO_ATTEMPTS)
            # Discard transitional exposure; the photograph itself supplies all
            # centering/focus evidence and is the sole saved result if accepted.
            after_move=self._move_finished
            self.r.closed.wait(.5 if attempts>1 else .3)
            self.verification_check(deadline)
            name='task_'+uuid.uuid4().hex+'.jpg'
            path=self.r.directory/name
            target['photo_status']='capture_inflight'
            self.owner.save_targets(self.ident,self.targets,self.generation)
            try:
                photo=self.r.dispatch(self.ident,self.generation,dict(action='capture',target_id=target['target_id']),
                                      lambda:self.r.camera.call(dict(action='capture',path=str(path))))
                self.check()
                if (photo['sequence']<=self.state['last_sequence'] or photo['monotonic']<after_move
                        or not 0<=time.monotonic()-photo['monotonic']<=.5):
                    raise TaskError('结果照不是运动停止后的新鲜曝光')
                self.state['last_sequence']=photo['sequence']
                data=self.r.camera.call(dict(action='image_for_cloud',path=str(path)))['data']
                try:
                    result=self.photo_request(photo,data,deadline)
                except (ValueError,TimeoutError,OSError):
                    self.verification_check(deadline)
                    self.reject_photo(target,'service',attempts)
                    continue
                self.verification_check(deadline)
                if result['sequence']!=photo['sequence']:
                    raise TaskError('照片识别源帧不一致')
                proof=self.r.camera.call(dict(action='photo_evidence',path=str(path),detections=result['detections']))
                self.check()
                if not fresh(dict(captured_at=photo['captured_at'])):
                    raise TaskError('结果照片证据已过期')
                current=[{**d,'pose':[self.r.vision.x,self.r.vision.y],'sequence':photo['sequence'],
                          'captured_at':photo['captured_at']} for d in proof['detections']]
                # Both paired views must corroborate this unique photo region.
                matches=photo_matches(target['paired_evidence'],current,self.r.calibration.profile)
                chosen=matches[0] if len(matches)==1 else None
                ex,ey=(tuple(v-.5 for v in center(chosen['box'])) if chosen else (1.,1.))
                quality=(proof.get('sharpness',photo.get('sharpness',0))>=40
                         and 5<=proof.get('brightness',photo.get('brightness',0))<=250)
                self.verification_check(deadline)
                if chosen and centered(ex,ey,.03) and quality and path.is_file() and path.stat().st_size>100:
                    path.chmod(0o600);self.r.vault.seal(path)
                    metadata=dict(verified=True,verification_status='verified',encrypted=True,retain_until=photo['captured_at']+7*86400,
                                  captured_at=photo['captured_at'],source_sequence=photo['sequence'],
                                  box=chosen['box'],centering_error=max(abs(ex),abs(ey)),
                                  centering_error_x=abs(ex),centering_error_y=abs(ey),
                                  centering_tolerance=.03,completion_basis='paired_verified_photo',
                                  sharpness=proof.get('sharpness',photo.get('sharpness')),brightness=proof.get('brightness',photo.get('brightness')),
                                  provider=result.get('provider'),corrections=corrections,paired_evidence=target['paired_evidence'],
                                  photo_evidence=dict(chosen),
                                  photo_match_basis='paired_geometry+target_appearance_or_unique_region_features;context_diagnostic')
                    self.owner.save_photo(self.ident,target['target_id'],name,metadata,self.generation)
                    target.update(photo=name,photo_status='verified',pose=[self.r.vision.x,self.r.vision.y],box=chosen['box'],corrections=corrections,
                                  latest_evidence=dict(chosen),verification_reason=None)
                    self.owner.save_targets(self.ident,self.targets,self.generation)
                    self.save()
                    return
                target.update(photo_status='rejected',corrections=corrections)
                self.owner.save_targets(self.ident,self.targets,self.generation)
                diagnostics=[dict(box=d['box'],confidence=d.get('confidence'),
                                  centering_error=[round(v-.5,4) for v in center(d['box'])],
                                  paired_geometry=[photo_geometry(old,d,self.r.calibration.profile) for old in target['paired_evidence']],
                                  region_correspondence=[region_correspondence(old.get('region_features'),d.get('region_features'),old['box'],d['box']) for old in target['paired_evidence']],
                                  appearance=[round(similarity(old.get('signature'),d.get('signature')),4) for old in target['paired_evidence']],
                                  context=[round(similarity(old.get('context_signature'),d.get('context_signature')),4) for old in target['paired_evidence']]) for d in current]
                self.owner.record(self.ident,'photo_rejected',dict(target_id=target['target_id'],attempt=attempts,
                                  provider=result.get('provider'),
                                  reason='not_detected' if not current else 'ambiguous' if len(matches)>1 else 'association' if chosen is None else 'quality' if not quality else 'off_center',
                                  quality=quality,matched_candidates=len(matches),candidates=diagnostics),generation=self.generation)
                if chosen is None or not quality:
                    reason='quality' if not quality else 'not_detected' if not current else 'ambiguous' if len(matches)>1 else 'association'
                    self.reject_photo(target,reason,attempts)
                    continue
                if corrections>=2 or attempts>=FINAL_PHOTO_ATTEMPTS:
                    raise TaskError(FINAL_REASONS['off_center'])
                self.verification_check(deadline)
                correction=snapshot_projection(chosen,self.r.calibration.profile)
                requested=correction['destination']
                destination=bounded_destination(requested,self.r.calibration.profile)
                self.owner.record(self.ident,'paired_correction',dict(target_id=target['target_id'],attempt=corrections+1,
                                  requested_destination=requested,destination=destination,
                                  bounded_destination=destination!=requested),generation=self.generation)
                if destination==[self.r.vision.x,self.r.vision.y]:
                    raise TaskError('目标居中需要超出已确认安全范围，已到达边界，未计入成功')
                self.move(destination,correction=True,deadline=deadline)
                corrections+=1
                target.update(corrections=corrections,verification_reason=None)
                self.owner.save_targets(self.ident,self.targets,self.generation)
            finally:
                # A committed encrypted photo is retained even if pause occurs
                # immediately after save_photo; resume discovers it by target ID.
                saved=self.owner.current(self.ident)['photos']
                if not any(p['name']==name for p in saved):
                    path.unlink(missing_ok=True)

    def signal(self,target):
        self.stage('paired_signal')
        target['lamp_state']='inflight'
        self.owner.save_targets(self.ident,self.targets,self.generation)
        self.state['signal_target']=target['target_id']
        self.state['signal_token']=uuid.uuid4().hex
        self.save()
        token=self.state['signal_token']
        def pulse():
            result=dict(target_id=target['target_id'],state='done',seconds=2,off_confirmed=False)
            try:
                self.check();self.r.vision.set_lights(True)
                deadline=time.monotonic()+2
                while time.monotonic()<deadline:
                    self.r.closed.wait(min(.05,max(0,deadline-time.monotonic())))
                    try:self.check()
                    except TaskError:
                        result['state']='cancelled';break
            except Exception:
                result.update(state='failed',reason='结果照已保存，提示灯开启失败')
            finally:
                try:
                    self.r.vision.set_lights(False);result['off_confirmed']=True
                except Exception:
                    result.update(state='off_unknown',reason='提示灯关闭未确认，请手动处理')
                # Only this exact signal token may settle safety metadata across
                # a pause/stop. Never overwrite another generation's progress.
                self.owner.settle_paired_signal(self.ident,token,result)
            return result
        result=self.r.dispatch(self.ident,self.generation,dict(action='completion_signal',target_id=target['target_id'],seconds=2),pulse)
        self.check()
        self.state=self.owner.current(self.ident)['paired_scan']
        target.update(lamp_state=result['state'],lamp_result=result)
        self.owner.save_targets(self.ident,self.targets,self.generation)
        if not result['off_confirmed']:
            self.owner.control(self.ident,dict(request_id=uuid.uuid4().hex,action='pause'))
            raise TaskError('关灯未确认，已暂停继续扫描')

    def process(self,target):
        if target['status'] in ('completed','failed','rejected','pending_confirmation'):
            return
        try:
            if target['status']=='pending_pair':
                self.supplement(target)
                self.owner.save_targets(self.ident,self.targets,self.generation)
            if target['status']!='confirmed':
                return
            self.check()
            photos=[p for p in self.owner.current(self.ident)['photos'] if p['target_id']==target['target_id'] and p['data'].get('verified')]
            if photos:
                target.update(photo=photos[0]['name'],photo_status='verified')
                # This frame's actual pose belongs to the atomic photo commit.
                # A pause can interrupt the later target checkpoint; never
                # reconstruct a missing old photo pose from the current pose.
                if photos[0]['data'].get('photo_evidence'):
                    target['latest_evidence']=photos[0]['data']['photo_evidence']
            elif target.get('photo_status')=='capture_inflight':
                target.update(status='pending_confirmation',reason='在途拍照结果未确认，不自动重拍')
                return
            else:
                if not all(fresh(s) for s in target['paired_evidence']):
                    target.update(status='pending_confirmation',reason='双图证据已过期，请重新开始')
                    return
                self.verify_target(target)
            settled=self.state.get('signal_results',{}).get(target['target_id'])
            if settled:
                target.update(lamp_state=settled['state'],lamp_result=settled)
                if not settled['off_confirmed']:
                    self.owner.control(self.ident,dict(request_id=uuid.uuid4().hex,action='pause'))
                    raise TaskError('关灯未确认，请现场处理后重新开始')
            elif target['lamp_state']=='inflight':
                self.owner.control(self.ident,dict(request_id=uuid.uuid4().hex,action='pause'))
                raise TaskError('在途灯光结果未确认，不自动重复亮灯')
            else:
                self.signal(target)
            target['status']='completed'
        except (TaskError, ValueError) as exc:
            self.check()
            target.update(status='failed',reason=str(exc))
            self.owner.record(self.ident,'target_failed',dict(target_id=target['target_id'],reason=str(exc)),generation=self.generation)
        finally:
            current=self.owner.current(self.ident)
            if current['generation']==self.generation and current['state']=='running':
                self.owner.save_targets(self.ident,self.targets,self.generation)
                self.save()

    def run(self):
        while self.state['cursor']<self.state['total'] or self.state['samples']:
            self.check()
            if self.state['group_targets'] is None:
                self.stage('paired_sampling')
                # Retain done lanes independently; only stale lanes are sampled
                # again on resume. Checked counts are decremented before reuse.
                for sample in self.state['samples']:
                    if sample['status']!='failed' and not fresh(sample):
                        if sample['status']=='done' and sample['point_index'] is not None:
                            self.state['checked']-=1
                        replacement=self.take_sample(sample['pose'],sample['point_index'])
                        sample.clear();sample.update(replacement)
                        self.save()
                while len(self.state['samples'])<2 and self.state['cursor']<self.state['total']:
                    index=self.state['cursor']
                    sample=self.take_sample(self.state['positions'][index],index)
                    self.state['samples'].append(sample)
                    self.state['cursor']+=1
                    self.save()
                if len(self.state['samples'])==1:
                    prior=next((s for s in reversed(self.state['observations']) if s['status']=='done' and fresh(s)
                                and s['sequence']!=self.state['samples'][0]['sequence']),None)
                    if prior is not None:
                        self.state['samples'].append(prior)
                    else:
                        sample=self.take_sample(self.state['samples'][0]['pose'],purpose='odd_tail')
                        self.state['samples'].append(sample)
                    self.save()
                self.analyze(self.state['samples'])
                self.build_targets()
            for ident in self.state['group_targets']:
                target=next(t for t in self.targets if t['target_id']==ident)
                self.process(target)
                if target['status']=='completed' and self.goal['quantity']=='single':
                    return self.finish(early=True)
            self.state['observations'].extend(self.state['samples'])
            self.state['samples']=[]
            self.state['group_targets']=None
            self.state['group_index']+=1
            self.save()
        self.finish()

    def finish(self,early=False):
        self.check()
        pending=sum(t['status']=='pending_confirmation' for t in self.targets)
        succeeded=sum(t['photo_status']=='verified' for t in self.targets)
        failed=sum(t['status']=='failed' for t in self.targets)
        self.owner.record(self.ident,'scan_complete',dict(covered=self.state['checked'],total=self.state['total'],
                          early_exit=early,no_target=not self.targets,analysis_failures=self.state['recognition_failures'],
                          scope='仅计划采样姿态；不保证空间全覆盖或人物身份'),generation=self.generation)
        if self.state['stage']=='returning_origin' and not self.state['returned_origin']:
            self.owner.record(self.ident,'return_uncertain',dict(reason='返回动作结果未确认，不自动重放'),state='awaiting_confirmation',generation=self.generation)
            return
        if not self.state['returned_origin']:
            self.stage('returning_origin')
            self.owner.record(self.ident,'returning_origin',dict(destination=self.state['return_pose']),generation=self.generation)
            self.move(self.state['return_pose'])
            self.check()
            self.state['returned_origin']=True
            self.save()
            self.owner.record(self.ident,'returned_origin',dict(pose=self.state['return_pose'],basis='controlled_command_completed'),generation=self.generation)
        self.state['stage']='finished'
        self.save()
        failures=bool(self.state['recognition_failures'])
        self.owner.record(self.ident,'finished',dict(success=succeeded,failed=failed,pending_confirmation=pending,
                          failure_type='recognition_unavailable' if failures else 'uncertain' if pending else 'not_found' if not self.targets else None,
                          returned_origin=True,completion_basis='paired_verified_photo'),
                          state='completed' if succeeded and not(failed or pending or failures) else 'failed',generation=self.generation)
