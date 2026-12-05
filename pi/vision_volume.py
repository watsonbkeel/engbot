"""Read and set only the selected speaker's mixer, without opening audio streams."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
from threading import RLock

from pydantic import BaseModel, ConfigDict, Field
from .vision_bluetooth import BluetoothError, audio_environment, playback_device, read_route


class VolumeInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    volume: int = Field(strict=True, ge=0, le=100)
    output_id: str = Field(pattern=r'^[a-f0-9]{64}$')


class VolumeError(RuntimeError):
    def __init__(self, message, status=503):
        super().__init__(message)
        self.status = status


def execute(args):
    try:
        result = subprocess.run(args, capture_output=True, text=True, timeout=4,
                                env=audio_environment(), check=False)
    except (OSError, subprocess.TimeoutExpired):
        raise VolumeError('音量服务未响应，请检查音箱连接和音频工具') from None
    if result.returncode or len(result.stdout) > 200000:
        raise VolumeError('音量操作未确认，请检查设备连接和音频权限后刷新')
    return result.stdout


def mixer_controls(text):
    controls = []
    for block in re.split(r'(?m)(?=^Simple mixer control )', text):
        header = re.match(r"Simple mixer control '([^'\n]+)',(\d+)", block)
        caps = re.search(r'(?m)^\s*Capabilities:\s*(.*)$', block)
        if not header or not caps or 'pvolume' not in caps[1].split():
            continue
        values = re.findall(r'(?m)^\s*[^\n:]+:\s*Playback\s+[-\d]+\s+\[(\d+)%\]([^\n]*)', block)
        if not values or any(not 0 <= int(v) <= 100 for v, _ in values):
            continue
        switches = [s for _, suffix in values for s in re.findall(r'\[(on|off)\]', suffix)]
        controls.append({'name': header[1], 'index': int(header[2]),
                         'control': header[1] + ',' + header[2],
                         'volume': max(int(v) for v, _ in values),
                         'muted': bool(switches) and all(s == 'off' for s in switches),
                         'switch': 'pswitch' in caps[1].split()})
    return controls


def read_usb_topology(card):
    try:
        return (Path('/proc/asound') / card / 'usbmixer').read_text()
    except FileNotFoundError:
        return ''  # Non-USB cards do not expose USB feature units.
    except OSError:
        raise VolumeError('无法确认音箱总音量通道，请检查声卡权限后刷新') from None


def usb_master_group(text, selected, controls):
    """Resolve master and channels only within the same USB playback feature unit.

    ALSA can give channel gains index 0 and master gain index 1. The index is
    not a signal-flow order. cmask=0 identifies USB channel 0 (master).
    """
    entries = []
    for block in re.split(r'(?m)(?=^\s*Unit: \d+\s*$)', text):
        unit = re.search(r'Unit: (\d+)', block)
        name = re.search(r'Control: name="([^"]+) Playback Volume", index=(\d+)', block)
        info = re.search(r'Info: id=(\d+), control=2, cmask=(0x[0-9a-fA-F]+), channels=(\d+)', block)
        if unit and name and info and unit[1] == info[1] and int(info[3]) > 0:
            entries.append({'unit': int(unit[1]), 'control': name[1]+','+name[2],
                            'name': name[1], 'mask': int(info[2], 16)})
    matches = [e for e in entries if e['control'] == selected['control']]
    if len(matches) != 1:
        return None
    entry = matches[0]
    members = [e for e in entries if e['unit'] == entry['unit'] and e['name'] == entry['name']]
    masters = [e for e in members if e['mask'] == 0]
    channels = [e for e in members if e['mask'] != 0]
    if not masters or not channels:
        return None
    available = {c['control']: c for c in controls}
    if len(masters) != 1 or len({e['control'] for e in members}) != len(members) or any(e['control'] not in available for e in members):
        raise VolumeError('音箱总音量与声道关系不明确，请刷新后核对声卡')
    return (entry['unit'], available[masters[0]['control']],
            [available[e['control']] for e in sorted(channels, key=lambda e: e['control'])])


class OutputVolume:
    def __init__(self, runner=None, lock=None, topology_reader=None):
        self.runner = runner or execute
        self.lock = lock or RLock()
        self.topology_reader = topology_reader or read_usb_topology

    def _snapshot(self):
        route = read_route()
        configured = os.environ.get('PLAYBACK_DEVICE', 'default')
        selected = playback_device(configured, runner=self.runner)
        identity = {'route': route, 'configured': configured, 'selected': selected}
        if selected.startswith('pulse:'):
            name = selected[6:]
            if not re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.:-]*', name):
                raise VolumeError('所选音频输出名称无效，请重新选择设备')
            try:
                nodes = json.loads(self.runner(['pactl', '-f', 'json', 'list', 'sinks']))
                if not isinstance(nodes, list): raise ValueError()
                sink = next(n for n in nodes if n.get('name') == name)
                channels = sink['volume'].values()
                values = [float(c['value_percent'].removesuffix('%')) for c in channels]
                if not values or any(not 0 <= v <= 2000 for v in values): raise ValueError()
                level = round(max(values))
                if type(sink['mute']) is not bool: raise ValueError()
            except (ValueError, TypeError, AttributeError, KeyError, StopIteration):
                raise VolumeError('无法读取所选音箱的实际音量，请刷新或重连') from None
            identity.update(backend='pulse', sink=name)
            endpoint = {'backend': 'pulse', 'sink': name}
            state = {'backend': 'pulse', 'device': str(sink.get('description') or name)[:160],
                     'volume': level, 'muted': sink['mute']}
        else:
            named = re.fullmatch(r'(?:plug)?hw:CARD=([A-Za-z0-9_-]+),DEV=\d+', selected)
            numeric = re.fullmatch(r'(?:plug)?hw:(\d+),\d+', selected)
            card = named[1] if named else None
            if numeric:
                try: card = Path('/proc/asound/card' + numeric[1] + '/id').read_text().strip()
                except OSError: raise VolumeError('无法确认当前播放声卡，请使用稳定CARD名称') from None
            if not card:
                raise VolumeError('播放设备尚未使用明确声卡名，请配置PLAYBACK_DEVICE后刷新')
            if not re.fullmatch(r'[A-Za-z0-9_-]+', card): raise VolumeError('播放声卡名无效')
            controls = mixer_controls(self.runner(['amixer', '-c', card, 'scontents']))
            preferred = os.environ.get('VISIBOT_VOLUME_CONTROL', '')
            if preferred:
                choices = [c for c in controls if c['control'] == preferred]
            else:
                priority = ['Speaker', 'Master', 'Headphone', 'Headphones', 'PCM']
                choices = sorted((c for c in controls if c['name'] in priority),
                                 key=lambda c: (priority.index(c['name']), c['index']))
                if not choices and len(controls) == 1: choices = controls
            if not choices: raise VolumeError('所选音箱没有可确认的播放音量控件，请检查声卡配置')
            control = choices[0]
            companions = []
            if not preferred:
                group = usb_master_group(self.topology_reader(card), control, controls)
                if group:
                    unit, control, companions = group
                    identity.update(usb_unit=unit, channels=[c['control'] for c in companions])
            identity.update(backend='alsa', card=card, control=control['control'])
            endpoint = {'backend': 'alsa', 'card': card, **control, 'companions': companions}
            state = {'backend': 'alsa', 'device': card, 'volume': control['volume'],
                     'muted': control['muted'] or any(c['muted'] for c in companions)}
        state.update(available=True, min=0, max=100,
                     output_id=hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest(),
                     message='已读取实际播放音量；调整仅影响音箱')
        return state, endpoint

    def read(self):
        with self.lock:
            try: return self._snapshot()[0]
            except (VolumeError, BluetoothError) as exc:
                return {'available': False, 'volume': None, 'muted': None, 'backend': None,
                        'device': None, 'output_id': None, 'min': 0, 'max': 100, 'message': str(exc)}

    def set(self, payload):
        try: body = VolumeInput.model_validate(payload)
        except ValueError: raise VolumeError('音量须为0至100的整数，并提供当前输出标识', 422) from None
        with self.lock:
            try:
                before, endpoint = self._snapshot()
                if body.output_id != before['output_id']:
                    raise VolumeError('输出设备已变化，请刷新音量后再调节', 409)
                if endpoint['backend'] == 'alsa':
                    command = ['amixer', '-c', endpoint['card'], 'sset', endpoint['control'],
                               'playback', str(body.volume) + '%']
                    if endpoint['switch']: command.append('unmute')
                    self.runner(command)
                    # Set master first so reducing volume or choosing zero cannot
                    # transiently amplify output while channel attenuation clears.
                    for channel in endpoint['companions']:
                        command = ['amixer', '-c', endpoint['card'], 'sset', channel['control'],
                                   'playback', '100%']
                        if channel['switch']: command.append('unmute')
                        self.runner(command)
                else:
                    self.runner(['pactl', 'set-sink-volume', endpoint['sink'], str(body.volume) + '%'])
                    self.runner(['pactl', 'set-sink-mute', endpoint['sink'], '0'])
                after, after_endpoint = self._snapshot()
                if after['output_id'] != before['output_id']:
                    raise VolumeError('设置后输出设备发生变化，请刷新核对', 409)
                if any(c['volume'] != 100 or c['muted'] for c in after_endpoint.get('companions', [])):
                    raise VolumeError('音量操作未确认，请检查设备连接和音频权限后刷新')
                return after
            except BluetoothError as exc:
                raise VolumeError(str(exc)) from None
