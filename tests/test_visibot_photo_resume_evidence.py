"""A pause after atomic photo commit must retain the real photographed pose."""
import threading

import pytest

from tests.test_visibot_paired_scan import rig  # noqa: F401
from tests.test_visibot_stream_scan import stream_rig  # noqa: F401


@pytest.mark.parametrize('fixture_name',['rig','stream_rig'])
def test_committed_photo_evidence_survives_pause_before_target_checkpoint(request,fixture_name):
    rt,owner,task,trace,peak=request.getfixturevalue(fixture_name)
    original=owner.save_photo
    paused=threading.Event()
    def pause_after_commit(ident,target,name,data,generation):
        result=original(ident,target,name,data,generation)
        if not paused.is_set():
            paused.set()
            owner.control(ident,dict(request_id='pause-photo-evidence-commit',action='pause'))
        return result
    owner.save_photo=pause_after_commit
    rt.start(task['task_id']);rt.thread.join(8)
    saved=owner.current(task['task_id'])
    assert saved['state']=='paused' and len(saved['photos'])==1
    # The target update occurs after save_photo and is interrupted by pause.
    assert 'latest_evidence' not in saved['targets'][0]
    photo=saved['photos'][0]
    assert 'photo_evidence' in photo['data'], 'the photo commit must atomically include its real-frame evidence'
    committed=photo['data']['photo_evidence']
    assert committed['pose']==[-48,10]
    assert committed['sequence']==photo['data']['source_sequence']
    assert committed['captured_at']==photo['data']['captured_at']
    owner.control(task['task_id'],dict(request_id='resume-photo-evidence-commit',action='resume'))
    rt.start(task['task_id']);rt.thread.join(8)
    saved=owner.current(task['task_id'])
    assert saved['state']=='completed'
    assert saved['targets'][0]['latest_evidence']==committed
    assert rt.camera.captures==len(saved['photos'])==1
    assert (rt.vision.x,rt.vision.y)==(0,0)
    assert committed['pose']!=[rt.vision.x,rt.vision.y], 'never reconstruct photo pose from later home/current pose'


def test_legacy_photo_without_frame_evidence_is_not_reconstructed_from_current_pose(rig):
    rt,owner,task,trace,peak=rig
    original=owner.save_photo
    paused=threading.Event()
    def legacy_commit(ident,target,name,data,generation):
        legacy={key:value for key,value in data.items() if key!='photo_evidence'}
        result=original(ident,target,name,legacy,generation)
        if not paused.is_set():
            paused.set()
            owner.control(ident,dict(request_id='pause-legacy-photo-evidence',action='pause'))
        return result
    owner.save_photo=legacy_commit
    rt.start(task['task_id']);rt.thread.join(8)
    saved=owner.current(task['task_id'])
    assert saved['state']=='paused' and len(saved['photos'])==1
    owner.control(task['task_id'],dict(request_id='resume-legacy-photo-evidence',action='resume'))
    rt.start(task['task_id']);rt.thread.join(8)
    saved=owner.current(task['task_id'])
    assert saved['state']=='completed'
    assert 'photo_evidence' not in saved['photos'][0]['data']
    assert 'latest_evidence' not in saved['targets'][0]
    assert rt.camera.captures==1
