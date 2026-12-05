"""Opt-in PT encoder feedback. No movement, light or camera commands.

Only for the verified Waveshare PT firmware with T1001 pan/tilt feedback.
Executed with VISION_PYTHON so pyserial comes from the hardware environment.
"""
from __future__ import annotations
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import time

MESSAGES = {
    'checking': '正在开机自检，请稍候。',
    'ready': '开机自检通过，可直接对话。',
    'no_profile': '首次使用，请先设置安全范围。',
    'no_home': '默认中位无效，请检查配置。',
    'outside_range': '当前位置超出已保存范围。',
    'servo_error': '舵机反馈异常，请检查接线。',
    'unavailable': '位置读取失败，请检查云台。',
    'unstable': '云台尚未稳定，请稍后重试。',
    'cancelled': '开机自检已停止。',
    'configuration': '开机自检配置无效。',
    'maintenance': '设备处于维护模式。',
}


class StartupError(RuntimeError):
    def __init__(self,code):
        self.code=code if code in MESSAGES else 'unavailable'
        super().__init__(MESSAGES[self.code])


def position(value):
    if not isinstance(value,dict) or any(type(value.get(k)) not in (int,float) or not math.isfinite(value[k]) for k in ('pan','tilt')):
        raise StartupError('unavailable')
    if not -180<=value['pan']<=180 or not -30<=value['tilt']<=90:
        raise StartupError('outside_range')
    return {k:float(value[k]) for k in ('pan','tilt')}


def collect_position(port, *, clock=time.monotonic):
    """Observe a full window, including fault frames after a good sample.

    PT firmware may retain cached angles after servo failure. Diagnostics must
    be enabled AND observed via command echo before any angle can be trusted.
    """
    def send(value):
        data=(json.dumps(value)+'\n').encode()
        if port.write(data)!=len(data):raise StartupError('unavailable')
    samples=[];diagnostics=False
    port.reset_input_buffer()
    try:
        for command in ({'T':137,'s':0,'y':0},{'T':605,'cmd':1},
                        {'T':143,'cmd':1},{'T':4,'cmd':2}):send(command)
        start=clock();next_query=start
        while clock()-start<2.:
            if clock()>=next_query:
                send({'T':130});next_query=clock()+.2
            raw=port.readline(4096)
            try:frame=json.loads(raw)
            except (ValueError,UnicodeDecodeError):continue
            if not isinstance(frame,dict):continue
            if frame.get('T')==1005 and frame.get('id') in (1,2) and frame.get('status')==0:
                raise StartupError('servo_error')
            if frame.get('T')==4 and frame.get('cmd')==2:
                diagnostics=True
            # Ignore buffered angles preceding confirmed diagnostics / warmup.
            if frame.get('T')!=1001 or not diagnostics or clock()-start<.3:continue
            if 'pan' not in frame or 'tilt' not in frame:continue
            measured=position(frame)
            samples.append((clock(),measured))
        if (not diagnostics or len(samples)<3 or samples[-1][0]-samples[0][0]<.5
                or clock()-samples[-1][0]>.3):
            raise StartupError('unavailable')
        if any(max(v[k] for _,v in samples)-min(v[k] for _,v in samples)>.5 for k in ('pan','tilt')):
            raise StartupError('unstable')
        return samples[-1][1]
    finally:
        # RAM-only settings; restore normal diagnostics, retain feedback mode.
        send({'T':143,'cmd':0});send({'T':605,'cmd':2})


def read_position(directory):
    try:
        result=subprocess.run([os.environ.get('VISION_PYTHON','/usr/bin/python3'),
            str(Path(__file__).resolve()),str(directory)],capture_output=True,timeout=6,check=True)
        value=json.loads(result.stdout)
    except (OSError,subprocess.SubprocessError,ValueError):
        raise StartupError('unavailable') from None
    if value.get('error'):raise StartupError(value['error'])
    return position(value)


def main():
    import fcntl
    # Match the existing movement worker's explicitly configured vendor path.
    sys.path.insert(0,os.environ.get('VISION_BASE_DIR',str(Path(__file__).resolve().parent.parent/'hardware'/'ugv_rpi')))
    try:
        import serial
        with (Path(sys.argv[1])/'vision-hardware.lock').open('a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            with serial.Serial(os.environ.get('VISION_SERIAL','/dev/serial0'),115200,
                               timeout=.1,write_timeout=.5,exclusive=True) as port:
                result=collect_position(port)
    except StartupError as exc:result={'error':exc.code}
    except Exception:result={'error':'unavailable'}
    print(json.dumps(result))


if __name__=='__main__':main()
