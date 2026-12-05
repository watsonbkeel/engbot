"""Twenty-second voice idle cleanup; no live provider or hardware."""
from __future__ import annotations

import threading
import time
from unittest.mock import Mock

from pi.visibot_prompts import PROMPTS
from pi.visibot_voice import CommandPipeline, VisualVoice
from pi.vision_client import VisionClient


def _speech():
    speech = Mock(playing=False, guard_until=0.0, epoch=1)
    speech.say = Mock()
    speech.clear_pending = Mock()
    speech.interrupt = Mock()
    return speech


def test_wake_only_opens_a_twenty_second_command_window(monkeypatch):
    now = [100.0]
    monkeypatch.setattr("pi.visibot_voice.time.monotonic", lambda: now[0])
    voice = VisualVoice(client=Mock(poll_terminal=Mock(return_value=False)), speak=Mock())

    assert voice.handle("防空营长", .99)
    assert voice.until == 120.0


def test_expired_window_runs_cleanup_once_and_waits_for_next_wake():
    client = Mock(poll_terminal=Mock(return_value=False), watching_task=False)
    client.idle_timeout_recover.return_value = PROMPTS["manual_done"]
    speech = _speech()
    voice = VisualVoice(client=client, speak=speech.say)
    pipeline = CommandPipeline(voice, speech, transcribe=Mock())
    try:
        voice.until = time.monotonic() - 1
        assert pipeline.expire_idle() is True
        assert pipeline.expire_idle() is False
        pipeline.timeout_future.result(timeout=2)

        assert voice.until == 0
        client.idle_timeout_recover.assert_called_once()
        assert [item.args for item in speech.say.call_args_list] == [
            (PROMPTS["stopping"],),
            (PROMPTS["manual_done"],),
        ]
    finally:
        pipeline.close()


def test_idle_timeout_does_not_cancel_a_command_already_being_processed():
    client = Mock(poll_terminal=Mock(return_value=False), watching_task=False)
    speech = _speech()
    voice = VisualVoice(client=client, speak=speech.say)
    pipeline = CommandPipeline(voice, speech, transcribe=Mock())
    try:
        voice.until = time.monotonic() - 1
        pipeline.pending_epoch = pipeline.epoch
        assert pipeline.expire_idle() is False
        client.idle_timeout_recover.assert_not_called()
    finally:
        pipeline.pending_epoch = None
        pipeline.close()


def test_timeout_recovery_stops_owned_task_then_turns_light_off_and_centers(monkeypatch):
    client = VisionClient()
    client.watching_task = True
    client.watched_id = "voice-task"
    client._lease_generation = 3
    calls = []
    status = {
        "operator": {"operator": True, "occupied": True},
        "active_task": {"task_id": "voice-task", "state": "running", "generation": 4},
        "operation_in_progress": True,
        "lights_on": True,
        "camera_active": True,
        "execution_ready": True,
        "calibrated": True,
        "x": 15,
        "y": 5,
        "default_center": {"x": 0, "y": 0},
        "calibration": {"x_min": -60, "x_max": 60, "y_min": -20, "y_max": 30},
    }
    task = {
        "task_id": "voice-task", "state": "running", "generation": 4,
        "paired_scan": {"signal_token": "pulse", "signal_target": "T001", "signal_results": {}},
    }

    def request(method, path, body=None):
        calls.append((method, path, body))
        if path == "/api/status":
            return dict(status)
        if path == "/api/tasks/voice-task" and method == "GET":
            return dict(task)
        if path == "/api/tasks/voice-task/control":
            task["state"] = "stopping"
            status["active_task"] = {"task_id": "voice-task", "state": "stopping", "generation": 5}
            return dict(task)
        if path == "/api/operator" and body == {"renew": True}:
            return {"operator": True}
        if path == "/api/operator" and body == {}:
            return {"operator": True}
        if path == "/api/operator" and body == {"release": True}:
            return {"operator": False}
        if path == "/api/camera" and body == {"on": False}:
            status["camera_active"] = False
            return dict(status)
        if path == "/api/commands":
            steps = body["steps"]
            if steps == [{"action": "lights", "on": False}]:
                status["lights_on"] = False
            elif steps == [{"action": "move", "direction": "center", "angle": 0}]:
                status["x"] = status["y"] = 0
            else:
                raise AssertionError(steps)
            return {"ok": True, "x": status["x"], "y": status["y"], "calibrated": True}
        raise AssertionError((method, path, body))

    client.request = request
    # Settle the old worker on the first bounded wait.
    def settle(_event, _delay):
        task["state"] = "stopped"
        task["paired_scan"]["signal_results"]["T001"] = {"off_confirmed": True}
        status["active_task"] = None
        status["operation_in_progress"] = False
        return False

    client._watch_wait = settle
    try:
        assert client.idle_timeout_recover() == PROMPTS["manual_done"]
    finally:
        client.close()

    assert sum(path == "/api/tasks/voice-task/control" for _, path, _ in calls) == 1
    commands = [body["steps"] for method, path, body in calls if method == "POST" and path == "/api/commands"]
    assert commands == [
        [{"action": "lights", "on": False}],
        [{"action": "move", "direction": "center", "angle": 0}],
    ]
    assert [(path, body) for method, path, body in calls if method == "POST" and path == "/api/camera"] == [
        ("/api/camera", {"on": False})
    ]
    assert client.watching_task is False


