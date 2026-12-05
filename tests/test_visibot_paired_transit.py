"""Travel timing regressions; all hardware replacements remain in tests."""
from tests.test_visibot_paired_scan import rig, launch


def test_paired_scan_uses_existing_twenty_degree_transit_instead_of_double_steps(rig):
    runtime, owner, task, trace, _ = rig
    saved = launch(rig)
    first_frame = next(i for i, event in enumerate(trace) if event[0] == 'frame')
    moves = [event for event in trace[:first_frame] if event[0] == 'move']
    assert len(moves) == 4, '60 degrees horizontal plus 10 vertical should use four bounded moves'
    previous = (0, 0)
    for _, x, y in moves:
        assert abs(x - previous[0]) <= 20 and abs(y - previous[1]) <= 20
        assert -60 <= x <= 60 and 0 <= y <= 20
        previous = (x, y)
    assert saved['state'] == 'completed' and len(saved['photos']) == 1


def test_fast_transit_does_not_enable_unrestricted_legacy_motion(rig):
    import pytest
    from pi.visibot import TaskError, encode
    runtime, owner, task, trace, _ = rig
    with owner.store.connect() as con:
        con.execute('UPDATE tasks SET payload=? WHERE id=?',
                    (encode({**task['goal'], 'execution_mode': 'standard'}), task['task_id']))
    owner.begin(task['task_id'])
    runtime.lease_until = __import__('time').monotonic() + 30
    runtime.started = __import__('time').monotonic()
    with pytest.raises(TaskError):
        runtime.move_to(task['task_id'], 1, -20, 10, step_limit=20, face_search=True)
    assert not trace
