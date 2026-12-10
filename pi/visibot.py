"""Durable device ownership and action fencing, used by vision_runtime.

Recording a goal never moves hardware. Actual execution requires explicit
start, a live camera and this boot's on-site calibration confirmation.
"""
from __future__ import annotations

import hashlib
from .vision_geometry import FACE_POSITION_TOLERANCE, centered
import json
import os
import re
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from threading import RLock
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


LIVE = ('queued', 'running', 'paused', 'stopping', 'interrupted', 'awaiting_confirmation')
ID_PATTERN = r'^[A-Za-z0-9_-]{8,80}$'


class TaskError(RuntimeError):
    def __init__(self, message, status=409):
        super().__init__(message)
        self.status = status


class Input(BaseModel):
    model_config = ConfigDict(extra='forbid')


class TaskInput(Input):
    request_id: str = Field(pattern=ID_PATTERN)
    description: str = Field(min_length=1, max_length=1000)
    target_kind: Literal['red_balloon', 'bottle', 'face', 'person', 'reference', 'other']
    quantity: Literal['single', 'all']
    target_count: int | None = Field(default=None, strict=True, ge=1, le=64)
    match_mode: Literal['category', 'appearance', 'face', 'semantic'] = 'category'
    framing_version: Literal[1, 2] = 1
    execution_mode: Literal['standard', 'find_and_return', 'paired_scan_as_you_go', 'scan_then_align'] = 'standard'
    reference_id: str | None = Field(default=None, pattern=ID_PATTERN)
    subject: tuple[float, float, float, float] | None = None

    @model_validator(mode='after')
    def target_rules(self):
        if self.quantity=='single':
            if self.target_count not in (None,1):
                raise ValueError('单目标数量只能为1')
            self.target_count=1
        elif self.target_count is not None and self.execution_mode!='scan_then_align':
            raise ValueError('指定目标数量仅支持六点扫描后逐个验证流程')
        if self.execution_mode in ('paired_scan_as_you_go','scan_then_align') and self.framing_version!=2:
            raise ValueError('双图照片验证流程须使用v2取景合同')
        if self.execution_mode=='find_and_return' and (self.framing_version!=2 or self.quantity!='single'):
            raise ValueError('快速查找回正仅支持v2单目标')
        self.description = self.description.strip()
        if not self.description:
            raise ValueError('请填写目标描述')
        # Structured quantity is authoritative only when it does not visibly
        # contradict an explicit search count. Reject rather than guess intent.
        one=re.match(r'^(?:(?:请|帮我|请帮我)\s*)?(?:(?:找到|寻找|找|搜索)\s*)?(?:一个|一部|一台|一只|一瓶|一位|1个)\s*[^，。！？\s]+',self.description)
        if (self.framing_version==2 and one and self.quantity!='single' and self.target_count!=1):
            raise ValueError('文字中的目标数量“一个”与数量选择冲突，请选择“一个”或修改描述')
        if self.target_kind == 'reference':
            if self.match_mode not in ('appearance','face','semantic') or not self.reference_id or self.subject is None:
                raise ValueError('参考图任务须提供已上传参考图及明确主体，使用外观匹配')
            x,y,w,h = self.subject
            if not all(__import__('math').isfinite(v) for v in self.subject) or not (0 <= x < 1 and 0 <= y < 1 and w > 0 and h > 0 and x+w <= 1 and y+h <= 1):
                raise ValueError('主体范围须位于图片内')
        elif self.match_mode != 'category' or self.reference_id or self.subject:
            raise ValueError('类别查找不能携带参考图或外观匹配参数')
        return self


class TaskEditInput(TaskInput):
    expected_generation:int=Field(strict=True,ge=1)
    expected_revision:int=Field(strict=True,ge=1)


class TaskHandoffInput(Input):
    request_id: str = Field(pattern=ID_PATTERN)
    old_task_id: str = Field(pattern=ID_PATTERN)
    expected_generation: int = Field(strict=True,ge=1)
    new_goal: TaskInput

    @model_validator(mode='after')
    def separate_request_ids(self):
        if self.request_id==self.new_goal.request_id:
            raise ValueError('替换收据和新目标须使用不同请求编号')
        return self