def test_timeout_never_moves_when_stop_or_position_is_unconfirmed():
    client = VisionClient()
    client.watching_task = True
    client.watched_id = "voice-task"
    calls = []
    task = {"task_id": "voice-task", "state": "running", "generation": 1, "paired_scan": {}}
    status = {
        "operator": {"operator": True, "occupied": True},
        "active_task": {"task_id": "voice-task", "state": "running", "generation": 1},
        "operation_in_progress": True,
        "lights_on": None,
        "execution_ready": False,
        "calibrated": False,
        "x": 0,
        "y": 0,
        "default_center": {"x": 0, "y": 0},
        "calibration": None,
    }

    def request(method, path, body=None):
        calls.append((method, path, body))
        if path == "/api/status":
            return dict(status)
        if path == "/api/tasks/voice-task" and method == "GET":
            return dict(task)
        if path == "/api/tasks/voice-task/control":
            task["state"] = "stopping"
            return dict(task)
        raise AssertionError((method, path, body))

    client.request = request
    client.idle_settle_seconds = 0
    try:
        assert client.idle_timeout_recover() == PROMPTS["operation_error"]
    finally:
        client.close()
    assert not any(path == "/api/commands" for _, path, _ in calls)


def test_timeout_does_not_stop_or_move_someone_elses_task():
    client = VisionClient()
    client.watching_task = True
    client.watched_id = "old-voice-task"
    calls = []
    status = {
        "operator": {"operator": True, "occupied": True},
        "active_task": None,
        "operation_in_progress": True,
        "lights_on": False,
        "execution_ready": True,
        "calibrated": True,
        "x": 10,
        "y": 0,
        "default_center": {"x": 0, "y": 0},
        "calibration": {"x_min": -60, "x_max": 60, "y_min": -20, "y_max": 30},
    }
    task = {"task_id": "old-voice-task", "state": "running", "generation": 1, "paired_scan": {}}
    status_reads = [0]

    def request(method, path, body=None):
        calls.append((method, path, body))
        if path == "/api/status":
            status_reads[0] += 1
            if status_reads[0] > 1:
                status["operator"] = {"operator": False, "occupied": True}
                status["active_task"] = {"task_id": "old-voice-task", "state": "running", "generation": 2}
            return dict(status)
        if path == "/api/tasks/old-voice-task" and method == "GET":
            return dict(task)
        raise AssertionError((method, path, body))

    client.request = request
    try:
        assert client.idle_timeout_recover() == PROMPTS["controller_busy"]
    finally:
        client.close()
    assert not any(path.endswith("/control") or path == "/api/commands" for _, path, _ in calls)
