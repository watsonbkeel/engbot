"""Voice client for the single device owner. Fail closed, without local fallback."""
from __future__ import annotations

import os
import copy
import hashlib
from datetime import datetime
from zoneinfo import ZoneInfo
import logging
import math
import re
import time
import uuid
from contextlib import contextmanager
from queue import Queue, Empty
from threading import Thread, local, RLock, Event

import httpx
from .visibot_prompts import PROMPTS, REFRESH_READY, accepted_goal, speech_text, photo_count, returning_count

LOG = logging.getLogger('visibot-voice')


class VisionControlError(RuntimeError):
    """Only locally chosen, safe operator guidance; never raw upstream text."""


class ControlLeaseLost(VisionControlError):
    """A watcher cannot claim a lost lease again."""


INTENT_CLARIFY=PROMPTS['intent_clarify']
INTENT_UNAVAILABLE=PROMPTS['intent_unavailable']


def non_command_context(text):
    """Keep quoted examples, hypotheticals and language questions off controls."""
    compact=re.sub(r'\s+','',text)
    return bool(
        re.fullmatch(r'[“‘"\'].*[”’"\']',compact)
        or re.match(r'^(?:请问|请|帮我|麻烦)?(?:解释|翻译|说明|举例|示例|例如|比如|如果|假如|假设|他说|她说|我说过|听说|听到|曾经)',compact)
        or re.search(r'(?:说|听到|听见)(?:了|过)?[“‘"\']',compact)
        or re.search(r'(?:这句话|这个词|这词|词语|句子)(?:的)?(?:是什么|什么)?(?:意思|含义|翻译)',compact)
        or re.search(r'是什么意思|什么意思|怎么说|为什么|怎么操作|如何操作',compact)
        or re.search(r'是.{0,12}说的$',compact))


class VoiceReply(str):
    """Keep existing string results while carrying complete short sentences."""
    def __new__(cls,text,sentences,*,keep_session=False):
        value=super().__new__(cls,text)
        value.sentences=tuple(sentences);value.keep_session=keep_session
        return value


def parse_replacement(text):
    """Only an affirmative, complete old-task cancellation grants handoff."""
    if non_command_context(text):return None
    compact=re.sub(r'\s+','',text).strip('，。！？,.!?、;；:：')
    if re.search(r'不要|不用|不想|不准|不必|别|能否|是否|[?？]|吗|么',compact):return None
    match=re.match(r'^(?:请|帮我|麻烦)?取消(?:之前|前面|上个|上一个|前一个|原来)(?:的)?(?:视觉)?任务',compact)
    if not match:return None
    rest=compact[match.end():].lstrip('，。！？,.!?、;；:：')
    rest=re.sub(r'^(?:并且|然后|接着|并|再)','',rest).lstrip('，。！？,.!?、;；:：')
    if not rest or re.fullmatch(r'(?:立即|马上)?(?:执行|开始|继续执行)(?:我)?(?:这次|本次|刚才|现在)(?:的)?(?:新)?(?:目标|任务)?',rest):
        return {'use_pending':True}
    # The remainder retains negations and is resolved through the same strict
    # goal model. It cannot supply actions, manual plans or an old task ID.
    return {'text':rest}


def goal_sentences(task):
    goal=task.get('goal',{});description=goal.get('description')
    if not isinstance(description,str) or not 1<=len(description)<=1000:return None
    description=re.sub(r'\s+',' ',description).strip()
    # Expand numerals before splitting, without truncating names/negations.
    from .visibot_prompts import spoken_number
    try:description=re.sub(r'[0-9]+',lambda m:spoken_number(int(m[0])),description)
    except ValueError:return None
    chunks=[]
    for part in re.split(r'[，。！？,.!?;；]',description):
        part=part.strip()
        while part:
            chunks.append(part[:15].strip()+'。');part=part[15:].lstrip()
    if not chunks:return None
    count=goal.get('target_count')
    if type(count) is int and 1<=count<=64:chunks.append('目标数量'+spoken_number(count)+'个。')
    elif goal.get('quantity')=='single':chunks.append('目标数量一个。')
    elif goal.get('quantity')=='all':chunks.append('查找全部匹配目标。')
    started=task.get('started_at')
    if started is None:
        chunks.append(PROMPTS['old_not_started'] if task.get('state')=='queued' else PROMPTS['old_time_unknown'])
    elif type(started) in (int,float):
        try:
            when=datetime.fromtimestamp(started,ZoneInfo('Asia/Shanghai'))
            today=datetime.now(ZoneInfo('Asia/Shanghai'))
            if when.date()!=today.date():
                if when.year!=today.year:chunks.append(spoken_number(when.year)+'年。')
                chunks.append(spoken_number(when.month)+'月'+spoken_number(when.day)+'日。')
            chunks.append(('今天' if when.date()==today.date() else '')+spoken_number(when.hour)+'点'+spoken_number(when.minute)+'分开始。')
        except (ValueError,OverflowError,OSError):chunks.append(PROMPTS['old_time_unknown'])
    else:chunks.append(PROMPTS['old_time_unknown'])
    return tuple([PROMPTS['old_goal'],*chunks])


def reference_mention(compact):
    return bool(any(word in compact for word in ('参考图','照片里','图片里','图里','图中'))
        or re.search(r'(?:和|跟|与)(?:这张|那张|上传的|已选的)?(?:照片|图片)(?:一样|相似)',compact))


def parse_explicit_manual(text):
    """A complete manual plan only; object requests must reach the model.

    The legacy parser recognizes action substrings in longer speech. Require
    every character to belong to explicit manual grammar before using it.
    """
    from .vision import parse_vision_command
    compact=re.sub(r'[\s，。！？,.!?、;；:：]','',text).replace('向佐','向左')
    number=r'[0-9零〇一二两三四五六七八九十百]+'
    motion=r'(?:向|往)?[左右上下](?:转动|转|移动|移)?'+number+r'度?'
    photo=r'(?:拍照|照相|拍(?:一张|张|个)?照片|拍一张|拍张)'
    clause=r'(?:摄像头|镜头|云台)?(?:'+motion+r'|回中|归位|复位|回正|'+photo+r')'
    if not re.fullmatch(r'(?:请|帮我|麻烦)?'+clause+r'(?:(?:然后|接着|之后|并|再)?'+clause+r')*',compact):
        return None
    return parse_vision_command(text)


def is_refresh_command(text):
    """A complete affirmative four-syllable recovery command, tones ignored."""
    if non_command_context(text):return False
    if re.search(r'不要|不用|不想|别|是否|能否|吗|么|[?？]',text):return False
    compact=re.sub(r'[\s，。！？,.!?、;；:：]','',text)
    compact=re.sub(r'^(?:请|帮我|麻烦)','',compact)
    if len(compact)!=4:return False
    from pypinyin import lazy_pinyin
    syllables=lazy_pinyin(compact)
    return all(actual in allowed for actual,allowed in zip(syllables,
        ({'shua','sua'},{'xin','xing'},{'ren','reng'},{'wu'}))) and len(syllables)==4