class ControlInput(Input):
    request_id: str = Field(pattern=ID_PATTERN)
    action: Literal['pause', 'resume', 'stop', 'takeover', 'start', 'restart', 'delete', 'cancel_unstarted']
    execution_mode: Literal['find_and_return', 'paired_scan_as_you_go', 'scan_then_align'] | None = None
    expected_generation: int | None = Field(default=None,strict=True,ge=1)
    expected_revision: int | None = Field(default=None,strict=True,ge=1)

    @model_validator(mode='after')
    def execution_upgrade(self):
        if self.action=='cancel_unstarted':
            if self.expected_generation is None or self.expected_revision is None:
                raise ValueError('取消未启动目标须提供原始任务代次和事件版本')
        elif self.action=='stop':
            if self.expected_revision is not None:
                raise ValueError('条件停止仅比较任务代次')
        elif self.expected_generation is not None or self.expected_revision is not None:
            raise ValueError('仅取消未启动目标可携带清理版本条件')
        if self.execution_mode and self.action not in ('start','restart'):
            raise ValueError('仅明确开始或重新开始可选择执行流程')
        return self


class StopInput(Input):
    request_id: str = Field(pattern=ID_PATTERN)


class LeaseInput(Input):
    expected_generation: int | None = Field(default=None,strict=True,ge=1)


class Step(Input):
    action: Literal['move', 'capture', 'lights']
    direction: Literal['left', 'right', 'up', 'down', 'center'] | None = None
    angle: int = Field(default=0, strict=True, ge=0, le=180)
    on: bool | None = Field(default=None, strict=True)

    @model_validator(mode='after')
    def consistent(self):
        if self.action == 'move':
            if not self.direction or self.on is not None:
                raise ValueError('转动方向无效')
            if (self.direction == 'center') != (self.angle == 0):
                raise ValueError('相对转动角度须为1至180，回中角度须为0')
        elif self.direction is not None or self.angle != 0:
            raise ValueError('非转动动作不能携带方向或角度')
        if (self.action == 'lights') != (self.on is not None):
            raise ValueError('照明动作须指定开关')
        return self


class CommandInput(Input):
    request_id: str = Field(pattern=ID_PATTERN)
    expires_at: float = Field(allow_inf_nan=False)
    steps: list[Step] = Field(min_length=1, max_length=8)


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


