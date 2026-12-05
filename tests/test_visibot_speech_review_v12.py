"""Independent HTTP/thread-boundary review, with substitutes confined to tests."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import threading

from tests.test_visibot_public import relay
from tests.test_visibot_voice_control import owner_api
from tests.test_visibot_voice_epoch_v12 import headers, goal
from tests.test_visibot_speech_routes_v12 import SpeechStub, DEVICE


def test_http_context_survives_sync_thread_and_fences_inflight_create(owner_api, monkeypatch):
    client, app, _ = owner_api
    assert client.post('/api/operator', headers=headers(1), json={}).status_code == 200
    entered = threading.Event(); release = threading.Event(); observed = []
    original = app.state.coordinator.create

    def delayed(payload):
        observed.append(app.state.voice_epoch_context.get())
        entered.set()
        assert release.wait(5)
        return original(payload)

    monkeypatch.setattr(app.state.coordinator, 'create', delayed)
    with ThreadPoolExecutor(max_workers=1) as worker:
        late = worker.submit(client.post, '/api/tasks', headers=headers(1), json=goal('review-delayed-create'))
        try:
            assert entered.wait(5)
            assert client.post('/api/stop', headers=headers(2), json={'request_id':'review-stop-new'}).status_code == 200
        finally:
            release.set()
        assert late.result(timeout=5).status_code == 409
    assert observed == [('voice-epoch-test-client', 1)]
    assert app.state.coordinator.history()['tasks'] == []


def test_device_and_global_speech_caps_release_after_completed_calls(relay):
    client, forwarded = relay
    config = Path(os.environ['VISION_DEVICES_FILE'])
    devices = json.loads(config.read_text())
    devices['camera-b'] = dict(devices['camera-a'])
    devices['camera-c'] = dict(devices['camera-a'])
    config.write_text(json.dumps(devices))
    condition = threading.Condition(); release = threading.Event()

    class Blocked(SpeechStub):
        async def synthesize(self, text):
            with condition:
                self.calls.append(('entered', text)); condition.notify_all()
            assert await asyncio.to_thread(release.wait, 10)
            return await super().synthesize(text)

    service = Blocked(); client.app.state.visibot_speech = service
    def call(device):
        return client.post('/api/vision/devices/' + device + '/speech/tts',
            headers={**DEVICE, 'X-Vision-Device':device}, json={'text':'到，请指示！'})

    with ThreadPoolExecutor(max_workers=4) as workers:
        pending = [workers.submit(call, device) for device in ('camera-a','camera-a','camera-b','camera-b')]
        try:
            with condition:
                assert condition.wait_for(lambda: sum(row[0]=='entered' for row in service.calls)==4, timeout=5)
            assert call('camera-a').status_code == 429  # Per-device cap 2.
            assert call('camera-c').status_code == 429  # Global cap 4.
        finally:
            release.set()
        assert [future.result(timeout=5).status_code for future in pending] == [200]*4
    assert call('camera-a').status_code == 200  # Completion released all counters.
    assert forwarded == []
