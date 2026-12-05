"""Submit each of six snapshots immediately; align only after the scan settles.

Upload workers own only one encrypted image read and a bounded provider call.
The executor thread alone owns camera operations and durable progress updates.
"""
from __future__ import annotations

import base64
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from threading import RLock
import time
import uuid

from .visibot import TaskError, encode
from .vision_geometry import similarity
from .vision_paired_scan import PairedScan, associated, fresh, photo_matches, MAX_EVIDENCE_AGE

MODE = 'scan_then_align'
REQUEST_TIMEOUT = 50.
SCAN_TIMEOUT = 90.


class ScanThenAlign(PairedScan):
    progress_version=2

    def order_positions(self,positions):
        return positions

    def __init__(self, runtime, task, reference):
        self.r=runtime;self.owner=runtime.owner
        self.ident=task['task_id'];self.generation=task['generation'];self.goal=task['goal']
        self.reference=reference
        self.reference_data=runtime.perception.reference_data(reference,runtime.vault) if reference else None
        self.targets=task['targets']
        self._timing_lock=RLock()
        self._scan_deadline_mono=None
        self.state=task.get('paired_scan')
        if self.state is None:
            home=getattr(runtime.vision,'default_center',None)
            if not home or not all(type(home.get(axis)) in (int,float) for axis in ('x','y')):
                raise TaskError('未保存可信默认中位，不能启动扫描后回正')
            c=runtime.calibration.profile
            if not all(c[axis+'_min']<=home[axis]<=c[axis+'_max'] for axis in ('x','y')):
                raise TaskError('默认中位超出已确认安全范围')
            positions=runtime.stream_positions()
            if len(positions)!=6:
                raise TaskError('本版要求六个已确认安全扫描位置')
            positions=self.order_positions(positions)
            self.state=dict(version=self.progress_version,schedule=MODE,round_generation=task.get('round_generation') or self.generation,
                            generation=self.generation,positions=positions,total=len(positions),return_pose=[home['x'],home['y']],
                            returned_home=False,returned_origin=False,cursor=0,checked=0,group_index=1,
                            stage='stream_sampling',samples=[],observations=[],group_targets=None,
                            recognition_failures=[],last_sequence=-1,scan_settled=False,targets_built=False,
                            scan_complete_recorded=False)
        elif self.state.get('version')!=self.progress_version or self.state.get('schedule')!=MODE:
            raise TaskError('执行流程与旧扫描检查点不同，请明确重新开始')
        self.state['generation']=self.generation
        self.state.setdefault('scan_timeout_seconds',SCAN_TIMEOUT)
        self.save()

    def stage(self, phase):
        phases={'paired_sampling':'stream_sampling','paired_analyzing':'stream_analyzing',
                'paired_supplement':'stream_supplement','paired_aligning':'stream_aligning',
                'paired_verifying':'stream_verifying','paired_signal':'stream_signal'}
        super().stage(phases.get(phase,phase))

    def _ensure_scan_budget(self,captured_at):
        if self._scan_deadline_mono is not None:return
        self.state.setdefault('scan_started_at',captured_at)
        self.state.setdefault('scan_deadline_at',self.state['scan_started_at']+self.state['scan_timeout_seconds'])
        self._scan_deadline_mono=time.monotonic()+self.state['scan_deadline_at']-time.time()
        self.save()

    def _upload(self, sample, deadline, timing):
        # No camera, target mutation or persistence is allowed on this worker.
        with self._timing_lock:timing.update(worker_started_at=time.time(),worker_started_mono=time.monotonic())
        def started(at):
            with self._timing_lock:
                timing.update(request_started_at=time.time(),request_started_mono=at,
                              request_deadline_mono=at+REQUEST_TIMEOUT)
        try:
            if time.monotonic()>=deadline:raise TimeoutError('扫描或源图预算到期，未发送排队请求')
            data=base64.b64encode(self.r.vault.read(self.r.directory/sample['thumbnail'])).decode()
            if time.monotonic()>=deadline:raise TimeoutError('图像读取后扫描或源图预算到期，未发送请求')
            return self.r.perceive_limited(self.ident,self.generation,data,self.goal,sample['sequence'],
                                           self.reference_data,deadline=deadline,on_start=started)
        finally:
            with self._timing_lock:
                timing['worker_finished_mono']=time.monotonic()
                if 'request_started_mono' in timing:
                    timing.update(request_finished_at=time.time(),request_finished_mono=timing['worker_finished_mono'])

    def _sync_timing(self,sample,timing):
        with self._timing_lock:observed=dict(timing)
        values={k:observed[k] for k in ('worker_started_at','request_started_at','request_finished_at') if k in observed}
        if 'request_started_mono' in observed:
            values['queue_wait_ms']=round((observed['request_started_mono']-observed['submitted_mono'])*1000,3)
            values['request_state']='inflight' if 'request_finished_mono' not in observed else 'response_ready'
        elif 'worker_started_mono' in observed:
            values['request_state']='active_worker'
        if 'request_finished_mono' in observed:
            values['request_duration_ms']=round((observed['request_finished_mono']-observed['request_started_mono'])*1000,3)
        if any(sample.get(k)!=v for k,v in values.items()):
            sample.update(values);self.save()
        return observed

    def _failure(self, sample, reason):
        sample.update(status='failed',request_state='failed',error=reason)
        self.state['recognition_failures'].append(dict(point_index=sample['point_index'],
                                                      sample_id=sample['sample_id'],reason=reason))
        self.save()
        self.owner.record(self.ident,'stream_analysis',dict(sample_id=sample['sample_id'],
                          point_index=sample['point_index'],status='failed',reason=reason,
                          checked=self.state['checked'],total=self.state['total']),generation=self.generation)

    def _expire_settled(self):
        # Fast lanes can age while the last frame/request is still pending.
        # Expired evidence is a recognition failure, never a negative finding.
        for sample in self.state['samples']:
            if sample['status']=='done' and not fresh(sample):
                self.state['checked']-=1
                self._failure(sample,'六点收齐时源图已过期，未作为无目标结果')

    def _settle(self, future, sample):
        self.check()
        try:
            result=future.result()
            if result['sequence']!=sample['sequence']:
                raise ValueError('识别响应不属于采样源帧')
            if not fresh(sample):raise ValueError('六点采样证据已过期')
            # The background future never retains an additional encoded image.
            # Re-read just this encrypted source on the hardware owner thread.
            data=base64.b64encode(self.r.vault.read(self.r.directory/sample['thumbnail'])).decode()
            evidence=self.r.camera.call(dict(action='snapshot_evidence',data=data,detections=result['detections']))
            self.check()
            sample.update(status='done',request_state='done',detections=evidence['detections'],provider=result.get('provider'))
            self.state['checked']+=1
            self.save()
            self.owner.record(self.ident,'stream_analysis',dict(sample_id=sample['sample_id'],
                              point_index=sample['point_index'],status='done',checked=self.state['checked'],
                              total=self.state['total']),generation=self.generation)
        except (ValueError,TimeoutError,TaskError) as exc:
            self.check()
            self._failure(sample,str(exc))

    def _collect(self, pending, *, block=False):
        self.check()
        if block and pending:
            wait(pending,timeout=.1,return_when=FIRST_COMPLETED)
        for future,(sample,hard_deadline,timing) in list(pending.items()):
            observed=self._sync_timing(sample,timing)
            done=future.done()
            if done:
                # Future completion follows the worker's finally block. Take a
                # final snapshot after observing done, so timing and deadline
                # proof cannot belong to the earlier in-flight snapshot.
                observed=self._sync_timing(sample,timing)
            deadline=min(hard_deadline,observed.get('request_deadline_mono',float('inf')))
            completed=observed.get('worker_finished_mono')
            if done and completed is not None and completed<=deadline and 'request_finished_mono' in observed:
                pending.pop(future)
                self._settle(future,sample)
            elif time.monotonic()>=deadline or (done and completed is not None and completed>deadline):
                future.cancel();pending.pop(future)
                request_timeout=observed.get('request_deadline_mono',float('inf'))<=hard_deadline
                sample['timeout_phase']='request' if request_timeout else 'scan'
                self._failure(sample,'实际识别请求50秒预算已到；迟到结果丢弃，真实调用仍占槽' if request_timeout
                              else '本轮扫描90秒或源图预算已到；排队任务不再发送，迟到结果丢弃')
            elif done:
                pending.pop(future)
                self._failure(sample,'识别完成缺少实际请求起止证明，未作为成功结果')

    def scan(self):
        """Sampling never waits for the first pair or any queued upload result."""
        self.stage('stream_sampling')
        if self.state['samples']:
            self._ensure_scan_budget(min(s['captured_at'] for s in self.state['samples']))
            if time.monotonic()>=self._scan_deadline_mono:
                raise TaskError('本轮扫描90秒预算已到，请重新开始；未重放动作')
        executor=ThreadPoolExecutor(max_workers=2,thread_name_prefix='stream-cloud')
        pending={}
        def submit(sample):
            self.check()
            self._ensure_scan_budget(sample['captured_at'])
            sample.update(status='submitted',request_state='queued',submitted_at=time.time(),
                          request_timeout_seconds=REQUEST_TIMEOUT)
            self.save()
            deadline=min(self._scan_deadline_mono,time.monotonic()+max(0,MAX_EVIDENCE_AGE-(time.time()-sample['captured_at'])))
            timing={'submitted_mono':time.monotonic()}
            pending[executor.submit(self._upload,sample,deadline,timing)]=(sample,deadline,timing)
            self.owner.record(self.ident,'stream_sample_submitted',dict(sample_id=sample['sample_id'],
                              point_index=sample['point_index'],source_sequence=sample['sequence'],
                              timeout_seconds=REQUEST_TIMEOUT,timeout_basis='actual_request_start',
                              scan_deadline_at=self.state['scan_deadline_at']),generation=self.generation)
        try:
            # A fresh completed lane is reusable across an explicit pause/resume.
            # Unsettled provider responses belong to the old generation and are
            # reissued; expired source exposures are resampled before reissue.
            for sample in self.state['samples']:
                self.check()
                if sample['status']=='failed':continue
                if not fresh(sample):
                    if sample['status']=='done':self.state['checked']-=1
                    replacement=self.take_sample(sample['pose'],sample['point_index'])
                    sample.clear();sample.update(replacement);self.save()
                if sample['status']!='done':submit(sample)
                self._collect(pending)
            while self.state['cursor']<6:
                self.check()
                if self._scan_deadline_mono is not None and time.monotonic()>=self._scan_deadline_mono:
                    raise TaskError('本轮扫描90秒预算已到，未继续采样')
                index=self.state['cursor']
                self.state['group_index']=index//2+1
                sample=self.take_sample(self.state['positions'][index],index)
                self.state['samples'].append(sample)
                self.state['cursor']=index+1
                self.save()
                submit(sample)
                self._collect(pending)
            self.stage('stream_analyzing')
            while pending:self._collect(pending,block=True)
            self.check()
            self._expire_settled()
            self.state['scan_settled']=True
            self.state['observations']=list(self.state['samples'])
            self.save()
        finally:
            for future in pending:future.cancel()
            executor.shutdown(wait=False,cancel_futures=True)

    @staticmethod
    def _key(row):
        return row['sample_id'],tuple(row['box'])

    def _target_tracks(self):
        """Conservative global tracks with reciprocal per-view uniqueness.

        A third/fourth view extends an existing track; it is never emitted as a
        second target merely because the earlier pair was already consumed.
        Ambiguous edges keep an uncertainty record instead of forcing a merge.
        """
        rows=self.rows(self.state['samples'])
        by_view={}
        for row in rows:by_view.setdefault(row['sample_id'],[]).append(row)
        graph={self._key(r):set() for r in rows}
        ambiguous=set()
        index={self._key(r):r for r in rows}
        views=list(by_view.values())
        for i,left in enumerate(views):
            for right in views[i+1:]:
                for a in left:
                    matches=[b for b in right if associated(a,b,self.r.calibration.profile)]
                    if len(matches)>1:ambiguous.add(self._key(a));ambiguous.update(self._key(b) for b in matches)
                    if len(matches)!=1:continue
                    b=matches[0]
                    reverse=[candidate for candidate in left if associated(b,candidate,self.r.calibration.profile)]
                    if len(reverse)!=1:
                        ambiguous.add(self._key(b));ambiguous.update(self._key(r) for r in reverse)
                        continue
                    graph[self._key(a)].add(self._key(b));graph[self._key(b)].add(self._key(a))
        seen=set();components=[]
        for node in graph:
            if node in seen:continue
            stack=[node];component=[]
            while stack:
                current=stack.pop()
                if current in seen:continue
                seen.add(current);component.append(index[current]);stack.extend(graph[current]-seen)
            components.append(component)
        targets=[]
        for component in components:
            if len(targets)>=64:raise TaskError('候选超过64个，请缩小范围')
            # A connected component containing two detections from one exposure
            # crossed tracks and cannot represent a single reliable target.
            view_ids=[r['sample_id'] for r in component]
            uncertain=(len(view_ids)!=len(set(view_ids)) or any(self._key(r) in ambiguous for r in component))
            component.sort(key=lambda r:(r.get('point_index',999),r['sequence']))
            seed=component[0]
            paired=[]
            if not uncertain:
                for a in component:
                    other=next((b for b in component if self._key(b) in graph[self._key(a)]),None)
                    if other is not None:
                        paired=[a,other];break
            target={**seed,'target_id':f'T{len(targets)+1:03d}',
                    'status':'pending_confirmation' if uncertain else 'confirmed' if paired else 'pending_pair',
                    'views':len(set(view_ids)),'paired_evidence':paired or [seed],
                    'scan_evidence':component,'supplement_count':0,'photo_status':'pending','lamp_state':'pending',
                    'completion_basis':'paired_verified_photo',
                    'association_evidence':'global_reciprocal_per_view_geometry+appearance+background;no_identity_or_depth'}
            if uncertain:target['reason']='多视角目标关联不唯一，保留待确认'
            elif seed.get('confidence')!='high':
                target.update(status='pending_confirmation',reason='采样置信度不足，保留待确认')
            targets.append(target)
        # Disconnected similar components may be a moving old region. Distinct
        # simultaneous regions prove multiplicity; appearance alone does not.
        for i,target in enumerate(targets):
            for other in targets[:i]:
                left=target['scan_evidence'];right=other['scan_evidence']
                co_visible=any(a['sequence']==b['sequence'] for a in left for b in right)
                looks_same=any(similarity(a.get('signature'),b.get('signature'))>=.95 and
                               similarity(a.get('context_signature'),b.get('context_signature'))>=.9 for a in left for b in right)
                if not co_visible and looks_same:
                    # A medium-only observation remains visible as uncertainty;
                    # it must not downgrade an independently high/high track.
                    if ((target['status']=='pending_confirmation' and other['status']=='confirmed')
                            or (other['status']=='pending_confirmation' and target['status']=='confirmed')):
                        continue
                    target.update(status='pending_confirmation',reason='不同视角相似目标无法可靠去重，保留待确认')
                    other.update(status='pending_confirmation',reason='不同视角相似目标无法可靠去重，保留待确认')
        return targets

    def build_targets(self):
        self.store_targets(self._target_tracks())

    def store_targets(self,targets):
        self.targets=targets
        self.state['group_targets']=[t['target_id'] for t in targets]
        self.state['targets_built']=True
        self.owner.save_targets(self.ident,self.targets,self.generation)
        self.save()
        self.owner.record(self.ident,'stream_targets_ready',dict(candidates=len(targets),
                          confirmed=sum(t['status']=='confirmed' for t in targets),
                          pending=sum(t['status']=='pending_confirmation' for t in targets)),generation=self.generation)

    def scan_complete(self):
        if self.state['scan_complete_recorded']:return
        self.check()
        data=dict(covered=self.state['checked'],total=self.state['total'],early_exit=self.state['cursor']<self.state['total'],no_target=not self.targets,
                  analysis_failures=self.state['recognition_failures'],schedule=MODE,
                  scope=('当前朝向及已确认计划位置；单目标验证成功即可提前结束' if self.progress_version==3
                         else '六个计划采样姿态；不保证空间全覆盖或人物身份'))
        # The event and its checkpoint commit together, so pause at this
        # boundary cannot append a second scan_complete after resume.
        with self.owner.lock,self.owner.store.connect() as con:
            task=self.owner.store.view(con,self.ident)
            if task['state']!='running' or task['generation']!=self.generation:
                raise TaskError('任务代次已撤销')
            self.state['scan_complete_recorded']=True
            con.execute('INSERT OR REPLACE INTO task_progress VALUES (?,?)',(self.ident,encode(self.state)))
            self.owner.store.event(con,self.ident,'scan_complete',data)

    @staticmethod
    def _co_visible_distinct(left,right):
        for a in left:
            for b in right:
                if a['sequence']!=b['sequence']:continue
                ax,ay,aw,ah=a['box'];bx,by,bw,bh=b['box']
                overlap=max(0,min(ax+aw,bx+bw)-max(ax,bx))*max(0,min(ay+ah,by+bh)-max(ay,by))
                union=aw*ah+bw*bh-overlap
                distance=((ax+aw/2-bx-bw/2)**2+(ay+ah/2-by-bh/2)**2)**.5
                if union>0 and overlap/union<.5 and distance>.05:return True
        return False

    def _completed_duplicate(self,target):
        evidence=target.get('paired_evidence',[])
        if len(evidence)<2 or not all(d.get('confidence')=='high' and fresh(d) for d in evidence):return False
        matches=[]
        for previous in self.targets:
            if previous['target_id']==target['target_id'] or previous['status']!='completed':continue
            prior=previous.get('latest_evidence')
            if not prior or prior.get('confidence')!='high' or not fresh(prior):continue
            if self._co_visible_distinct(target.get('scan_evidence',evidence),
                                         previous.get('scan_evidence',previous.get('paired_evidence',[]))):continue
            # The verified photograph must corroborate both new source poses
            # and target appearance/unique region features. Color or changed
            # context alone never causes a duplicate decision.
            if photo_matches(evidence,[prior],self.r.calibration.profile):matches.append(previous['target_id'])
        if not matches:return False
        self.check()
        target.update(status='pending_confirmation',reason='可能与已完成目标重复，未再次拍照或亮灯',
                      possible_duplicate_of=matches)
        self.owner.save_targets(self.ident,self.targets,self.generation)
        self.owner.record(self.ident,'stream_duplicate_uncertain',dict(target_id=target['target_id'],
                          completed_target_ids=matches,reason=target['reason']),generation=self.generation)
        return True

    def supplement(self,target):
        super().supplement(target)
        if target['status']=='confirmed':self._completed_duplicate(target)

    def process(self,target):
        if target['status']=='confirmed' and self._completed_duplicate(target):return
        super().process(target)

    def requested_count(self):
        return 1 if self.goal['quantity']=='single' else self.goal.get('target_count')

    def successful_targets(self):
        return [t for t in self.targets if t['status']=='completed' and t.get('photo_status')=='verified']

    def select_count(self):
        selected=[t['target_id'] for t in self.successful_targets()]
        if self.state.get('selected_target_ids')==selected:return
        self.check()
        skipped=[]
        for target in self.targets:
            if target['target_id'] not in selected and target['status'] in ('confirmed','pending_pair','pending_confirmation'):
                target.update(status='rejected',reason='所需目标数量已完成，其余候选未选取')
                skipped.append(target['target_id'])
        # Selection and skipped evidence commit together; resuming cannot turn
        # the unselected candidates into extra photographs or a partial result.
        with self.owner.lock,self.owner.store.connect() as con:
            task=self.owner.store.view(con,self.ident)
            if task['state']!='running' or task['generation']!=self.generation:
                raise TaskError('任务代次已撤销')
            self.state['selected_target_ids']=selected
            if self.goal['quantity']=='single':self.state['single_selected']=selected[0]
            for target in self.targets:
                con.execute('INSERT OR REPLACE INTO targets VALUES (?,?,?)',(self.ident,target['target_id'],encode(target)))
            con.execute('INSERT OR REPLACE INTO task_progress VALUES (?,?)',(self.ident,encode(self.state)))
            if self.goal['quantity']=='single':
                self.owner.store.event(con,self.ident,'stream_single_selected',dict(selected_target_id=selected[0],skipped_ids=skipped))
            else:
                self.owner.store.event(con,self.ident,'stream_count_selected',dict(selected_target_ids=selected,requested_count=self.requested_count(),skipped_ids=skipped))

    def run(self):
        if not self.state['scan_settled']:self.scan()
        if not self.state['targets_built']:
            self.stage('stream_targets')
            self._expire_settled()
            self.build_targets()
            self.scan_complete()
        elif not self.state['scan_complete_recorded']:
            self.scan_complete()
        for ident in self.state['group_targets']:
            self.check()
            if self.requested_count() is not None and len(self.successful_targets())>=self.requested_count():
                self.select_count()
                break
            target=next(t for t in self.targets if t['target_id']==ident)
            self.process(target)
            if self.requested_count() is not None and len(self.successful_targets())>=self.requested_count():
                self.select_count()
                break
        self.finish()

    def finish(self,early=False):
        self.check()
        pending=sum(t['status']=='pending_confirmation' for t in self.targets)
        succeeded=len(self.successful_targets())
        requested=self.requested_count()
        satisfied=succeeded>=requested if requested is not None else False
        failed=sum(t['status']=='failed' for t in self.targets)
        if self.state['stage']=='returning_home' and not self.state['returned_home']:
            self.owner.record(self.ident,'return_uncertain',dict(reason='回正动作结果未确认，不自动重放'),
                              state='awaiting_confirmation',generation=self.generation)
            return
        if not self.state['returned_home']:
            self.stage('returning_home')
            self.owner.record(self.ident,'returning_home',dict(destination=self.state['return_pose']),generation=self.generation)
            self.move(self.state['return_pose'])
            self.check()
            self.state['returned_home']=True
            self.save()
            self.owner.record(self.ident,'returned_home',dict(pose=self.state['return_pose'],basis='controlled_command_completed'),generation=self.generation)
        self.state['stage']='finished';self.save()
        failures=bool(self.state['recognition_failures'])
        complete=satisfied if requested is not None else bool(succeeded) and not(failed or pending or failures)
        self.owner.record(self.ident,'finished',dict(success=succeeded,failed=failed,pending_confirmation=pending,
                          requested_count=requested,remaining_count=max(0,requested-succeeded) if requested is not None else None,
                          count_satisfied=complete,
                          failure_type=None if complete else 'recognition_unavailable' if failures else 'uncertain' if pending else 'not_found' if not self.targets else 'insufficient_targets' if requested is not None and not satisfied else None,
                          returned_home=True,completion_basis='paired_verified_photo',schedule=MODE),
                          state='completed' if complete else 'failed',generation=self.generation)
