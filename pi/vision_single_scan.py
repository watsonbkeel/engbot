"""Explicit one-target search; finish only after the original photo/light gates.

Version 3 checkpoints freeze the current pose and a nearby-first ordering of
all six safe positions. Existing version 2 rounds retain their full scan.
"""
from concurrent.futures import ThreadPoolExecutor
import time

from .visibot import TaskError, encode
from .vision_paired_scan import fresh, MAX_EVIDENCE_AGE
from .vision_stream_scan import ScanThenAlign, REQUEST_TIMEOUT


class SingleTargetScan(ScanThenAlign):
    progress_version=3

    def __init__(self,runtime,task,reference):
        if task['goal'].get('target_count')!=1:
            raise TaskError('单目标快速检查点与目标数量不一致，请重新开始')
        super().__init__(runtime,task,reference)

    def order_positions(self,positions):
        current=[self.r.vision.x,self.r.vision.y]
        c=self.r.calibration.profile
        if not (c['x_min']<=current[0]<=c['x_max'] and c['y_min']<=current[1]<=c['y_max']):
            raise TaskError('当前位置超出已确认安全范围')
        ordered=[current]
        remaining=[list(p) for p in positions if list(p)!=current]
        while remaining:
            nearest=min(remaining,key=lambda p:abs(p[0]-ordered[-1][0])+abs(p[1]-ordered[-1][1]))
            ordered.append(nearest);remaining.remove(nearest)
        return ordered

    def stage(self,phase):
        super().stage({'stream_sampling':'single_sampling','stream_analyzing':'single_analyzing',
                       'stream_targets':'single_targets'}.get(phase,phase))

    def scan_batch(self):
        if self.state['samples']:
            self._ensure_scan_budget(min(s['captured_at'] for s in self.state['samples']))
            if time.monotonic()>=self._scan_deadline_mono:
                raise TaskError('本轮扫描90秒预算已到，未继续采样')
        self.stage('stream_sampling')
        executor=ThreadPoolExecutor(max_workers=2,thread_name_prefix='single-cloud')
        pending={}
        def submit(sample):
            self.check();self._ensure_scan_budget(sample['captured_at'])
            if time.monotonic()>=self._scan_deadline_mono:
                raise TaskError('本轮扫描90秒预算已到，未继续采样')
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
            # Resume only the unfinished batch. A saved sample belongs to its
            # own exposure; late old workers cannot commit detections.
            unfinished=[s for s in self.state['samples'] if s['status'] not in ('done','failed')]
            for sample in unfinished:
                if not fresh(sample):
                    replacement=self.take_sample(sample['pose'],sample['point_index'])
                    sample.clear();sample.update(replacement)
                submit(sample)
            if not unfinished:
                for _ in range(min(2,self.state['total']-self.state['cursor'])):
                    self.check()
                    if self._scan_deadline_mono is not None and time.monotonic()>=self._scan_deadline_mono:
                        raise TaskError('本轮扫描90秒预算已到，未继续采样')
                    index=self.state['cursor'];self.state['group_index']=index//2+1
                    sample=self.take_sample(self.state['positions'][index],index)
                    self.state['samples'].append(sample);self.state['cursor']=index+1
                    self.save();submit(sample)
            self.stage('stream_analyzing')
            while pending:self._collect(pending,block=True)
            self.check();self._expire_settled()
            self.state['observations']=list(self.state['samples']);self.save()
        finally:
            for future in pending:future.cancel()
            executor.shutdown(wait=False,cancel_futures=True)

    def build_targets(self):
        # Resume can arrive after the last pair settled but before its targets
        # were built. Stale sources are failed recognition, never an empty view.
        self._expire_settled()
        # Keep terminal attempts and their photo/signal IDs. A later view must
        # never reset a failed/inflight attempt and replay its light or photo.
        retained=[t for t in self.targets if t['status'] in ('completed','failed','rejected')
                  or t.get('photo_status') in ('verified','capture_inflight') or t.get('lamp_state')=='inflight']
        consumed={self._key(row) for target in retained for row in target.get('scan_evidence',target.get('paired_evidence',[]))}
        serial=max([self.state.get('target_serial',0)]+[int(t['target_id'][1:]) for t in self.targets])
        targets=list(retained)
        assigned={t['target_id'] for t in targets}
        previous=[(t,{self._key(row) for row in t.get('scan_evidence',t.get('paired_evidence',[]))})
                  for t in self.targets if t['target_id'] not in assigned]
        for candidate in self._target_tracks():
            keys={self._key(row) for row in candidate['scan_evidence']}
            if keys & consumed:continue
            prior=[t for t,evidence in previous if keys & evidence]
            # New independent high-confidence views may confirm an uncertain
            # candidate, but an empty batch must not buy another supplement.
            candidate['supplement_count']=max([0]+[t.get('supplement_count',0) for t in prior])
            if len(prior)==1 and prior[0]['target_id'] not in assigned:
                candidate['target_id']=prior[0]['target_id']
            else:
                serial+=1
                if serial>64:raise TaskError('候选超过64个，请缩小范围')
                candidate['target_id']=f'T{serial:03d}'
            assigned.add(candidate['target_id']);targets.append(candidate)
        self.state['target_serial']=serial
        self.store_targets(targets)

    def store_targets(self,targets):
        # Replace superseded, unattempted candidates and their checkpoint in
        # one commit. Otherwise an old pending row could reappear after resume.
        with self.owner.lock,self.owner.store.connect() as con:
            task=self.owner.store.view(con,self.ident)
            if task['state']!='running' or task['generation']!=self.generation:
                raise TaskError('任务代次已撤销')
            self.targets=targets
            self.state.update(group_targets=[t['target_id'] for t in targets],targets_built=True)
            con.execute('DELETE FROM targets WHERE task_id=?',(self.ident,))
            for target in targets:
                con.execute('INSERT INTO targets VALUES (?,?,?)',(self.ident,target['target_id'],encode(target)))
            con.execute('INSERT OR REPLACE INTO task_progress VALUES (?,?)',(self.ident,encode(self.state)))
            self.owner.store.event(con,self.ident,'stream_targets_ready',dict(candidates=len(targets),
                confirmed=sum(t['status']=='confirmed' for t in targets),
                pending=sum(t['status']=='pending_confirmation' for t in targets)))

    def run(self):
        while not self.state['scan_settled']:
            self.check()
            if self.successful_targets():break
            if not self.state['targets_built']:
                unprocessed=self.state['cursor']>self.state.get('processed_cursor',0)
                unfinished=any(s['status'] not in ('done','failed') for s in self.state['samples'])
                if not unprocessed and self.state['cursor']>=self.state['total']:break
                if not unprocessed or unfinished:self.scan_batch()
                self.stage('stream_targets');self.build_targets()
            for ident in self.state['group_targets']:
                self.check()
                target=next(t for t in self.targets if t['target_id']==ident)
                self.process(target)
                if self.successful_targets():break
            if self.successful_targets():break
            self.state.update(targets_built=False,processed_cursor=self.state['cursor']);self.save()
        self.check()
        if self.successful_targets():self.select_count()
        self.state['scan_settled']=True;self.save()
        self.scan_complete();self.finish()
