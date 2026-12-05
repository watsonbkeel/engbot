import importlib.util
from pathlib import Path

import pytest


def module():
    path=Path(__file__).resolve().parents[1]/'scripts/wait_english_audio.py'
    spec=importlib.util.spec_from_file_location('audio_ready_test',path)
    m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
    return m


@pytest.mark.parametrize('device,listing,expected',[
    ('plughw:CARD=Audio,DEV=0','',False),
    ('plughw:CARD=Audio,DEV=0','card 0: Headphones [Headphones], device 0: headphone',False),
    ('plughw:CARD=Audio,DEV=0','card 3: Audio [USB Audio], device 0: USB Audio',True),
    ('plughw:CARD=Audio,DEV=1','card 3: Audio [USB Audio], device 0: USB Audio',False),
    ('plughw:3,0','card 3: Audio [USB Audio], device 0: USB Audio',True),
    ('auto','card 3: Audio [USB Audio], device 0: USB Audio',True),
    ('auto','card 0: Headphones [Headphones], device 0: headphone',False),
    ('default','',False),
])
def test_readonly_audio_detection_waits_for_the_configured_hardware(device,listing,expected):
    assert bool(module().available(device,listing)) is expected


def test_boot_probe_uses_only_device_enumeration(monkeypatch):
    from types import SimpleNamespace
    m=module();seen=[]
    def run(args,**kwargs):
        seen.append(args);return SimpleNamespace(returncode=0,stdout='card 3: Audio [USB Audio], device 0: USB Audio')
    monkeypatch.setattr(m.subprocess,'run',run)
    monkeypatch.setenv('CAPTURE_DEVICE','plughw:CARD=Audio,DEV=0')
    monkeypatch.setenv('PLAYBACK_DEVICE','plughw:CARD=Audio,DEV=0')
    assert m.ready()
    assert seen==[['arecord','-l'],['aplay','-l']]


def test_bluetooth_headset_boot_does_not_wait_for_removed_usb(tmp_path,monkeypatch):
    import json
    path=tmp_path/'audio.json';monkeypatch.setenv('VISION_AUDIO_FILE',str(path))
    path.write_text(json.dumps({'output':'bluetooth','address':'11:22:33:44:55:66','profile':'hfp','microphone':True}))
    m=module();monkeypatch.setattr(m.subprocess,'run',lambda *_a,**_kw:pytest.fail('HFP route must start without USB'))
    assert m.ready()