def parse_control_intent(text):
    """Only deterministic controls, explicit refusal and reference selection."""
    if non_command_context(text):return None
    if is_refresh_command(text):return {'action':'refresh'}
    compact=re.sub(r'[\s，。！？,.!?、;；:：]','',text)
    controls={'停止':'stop','结束':'stop','暂停':'pause','继续':'resume',
              '停止任务':'stop','结束任务':'stop','停止视觉任务':'stop','暂停任务':'pause','继续任务':'resume',
              '恢复任务':'resume','手动接管':'takeover','开始参考图任务':'start_selected',
              '开始已选任务':'start_selected','执行当前视觉任务':'start_selected'}
    if compact in controls:
        result={'action':controls[compact]}
        if result['action']=='start_selected':result['reference_only']=compact=='开始参考图任务'
        return result
    camera=re.fullmatch(r'(?:请|帮我|麻烦)?(打开|开启|启动|关闭|关掉)(?:相机|摄像头|镜头)',compact)
    if camera:return {'action':'camera_off' if camera[1] in ('关闭','关掉') else 'camera_on'}
    if (any(word in compact for word in ('不要','不用','不想','不准','不必','取消','不向','不往','不转','不拍','不找'))
            or compact=='别' or re.search(r'(?<![识特])别(?:再|继续|帮|给|替|把|找|寻|搜|识|定|拍|照|转|移|动|开|关|回|对|居|执行|启动|开始|恢复|扫描)',compact)):
        return {'clarification':PROMPTS['negated']}
    if any(word in compact for word in ('同一个人','是谁','头像','本人')):
        return {'clarification':PROMPTS['identity_unsupported']}
    reference=reference_mention(compact)
    search=r'(?:寻找|搜索|搜寻|找到|找出|识别|定位|找)'
    explicit_reference_request=re.match(r'(?:请|帮我|麻烦)?(?:'+search+r'|(?:按|根据).+'+search+r')',compact)
    if reference and explicit_reference_request and not re.search(r'是否|能否|吗|么',compact):
        return {'action':'start_selected','reference_only':True}
    return None


def validate_resolved_intent(value):
    """Validate only data goals; model outputs cannot contain motion/lease data."""
    if value is None:return None
    if not isinstance(value,dict):raise ValueError('invalid intent')
    if set(value)=={'clarification'}:
        if value['clarification'] not in (INTENT_CLARIFY,PROMPTS['repeat'],PROMPTS['negated'],PROMPTS['identity_unsupported']):
            raise ValueError('invalid clarification')
        return dict(value)
    if 'action' in value:
        action=value['action']
        if action not in ('camera_on','camera_off','start_selected','pause','resume','stop','takeover'):
            raise ValueError('invalid action')
        if set(value)-{'action','reference_only'} or ('reference_only' in value and (action!='start_selected' or type(value['reference_only']) is not bool)):
            raise ValueError('invalid action fields')
        return dict(value)
    required={'description','target_kind','quantity','match_mode','framing_version','execution_mode'}
    if set(value)-required-{'target_count'} or not required<=set(value):raise ValueError('invalid goal fields')
    if (not isinstance(value['description'],str) or not 1<=len(value['description'].strip())<=1000
            or any(word in value['description'] for word in ('同一个人','是谁','头像','本人'))
            or value['target_kind'] not in ('other','person','face','bottle','red_balloon')
            or value['quantity'] not in ('single','all') or value['match_mode']!='category'
            or type(value['framing_version']) is not int or value['framing_version']!=2
            or value['execution_mode']!='scan_then_align'):
        raise ValueError('invalid goal')
    count=value.get('target_count')
    if count is not None and (type(count) is not int or not 1<=count<=64):raise ValueError('invalid count')
    if value['quantity']=='single' and count not in (None,1):raise ValueError('conflicting count')
    if value['quantity']=='all' and count==1:raise ValueError('conflicting count')
    result={**value,'description':value['description'].strip()}
    if value['quantity']=='single':result['target_count']=1
    return result


def parse_task_intent(text):
    if non_command_context(text):return None
    control=parse_control_intent(text)
    if control:return control
    compact = re.sub(r'[\s，。！？,.!?、;；:：]', '', text)
    if reference_mention(compact):return None
    if compact in ('开始参考图任务','开始已选任务','执行当前视觉任务'):
        return {'action':'start_selected', 'reference_only': compact=='开始参考图任务'}
    for phrase, action in [('停止任务', 'stop'), ('停止视觉任务', 'stop'), ('暂停任务', 'pause'),
                           ('继续任务', 'resume'), ('恢复任务', 'resume'), ('手动接管', 'takeover')]:
        if compact == phrase:return {'action': action}
    # “识别” and “特别” contain 别 without expressing a negative command.
    if (any(word in compact for word in ('不要','不用','不想','不准','不必','取消','不向','不往','不转','不拍','不找'))
            or compact == '别' or re.search(r'(?<![识特])别(?:再|继续|帮|给|替|把|找|寻|搜|识|定|拍|照|转|移|动|开|关|回|对|居|执行|启动|开始|恢复|扫描)', compact)):
        return {'clarification':PROMPTS['negated']}
    verb = re.search(r'寻找|搜索|搜寻|找到|找出|识别|定位|找', compact)
    if not verb:return None
    if any(word in compact for word in ('或者','还是','好像','似乎','可能','不知道','要不')):
        return {'clarification':PROMPTS['repeat']}
    if any(word in compact for word in ('同一个人','是谁','头像','本人')):
        return {'clarification':'不支持通过头像确认人物身份；可以找匿名人脸，或按参考图查找物品。'}
    # No extra language-model classification call. Ordinary people requests
    # use visible bodies; only an explicit face request requires a face region.
    description=compact[verb.end():]
    description=re.sub(r'^(一下|一找|一只|一个|一位|一瓶|一束|一盆|这间|这个)+','',description)
    description=re.split(r'在哪里|在哪儿|在哪|并|然后|接着|居中|对齐|拍照|开灯|关灯|回正',description,maxsplit=1)[0]
    description=description.strip('的呢吗呀吧')
    # A place/scope without a subject can be another fragment of an utterance.
    subject=re.sub(r'^(?:(?:在)?(?:这个|这间|整个|这|本)?(?:房间|屋子|屋|教室|客厅|办公室)(?:里面|里|内|中)?|的|所有|全部|全范围|一下|一找)+','',description)
    if not subject or subject in ('出','出来','来','到','一下','一找','那个','这个','东西','目标','什么','哪里','那边','这边'):
        return {'clarification':PROMPTS['repeat']}
    human=(any(word in compact for word in ('人脸','男人','女人','男生','女生','男孩','女孩','小朋友','小孩','老人','帅哥','美女','老师','同学','找人','一个人','那个人','所有人','全部人','人体'))
           or bool(re.search(r'(?:所有|全部)的人|(?:房间|屋子|屋)(?:里面|里|内|中)?的人', description))
           or description in ('人','人们'))
    kind=(('face' if '人脸' in description else 'person') if human else 'red_balloon' if any(w in compact for w in ('红气球','红色气球'))
          else 'bottle' if any(w in compact for w in ('水瓶','瓶水','瓶子')) else 'other')
    all_targets=any(w in compact for w in ('全部','所有','全范围'))
    explicit_single=bool(re.search(r'(?:一个|一只|一瓶|一束|一盆|一位|单个|只拍一个|只找一个)',compact))
    if (all_targets and explicit_single) or re.search(r'[二两三四五六七八九十百\d]+(?:个|只|瓶|束|盆|位)',compact):
        return {'clarification':PROMPTS['repeat']}
    if human:description='人脸' if kind=='face' else '人体'
    return {'description':description,'target_kind':kind,'quantity':'single' if explicit_single else 'all',
            'match_mode':'category','framing_version':2,
            'execution_mode':'scan_then_align'}


