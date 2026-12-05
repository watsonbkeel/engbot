"""Stop fences authenticated old voice requests at the actual owner boundary."""
from tests.test_visibot_voice_control import owner_api


def headers(epoch, token='voice-test-private-control-token'):
    return {'Authorization': 'Bearer ' + token, 'X-Vision-Device': 'camera',
            'X-Vision-Client': 'voice-epoch-test-client', 'X-Vision-Voice-Epoch': str(epoch)}


def goal(ident):
    return {'request_id': ident, 'description': '找花', 'target_kind': 'other',
            'quantity': 'all', 'framing_version': 2, 'execution_mode': 'paired_scan_as_you_go'}


def test_late_old_voice_create_cannot_revive_after_new_stop(owner_api):
    client, app, _ = owner_api
    assert client.post('/api/operator', headers=headers(1), json={}).status_code == 200
    assert client.post('/api/stop', headers=headers(2), json={'request_id': 'epoch-stop-new'}).status_code == 200
    result = client.post('/api/tasks', headers=headers(1), json=goal('epoch-old-create'))
    assert result.status_code == 409
    assert app.state.coordinator.history()['tasks'] == []


def test_unauthorized_epoch_cannot_poison_an_authorized_client(owner_api):
    client, app, _ = owner_api
    assert client.post('/api/stop', headers=headers(999, 'wrong-secret'), json={'request_id': 'epoch-fake-stop'}).status_code == 401
    assert client.post('/api/stop', headers=headers(1), json={'request_id': 'epoch-real-stop'}).status_code == 200
    assert app.state.coordinator.history()['tasks'] == []


def test_request_guard_rechecks_queued_request_after_stop_epoch_advances(owner_api):
    client, app, _ = owner_api
    context = app.state.voice_epoch_context
    assert client.post('/api/stop', headers=headers(3), json={'request_id': 'epoch-latest-stop'}).status_code == 200
    marker = context.set(('voice-epoch-test-client', 2))
    try:
        from pi.visibot import TaskError
        import pytest
        with pytest.raises(TaskError, match='过期|停止|撤销'):
            app.state.coordinator.create(goal('epoch-delayed-queued'))
    finally:
        context.reset(marker)
    assert app.state.coordinator.history()['tasks'] == []