class TaskStore:
    """Separate SQLite store, owned by a single service process; no class DB use."""
    def __init__(self, path, device_id):
        self.path = Path(path)
        self.device_id = device_id
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with self.connect() as con:
            con.executescript('''
                CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS tasks (
                    id TEXT PRIMARY KEY, state TEXT NOT NULL, generation INTEGER NOT NULL,
                    payload TEXT NOT NULL, created REAL NOT NULL, updated REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS events (
                    task_id TEXT NOT NULL, sequence INTEGER NOT NULL, kind TEXT NOT NULL,
                    data TEXT NOT NULL, created REAL NOT NULL, PRIMARY KEY(task_id,sequence));
                CREATE TABLE IF NOT EXISTS requests (
                    id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, result TEXT);
                CREATE TABLE IF NOT EXISTS targets (
                    task_id TEXT NOT NULL, id TEXT NOT NULL, data TEXT NOT NULL,
                    PRIMARY KEY(task_id,id));
                CREATE TABLE IF NOT EXISTS observations (
                    task_id TEXT NOT NULL, id TEXT NOT NULL, data TEXT NOT NULL,
                    PRIMARY KEY(task_id,id));
                CREATE TABLE IF NOT EXISTS photos (
                    task_id TEXT NOT NULL, target_id TEXT NOT NULL, name TEXT NOT NULL,
                    data TEXT NOT NULL, PRIMARY KEY(task_id,name));
                CREATE TABLE IF NOT EXISTS task_progress (
                    task_id TEXT PRIMARY KEY, data TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS task_handoffs (
                    request_id TEXT PRIMARY KEY, data TEXT NOT NULL);
            ''')
            row = con.execute("SELECT value FROM metadata WHERE key='device_id'").fetchone()
            if row and row[0] != device_id:
                raise TaskError('视觉任务库不属于当前设备', 503)
            con.execute("INSERT OR IGNORE INTO metadata VALUES ('device_id',?)", (device_id,))
        self.path.chmod(0o600)

    @contextmanager
    def read(self):
        # A snapshot may share a RESERVED writer lock; it can never mutate state.
        con=sqlite3.connect(self.path.resolve().as_uri()+'?mode=ro',uri=True,timeout=5)
        con.row_factory=sqlite3.Row
        try:
            con.execute('PRAGMA query_only=ON');con.execute('BEGIN')
            yield con
        finally:
            con.rollback();con.close()

    @contextmanager
    def connect(self):
        con = sqlite3.connect(self.path, timeout=5)
        con.row_factory = sqlite3.Row
        try:
            con.execute('PRAGMA synchronous=FULL')
            con.execute('BEGIN IMMEDIATE')
            yield con
            con.commit()
        except BaseException:
            con.rollback()
            raise
        finally:
            con.close()

    def event(self, con, task_id, kind, data=None):
        sequence = con.execute('SELECT COALESCE(MAX(sequence),0)+1 FROM events WHERE task_id=?', (task_id,)).fetchone()[0]
        con.execute('INSERT INTO events VALUES (?,?,?,?,?)', (task_id, sequence, kind, encode(data or {}), time.time()))

    def view(self, con, task_id):
        row = con.execute('SELECT * FROM tasks WHERE id=?', (task_id,)).fetchone()
        if not row:
            raise TaskError('未找到这个视觉任务', 404)
        result = dict(row)
        archived=set()
        for event in con.execute("SELECT data FROM events WHERE task_id=? AND kind IN ('restarted','edited')",(task_id,)):
            archived.update(p['name'] for p in json.loads(event[0]).get('previous_photos',[]))
        view={'task_id': result['id'], 'device_id': self.device_id,
                'state': result['state'], 'generation': result['generation'],
                'goal': json.loads(result['payload']), 'created_at': result['created'], 'updated_at': result['updated'],
                'execution_ready': False, 'not_ready_reason': '未完成本次开机的现场标定确认，已阻止自动运动',
                'targets': [json.loads(r[0]) for r in con.execute('SELECT data FROM targets WHERE task_id=? ORDER BY id', (task_id,))],
                'photos': [{**dict(r),'data':json.loads(r['data'])} for r in con.execute('SELECT target_id,name,data FROM photos WHERE task_id=? ORDER BY name', (task_id,)) if r['name'] not in archived],
                'events': [{'sequence': r['sequence'], 'kind': r['kind'], 'data': json.loads(r['data']), 'created_at': r['created']}
                           for r in con.execute('SELECT * FROM events WHERE task_id=? ORDER BY sequence', (task_id,))]}

        round_event=next((e for e in reversed(view['events']) if e['kind'] in ('restarted','edited')),None) or next((e for e in view['events'] if e['kind']=='started'),None)
        boundary=max((e['sequence'] for e in view['events'] if e['kind'] in ('restarted','edited')),default=0)
        view['started_at']=next((e['created_at'] for e in view['events'] if e['kind']=='started' and e['sequence']>boundary),None)
        view['round_generation']=round_event['data'].get('round_generation') if round_event else None
        progress=con.execute('SELECT data FROM task_progress WHERE task_id=?',(task_id,)).fetchone()
        view['paired_scan']=json.loads(progress[0]) if progress else None
        verified={p['target_id'] for p in view['photos'] if p['data'].get('verified') is True}
        position_mode=(view['goal'].get('execution_mode')=='find_and_return' or (view['goal'].get('execution_mode') not in ('paired_scan_as_you_go','scan_then_align') and view['goal'].get('framing_version')==2 and view['goal']['target_kind']=='face' and view['goal']['quantity']=='single'))
        round_start=round_event['sequence'] if round_event else 0
        positioned=set();estimated=set()
        if position_mode:
            for t in view['targets']:
                estimate=t.get('estimate_verification',{})
                estimated_event=any(e['kind']=='estimated_position_reached' and e['sequence']>round_start and e['data']==estimate for e in view['events'])
                if (t['status']=='completed' and t.get('completion_basis')=='snapshot_estimated' and estimated_event
                        and estimate.get('target_id')==t['target_id'] and estimate.get('destination')==t.get('pose')
                        and estimate.get('live_verified') is False and 0<=estimate.get('snapshot_age',121)<=120):
                    estimated.add(t['target_id'])
                proof=t.get('position_verification',{})
                recorded=any(e['kind']=='position_confirmed' and e['sequence']>round_start and e['data']==proof for e in view['events'])
                if (t['status']=='completed' and proof.get('target_id')==t['target_id'] and t.get('completion_basis')=='live_centered_2s' and recorded
                        and proof.get('stable_seconds',0)>=2 and proof.get('stable_frames',0)>=20
                        and 0<=proof.get('frame_age',1)<=.5 and centered(proof.get('centering_error',1),0,FACE_POSITION_TOLERANCE) and proof.get('confidence')=='high'):
                    positioned.add(t['target_id'])
        succeeded=positioned|estimated|verified if position_mode else verified
        requested=1 if view['goal']['quantity']=='single' else view['goal'].get('target_count')
        fixed_stream=view['goal'].get('execution_mode')=='scan_then_align' and requested is not None
        if fixed_stream:
            succeeded&={t['target_id'] for t in view['targets'] if t['status']=='completed'}
        failed=sum(t['status'] in ('failed','lost') for t in view['targets'])
        skipped=sum(t['status']=='rejected' for t in view['targets'])
        terminal=view['state'] in ('completed','failed','stopped','interrupted','deleted')
        outcome=None
        if terminal:
            if view['state'] in ('stopped','deleted'):outcome='stopped'
            elif view['state']=='interrupted':outcome='interrupted'
            elif succeeded:outcome='success' if view['state']=='completed' and (len(succeeded)>=requested if fixed_stream else not failed and all(t['status']=='rejected' or t['target_id'] in succeeded for t in view['targets'])) else 'partial'
            else:
                # Only an explicit successful scan with no candidates is not_found.
                scanned=next((e for e in reversed(view['events']) if e['kind'] in ('scan_complete','restarted','edited')),None)
                finished=bool(view['events'] and view['events'][-1]['kind']=='finished')
                outcome='not_found' if finished and scanned and scanned['kind']=='scan_complete' and not view['targets'] and (view['goal'].get('execution_mode') not in ('find_and_return','paired_scan_as_you_go','scan_then_align') or view['events'][-1]['data'].get('failure_type')=='not_found') else 'failed'
        view['result_summary']={'outcome':outcome,'succeeded':len(succeeded),'failed':failed,'skipped':skipped,'generation':view['round_generation'],
            'requested_count':requested,'remaining_count':max(0,requested-len(succeeded)) if requested is not None else None,
            'count_satisfied':len(succeeded)>=requested if requested is not None else view['state']=='completed' and bool(succeeded) and not failed,
            'completion_basis':'paired_verified_photo' if view['goal'].get('execution_mode') in ('paired_scan_as_you_go','scan_then_align') else 'snapshot_estimated' if estimated else 'live_centered_2s' if position_mode and positioned else 'verified_photo' if verified or not position_mode else 'snapshot_estimated',
            'returned_origin':bool(view['paired_scan'] and view['paired_scan'].get('returned_origin')),
            'returned_home':any(e['kind']=='returned_home' and e['sequence']>round_start for e in view['events']),'positioned':len(positioned),'estimated':len(estimated),'photos_verified':len(verified),'photos_saved':len(view['photos'])}
        return view

    def replay(self, con, key, operation, payload):
        fingerprint = hashlib.sha256(encode([operation, payload]).encode()).hexdigest()
        row = con.execute('SELECT * FROM requests WHERE id=?', (key,)).fetchone()
        if row:
            # Before target_count, default quantity requests persisted a hash
            # without that field. Retrying the same old request must still
            # replay its result; an explicit all+N never aliases an old goal.
            legacy=None
            if ((operation=='create' or operation.startswith('edit:')) and
                    ((payload.get('quantity')=='single' and payload.get('target_count')==1) or
                     (payload.get('quantity')=='all' and payload.get('target_count') is None))):
                legacy=hashlib.sha256(encode([operation,{k:v for k,v in payload.items() if k!='target_count'}]).encode()).hexdigest()
            if row['fingerprint'] not in (fingerprint,legacy):
                raise TaskError('请求编号已用于不同的操作')
            if row['result'] is None:
                raise TaskError('该指令执行结果未确认，请读取状态；不会自动重发硬件动作')
            return json.loads(row['result'])
        con.execute('INSERT INTO requests VALUES (?,?,NULL)', (key, fingerprint))
        return None

    def finish(self, con, key, result):
        con.execute('UPDATE requests SET result=? WHERE id=?', (encode(result), key))


