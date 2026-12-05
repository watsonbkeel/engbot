"""Wait for configured ALSA hardware without opening or recording audio."""
import argparse
import os
from pathlib import Path
import re
import subprocess
import sys
import time


def available(device, listing):
    devices=re.findall(r'card\s+(\d+):\s*([^\s]+).*?device\s+(\d+):',listing)
    if device=='auto':
        return any(('USB' in line.upper()) and re.search(r'card\s+\d+:',line)
                   for line in listing.splitlines())
    if device=='default':return bool(devices)
    named=re.fullmatch(r'(?:plug)?hw:CARD=([^,]+),DEV=(\d+)',device)
    numeric=re.fullmatch(r'(?:plug)?hw:(\d+),(\d+)',device)
    if named:return any(card==named[1] and dev==named[2] for _,card,dev in devices)
    if numeric:return any(index==numeric[1] and dev==numeric[2] for index,_,dev in devices)
    # Unknown software/ALSA aliases must retain their original runtime handling.
    return True


def ready():
    try:
        from pi.vision_bluetooth import read_route
        route=read_route()
    except (ImportError,RuntimeError):route={}
    for key,tool,default in [('CAPTURE_DEVICE','arecord','auto'),('PLAYBACK_DEVICE','aplay','default')]:
        if route.get('output')=='bluetooth' and (key=='PLAYBACK_DEVICE' or route.get('microphone')):continue
        try:r=subprocess.run([tool,'-l'],capture_output=True,text=True,timeout=10)
        except (OSError,subprocess.TimeoutExpired):return False
        if r.returncode or not available(os.environ.get(key,default),r.stdout):return False
    return True


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--env',type=Path,required=True)
    args=parser.parse_args()
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
    from english_class.run import load_env
    load_env(args.env)
    if ready():return
    print('等待配置的USB耳麦；不采集、不播放，插入后自动启动视觉语音。',flush=True)
    while not ready():time.sleep(5)
    print('配置的音频硬件已出现，启动视觉语音。',flush=True)


if __name__=='__main__':main()
