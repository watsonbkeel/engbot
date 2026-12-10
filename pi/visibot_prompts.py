"""Exact, short Visibot speech. Never truncate a target or a negation."""
from __future__ import annotations
import re

PROMPTS = {
    'old_goal': '上个目标是。',
    'pending_saved': '本次目标已保留。',
    'replace_hint': '请说取消之前任务。',
    'pending_expired': '本次目标已过期，请重说。',
    'pending_missing': '没有保留目标，请重说。',
    'old_not_started': '该任务尚未开始。',
    'old_time_unknown': '开始时间未记录。',
    'handoff_blocked': '未开始新目标，请查看页面。',
    'handoff_unknown': '交接未确认，请查看页面。',
    'handoff_changed': '旧任务有变化，请重说。',
    'pending_discarded': '已放弃本次目标。',
    'wake': '到，请指示！',
    'accepted': '收到，开始查找。',
    'accepted_all': '收到，开始全范围查找。',
    'repeat': '没听清，请再说一遍。',
    'not_ready': '请先确认位置和安全范围。',
    'camera_off': '请先在页面开启相机。',
    'frame_unavailable': '画面未就绪，请稍后重试。',
    'camera_open_failed': '相机开启失败，请检查设备。',
    'camera_on': '相机已开启。',
    'camera_closed': '相机已关闭。',
    'control_busy': '设备已占用，请稍后再试。',
    'pending_paused': '上个任务已暂停，请继续或停止。',
    'pending_queued': '任务尚未启动，请开始或停止。',
    'pending_interrupted': '上个任务已中断，请先停止。',
    'pending_confirmation': '目标待确认，请确认或停止。',
    'pending_stopping': '正在停止，请稍候。',
    'pending_running': '上个任务执行中，请先停止。',
    'controller_busy': '其他控制端正在操作。',
    'reconnecting': '连接中断，正在重连。',
    'reconnect_failed': '重连失败，请检查连接。',
    'no_task': '当前没有可执行任务。',
    'need_stop': '请先停止现有任务。',
    'selected_pending': '请先开始已选任务。',
    'task_paused': '任务已暂停。',
    'task_resumed': '任务已继续。',
    'manual_done': '操作已完成。',
    'intent_clarify': '请明确目标和数量。',
    'intent_unavailable': '目标解析暂不可用。',
    'reference_needed': '请先保存物品参考图任务。',
    'manual_unsupported': '请使用查找或拍照指令。',
    'identity_unsupported': '不支持人物身份匹配。',
    'stopping': '收到，正在停止。',
    'stopped': '已停止。',
    'busy': '正在处理，请稍候。',
    'continue': '已拍好，继续搜索。',
    'returning': '扫描结束，正在返回。',
    'returned': '已回到原位，任务结束。',
    'not_found': '未发现目标，任务结束。',
    'not_found_returned': '未发现目标，已回原位。',
    'partial': '部分完成，请查看页面。',
    'uncertain': '目标待确认，请查看页面。',
    'asr_error': '识别暂不可用，请稍后重试。',
    'operation_error': '操作未确认，请查看页面。',
    'speech_error': '播报不可用，请查看页面。',
    'failed': '任务未完成，请查看页面。',
    'estimated': '估算定位结束，请现场核对。',
    'estimated_returned': '估算定位结束，已回原位。',
    'light_error': '提示灯未确认，请现场核对。',
    'connection_lost': '连接中断，请查看页面。',
    'details': '请在页面查看详情。',
    'negated': '未启动查找，请查看页面。',
}

FRAGMENTS = {
    **{'number_'+str(n):text for n,text in enumerate(('一','二','三','四','五','六','七','八','九','十'),1)},
    'photo_prefix':'已拍好第', 'photo_suffix':'个，继续搜索。',
    'total_prefix':'共拍', 'total_suffix':'个，正在返回原位。',
}

# Recovery sentences use bounded dynamic TTS, preserving the installed fixed
# prompt catalog and its exact audio manifest during an incremental upgrade.
REFRESH_HINT = ('如需启动新任务，', '请说“刷新任务”。')
REFRESH_READY = '刷新完成，请说新任务。'
REFRESH_WORKING = '正在刷新，请稍候。'
REFRESH_FAILURES = frozenset(PROMPTS[key] for key in (
    'repeat','not_ready','frame_unavailable','camera_open_failed','control_busy',
    'pending_paused','pending_queued','pending_interrupted','pending_confirmation',
    'pending_stopping','pending_running','controller_busy','reconnect_failed',
    'need_stop','intent_clarify','intent_unavailable','identity_unsupported','asr_error','busy',
    'reference_needed','operation_error','failed','light_error','connection_lost',
    'partial','uncertain','not_found','not_found_returned','handoff_blocked','handoff_unknown','handoff_changed'))


def prompt_catalog():
    return {**PROMPTS, **FRAGMENTS}


def spoken_number(value: int) -> str:
    if value < 0 or value > 9999:
        raise ValueError('数量超出口语播报范围')
    if value == 0:
        return '零'
    digits = '零一二三四五六七八九'; parts = []; zero = False
    for unit, label in ((1000, '千'), (100, '百'), (10, '十'), (1, '')):
        digit, value = divmod(value, unit)
        if digit:
            if zero: parts.append('零')
            parts.append(digits[digit] + label); zero = False
        elif parts and value:
            zero = True
    result=''.join(parts)
    return result[1:] if result.startswith('一十') else result


def speech_text(text: str, fallback: str = 'details') -> str:
    """Validate the actual spoken string, including numeral expansion."""
    text = str(text).strip()
    try:
        text = re.sub(r'[0-9]+', lambda match: spoken_number(int(match[0])), text)
    except ValueError:
        return PROMPTS[fallback]
    if text and len(text) <= 16 and not any(c.isdigit() for c in text):
        return text
    if any(word in text for word in ('不要', '不用', '别找', '未启动')):
        return PROMPTS['negated']
    return PROMPTS[fallback]


def accepted_goal(description: str, quantity: str) -> str:
    if quantity == 'all':
        return PROMPTS['accepted_all']
    # Long names and ambiguous abbreviations use a complete generic sentence.
    if isinstance(description, str) and 1 <= len(description) <= 6:
        return speech_text('收到，寻找' + description + '。', 'accepted')
    return PROMPTS['accepted']


def returning_count(count: int) -> str:
    try:
        if type(count) is not int or not 1<=count<=64:return PROMPTS['returning']
        return speech_text(FRAGMENTS['total_prefix'] + spoken_number(count) + FRAGMENTS['total_suffix'], 'returning')
    except (TypeError, ValueError):
        return PROMPTS['returning']


def photo_count(count: int) -> str:
    try:
        if type(count) is not int or not 1<=count<=64:return PROMPTS['continue']
        return speech_text(FRAGMENTS['photo_prefix'] + spoken_number(count) + FRAGMENTS['photo_suffix'], 'continue')
    except (TypeError, ValueError):
        return PROMPTS['continue']


def local_fragments(text: str):
    """Only compose exact supported sentences, never arbitrary word fragments."""
    for count in range(1,65):
        digits=number_fragments(count)
        if text==photo_count(count):return ('photo_prefix',*digits,'photo_suffix')
        if text==returning_count(count):return ('total_prefix',*digits,'total_suffix')
    return None


def number_fragments(count):
    if not 1<=count<=64:raise ValueError('数量不在本地组合范围')
    if count<=10:return ('number_'+str(count),)
    tens,ones=divmod(count,10)
    return (('number_'+str(tens),) if tens>1 else ()) + ('number_10',) + (('number_'+str(ones),) if ones else ())