class TaskCoordinator:
    def __init__(self, store, vision):
        self.store, self.vision = store, vision
        self.lock, self.hardware_lock = RLock(), RLock()
        self.inflight = None
        self.manual_epoch = 0
        self.manual_inflight = False
        self.storage_failed = False
        self.request_guard = None

    def check_request(self):
        if self.request_guard is not None:self.request_guard()

    def writable(self):
        if self.storage_failed:
            raise TaskError('视觉记录写入失败，须恢复存储并重启服务；已禁止后续动作', 503)

    def recover(self):
        with self.lock, self.store.connect() as con:
            # A receipt is evidence, never a durable authorization to resume
            # motor work after a process restart.
            for row in con.execute('SELECT request_id,data FROM task_handoffs').fetchall():
                receipt=json.loads(row['data'])
                if receipt['phase']=='waiting':
                    receipt.update(phase='blocked',error_code='service_restarted',
                                   detail='服务重启，旧替换授权不自动恢复',updated_at=time.time())
                    con.execute('UPDATE task_handoffs SET data=? WHERE request_id=?',(encode(receipt),row['request_id']))
            for row in con.execute("SELECT id,state FROM tasks WHERE state IN ('queued','running','paused','stopping','awaiting_confirmation','interrupted')").fetchall():
                if row['state'] == 'interrupted':
                    events = con.execute('SELECT kind,data FROM events WHERE task_id=?', (row['id'],)).fetchall()
                    # Upgrade from the old shutdown rule only when the entire
                    # history proves this goal was saved and never executed.
                    if events and all(e['kind'] == 'created' or (e['kind'] == 'interrupted'
                            and json.loads(e['data']).get('reason') == 'service_restarted') for e in events):
                        con.execute("UPDATE tasks SET state='queued', generation=generation+1, updated=? WHERE id=?",
                                    (time.time(), row['id']))
                        self.store.event(con, row['id'], 'preparation_restored', {'reason':'never_started_goal'})
                    continue
                # A saved goal has never owned hardware. Keep it available for
                # explicit preparation/start, without resuming prior execution.
                if row['state'] == 'queued' and not con.execute(
                        "SELECT 1 FROM events WHERE task_id=? AND kind='started' LIMIT 1", (row['id'],)).fetchone():
                    continue
                con.execute("UPDATE tasks SET state='interrupted', generation=generation+1, updated=? WHERE id=?", (time.time(), row[0]))
                self.store.event(con, row[0], 'interrupted', {'reason': 'service_restarted'})

    def current(self, task_id):
        with self.lock, self.store.read() as con:
            return self.store.view(con, task_id)

    def history(self):
        with self.lock, self.store.read() as con:
            # Bound the page; detail is requested separately.
            return {'device_id': self.store.device_id, 'tasks': [
                {'task_id': r['id'], 'state': r['state'], 'generation':r['generation'],
                 'goal': json.loads(r['payload']), 'created_at':r['created'],
                 'started_at':r['started_at'], 'updated_at': r['updated']}
                for r in con.execute("""SELECT t.*,(SELECT MIN(e.created) FROM events e
                    WHERE e.task_id=t.id AND e.kind='started' AND e.sequence>COALESCE(
                    (SELECT MAX(b.sequence) FROM events b WHERE b.task_id=t.id AND b.kind IN ('edited','restarted')),0)) AS started_at
                    FROM tasks t WHERE state!='deleted' ORDER BY updated DESC LIMIT 50""")]}

    def _active(self, con):
        return con.execute("SELECT id FROM tasks WHERE state IN ('queued','running','paused','stopping','interrupted','awaiting_confirmation') LIMIT 1").fetchone()

    def _preparable(self, con, task_id):
        row = con.execute('SELECT state FROM tasks WHERE id=?', (task_id,)).fetchone()
        return (row and row['state'] == 'queued' and not self.inflight and not self.manual_inflight
                and not con.execute("SELECT 1 FROM events WHERE task_id=? AND kind='started' AND sequence>COALESCE((SELECT MAX(sequence) FROM events WHERE task_id=? AND kind IN ('edited','restarted')),0) LIMIT 1",
                                    (task_id,task_id)).fetchone())

    def create(self, payload):
        self.writable()
        payload = TaskInput.model_validate(payload).model_dump()
        key = payload['request_id']
        with self.lock, self.store.connect() as con:
            self.check_request()
            old = self.store.replay(con, key, 'create', payload)
            if old is not None:
                return old
            if self._active(con) or self.inflight or self.manual_inflight:
                raise TaskError('设备已有任务，请先停止或明确手动接管')
            ident, now = uuid.uuid4().hex, time.time()
            goal = {k: v for k, v in payload.items() if k != 'request_id'}
            con.execute('INSERT INTO tasks VALUES (?,?,?,?,?,?)', (ident, 'queued', 1, encode(goal), now, now))
            self.store.event(con, ident, 'created')
            result = self.store.view(con, ident)
            self.store.finish(con, key, result)
            return result

    def edit(self,task_id,payload):
        self.writable()
        payload=TaskEditInput.model_validate(payload).model_dump()
        with self.lock,self.store.connect() as con:
            self.check_request()
            cached=self.store.replay(con,payload['request_id'],'edit:'+task_id,payload)
            if cached is not None:return cached
            task=self.store.view(con,task_id)
            if task['state'] not in ('queued','stopped','completed','failed','interrupted') or self.inflight or self.manual_inflight:
                raise TaskError('请先停止任务并等待当前动作结束，再编辑')
            active=self._active(con)
            if active and active['id']!=task_id:raise TaskError('设备已有未结束任务，请先处理后再编辑')
            revision=(task['events'] or [{}])[-1].get('sequence',0)
            if (task['generation'],revision)!=(payload['expected_generation'],payload['expected_revision']):
                raise TaskError('任务已变化，请刷新后重新编辑')
            goal={k:v for k,v in payload.items() if k not in ('request_id','expected_generation','expected_revision')}
            generation=task['generation']+1
            self.store.event(con,task_id,'edited',{'previous_goal':task['goal'],'previous_targets':task['targets'],'previous_photos':task['photos'],'previous_state':task['state'],'round_generation':generation})
            con.execute('DELETE FROM targets WHERE task_id=?',(task_id,))
            con.execute('DELETE FROM task_progress WHERE task_id=?',(task_id,))
            con.execute("UPDATE tasks SET payload=?,state='queued',generation=?,updated=? WHERE id=?",(encode(goal),generation,time.time(),task_id))
            result=self.store.view(con,task_id);self.store.finish(con,payload['request_id'],result)
            return result

    def control(self, task_id, payload):
        self.writable()
        payload = ControlInput.model_validate(payload).model_dump(exclude_none=True)
        with self.lock, self.store.connect() as con:
            if payload['action']!='stop':self.check_request()
            old = self.store.replay(con, payload['request_id'], 'control:' + task_id, payload)
            if old is not None:
                return old
            task = self.store.view(con, task_id)
            state, action = task['state'], payload['action']
            if action=='stop' and payload.get('expected_generation') is not None:
                self.check_request()
                if task['generation']!=payload['expected_generation']:
                    raise TaskError('任务代次已变化，未停止新一轮任务')
            if action=='cancel_unstarted':
                revision=(task['events'] or [{}])[-1].get('sequence',0)
                if (task['generation'],revision)!=(payload['expected_generation'],payload['expected_revision']):
                    raise TaskError('任务已变化，未取消未启动目标')
                if (state!='queued' or task['generation']!=1 or len(task['events'])!=1
                        or task['events'][0]['kind']!='created' or self.inflight or self.manual_inflight):
                    raise TaskError('任务已开始、修改或存在在途动作，不能自动清理')
                state='stopped'
            elif action=='delete':
                if state in ('running','stopping','awaiting_confirmation') or self.inflight==task_id:
                    raise TaskError('请先停止任务并等待当前动作结束，再删除')
                state='deleted'
            elif action in ('start','restart'):
                raise TaskError('请通过执行器开始任务')
            elif state=='deleted':
                raise TaskError('任务已删除，不能操作',404)
            elif state not in LIVE:
                if action not in ('stop', 'takeover'):
                    raise TaskError('任务已结束，不能继续或暂停')
            elif action == 'start':
                raise TaskError('请通过执行器开始任务')
            elif action == 'pause':
                if state not in ('queued', 'running', 'paused'):
                    raise TaskError('任务已中断或正在停止')
                state = 'paused'
            elif action == 'resume':
                if state != 'paused' or not self.vision.web_calibrated:
                    raise TaskError('请先确认参考位置；中断任务须停止后新建')
                state = 'queued'
            else:
                state = 'stopping' if self.inflight == task_id else 'stopped'
            con.execute('UPDATE tasks SET state=?, generation=generation+1, updated=? WHERE id=?', (state, time.time(), task_id))
            self.store.event(con, task_id, action,{'expected_generation':payload['expected_generation'],
                             'expected_revision':payload['expected_revision'],'basis':'created_only_never_started'}
                             if action=='cancel_unstarted' else None)
            result = self.store.view(con, task_id)
            self.store.finish(con, payload['request_id'], result)
            return result

    def begin(self, task_id, *, restart=False,goal=None):
        """Executor boundary, intentionally not exposed as a public HTTP action."""
        self.writable()
        with self.lock, self.store.connect() as con:
            self.check_request()
            task = self.store.view(con, task_id)
            active=con.execute("SELECT id FROM tasks WHERE state IN ('queued','running','paused','stopping','interrupted','awaiting_confirmation') AND id!=?",(task_id,)).fetchone()
            if self.manual_inflight or self.inflight or active:
                raise TaskError('手动准备动作尚未结束，请稍候再开始任务')
            allowed=('stopped','completed','failed','interrupted') if restart else ('queued',)
            if task['state'] not in allowed or not self.vision.web_calibrated:
                raise TaskError('任务未就绪，请确认参考位置')
            if restart:
                self.store.event(con,task_id,'restarted',{'previous_targets':task['targets'],'previous_photos':task['photos'],'previous_state':task['state'],'previous_goal':task['goal'],'round_generation':task['generation']+1})
                con.execute('DELETE FROM targets WHERE task_id=?',(task_id,))
                con.execute('DELETE FROM task_progress WHERE task_id=?',(task_id,))
                con.execute('UPDATE tasks SET generation=generation+1 WHERE id=?',(task_id,))
            if goal is not None:
                validated=TaskInput.model_validate({'request_id':'execution-upgrade',**goal}).model_dump(exclude={'request_id'})
                con.execute('UPDATE tasks SET payload=? WHERE id=?',(encode(validated),task_id))
                self.store.event(con,task_id,'execution_upgraded',{'previous_goal':task['goal'],'execution_mode':validated['execution_mode']})
            con.execute("UPDATE tasks SET state='running', updated=? WHERE id=?", (time.time(), task_id))
            self.store.event(con, task_id, 'started',{'round_generation':task.get('round_generation') or task['generation']})

    def record(self, task_id, kind, data=None, *, state=None, generation=None):
        self.writable()
        with self.lock, self.store.connect() as con:
            task = self.store.view(con, task_id)
            if generation is not None and (task['generation'] != generation or task['state'] != 'running'):
                raise TaskError('任务代次已撤销')
            if state:
                con.execute('UPDATE tasks SET state=?, updated=? WHERE id=?',(state,time.time(),task_id))
            self.store.event(con, task_id, kind, data)

    def save_targets(self, task_id, targets, generation):
        with self.lock, self.store.connect() as con:
            task=self.store.view(con,task_id)
            if task['generation'] != generation or task['state'] != 'running':
                raise TaskError('任务代次已撤销')
            for t in targets:
                con.execute('INSERT OR REPLACE INTO targets VALUES (?,?,?)',(task_id,t['target_id'],encode(t)))

    def save_paired_progress(self,task_id,data,generation):
        self.writable()
        with self.lock,self.store.connect() as con:
            task=self.store.view(con,task_id)
            if task['generation']!=generation or task['state']!='running':
                raise TaskError('任务代次已撤销，扫描进度未写入')
            con.execute('INSERT OR REPLACE INTO task_progress VALUES (?,?)',(task_id,encode(data)))

    def settle_paired_signal(self,task_id,token,result):
        """Settle only a specific committed pulse, including safety off on pause.

        This never creates new work or replaces a newer round's cursor.
        """
        with self.lock,self.store.connect() as con:
            row=con.execute('SELECT data FROM task_progress WHERE task_id=?',(task_id,)).fetchone()
            if row is None:return
            data=json.loads(row[0])
            if data.get('signal_token')!=token or data.get('signal_target')!=result['target_id']:return
            data.setdefault('signal_results',{})[result['target_id']]=result
            con.execute('UPDATE task_progress SET data=? WHERE task_id=?',(encode(data),task_id))
            self.store.event(con,task_id,'paired_signal_settled',result)

    def save_photo(self, task_id, target_id, name, data, generation):
        with self.lock, self.store.connect() as con:
            task=self.store.view(con,task_id)
            if task['generation'] != generation or task['state'] != 'running':
                raise TaskError('任务代次已撤销，照片未计入完成')
            data={**data,'generation':task.get('round_generation') or generation}
            con.execute('INSERT INTO photos VALUES (?,?,?,?)',(task_id,target_id,name,encode(data)))
            if getattr(self,'media',None):self.media.add(con,name,self.media.runtime.directory/name,'task',task_id,data['generation'],data)
            self.store.event(con,task_id,'photo_verified' if data.get('verified') is True else 'photo_saved',{'target_id':target_id,'name':name,**data})

    def dispatch(self, task_id, generation, operation, *, action_id, expires_at, intent):
        """Serial dispatch rechecks the generation after acquiring the mutex.

        Stop/pause use only the state mutex so they can invalidate queued work
        while an uninterruptible camera/UART call is still completing.
        """
        with self.hardware_lock:
            self.writable()
            with self.lock:
                self.check_request()
                if not re.fullmatch(ID_PATTERN, action_id):
                    raise TaskError('动作请求编号无效', 422)
                with self.store.connect() as con:
                    old = self.store.replay(con, action_id, 'dispatch', {'task_id':task_id, 'generation':generation, 'intent':intent, 'expires_at':expires_at})
                    if old is not None:
                        if old.get('failed'):
                            raise TaskError('该动作已失败，不会重复执行', 503)
                        return old['result']
                    task = self.store.view(con, task_id)
                    if task['state'] != 'running' or task['generation'] != generation or not time.time() < expires_at <= time.time() + 30:
                        raise TaskError('任务动作已失效、停止或过期')
                self.inflight = task_id
            try:
                result = operation()
                with self.lock, self.store.connect() as con:
                    self.store.finish(con, action_id, {'result':result})
                return result
            except sqlite3.Error:
                self.storage_failed = True
                raise
            except Exception:
                with self.lock, self.store.connect() as con:
                    task = self.store.view(con, task_id)
                    if task['state'] == 'running':
                        con.execute("UPDATE tasks SET state='failed', generation=generation+1, updated=? WHERE id=?", (time.time(), task_id))
                        self.store.event(con, task_id, 'failed', {'reason':'operation_failed'})
                    self.store.finish(con, action_id, {'failed':True})
                raise
            finally:
                with self.lock:
                    self.inflight = None
                    try:
                        with self.store.connect() as con:
                            task = self.store.view(con, task_id)
                            if task['state'] == 'stopping':
                                con.execute("UPDATE tasks SET state='stopped', updated=? WHERE id=?", (time.time(), task_id))
                                self.store.event(con, task_id, 'stopped')
                    except sqlite3.Error:
                        self.storage_failed = True
                        raise

    @contextmanager
    def manual_access(self, *, allow_queued_preparation=False):
        with self.hardware_lock:
            self.writable()
            with self.lock, self.store.connect() as con:
                self.check_request()
                active = self._active(con)
                if active:
                    preparing = allow_queued_preparation and self._preparable(con, active['id'])
                    if not preparing:
                        raise TaskError('设备由任务占用，请先停止或明确手动接管')
            yield

    def command(self, payload):
        payload = CommandInput.model_validate(payload).model_dump()
        key = payload['request_id']
        # Capture before joining the serial queue. Stop invalidates commands
        # already waiting for the hardware mutex as well as compound next steps.
        with self.lock:
            self.check_request()
            arrival_epoch = self.manual_epoch
        with self.hardware_lock:
            self.writable()
            with self.lock:
                self.check_request()
                with self.store.connect() as con:
                    old = self.store.replay(con, key, 'manual', payload)
                    if old is not None:
                        return old
                    if arrival_epoch != self.manual_epoch:
                        raise TaskError('排队指令已因停止而失效，请确认后重新操作')
                    active = self._active(con)
                    if active and not self._preparable(con, active['id']):
                        raise TaskError('设备由任务占用，请先停止或明确手动接管')
                    if not time.time() < payload['expires_at'] <= time.time() + 30:
                        raise TaskError('指令已过期或有效期超过30秒，请读取状态后重新操作')
                    if not self.vision.web_calibrated and any(s['action'] == 'move' and s['direction'] != 'center' for s in payload['steps']):
                        raise TaskError('当前位置未知，请先明确回中校准')
                    # Commit intent before hardware; uncertain results never replay.
                epoch = self.manual_epoch
                self.manual_inflight = True
            steps = payload['steps']
            def check():
                if epoch != self.manual_epoch or time.time() >= payload['expires_at']:
                    raise RuntimeError('指令已停止或过期，后续动作已取消')
            try:
                result = self.vision.execute({'steps': steps, 'actions': [s['action'] for s in steps]}, before_step=check)
                ok = self.vision.last_error is None
                if ok and any(s['direction'] == 'center' for s in steps):
                    self.vision.web_calibrated = True
                response = {'ok': ok, 'message': result, 'x': self.vision.x, 'y': self.vision.y,
                            'calibrated': self.vision.web_calibrated,
                            'name': self.vision.latest.name if self.vision.latest else None}
            except Exception:
                response = {'ok': False, 'message': '指令执行结果未确认，请读取设备状态'}
            finally:
                with self.lock:
                    self.manual_inflight = False
            with self.lock, self.store.connect() as con:
                self.store.finish(con, key, response)
            return response

    def halt(self, payload):
        payload = StopInput.model_validate(payload).model_dump()
        with self.lock, self.store.connect() as con:
            old = self.store.replay(con, payload['request_id'], 'halt', payload)
            if old is not None:
                return old
            active = self._active(con)
            if active:
                state = 'stopping' if self.inflight == active['id'] else 'stopped'
                con.execute('UPDATE tasks SET state=?, generation=generation+1, updated=? WHERE id=?', (state, time.time(), active['id']))
                self.store.event(con, active['id'], 'stop')
            self.manual_epoch += 1
            result = {'ok':True, 'stopping':bool(self.manual_inflight or self.inflight),
                      'message':'停止已受理，当前硬件调用结束后不再派发后续动作'}
            self.store.finish(con, payload['request_id'], result)
            return result


@contextmanager
def device_owner(path):
    """Process lifetime ownership, separate from the vendor's per-call flock."""
    import fcntl
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with path.open('a') as stream:
        os.chmod(path, 0o600)
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError('设备已有统一控制者，拒绝启动第二个控制服务') from None
        try:
            yield
        finally:
            fcntl.flock(stream, fcntl.LOCK_UN)
