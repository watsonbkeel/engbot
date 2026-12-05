"""Cold-start transient feedback must not permanently latch a failed boot."""
from threading import Event
from unittest.mock import Mock
import pytest
from tests.test_visibot_startup import boot
from pi import vision_startup


@pytest.mark.parametrize('code',['unavailable','unstable'])
def test_transient_position_read_recovers_from_fresh_feedback(boot,monkeypatch,code):
    reader=Mock(side_effect=[vision_startup.StartupError(code),{'pan':-49.6,'tilt':.1}])
    monkeypatch.setattr(vision_startup,'read_position',reader)
    boot.start_startup_check();boot.startup_thread.join(3)
    status=boot.status()
    assert reader.call_count==2
    assert status['execution_ready'] and status['startup_check']['state']=='ready'
    assert status['startup_check']['position']=={'pan':-49.6,'tilt':.1}
    boot.vision._hardware.assert_not_called()


def test_missing_position_feedback_has_bounded_retries(boot,monkeypatch):
    reader=Mock(side_effect=vision_startup.StartupError('unavailable'))
    monkeypatch.setattr(vision_startup,'read_position',reader)
    boot.start_startup_check();boot.startup_thread.join(4)
    assert not boot.startup_thread.is_alive()
    assert reader.call_count==3
    assert not boot.status()['execution_ready']
    assert boot.status()['startup_check']['code']=='unavailable'
    assert not boot.owner.manual_inflight
    boot.vision._hardware.assert_not_called()


@pytest.mark.parametrize('code',['servo_error','outside_range','configuration','maintenance'])
def test_hard_faults_are_not_retried(boot,monkeypatch,code):
    reader=Mock(side_effect=vision_startup.StartupError(code))
    monkeypatch.setattr(vision_startup,'read_position',reader)
    boot.start_startup_check();boot.startup_thread.join(2)
    assert reader.call_count==1 and not boot.status()['execution_ready']
    assert boot.status()['startup_check']['code']==code


def test_stop_during_retry_backoff_prevents_another_read(boot,monkeypatch):
    entered=Event()
    def read(_):
        entered.set();raise vision_startup.StartupError('unavailable')
    reader=Mock(side_effect=read);monkeypatch.setattr(vision_startup,'read_position',reader)
    boot.start_startup_check();assert entered.wait(1)
    boot.owner.halt({'request_id':'stop-feedback-retry'})
    boot.startup_thread.join(3)
    assert reader.call_count==1 and not boot.status()['execution_ready']
    assert boot.status()['startup_check']['code']=='cancelled'
    assert not boot.owner.manual_inflight


def test_retry_cannot_accept_out_of_saved_range_feedback(boot,monkeypatch):
    reader=Mock(side_effect=[vision_startup.StartupError('unavailable'),{'pan':-120.,'tilt':0.}])
    monkeypatch.setattr(vision_startup,'read_position',reader)
    boot.start_startup_check();boot.startup_thread.join(3)
    assert reader.call_count==2
    assert not boot.status()['execution_ready']
    assert boot.status()['startup_check']['code']=='outside_range'