class VisionClient:
    def __init__(self, transport=None, speech_http=None):
        from .visibot_http import SpeechHTTP
        self.speech_http=speech_http if speech_http is not None else SpeechHTTP(transport)
        self.control_http=SpeechHTTP(transport);self.stop_http=SpeechHTTP(transport)
        self._owns_speech_http=speech_http is None
        self.url = os.environ.get('VISION_OWNER_URL', 'http://127.0.0.1:8765').rstrip('/')
        self.token = os.environ.get('VISION_WEB_TOKEN', '')
        self.device_id = os.environ.get('VISION_DEVICE_ID', 'camera')
        self.transport = transport
        self.last_error = None
        self.session_lock=RLock();self.pending_goal=None;self.pending_version=0
        self.messages=Queue()
        self.watch_epoch=0
        self.terminal_epoch=None
        self.watching_task=False
        self._watch_cancel=Event();self.watched_id=None;self._watch_lock=RLock()
        self.client_id="voice-"+uuid.uuid4().hex
        self.voice_epoch=0;self.dispatch_context=local()
        self._lease_lock=RLock();self._lease_generation=0

    def close(self):
        self._watch_cancel.set()
        self.control_http.close();self.stop_http.close()
        if self._owns_speech_http:self.speech_http.close()

    @contextmanager
    def dispatch_scope(self,guard,epoch):
        previous=getattr(self.dispatch_context,'value',None)
        self.dispatch_context.value=(guard,epoch)
        try:yield
        finally:self.dispatch_context.value=previous

    def request(self, method, path, body=None):
        context=getattr(self.dispatch_context,'value',None)
        if context and context[0] is not None and not context[0]():
            raise VisionControlError('指令已失效，请重新下达。')
        if len(self.token) < 16:
            raise RuntimeError('统一控制凭证未配置')
        headers={'Authorization':'Bearer '+self.token,'X-Vision-Device':self.device_id,'X-Vision-Client':self.client_id}
        if method.upper() not in ('GET','HEAD'):
            headers['X-Vision-Voice-Epoch']=str(context[1] if context and context[1] is not None else self.voice_epoch)
        cleanup=method.upper()=='POST' and path=='/api/operator' and body=={'release':True}
        timeout=2 if cleanup else getattr(self.dispatch_context,'timeout',65)
        deadline=getattr(self.dispatch_context,'deadline',None)
        if deadline is not None:
            remaining=deadline-time.monotonic()
            if remaining<=0:raise TimeoutError('监控重连时限已到')
            timeout=min(timeout,remaining)
        stopping=(method.upper()=='POST' and (path=='/api/stop' or
                  (path.endswith('/control') and isinstance(body,dict) and body.get('action')=='stop')))
        pool=self.stop_http if stopping else self.control_http
        with pool.connection() as client:
            response = client.request(method, self.url + path, json=body, headers=headers,
                                      timeout=httpx.Timeout(timeout,connect=min(timeout,3),pool=min(timeout,1)))
            if response.status_code==409:
                raise VisionControlError(PROMPTS['control_busy'])
            if response.status_code >= 300:
                raise RuntimeError('统一控制服务未确认操作，请刷新状态，不会转为本地执行')
            result = response.json()
            if not isinstance(result, dict):
                raise RuntimeError('统一控制服务返回数据无效')
            return result

    def resolve_intent(self,text):
        """Resolve an authorized utterance with the device-only server model.

        Explicit controls remain local. Arbitrary object/quantity extraction
        never falls back to a guessed local task after a provider failure.
        """
        if not isinstance(text,str) or not 1<=len(text.strip())<=1000:raise ValueError('invalid intent text')
        if non_command_context(text):return None
        replacement=parse_replacement(text)
        if replacement:
            if replacement.get('use_pending'):return {'action':'replace_pending'}
            resolved=self.resolve_intent(replacement['text'])
            if resolved is None or resolved.get('clarification'):return resolved
            if 'action' in resolved or 'manual' in resolved:return {'clarification':INTENT_CLARIFY}
            return {'handoff_goal':validate_resolved_intent(resolved)}
        local=parse_control_intent(text)
        if local:return local
        manual=parse_explicit_manual(text)
        if manual:return {'manual':manual}
        context=getattr(self.dispatch_context,'value',None)
        def check():
            if context and context[0] is not None and not context[0]():raise VisionControlError('指令已失效，请重新下达。')
        check()
        base=os.environ.get('VISIBOT_SPEECH_URL','').rstrip('/')
        token=os.environ.get('VISIBOT_SPEECH_TOKEN','')
        if not base or len(token)<16:raise RuntimeError(INTENT_UNAVAILABLE)
        with self.speech_http.connection() as client:
            response=client.post(base+'/speech/intent',headers={'Authorization':'Bearer '+token,'X-Vision-Device':self.device_id},json={'text':text})
            check();response.raise_for_status()
            if len(response.content)>16384:raise ValueError('intent response too large')
            result=response.json()
            if not isinstance(result,dict) or set(result)-{'intent','provider'} or 'intent' not in result:raise ValueError('invalid intent response')
            if isinstance(result['intent'],dict) and ('action' in result['intent'] or 'manual' in result['intent']):
                raise ValueError('server cannot supply controls')
            return validate_resolved_intent(result['intent'])

    @staticmethod
    def pending_guidance(state):
        key={'queued':'pending_queued','running':'pending_running','paused':'pending_paused',
             'stopping':'pending_stopping','interrupted':'pending_interrupted',
             'awaiting_confirmation':'pending_confirmation'}.get(state)
        return PROMPTS[key] if key else PROMPTS['need_stop']

    def conflict_guidance(self):
        # Only trusted state selects a fixed prompt; never speak upstream text.
        previous=getattr(self.dispatch_context,'timeout',65)
        self.dispatch_context.timeout=2
        try:
            status=getattr(self.dispatch_context,'conflict_status',None)
            if status is None:status=self.request('GET','/api/status')
            self.dispatch_context.conflict_status=status
            active=status.get('active_task')
            if isinstance(active,dict) and active.get('state'):
                return self.pending_guidance(active['state'])
            if status.get('operation_in_progress'):return PROMPTS['busy']
            operator=status.get('operator',{})
            if operator.get('occupied') and not operator.get('operator'):
                return PROMPTS['controller_busy']
        except Exception:pass
        finally:self.dispatch_context.timeout=previous
        return PROMPTS['control_busy']

    def clear_pending_goal(self):
        with self.session_lock:
            self.check_current()
            self.pending_version+=1;self.pending_goal=None

    def _connection_identity(self):
        # Retained intent is local to one device/credential/client. Keep only
        # a credential digest in the snapshot, never another plaintext copy.
        return (self.url,self.device_id,self.client_id,hashlib.sha256(self.token.encode()).hexdigest())

    def _get_pending_goal(self):
        with self.session_lock:
            self.check_current()
            if self.pending_goal is not None and self.pending_goal['connection']!=self._connection_identity():
                self.pending_version+=1;self.pending_goal=None
                return None,False
            if self.pending_goal is not None and time.monotonic()>=self.pending_goal['expires_at']:
                self.pending_version+=1;self.pending_goal=None
                return None,True
            return copy.deepcopy(self.pending_goal),False

    def _retain_goal(self,intent,active,*,connection):
        """Store only this validated goal and the exact trusted old snapshot."""
        if (not isinstance(active,dict) or not isinstance(active.get('task_id'),str)
                or type(active.get('generation')) is not int or active['generation']<1):return None
        sentences=goal_sentences(active)
        if sentences is None:return None
        goal=validate_resolved_intent(intent)
        if not goal or 'action' in goal or 'clarification' in goal:return None
        with self.session_lock:
            self.check_current()
            if connection!=self._connection_identity():return None
            self.pending_version+=1
            self.pending_goal={'version':self.pending_version,'goal':copy.deepcopy(goal),
                'old_task':copy.deepcopy(active),'expires_at':time.monotonic()+120,
                'connection':connection,
                'handoff_request_id':None,'new_goal_request_id':None}
        return VoiceReply(self.pending_guidance(active['state']),
            (*sentences,self.pending_guidance(active['state']),PROMPTS['pending_saved'],PROMPTS['replace_hint']),keep_session=True)

    def _retain_conflicting_goal(self,intent,active=None):
        try:
            self.check_current()
            connection=self._connection_identity()
            if active is None:
                status=getattr(self.dispatch_context,'conflict_status',None)
                if status is None:status=self.request('GET','/api/status')
                self.dispatch_context.conflict_status=status
                active=status.get('active_task')
            return self._retain_goal(intent,active,connection=connection)
        except (httpx.HTTPError,RuntimeError,ValueError,KeyError,TypeError):return None

    def replace_pending_goal(self,new_goal=None,progress=None):
        pending,expired=self._get_pending_goal()
        if pending is None and new_goal is not None:
            # A complete new goal plus explicit old-task cancellation does not
            # require the user to first repeat a blocked find request.
            retained=self._retain_conflicting_goal(validate_resolved_intent(new_goal))
            if retained is not None:pending,expired=self._get_pending_goal()
        if pending is None:return PROMPTS['pending_expired'] if expired else PROMPTS['pending_missing']
        if new_goal is not None:
            # A fresh explicit replacement goal supersedes retained data only
            # before an unknown handoff has been sent; never replay writes.
            if pending['handoff_request_id'] is not None:return PROMPTS['handoff_unknown']
            goal=validate_resolved_intent(new_goal)
            with self.session_lock:
                self.check_current()
                if not self.pending_goal or self.pending_goal['version']!=pending['version']:return PROMPTS['handoff_changed']
                self.pending_version+=1
                self.pending_goal={**self.pending_goal,'version':self.pending_version,'goal':copy.deepcopy(goal),'expires_at':time.monotonic()+120}
                pending=copy.deepcopy(self.pending_goal)
        def current():
            self.check_current()
            with self.session_lock:
                return (self.pending_goal is not None and self.pending_goal['version']==pending['version']
                        and pending['connection']==self._connection_identity()
                        and time.monotonic()<self.pending_goal['expires_at'])
        old=pending['old_task'];request_id=pending['handoff_request_id'];receipt=None
        if request_id is None:
            request_id=uuid.uuid4().hex;goal_request_id=uuid.uuid4().hex
            with self.session_lock:
                if not current():return PROMPTS['handoff_changed']
                self.pending_goal['handoff_request_id']=request_id;self.pending_goal['new_goal_request_id']=goal_request_id
            # Watchers already check their epoch while holding _watch_lock.
            # Keep that lock order before session/guard, never the reverse.
            with self._watch_lock,self.session_lock:
                if not current():return PROMPTS['handoff_changed']
                self._cancel_monitor()
                if progress is not None:progress(PROMPTS['stopping'])
            payload={'request_id':request_id,'old_task_id':old['task_id'],'expected_generation':old['generation'],
                     'new_goal':{'request_id':goal_request_id,**pending['goal']}}
            try:receipt=self.request('POST','/api/task-handoffs',payload)
            except VisionControlError:
                # A definite 409 did not authorize cancellation. Re-read the
                # blocker, but require another explicit instruction next time.
                if current():
                    reply=self._retain_conflicting_goal(pending['goal'])
                    return reply or PROMPTS['handoff_changed']
                return PROMPTS['handoff_changed']
            except (httpx.HTTPError,RuntimeError,ValueError,KeyError):pass
        deadline=time.monotonic()+getattr(self,'handoff_wait_seconds',32.)
        previous=getattr(self.dispatch_context,'timeout',65);self.dispatch_context.timeout=3;next_renew=0.
        try:
            while current() and time.monotonic()<deadline:
                if receipt is not None:
                    if receipt.get('request_id')!=request_id or receipt.get('phase') not in ('waiting','started','blocked'):
                        raise ValueError('invalid handoff receipt')
                    if receipt['phase']=='started':
                        ident=receipt.get('new_task_id');generation=receipt.get('new_generation')
                        if not isinstance(ident,str) or type(generation) is not int or generation<1:raise ValueError('invalid started receipt')
                        with self.session_lock:
                            if not current():return PROMPTS['handoff_changed']
                            self.dispatch_context.watch_generation=generation
                            self.dispatch_context.watch_expected_epoch=self.watch_epoch
                            self.pending_version+=1;self.pending_goal=None
                        self.watch(ident)
                        return accepted_goal(pending['goal']['description'],pending['goal']['quantity'])
                    if receipt['phase']=='blocked':
                        with self.session_lock:
                            if current():
                                # Keep diagnostic receipt so a later phrase
                                # cannot silently issue a second cancellation.
                                self.pending_goal['blocked']=True
                        return PROMPTS['handoff_blocked']
                    # The backend transferred this tenure once. Only renew,
                    # never ordinary acquire/reclaim while its worker waits.
                    if time.monotonic()>=next_renew:
                        with self._lease_lock:
                            renewal=self.request('POST','/api/operator',{'renew':True})
                            if renewal.get('operator') is not True:return PROMPTS['handoff_blocked']
                            self._lease_generation+=1
                            self.dispatch_context.lease_generation=self._lease_generation
                        next_renew=time.monotonic()+3
                if not current():return PROMPTS['handoff_changed']
                try:receipt=self.request('GET','/api/task-handoffs/'+request_id)
                except (httpx.HTTPError,RuntimeError,ValueError,KeyError):receipt=None
                if receipt is None or receipt.get('phase')=='waiting':
                    # Short waits are cancellable by the next epoch; no owner
                    # or session lock is held across IO or waiting.
                    time.sleep(getattr(self,'handoff_poll_seconds',.2))
            return PROMPTS['handoff_unknown']
        finally:self.dispatch_context.timeout=previous

    def _cancel_unstarted(self,created,current):
        # Use only this call's original create response, never history/latest.
        if (created.get('state')!='queued' or current.get('state')!='queued'
                or type(created.get('generation')) is not int
                or current.get('generation')!=created['generation']
                or not created.get('events') or current.get('events')!=created['events']
                or any(e.get('kind')!='created' for e in created['events'])):
            return False
        revision=created['events'][-1].get('sequence')
        if type(revision) is not int:return False
        result=self.request('POST','/api/tasks/'+created['task_id']+'/control',{
            'request_id':uuid.uuid4().hex,'action':'cancel_unstarted',
            'expected_generation':created['generation'],'expected_revision':revision})
        return result.get('state')=='stopped'

    def reconcile_created(self,created,expected_watch_epoch):
        previous=getattr(self.dispatch_context,'timeout',65)
        self.dispatch_context.timeout=3
        def valid():
            context=getattr(self.dispatch_context,'value',None)
            return (expected_watch_epoch==self.watch_epoch
                    and (not context or context[0] is None or context[0]()))
        try:
            if not valid():return False
            current=self.request('GET','/api/tasks/'+created['task_id'])
            if not valid():return False
            if current.get('state')=='running' and current.get('generation')==created.get('generation'):
                self.dispatch_context.watch_generation=created.get('generation')
                self.dispatch_context.watch_expected_epoch=expected_watch_epoch
                self.watch(created['task_id'])
                return True
            self._cancel_unstarted(created,current)
        except Exception:
            # A read/cleanup failure cannot authorize a stop or a start replay.
            if not valid():return False
            LOG.info('视觉启动收尾未确认；保留任务并有限查询')
            self.dispatch_context.watch_generation=created.get('generation')
            self.dispatch_context.watch_expected_epoch=expected_watch_epoch
            self.watch(created['task_id'],created_task=created)
        finally:self.dispatch_context.timeout=previous
        return False

    def _cancel_monitor(self):
        with self._watch_lock:
            self._watch_cancel.set()
            self.watch_epoch+=1
            return self.watch_epoch

    def _watch_wait(self,event,delay):
        return event.wait(delay)

    def renew_control(self,epoch,generation):
        with self._lease_lock:
            if epoch!=self.watch_epoch:
                raise ControlLeaseLost(PROMPTS['connection_lost'])
            result=self.request('POST','/api/operator',{'renew':True})
            if epoch!=self.watch_epoch:raise ControlLeaseLost(PROMPTS['connection_lost'])
            if result.get('operator') is not True:
                raise ControlLeaseLost(PROMPTS['controller_busy'] if result.get('occupied') else PROMPTS['connection_lost'])
            self._lease_generation+=1
            return self._lease_generation

    def acquire_control(self):
        with self._lease_lock:
            result=self.request('POST','/api/operator',{})
            if result.get('operator') is not True:
                raise VisionControlError(self.conflict_guidance())
            self._lease_generation+=1
            self.dispatch_context.lease_generation=self._lease_generation

    def release_idle_control(self,generation):
        """Best effort: release only this claim, with server-side idle checks.

        A new local claim fences old finalizers/watchers. The owner endpoint
        additionally refuses unfinished tasks/actions and never releases a
        foreign controller. Cleanup failure cannot change a business result.
        """
        if generation is None:return
        # Never delay an emergency-stop reply behind a slow claim/renewal.
        if not self._lease_lock.acquire(blocking=False):return
        try:
            if generation!=self._lease_generation:return
            try:
                result=self.request('POST','/api/operator',{'release':True})
                if result.get('operator') is False:self._lease_generation+=1
            except Exception as exc:
                LOG.debug('视觉空闲控制权释放未确认 type=%s',type(exc).__name__)
        finally:self._lease_lock.release()

    def close_idle_camera(self,generation):
        """Best-effort camera shutdown fenced to this exact idle voice lease.

        A terminal watcher can race a new voice command or another controller.
        Close only while the old lease is still current and the authoritative
        status confirms there is no task/action, the lamp is off, and this
        client still owns control. A failed cleanup never changes the task
        result; the next command will explicitly prepare the camera again.
        """
        if generation is None:return False
        if not self._lease_lock.acquire(blocking=False):return False
        try:
            if generation!=self._lease_generation:return False
            try:
                status=self.request('GET','/api/status')
                operator=status.get('operator') or {}
                if (operator.get('operator') is not True
                        or status.get('active_task') is not None
                        or status.get('operation_in_progress') is not False
                        or status.get('lights_on') is not False):
                    return False
                if status.get('camera_active') is not True:return True
                result=self.request('POST','/api/camera',{'on':False})
                return result.get('camera_active') is False
            except Exception as exc:
                LOG.debug('视觉空闲相机关闭未确认 type=%s',type(exc).__name__)
                return False
        finally:self._lease_lock.release()

    @staticmethod
    def _idle_position_safe(status):
        """Only a boot-confirmed pose and saved in-range center permit motion."""
        if status.get('execution_ready') is not True or status.get('calibrated') is not True:
            return False
        current=(status.get('x'),status.get('y'))
        home=status.get('default_center')
        limits=status.get('calibration')
        number=lambda value:type(value) in (int,float) and math.isfinite(value)
        if (not all(map(number,current)) or not isinstance(home,dict)
                or not all(number(home.get(axis)) for axis in ('x','y')) or not isinstance(limits,dict)):
            return False
        try:
            return (limits['x_min']<=current[0]<=limits['x_max']
                    and limits['y_min']<=current[1]<=limits['y_max']
                    and limits['x_min']<=home['x']<=limits['x_max']
                    and limits['y_min']<=home['y']<=limits['y_max'])
        except (KeyError,TypeError):
            return False

    @staticmethod
    def _idle_light_settled(task):
        progress=task.get('paired_scan') or {}
        token=progress.get('signal_token')
        if not token:return True
        result=(progress.get('signal_results') or {}).get(progress.get('signal_target'))
        return isinstance(result,dict) and result.get('off_confirmed') is True

    def _idle_command(self,steps):
        result=self.request('POST','/api/commands',{
            'request_id':uuid.uuid4().hex,'expires_at':time.time()+15,'steps':steps})
        if result.get('ok') is not True:raise VisionControlError(PROMPTS['operation_error'])
        return result

    def refresh_task(self):
        """Cancel one observed round, settle, re-read position, then await a NEW goal.

        Never replays an old pending goal or an uncertain write. Conditional
        stop cannot cancel a restarted round. An idle-only transfer acquires
        control after settlement; every later action retains owner/epoch gates.
        """
        from .vision_startup import MESSAGES
        self.last_error=None
        self.clear_pending_goal();self._cancel_monitor()
        with self._watch_lock:
            self.watching_task=False;self.watched_id=None;self.terminal_epoch=None
            while self.poll_message() is not None:pass
        lease_generation=None
        try:
            status=self.request('GET','/api/status')
            active=status.get('active_task');ident=None
            if active:
                ident=active['task_id'];generation=active['generation']
                self.request('POST','/api/tasks/'+ident+'/control',{
                    'request_id':uuid.uuid4().hex,'action':'stop','expected_generation':generation})
            deadline=time.monotonic()+getattr(self,'refresh_settle_seconds',25.);delay=.1
            while True:
                self.check_current()
                status=self.request('GET','/api/status')
                active=status.get('active_task')
                if active and (active.get('task_id')!=ident or active.get('state')!='stopping'):
                    raise VisionControlError(PROMPTS['control_busy'])
                if not active and status.get('operation_in_progress') is False:break
                if time.monotonic()>=deadline:raise VisionControlError(PROMPTS['pending_stopping'])
                self._watch_wait(Event(),min(delay,max(0,deadline-time.monotonic())))
                delay=min(.8,delay*2)
            # Explicit refresh authorizes transfer only after all work is idle.
            # The server rechecks task/action state under its ownership locks.
            with self._lease_lock:
                result=self.request('POST','/api/operator',{'idle_takeover':True})
                if result.get('operator') is not True:raise VisionControlError(PROMPTS['controller_busy'])
                self._lease_generation+=1;lease_generation=self._lease_generation
            status=self.request('GET','/api/status')
            if (status.get('active_task') or status.get('operation_in_progress') is not False
                    or (status.get('operator') or {}).get('operator') is not True):
                raise VisionControlError(PROMPTS['control_busy'])
            if status.get('lights_on') is not False:
                self._idle_command([{'action':'lights','on':False}])
                status=self.request('GET','/api/status')
                if status.get('lights_on') is not False:raise VisionControlError(PROMPTS['light_error'])
            # Re-read even a previously ready pose: refresh must not rely on
            # a failed movement's old software coordinates. No motion here.
            self.request('POST','/api/startup-check')
            status=self.request('GET','/api/status')
            if not self._idle_position_safe(status):
                code=(status.get('startup_check') or {}).get('code')
                raise VisionControlError(MESSAGES.get(code,PROMPTS['not_ready'])
                    if code not in ('ready','checking') else PROMPTS['not_ready'])
            if (status.get('active_task') or status.get('operation_in_progress') is not False
                    or status.get('lights_on') is not False
                    or (status.get('operator') or {}).get('operator') is not True):
                raise VisionControlError(PROMPTS['control_busy'])
            home=status['default_center']
            if (status['x'],status['y'])!=(home['x'],home['y']):
                self._idle_command([{'action':'move','direction':'center','angle':0}])
            status=self.request('GET','/api/status')
            if (not self._idle_position_safe(status) or status.get('active_task')
                    or status.get('operation_in_progress') is not False or status.get('lights_on') is not False
                    or (status.get('x'),status.get('y'))!=(home['x'],home['y'])):
                raise VisionControlError(PROMPTS['operation_error'])
            self.close_idle_camera(lease_generation)
            return VoiceReply(REFRESH_READY,(REFRESH_READY,),keep_session=True)
        except VisionControlError as exc:
            self.last_error=str(exc)
            return self.last_error
        except (httpx.HTTPError,RuntimeError,ValueError,KeyError,TypeError):
            self.last_error=PROMPTS['operation_error'];return self.last_error
        finally:self.release_idle_control(lease_generation)

    def idle_timeout_recover(self):
        """Stop only this voice watch, settle light/action state, then center.

        A timeout is not a takeover. A different task/controller is left alone.
        After an owned stop, motion is allowed only after the exact task is
        terminal, no hardware call is in flight, the lamp is confirmed off and
        the current pose plus saved center are still boot-trusted and in range.
        """
        self.last_error=None
        self.clear_pending_goal()
        watched_id=self.watched_id if self.watching_task is True else None
        stop_sent=False;lease_generation=None
        try:
            status=self.request('GET','/api/status')
            active=status.get('active_task')
            if active:
                if (not watched_id or active.get('task_id')!=watched_id
                        or (status.get('operator') or {}).get('operator') is not True):
                    return PROMPTS['controller_busy']
            task=None
            if watched_id:
                task=self.request('GET','/api/tasks/'+watched_id)
                if task.get('state') in ('queued','running','paused','stopping','interrupted','awaiting_confirmation'):
                    # Status and task reads are separate HTTP snapshots. Recheck
                    # immediately before stop so a later restart/owner cannot be
                    # mistaken for the old voice-owned round.
                    status=self.request('GET','/api/status')
                    active=status.get('active_task')
                    if (not active or active.get('task_id')!=watched_id
                            or active.get('generation')!=task.get('generation')
                            or (status.get('operator') or {}).get('operator') is not True):
                        return PROMPTS['controller_busy']
                    self._cancel_monitor()
                    task=self.request('POST','/api/tasks/'+watched_id+'/control',{
                        'request_id':uuid.uuid4().hex,'action':'stop'})
                    stop_sent=True
                else:
                    self._cancel_monitor()

            deadline=time.monotonic()+getattr(self,'idle_settle_seconds',25.)
            settle_event=Event()
            while watched_id and stop_sent:
                task=self.request('GET','/api/tasks/'+watched_id)
                status=self.request('GET','/api/status')
                task_terminal=task.get('state') in ('stopped','completed','failed','deleted')
                no_action=status.get('operation_in_progress') is False
                if task_terminal and no_action and self._idle_light_settled(task):break
                if time.monotonic()>=deadline:
                    LOG.warning('视觉空闲超时停止收尾未确认 task_id=%s',watched_id)
                    return PROMPTS['operation_error']
                self._watch_wait(settle_event,min(.1,max(0,deadline-time.monotonic())))

            # A stopped worker may have released ownership. Reclaim normally;
            # never use takeover, and recheck the complete safety snapshot.
            self.acquire_control();lease_generation=self.dispatch_context.lease_generation
            status=self.request('GET','/api/status')
            if status.get('active_task') or status.get('operation_in_progress') is not False:
                return PROMPTS['control_busy']
            if status.get('lights_on') is not False:
                self._idle_command([{'action':'lights','on':False}])
                status=self.request('GET','/api/status')
                if status.get('lights_on') is not False or status.get('operation_in_progress') is not False:
                    return PROMPTS['light_error']
            if not self._idle_position_safe(status):return PROMPTS['not_ready']
            home=status['default_center']
            if (status['x'],status['y'])!=(home['x'],home['y']):
                self._idle_command([{'action':'move','direction':'center','angle':0}])
                status=self.request('GET','/api/status')
                if ((status.get('x'),status.get('y'))!=(home['x'],home['y'])
                        or status.get('calibrated') is not True
                        or status.get('lights_on') is not False
                        or status.get('operation_in_progress') is not False):
                    return PROMPTS['operation_error']
            self.close_idle_camera(lease_generation)
            return PROMPTS['manual_done']
        except VisionControlError as exc:
            LOG.info('视觉空闲超时收尾未受理 reason=%s',type(exc).__name__)
            return str(exc) if str(exc) in PROMPTS.values() else PROMPTS['operation_error']
        except (httpx.HTTPError,RuntimeError,ValueError,KeyError,TypeError,TimeoutError) as exc:
            LOG.warning('视觉空闲超时收尾未确认 type=%s',type(exc).__name__)
            return PROMPTS['operation_error']
        finally:
            if watched_id:
                with self._watch_lock:
                    self.watching_task=False;self.terminal_epoch=None;self.watched_id=None
            self.release_idle_control(lease_generation)

    def check_current(self):
        context=getattr(self.dispatch_context,'value',None)
        if context and context[0] is not None and not context[0]():
            raise VisionControlError(PROMPTS['stopped'])

    def wait_startup_ready(self,status):
        from .vision_startup import MESSAGES
        deadline=time.monotonic()+8.
        while status.get('execution_ready') is not True:
            self.check_current()
            startup=status.get('startup_check') or {}
            if startup.get('state')!='checking' or time.monotonic()>=deadline:
                message=MESSAGES.get(startup.get('code'),PROMPTS['not_ready'])
                raise VisionControlError(message)
            time.sleep(.1)
            self.check_current()
            status=self.request('GET','/api/status')
        return status

    def prepare_camera(self, *, require_motion=True):
        """Camera preparation is bounded and never establishes motor position."""
        self.check_current()
        status=self.request('GET','/api/status')
        if require_motion:status=self.wait_startup_ready(status)
        if status.get('camera_active') is not True:
            try:status=self.request('POST','/api/camera',{'on':True})
            except VisionControlError:raise
            except (httpx.HTTPError,RuntimeError,ValueError):
                raise VisionControlError(PROMPTS['camera_open_failed']) from None
        deadline=time.monotonic()+getattr(self,'camera_wait_seconds',6.)
        delay=.1
        while True:
            self.check_current()
            if require_motion and status.get('execution_ready') is not True:
                raise VisionControlError(PROMPTS['not_ready'])
            if status.get('camera_active') is True and status.get('camera_fresh') is True:
                self.acquire_control()
                return status
            if time.monotonic()>=deadline:
                raise VisionControlError(PROMPTS['frame_unavailable'])
            time.sleep(min(delay,max(0,deadline-time.monotonic())))
            delay=min(.8,delay*2)
            self.check_current()
            self.acquire_control()
            status=self.request('GET','/api/status')

    def execute(self, command):
        self.last_error = None
        self.dispatch_context.lease_generation=None
        steps = command.get('steps') or [
            {'action': action, **({'direction': command.get('direction'), 'angle': command.get('angle', 0)} if action == 'move' else {})}
            for action in command['actions']]
        if any(step['action'] == 'analyze' for step in steps):
            self.last_error=PROMPTS['manual_unsupported']
            return self.last_error
        try:
            self.acquire_control()
            if any(step['action']=='move' for step in steps):
                status=self.request('GET','/api/status')
                status=self.wait_startup_ready(status)
            if any(step['action']=='capture' for step in steps):
                self.prepare_camera(require_motion=any(step['action']=='move' for step in steps))
            result = self.request('POST', '/api/commands', {
                'request_id': uuid.uuid4().hex, 'expires_at': time.time() + 15, 'steps': steps})
            return PROMPTS['manual_done']
        except VisionControlError as exc:
            self.last_error=self.conflict_guidance() if str(exc)==PROMPTS['control_busy'] else str(exc);return self.last_error
        except (httpx.HTTPError, RuntimeError, ValueError, KeyError):
            self.last_error = '视觉指令结果未确认，请刷新状态，不会自动重发或改为本地控制。'
            return self.last_error
        finally:self.release_idle_control(getattr(self.dispatch_context,'lease_generation',None))

    def task_text(self, text, intent=None,progress=None):
        self.last_error = None
        self.dispatch_context.lease_generation=None
        self.dispatch_context.conflict_status=None
        intent = parse_task_intent(text) if intent is None else intent
        if not intent:
            return PROMPTS['intent_clarify']
        if intent.get('clarification'):
            return intent['clarification']
        try:
            if 'handoff_goal' in intent:return self.replace_pending_goal(intent['handoff_goal'],progress=progress)
            if 'action' in intent:
                if intent['action']=='refresh':return self.refresh_task()
                if intent['action']=='replace_pending':return self.replace_pending_goal(progress=progress)
                if intent['action'] == 'stop':
                    self.clear_pending_goal()
                    stop_watch_epoch=self._cancel_monitor()
                    result = self.request('POST', '/api/stop', {'request_id':uuid.uuid4().hex})
                    with self._watch_lock:
                        self.check_current()
                        if stop_watch_epoch!=self.watch_epoch:return PROMPTS['stopping'] if result['stopping'] else PROMPTS['stopped']
                        if self._lease_generation:
                            self.dispatch_context.lease_generation=self._lease_generation
                        if result['stopping'] and self.watched_id:
                            self.dispatch_context.watch_expected_epoch=stop_watch_epoch
                            self.watch(self.watched_id,renew=False)
                        elif not result['stopping']:
                            self.watching_task=False;self.terminal_epoch=self.watch_epoch
                            while self.poll_message() is not None:pass
                    return PROMPTS['stopping'] if result['stopping'] else PROMPTS['stopped']
                if intent['action'] in ('camera_on','camera_off'):
                    self.acquire_control()
                    status=self.request('GET','/api/status')
                    if status.get('active_task') or status.get('operation_in_progress'):
                        raise VisionControlError(PROMPTS['need_stop'])
                    if intent['action']=='camera_on':
                        self.prepare_camera(require_motion=False)
                        return PROMPTS['camera_on']
                    result=self.request('POST','/api/camera',{'on':False})
                    if result.get('camera_active') is not False:raise VisionControlError(PROMPTS['operation_error'])
                    return PROMPTS['camera_closed']
                history = self.request('GET', '/api/tasks')['tasks']
                task = next((t for t in history if t['state'] in ('queued', 'running', 'paused', 'stopping', 'interrupted','awaiting_confirmation')), None)
                if not task:
                    return PROMPTS['no_task']
                action=intent['action']
                if action=='start_selected':
                    if intent.get('reference_only') and task.get('goal',{}).get('target_kind')!='reference':
                        raise VisionControlError(PROMPTS['reference_needed'])
                    if task['state']=='running':
                        raise VisionControlError(PROMPTS['busy'])
                    if task['state']=='awaiting_confirmation':
                        raise VisionControlError(PROMPTS['uncertain'])
                    action='resume' if task['state']=='paused' else 'restart' if task['state']=='interrupted' else 'start'
                if intent['action']!='takeover':self.acquire_control()
                if action in ('start','restart','resume'):self.prepare_camera()
                selected_epoch=self.watch_epoch
                try:
                    result = self.request('POST', '/api/tasks/' + task['task_id'] + '/control', {
                        'request_id': uuid.uuid4().hex, 'action': action,
                        **({'execution_mode':'scan_then_align'} if action in ('start','restart') else {})})
                except (httpx.HTTPError,RuntimeError,ValueError,KeyError):
                    if action in ('start','restart','resume'):
                        self.check_current()
                        self.dispatch_context.watch_generation=None
                        self.dispatch_context.watch_expected_epoch=selected_epoch
                        self.watch(task['task_id'])
                    raise
                if result['state']=='running':
                    self.dispatch_context.watch_generation=result.get('generation')
                    self.watch(result['task_id'])
                return (PROMPTS['stopping'] if result['state']=='stopping' else
                        PROMPTS['task_paused'] if result['state']=='paused' else
                        PROMPTS['task_resumed'] if result['state']=='running' else PROMPTS['stopped'])
            self.acquire_control()
            history=self.request('GET','/api/tasks')['tasks']
            active=next((t for t in history if t['state'] in ('queued','running','paused','stopping','interrupted','awaiting_confirmation')),None)
            if active:
                reply=self._retain_conflicting_goal(intent,active)
                if reply is not None:return reply
                raise VisionControlError(self.pending_guidance(active['state']))
            self.prepare_camera()
            recovery_epoch=self.watch_epoch
            task=self.request('POST', '/api/tasks', {'request_id': uuid.uuid4().hex, **intent})
            LOG.info('视觉任务已创建 task_id=%s kind=%s quantity=%s target_chars=%d',
                     task['task_id'], intent['target_kind'], intent['quantity'], len(intent['description']))
            task=copy.deepcopy(task)
            try:
                result=self.request('POST','/api/tasks/'+task['task_id']+'/control',{'request_id':uuid.uuid4().hex,'action':'start','execution_mode':'scan_then_align'})
            except (httpx.HTTPError,RuntimeError,ValueError,KeyError):
                if self.reconcile_created(task,recovery_epoch):return accepted_goal(intent['description'],intent['quantity'])
                raise
            if result['state']=='running':
                self.check_current()
                if recovery_epoch!=self.watch_epoch:raise VisionControlError(PROMPTS['stopped'])
                self.dispatch_context.watch_generation=result.get('generation')
                self.dispatch_context.watch_expected_epoch=recovery_epoch
                self.watch(task['task_id'])
            with self.session_lock:
                self.check_current();self.clear_pending_goal()
            return accepted_goal(intent['description'],intent['quantity'])
        except VisionControlError as exc:
            if ('action' not in intent and 'handoff_goal' not in intent
                    and 'description' in intent):
                reply=self._retain_conflicting_goal(intent)
                if reply is not None:
                    self.last_error=None;return reply
            self.last_error=self.conflict_guidance() if str(exc)==PROMPTS['control_busy'] else str(exc)
            key=next((key for key,value in PROMPTS.items() if value==self.last_error),'operation_error')
            LOG.info('视觉任务未受理 reason=%s',key)
            return self.last_error
        except (httpx.HTTPError, RuntimeError, ValueError, KeyError):
            self.last_error=PROMPTS['operation_error']
            return self.last_error
        finally:self.release_idle_control(getattr(self.dispatch_context,'lease_generation',None))

    def watch(self,ident,*,renew=True,created_task=None):
        with self._watch_lock:
            self.check_current()
            expected=getattr(self.dispatch_context,'watch_expected_epoch',None)
            self.dispatch_context.watch_expected_epoch=None
            if expected is not None and expected!=self.watch_epoch:return
            self._cancel_monitor()
            self._watch_cancel=Event();cancel=self._watch_cancel
            self.watched_id=ident
            epoch=self.watch_epoch
            self.terminal_epoch=None
            self.watching_task=True
            lease_generation=getattr(self.dispatch_context,'lease_generation',None)
            while self.poll_message() is not None:pass
            created_task=copy.deepcopy(created_task)
            initial_generation=getattr(self.dispatch_context,'watch_generation',None)
        def publish(message):
            with self._watch_lock:
                if epoch==self.watch_epoch:self.messages.put(message)
        def validate(task):
            if task.get('state') not in ('queued','running','paused','stopping','interrupted','awaiting_confirmation','completed','failed','stopped','deleted'):
                raise ValueError('invalid task state')
            if not isinstance(task.get('events',[]),list):raise ValueError('invalid events')
            for event in task.get('events',[]):
                if (not isinstance(event,dict) or type(event.get('sequence')) is not int
                        or not isinstance(event.get('kind'),str) or not isinstance(event.get('data',{}),dict)):
                    raise ValueError('invalid event')
        def monitor():
            nonlocal lease_generation
            failures=0;deadline=None;task_generation=initial_generation;cleanup_attempted=False
            sequence=None
            completed_targets=set();verified_targets=set();recheck_announced=False
            while epoch==self.watch_epoch:
                voice_epoch=self.voice_epoch
                self.dispatch_context.value=(lambda: epoch==self.watch_epoch and voice_epoch==self.voice_epoch,voice_epoch)
                self.dispatch_context.timeout=3;self.dispatch_context.deadline=deadline
                try:
                    task=self.request('GET','/api/tasks/'+ident)
                    if epoch!=self.watch_epoch:return
                    if voice_epoch!=self.voice_epoch:continue
                    validate(task)
                    if task_generation is None:task_generation=task.get('generation')
                    elif task.get('generation')!=task_generation and task['state']=='running':
                        raise ControlLeaseLost(PROMPTS['connection_lost'])
                    if created_task and not cleanup_attempted and task['state']=='queued':
                        cleanup_attempted=True
                        if self._cancel_unstarted(created_task,task):
                            task={**task,'state':'stopped'}
                    terminal=task['state']!='running' and not (task['state']=='stopping' and not renew)
                    if terminal:
                        with self._watch_lock:
                            if epoch!=self.watch_epoch:return
                            while self.poll_message() is not None:pass
                            self.terminal_epoch=epoch
                            self.watching_task=False
                    if sequence is None:sequence=max((e['sequence'] for e in task.get('events',[]) if e['kind'] in ('restarted','edited')),default=0)
                    if task['state']=='running' and renew:
                        lease_generation=self.renew_control(epoch,lease_generation)
                        if epoch!=self.watch_epoch:return
                        body={'expected_generation':task_generation} if type(task_generation) is int else None
                        self.request('POST','/api/tasks/'+ident+'/lease',body)
                    if epoch!=self.watch_epoch:return
                    for event in task.get('events',[]):
                        if event['sequence']<=sequence:continue
                        sequence=event['sequence']
                        kind,data=event['kind'],event.get('data',{})
                        if terminal and kind not in ('finished','failed','search_failed','target_failed','completion_signal','paired_signal_settled'):continue
                        if kind=='photo_recheck' and data.get('retrying') and not recheck_announced:
                            publish('正在复核目标，请稍候。');recheck_announced=True
                        elif kind=='target_failed':
                            reason=data.get('reason','')
                            if '未识别到目标' in reason:publish('目标未识别到，未亮灯。')
                            elif '复核超时' in reason:publish('目标复核超时，未亮灯。')
                            elif '复核服务不可用' in reason:publish('识别服务不可用，未亮灯。')
                            elif '清晰度或亮度' in reason:publish('照片质量不合格，未亮灯。')
                            elif '居中校验' in reason:publish('居中校验未通过，未亮灯。')
                            elif '无法' in reason:publish('目标关联未确认，未亮灯。')
                        elif kind=='confirmation_required':publish(PROMPTS['uncertain'])
                        elif kind=='photo_verified':
                            if data.get('target_id'):verified_targets.add(data['target_id'])
                        elif kind=='paired_signal_settled':
                            if data.get('state')=='done' and data.get('off_confirmed') is True:
                                if data.get('target_id'):completed_targets.add(data['target_id'])
                                if not terminal:publish(photo_count(len(verified_targets) or len(completed_targets)))
                            elif data.get('state') in ('failed','off_unknown'):publish(PROMPTS['light_error'])
                        elif kind in ('returning_origin','returning_home'):
                            success=len({photo['target_id'] for photo in task.get('photos',[]) if photo.get('data',{}).get('verified') is True and photo.get('target_id')})
                            publish(returning_count(success or len(completed_targets)))
                        elif kind=='search_failed':publish(PROMPTS['not_found'] if data.get('failure_type')=='not_found' else PROMPTS['uncertain'] if data.get('failure_type')=='uncertain' else PROMPTS['failed'])
                        elif kind=='finished':
                            if data.get('failure_type') and any(e['kind']=='search_failed' and e['sequence']<event['sequence'] for e in task.get('events',[])):continue
                            summary=task.get('result_summary',{})
                            returned=(summary.get('returned_origin') is True or data.get('returned_origin') is True
                                      or summary.get('returned_home') is True or data.get('returned_home') is True)
                            if task.get('goal',{}).get('execution_mode')=='scan_then_align':
                                returned=summary.get('returned_home') is True or data.get('returned_home') is True
                            if summary.get('completion_basis')=='paired_verified_photo' or data.get('completion_basis')=='paired_verified_photo':
                                fixed_count=summary.get('requested_count',data.get('requested_count')) is not None
                                count_satisfied=summary.get('count_satisfied',data.get('count_satisfied'))
                                if data.get('failure_type')=='insufficient_targets' or (fixed_count and count_satisfied is False):
                                    publish(PROMPTS['partial'] if data.get('success',0) else PROMPTS['failed'])
                                elif fixed_count and count_satisfied is True:
                                    publish(PROMPTS['returned'] if returned and task['state']=='completed' else PROMPTS['failed'])
                                elif data.get('failure_type')=='recognition_unavailable':publish(PROMPTS['partial'] if data.get('success',0) else PROMPTS['failed'])
                                elif data.get('failure_type')=='not_found':publish(PROMPTS['not_found_returned'] if returned else PROMPTS['not_found'])
                                elif data.get('failed',0) or data.get('pending_confirmation',0):publish(PROMPTS['partial'] if data.get('success',0) else PROMPTS['failed'])
                                else:publish(PROMPTS['returned'] if returned else PROMPTS['failed'])
                            elif data.get('failure_type')=='not_found':publish(PROMPTS['not_found'])
                            elif data.get('failure_type')=='uncertain':publish(PROMPTS['uncertain'])
                            elif data.get('failure_type')=='recognition_unavailable':publish(PROMPTS['failed'])
                            elif summary.get('completion_basis')=='snapshot_estimated':
                                publish((PROMPTS['estimated_returned'] if summary.get('returned_home') else PROMPTS['estimated']) if summary.get('outcome')=='success' else PROMPTS['failed'])
                            else:publish(PROMPTS['partial'] if data.get('failed',0) else PROMPTS['details'])
                        elif kind=='completion_signal' and data.get('state')=='failed':publish(PROMPTS['light_error'])
                        elif kind=='failed':publish(PROMPTS['failed'])
                        elif kind=='connection_lost':publish(PROMPTS['connection_lost'])
                    if terminal:
                        if task['state'] in ('completed','failed','stopped','deleted'):
                            self.close_idle_camera(lease_generation)
                            self.release_idle_control(lease_generation)
                        elif not any(e.get('kind')=='connection_lost' for e in task.get('events',[])):
                            publish(self.pending_guidance(task['state']))
                        return
                    failures=0;deadline=None;self.dispatch_context.deadline=None
                    if self._watch_wait(cancel,3):return
                except ControlLeaseLost as exc:
                    if epoch==self.watch_epoch:publish(str(exc))
                    return
                except Exception:
                    if epoch!=self.watch_epoch:return
                    if voice_epoch!=self.voice_epoch:continue
                    failures+=1
                    if deadline is None:
                        deadline=time.monotonic()+20
                        publish(PROMPTS['reconnecting'])
                    if failures>3 or time.monotonic()>=deadline:
                        publish(PROMPTS['reconnect_failed'])
                        return
                    if self._watch_wait(cancel,min((1,2,4)[failures-1],max(0,deadline-time.monotonic()))):return
        def worker():
            previous={name:getattr(self.dispatch_context,name,None) for name in ('value','timeout','deadline')}
            try:monitor()
            finally:
                for name,value in previous.items():
                    if value is None:
                        if hasattr(self.dispatch_context,name):delattr(self.dispatch_context,name)
                    else:setattr(self.dispatch_context,name,value)
        Thread(target=worker,daemon=True).start()

    def poll_terminal(self):
        if self.terminal_epoch is not None and self.terminal_epoch==self.watch_epoch:
            self.terminal_epoch=None
            return True
        return False

    def poll_message(self):
        try:return self.messages.get_nowait()
        except Empty:return None
