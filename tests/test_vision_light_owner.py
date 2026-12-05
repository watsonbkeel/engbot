"""Lamp lifecycle checks; hardware substitutes stay in this test module."""
import json
import os
from pathlib import Path
from unittest.mock import Mock

import pytest


@pytest.fixture(autouse=True)
def service_identity(monkeypatch):
    from pi import vision_lights as lights
    monkeypatch.setattr(lights, 'process_start',
                        lambda pid: 'service-start' if pid in (os.getpid(), os.getppid()) else None)


def test_positive_lamp_request_starts_owner_but_off_invalidates_it(monkeypatch, tmp_path):
    from pi import vision_lights as lights
    monkeypatch.setenv('STATE_DIRECTORY', str(tmp_path))
    (tmp_path / 'vision-light-profile.json').write_text('{"protocol":"pan_tilt_a1a2_positive"}')
    def spawn(generation):
        lights.atomic_json(tmp_path / 'vision-lamp-ready.json', {'generation': generation})
        return Mock(poll=lambda: None)
    monkeypatch.setattr(lights, 'start_owner', spawn)
    on = lights.request(True)
    assert on['on'] is True
    assert lights.valid(tmp_path, on)
    lights.request(False)
    assert not lights.valid(tmp_path, on)


def test_owner_rechecks_request_after_hardware_lock_before_writing(monkeypatch, tmp_path):
    from pi import vision_lights as lights
    monkeypatch.setenv('STATE_DIRECTORY', str(tmp_path))
    (tmp_path / 'vision-light-profile.json').write_text('{"protocol":"pan_tilt_a1a2_positive"}')
    state = {'on': True, 'generation': 'a' * 32, 'owner_pid': os.getpid(),
             'owner_start': lights.process_start(os.getpid())}
    lights.atomic_json(tmp_path / 'vision-lamp-request.json', state)
    assert lights.valid(tmp_path, state)
    # Models an off request winning while the owner was waiting for UART.
    lights.atomic_json(tmp_path / 'vision-lamp-request.json', {'on': False, 'generation': 'b' * 32})
    send = Mock()
    monkeypatch.setattr(lights, 'write_pwm', send)
    assert lights.renew(tmp_path, state) is False
    send.assert_not_called()


def test_owner_bound_to_service_lifetime_and_selected_profile(tmp_path):
    from pi import vision_lights as lights
    (tmp_path / 'vision-light-profile.json').write_text('{"protocol":"pan_tilt_a1a2_positive"}')
    state = {'on': True, 'generation': 'a' * 32, 'owner_pid': os.getpid(),
             'owner_start': lights.process_start(os.getpid())}
    lights.atomic_json(tmp_path / 'vision-lamp-request.json', state)
    assert lights.valid(tmp_path, state)
    state['owner_start'] = 'wrong-start-time'
    assert not lights.valid(tmp_path, state)
    state['owner_start'] = lights.process_start(os.getpid())
    (tmp_path / 'vision-light-profile.json').write_text('{"protocol":"ugv"}')
    assert not lights.valid(tmp_path, state)


def test_owner_startup_failure_cancels_desired_on(monkeypatch, tmp_path):
    from pi import vision_lights as lights
    monkeypatch.setenv('STATE_DIRECTORY', str(tmp_path))
    monkeypatch.setattr(lights, 'start_owner', lambda generation: Mock(poll=lambda: 1))
    with pytest.raises(RuntimeError, match='照明灯维持进程启动失败'):
        lights.request(True)
    assert json.loads((tmp_path / 'vision-lamp-request.json').read_text())['on'] is False


def test_serial_failure_stops_owner_instead_of_retrying_on(monkeypatch, tmp_path):
    from pi import vision_lights as lights
    state = {'on': True, 'generation': 'a' * 32, 'owner_pid': os.getpid(),
             'owner_start': lights.process_start(os.getpid())}
    (tmp_path / 'vision-light-profile.json').write_text('{"protocol":"pan_tilt_a1a2_positive"}')
    lights.atomic_json(tmp_path / 'vision-lamp-request.json', state)
    send = Mock(side_effect=OSError('serial unavailable'))
    monkeypatch.setattr(lights, 'write_pwm', send)
    lights.run_owner(tmp_path, state['generation'])
    assert send.call_count == 1
    recorded = json.loads((tmp_path / 'vision-lamp-request.json').read_text())
    assert recorded['on'] is False
    assert recorded['error'] == '照明灯维持失败，已停止续发'


def test_superseded_owner_cannot_turn_off_a_new_on_request(monkeypatch, tmp_path):
    from pi import vision_lights as lights
    old = {'on': True, 'generation': 'a' * 32}
    current = {'on': True, 'generation': 'b' * 32}
    lights.atomic_json(tmp_path / 'vision-lamp-request.json', current)
    send = Mock()
    monkeypatch.setattr(lights, 'write_pwm', send)
    lights.finish(tmp_path, old)
    assert json.loads((tmp_path / 'vision-lamp-request.json').read_text()) == current
    send.assert_not_called()


@pytest.mark.parametrize('value', [255, 0])
def test_lamp_output_does_not_change_watchdog_or_servo_configuration(monkeypatch, value):
    from pi import vision_lights as lights
    from types import SimpleNamespace
    import sys
    port = Mock()
    port.write.side_effect = lambda wire: len(wire)
    constructor = Mock(return_value=port)
    monkeypatch.setitem(sys.modules, 'serial', SimpleNamespace(Serial=constructor))
    lights.write_pwm(value)
    port.write.assert_called_once_with((json.dumps({'T': 11, 'L': value, 'R': 0}) + '\n').encode())
    assert port.dtr is False and port.rts is False
    port.flush.assert_called_once()
    port.close.assert_called_once()
