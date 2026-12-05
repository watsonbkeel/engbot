"""Hardware boundary regression only; no serial device or camera is opened."""
import json
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from pi.vision import Vision, hardware_main


@pytest.mark.parametrize("on", [True, False])
def test_light_command_is_newline_terminated_and_head_only(monkeypatch, tmp_path, on):
    monkeypatch.setenv("STATE_DIRECTORY", str(tmp_path))
    serial = SimpleNamespace(exclusive=False, write=Mock(), flush=Mock())
    base = SimpleNamespace(ser=serial, gimbal_dev_close=Mock())
    base.lights_ctrl = lambda a, b: base.send_command({"T": 132, "IO4": a, "IO5": b})
    monkeypatch.setitem(sys.modules, "base_ctrl", SimpleNamespace(BaseController=lambda *args: base))
    monkeypatch.setattr("pi.vision.time.sleep", lambda _: None)
    hardware_main({"action": "lights", "on": on})
    wire = serial.write.call_args.args[0]
    assert wire.endswith(b"\n"), "Controller parses actual LF, not literal backslash-n"
    assert json.loads(wire) == {"T": 132, "IO4": 0, "IO5": 255 if on else 0}
    serial.flush.assert_called_once()
    base.gimbal_dev_close.assert_called_once()


def test_light_failure_is_not_reported_as_camera_capture_failure():
    vision = Vision(runner=lambda *a, **kw: SimpleNamespace(returncode=1, stderr="serial failed"))
    with pytest.raises(RuntimeError, match="照明灯控制失败"):
        vision.set_lights(True)
    assert vision.lights_on is None


@pytest.mark.parametrize('on',[True,False])
def test_pan_tilt_profile_uses_its_own_head_light_protocol(monkeypatch,tmp_path,on):
    monkeypatch.setenv('STATE_DIRECTORY',str(tmp_path))
    (tmp_path/'vision-light-profile.json').write_text('{"protocol":"pan_tilt"}')
    serial=SimpleNamespace(exclusive=False,write=Mock(),flush=Mock())
    base=SimpleNamespace(ser=serial,gimbal_dev_close=Mock())
    base.lights_ctrl=lambda a,b:base.send_command({'T':132,'IO4':a,'IO5':b})
    monkeypatch.setitem(sys.modules,'base_ctrl',SimpleNamespace(BaseController=lambda *args:base))
    monkeypatch.setattr('pi.vision.time.sleep',lambda _:None)
    hardware_main({'action':'lights','on':on})
    assert json.loads(serial.write.call_args.args[0])=={'T':41,'SA':255 if on else 0,'SB':0}
    assert serial.write.call_args.args[0].endswith(b'\n')
    assert serial.write.call_count==1


def test_unknown_light_profile_refuses_before_opening_serial(monkeypatch,tmp_path):
    monkeypatch.setenv('STATE_DIRECTORY',str(tmp_path))
    (tmp_path/'vision-light-profile.json').write_text('{"protocol":"guess"}')
    constructor=Mock(side_effect=AssertionError('must not open serial for an unknown profile'))
    monkeypatch.setitem(sys.modules,'base_ctrl',SimpleNamespace(BaseController=constructor))
    with pytest.raises(RuntimeError,match='灯光协议'):
        hardware_main({'action':'lights','on':True})
    constructor.assert_not_called()


@pytest.mark.parametrize('on', [True, False])
def test_pan_tilt_v09_a1_a2_lamp_uses_official_firmware_command(monkeypatch, tmp_path, on):
    """PT v0.9 routes T132/IO5 to A1/A2; legacy T41 is not handled."""
    monkeypatch.setenv('STATE_DIRECTORY', str(tmp_path))
    (tmp_path / 'vision-light-profile.json').write_text('{"protocol":"pan_tilt_v09"}')
    serial = SimpleNamespace(exclusive=False, write=Mock(), flush=Mock())
    base = SimpleNamespace(ser=serial, gimbal_dev_close=Mock())
    monkeypatch.setitem(sys.modules, 'base_ctrl', SimpleNamespace(BaseController=lambda *args: base))
    monkeypatch.setattr('pi.vision.time.sleep', lambda _: None)
    hardware_main({'action': 'lights', 'on': on})
    serial.write.assert_called_once_with(
        (json.dumps({'T': 132, 'IO4': 0, 'IO5': 255 if on else 0}) + '\n').encode()
    )
    serial.flush.assert_called_once()
    base.gimbal_dev_close.assert_called_once()


@pytest.mark.parametrize('on', [True, False])
def test_verified_positive_a1a2_profile_uses_lamp_owner(monkeypatch, tmp_path, on):
    from pi import vision_lights
    monkeypatch.setenv('STATE_DIRECTORY', str(tmp_path))
    (tmp_path / 'vision-light-profile.json').write_text('{"protocol":"pan_tilt_a1a2_positive"}')
    request = Mock()
    write = Mock()
    monkeypatch.setattr(vision_lights, 'request', request)
    monkeypatch.setattr(vision_lights, 'write_pwm', write)
    hardware_main({'action': 'lights', 'on': on})
    request.assert_called_once_with(on)
    write.assert_called_once_with(255 if on else 0)


def test_initial_positive_lamp_write_failure_cancels_owner_without_retry(monkeypatch, tmp_path):
    from pi import vision_lights
    monkeypatch.setenv('STATE_DIRECTORY', str(tmp_path))
    (tmp_path / 'vision-light-profile.json').write_text('{"protocol":"pan_tilt_a1a2_positive"}')
    request = Mock()
    write = Mock(side_effect=OSError('UART write failed'))
    monkeypatch.setattr(vision_lights, 'request', request)
    monkeypatch.setattr(vision_lights, 'write_pwm', write)
    with pytest.raises(OSError):
        hardware_main({'action': 'lights', 'on': True})
    assert [call.args[0] for call in request.call_args_list] == [True, False]
    write.assert_called_once()


def test_foreground_light_off_waits_for_brief_keepalive_uart_write(monkeypatch, tmp_path):
    from pi import vision_lights
    import fcntl
    monkeypatch.setenv('STATE_DIRECTORY', str(tmp_path))
    (tmp_path / 'vision-light-profile.json').write_text('{"protocol":"pan_tilt_a1a2_positive"}')
    flock = Mock(side_effect=[BlockingIOError('keepalive owns UART briefly'), None])
    monkeypatch.setattr(fcntl, 'flock', flock)
    monkeypatch.setattr('pi.vision.time.sleep', lambda _: None)
    request = Mock()
    write = Mock()
    monkeypatch.setattr(vision_lights, 'request', request)
    monkeypatch.setattr(vision_lights, 'write_pwm', write)
    hardware_main({'action': 'lights', 'on': False})
    request.assert_called_once_with(False)
    write.assert_called_once_with(0)
    assert flock.call_count == 2


def test_foreground_busy_timeout_never_sends_a_lamp_command(monkeypatch, tmp_path):
    from pi import vision_lights
    import fcntl
    monkeypatch.setenv('STATE_DIRECTORY', str(tmp_path))
    monkeypatch.setattr(fcntl, 'flock', Mock(side_effect=BlockingIOError('busy')))
    monkeypatch.setattr('pi.vision.time.monotonic', Mock(side_effect=[0, 2]))
    request = Mock()
    write = Mock()
    monkeypatch.setattr(vision_lights, 'request', request)
    monkeypatch.setattr(vision_lights, 'write_pwm', write)
    with pytest.raises(RuntimeError, match='硬件忙'):
        hardware_main({'action': 'lights', 'on': False})
    request.assert_not_called()
    write.assert_not_called()
