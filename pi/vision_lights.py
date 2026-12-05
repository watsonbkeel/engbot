"""Positive A1/A2 lamp output, only for the explicitly verified standalone PT.

The board's unchanged motor-output watchdog requires renewals. This helper is
started by an explicit on request, shares the UART lock, and is bound to the
live web owner's PID/start time. It never resumes a saved on request at boot.
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import uuid

PROFILE = 'pan_tilt_a1a2_positive'
INTERVAL = 0.4  # Board default watchdog is 3 seconds; do not disable it.


def directory():
    return Path(os.environ.get('STATE_DIRECTORY', '/var/lib/english-class-edge'))


def read_json(path):
    try:
        value = json.loads(path.read_text())
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def atomic_json(path, value):
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', dir=path.parent, delete=False) as f:
            temporary = Path(f.name)
            json.dump(value, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def process_start(pid):
    try:
        return Path(f'/proc/{int(pid)}/stat').read_text().rsplit(')', 1)[1].split()[19]
    except (OSError, ValueError, IndexError, TypeError):
        return None


def valid(state, request):
    current = read_json(state / 'vision-lamp-request.json')
    return (request.get('on') is True
            and current.get('generation') == request.get('generation')
            and current.get('on') is True
            and bool(request.get('owner_start'))
            and process_start(request.get('owner_pid')) == request['owner_start']
            and read_json(state / 'vision-light-profile.json').get('protocol') == PROFILE)


def start_owner(generation):
    # No pipes inherited from the short-lived hardware child; no boot startup.
    return subprocess.Popen([sys.executable, str(Path(__file__).resolve()), '--generation', generation],
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, start_new_session=True, close_fds=True)


def request(on):
    """Called with vision-hardware.lock held; newer requests fence older owners."""
    state = directory()
    value = {'on': bool(on), 'generation': uuid.uuid4().hex,
             'owner_pid': os.getppid(), 'owner_start': process_start(os.getppid())}
    if on and not value['owner_start']:
        raise RuntimeError('无法确认照明灯控制服务，未开启输出')
    atomic_json(state / 'vision-lamp-request.json', value)
    if not on:
        return value
    try:
        child = start_owner(value['generation'])
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            if child.poll() is not None:
                break
            if read_json(state / 'vision-lamp-ready.json').get('generation') == value['generation']:
                return value
            time.sleep(0.02)
    except OSError:
        pass
    value['on'] = False
    atomic_json(state / 'vision-lamp-request.json', value)
    raise RuntimeError('照明灯维持进程启动失败，未开启输出')


def write_pwm(value):
    # Import real pySerial from the existing hardware bundle, without the
    # vendor BaseController's unrelated USB sensor/lidar initialization.
    sys.path.insert(0, os.environ.get('VISION_BASE_DIR', '/opt/english-class/hardware/ugv_rpi'))
    import serial
    port = serial.Serial(port=None, baudrate=115200, timeout=0.1, write_timeout=1, exclusive=True)
    port.dtr = False
    port.rts = False
    port.port = os.environ.get('VISION_SERIAL', '/dev/serial0')
    port.open()
    try:
        wire = (json.dumps({'T': 11, 'L': value, 'R': 0}) + '\n').encode()
        if port.write(wire) != len(wire):
            raise OSError('incomplete lamp UART write')
        port.flush()
    finally:
        port.close()


def renew(state, value):
    with (state / 'vision-hardware.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return valid(state, value)
        if not valid(state, value):
            return False
        write_pwm(255)
        return True


def finish(state, value, failed=False):
    # Do not turn off a newer on request. Busy UART or serial failure leaves
    # the unchanged firmware watchdog to remove the output within 3 seconds.
    with (state / 'vision-hardware.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        current = read_json(state / 'vision-lamp-request.json')
        if current.get('generation') != value.get('generation'):
            return
        current['on'] = False
        if failed:
            current['error'] = '照明灯维持失败，已停止续发'
        atomic_json(state / 'vision-lamp-request.json', current)
        if not failed:
            try:
                write_pwm(0)
            except OSError:
                pass


def run_owner(state, generation):
    # On/off requests may arrive rapidly; a superseded owner exits before the
    # next one takes this separate lifecycle lock. UART locking stays separate.
    with (state / 'vision-lamp-owner.lock').open('a') as owner_lock:
        fcntl.flock(owner_lock, fcntl.LOCK_EX)
        value = read_json(state / 'vision-lamp-request.json')
        if value.get('generation') != generation or not valid(state, value):
            return
        atomic_json(state / 'vision-lamp-ready.json', {'generation': generation, 'pid': os.getpid()})
        failed = False
        try:
            while renew(state, value):
                time.sleep(INTERVAL)
        except Exception:
            failed = True  # Stop on error; do not retry an uncertain on write.
        finally:
            finish(state, value, failed=failed)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--generation', required=True)
    run_owner(directory(), parser.parse_args().generation)
