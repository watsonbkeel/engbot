"""Performance regressions preserve frame evidence and runtime decisions."""
import array
import base64
import json
import logging
import sqlite3
import time
import threading
from unittest.mock import Mock

import cv2
import numpy as np
import pytest
from tests.test_visibot_runtime import execution
from tests.test_visibot_speech_connections import http_server
from tests.test_visibot_public import relay, PARENT


def camera_frame(sequence=7):
    image=np.random.default_rng(7).integers(0,255,(360,640,3),dtype=np.uint8)
    ok,jpeg=cv2.imencode('.jpg',image,[cv2.IMWRITE_JPEG_QUALITY,70]);assert ok
    return dict(image=image,sequence=sequence,monotonic=time.monotonic(),captured_at=time.time(),
                jpeg=base64.b64encode(jpeg).decode(),motion=0.,brightness=100.,sharpness=50.)


def test_observation_reuses_same_frame_jpeg_without_changing_full_size_quality(monkeypatch):
    from pi.vision_worker import Worker
    worker=Worker();worker.camera=object();worker.producer=True
    frame=camera_frame();worker.latest=lambda **kwargs:dict(frame)
    encoder=Mock(side_effect=AssertionError('same frame must not be encoded twice'))
    monkeypatch.setattr(cv2,'imencode',encoder)
    result=worker.call({'action':'frame'})
    assert result['jpeg']==frame['jpeg'] and result['sequence']==7
    assert result['sharpness']==pytest.approx(cv2.Laplacian(cv2.cvtColor(frame['image'],cv2.COLOR_BGR2GRAY),cv2.CV_64F).var())
    encoder.assert_not_called()


def test_vad_logs_configured_silence_instead_of_hardcoded_six():
    from pi.audio import VoiceActivity
    rows=[];vad=VoiceActivity(silence_chunks=10,log=lambda fmt,*args:rows.append(fmt%args))
    vad.feed(array.array('h',[1000]*1600).tobytes())
    for _ in range(3):vad.feed(b'\0'*3200)
    assert any('3/10' in row for row in rows),rows


def test_metrics_distinguish_actual_operations_from_frames_and_bound_samples():
    from pi.visibot_metrics import Metrics
    metrics=Metrics('test',sample_limit=4)
    metrics.add('frames');metrics.add('encoded',2);metrics.add('reused',3)
    for i in range(10):metrics.observe('decode_ms',i)
    snap=metrics.snapshot()
    assert snap['counts']=={'frames':1,'encoded':2,'reused':3}
    assert snap['samples']['decode_ms']['total']==10
    assert snap['samples']['decode_ms']['window_count']==4
    assert metrics.snapshot()['run_id']==snap['run_id']
    assert Metrics('test').snapshot()['run_id']!=snap['run_id']


def test_voice_metrics_count_reasons_without_changing_admission_or_logging_text():
    from tests.test_visibot_voice_noise_v12 import setup
    from tests.test_visibot_speech_v12 import wav_bytes
    pipeline,voice,speech,client=setup(Mock())
    try:
        assert not pipeline.submit(wav_bytes(),'私密背景词',.8,echo=True)
        speech.playing=True
        assert not pipeline.submit(wav_bytes(),'另一私密词',.8)
        snap=pipeline.metrics.snapshot()
        assert snap['counts']['segments']==2
        assert snap['counts']['drop_unproven_echo']==1
        assert snap['counts']['drop_active_playback_guard']==1
        assert '私密' not in json.dumps(snap,ensure_ascii=False)
        pipeline.transcribe.assert_not_called()
    finally:pipeline.close()


def test_metadata_preview_never_encodes_but_task_frame_encodes_once(monkeypatch):
    from pi.vision_worker import Worker
    worker=Worker();worker.camera=object();worker.producer=True
    frame=camera_frame();frame.pop('jpeg');worker.latest=lambda **kwargs:dict(frame)
    original=cv2.imencode;encoded=[]
    monkeypatch.setattr(cv2,'imencode',lambda *a,**kw:(encoded.append(1) or original(*a,**kw)))
    assert 'jpeg' not in worker.call({'action':'preview','include_jpeg':False})
    assert encoded==[]
    task=worker.call({'action':'frame'})
    preview=worker.call({'action':'preview'})
    assert task['jpeg']==preview['jpeg'] and task['sequence']==preview['sequence']
    assert len(encoded)==1


def test_preview_wait_does_not_hold_state_lock_or_commit_after_camera_generation_changes(execution):
    runtime,owner,task=execution
    entered=threading.Event();release=threading.Event()
    def slow(body):
        entered.set();assert release.wait(2)
        runtime.closed.set()
        return {k:v for k,v in camera_frame().items() if k!='image'}
    runtime.camera.call=slow
    thread=threading.Thread(target=runtime.preview_loop);thread.start()
    try:
        assert entered.wait(1)
        acquired=runtime.lock.acquire(timeout=.1)
        assert acquired,'preview blocked lifecycle/state lock'
        try:runtime.camera_generation+=1;runtime.preview=None
        finally:runtime.lock.release()
        release.set();thread.join(2)
        assert runtime.preview is None,'old frame was committed after invalidation'
    finally:release.set();runtime.closed.set();thread.join(3)


def test_readonly_task_queries_do_not_request_write_lock_and_cannot_mutate(tmp_path):
    from pi.visibot import TaskStore,TaskCoordinator
    store=TaskStore(tmp_path/'state.sqlite','camera');owner=TaskCoordinator(store,Mock())
    with store.connect() as writer:
        # A RESERVED lock permits read-only snapshots, not another BEGIN IMMEDIATE.
        writer.execute('PRAGMA busy_timeout=10')
        result=[];errors=[]
        def read():
            try:result.append(owner.history())
            except Exception as e:errors.append(e)
        thread=threading.Thread(target=read);thread.start();thread.join(.4)
        assert result and not errors,'pure read waited behind reserved write lock'
    with store.read() as con:
        with pytest.raises(sqlite3.OperationalError):con.execute("DELETE FROM tasks")


def test_control_connections_reuse_tcp_but_stop_has_its_own_pool(http_server,monkeypatch):
    from pi.vision_client import VisionClient
    base,seen=http_server;monkeypatch.setenv('VISION_OWNER_URL',base)
    monkeypatch.setenv('VISION_WEB_TOKEN','performance-test-token')
    client=VisionClient()
    try:
        client.request('POST','/api/operator',{})
        client.request('POST','/api/operator',{})
        client.request('POST','/api/stop',{})
        assert seen[0][0]==seen[1][0]
        assert seen[2][0]!=seen[0][0]
    finally:client.close()


def test_relay_pools_live_for_app_lifespan_and_credentials_remain_per_request(relay,monkeypatch):
    client,seen=relay
    pools=client.app.state.vision_relay_pools
    url='/api/vision/devices/camera-a/status?student_id=s001'
    assert client.get(url,headers=PARENT).status_code==200
    monkeypatch.setenv('VISION_RELAY_TEST_TOKEN','rotated-device-test-token')
    assert client.get(url,headers=PARENT).status_code==200
    assert client.app.state.vision_relay_pools is pools
    assert len(pools)==3 and len({id(v) for v in pools.values()})==3
    assert seen[-1].headers['Authorization']=='Bearer rotated-device-test-token'


def test_camera_ready_backoff_keeps_freshness_and_bounds_request_count(monkeypatch):
    from pi.vision_client import VisionClient,VisionControlError
    import pi.vision_client as module
    clock=[100.];sleeps=[]
    monkeypatch.setattr(module.time,'monotonic',lambda:clock[0])
    def sleep(seconds):sleeps.append(seconds);clock[0]+=seconds
    monkeypatch.setattr(module.time,'sleep',sleep)
    client=VisionClient();client.acquire_control=Mock();requests=[]
    def request(*args):
        requests.append(args)
        return dict(execution_ready=True,camera_active=True,camera_fresh=False)
    client.request=request
    try:
        with pytest.raises(VisionControlError):client.prepare_camera()
        assert len(requests)+client.acquire_control.call_count<25
        assert sleeps[:4]==[.1,.2,.4,.8]
        assert clock[0]<=106.001
    finally:client.close()


def test_metrics_snapshot_is_throttled_before_serialization(monkeypatch):
    from pi.visibot_metrics import Metrics
    metric=Metrics('camera');snapshot=Mock(wraps=metric.snapshot)
    monkeypatch.setattr(metric,'snapshot',snapshot)
    assert metric.due_snapshot(force=True)['component']=='camera'
    for _ in range(100):assert metric.due_snapshot() is None
    assert snapshot.call_count==1


def test_inactive_camera_cannot_return_leftover_fresh_preview(execution):
    from pi.visibot import TaskError
    runtime,_,_=execution
    runtime.camera_active=False;runtime.preview=b'old';runtime.preview_frame={'monotonic':time.monotonic()}
    with pytest.raises(TaskError):runtime.request_preview()


def test_preview_demand_expires_but_metadata_keeps_updating(execution):
    runtime,_,_=execution
    seen=[]
    runtime.live_clients.clear();runtime.http_preview_until=time.monotonic()+3
    def call(body):
        seen.append(body['include_jpeg'])
        frame=camera_frame(len(seen));frame.pop('image')
        if not body['include_jpeg']:frame.pop('jpeg')
        if len(seen)==1:runtime.http_preview_until=0
        if len(seen)==2:runtime.live_clients.add('test-viewer')
        if len(seen)==3:runtime.closed.set()
        return frame
    runtime.camera.call=call
    runtime.preview_loop()
    assert seen==[True,False,True]
    assert runtime.preview is None and runtime.preview_frame['sequence']==2


def test_relay_real_tcp_reuse_and_lifespan_closes_pools(db,tmp_path,http_server,monkeypatch):
    from fastapi.testclient import TestClient
    from english_class.public_api import create_app
    base,seen=http_server
    db.add_student('s001','Parent_A_very_long_token','Brain_A_very_long_token')
    config=tmp_path/'devices.json'
    config.write_text(json.dumps({'camera-a':{'base_url':base,'token_env':'VISION_RELAY_TEST_TOKEN','students':['s001']}}));config.chmod(0o600)
    monkeypatch.setenv('VISION_DEVICES_FILE',str(config));monkeypatch.setenv('VISION_RELAY_TEST_TOKEN','test-device-token-1234')
    monkeypatch.setenv('VISIBOT_MP_STATE_DIR',str(tmp_path/'mp'))
    app=create_app(db)
    with TestClient(app) as client:
        pools=app.state.vision_relay_pools
        for _ in range(2):
            response=client.post('/api/vision/devices/camera-a/operator?student_id=s001',json={},headers=PARENT)
            assert response.status_code==200,response.text
        assert seen[0][0]==seen[1][0]
    assert app.state.vision_relay_pools is None
    assert all(pool.is_closed for pool in pools.values())


def test_stop_bypasses_saturated_control_pool_and_posts_are_not_retried(monkeypatch):
    from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
    from pi.vision_client import VisionClient,VisionControlError
    entered=threading.Barrier(5);release=threading.Event();seen=[];results=[]
    class Handler(BaseHTTPRequestHandler):
        protocol_version='HTTP/1.1'
        def log_message(self,*args):pass
        def do_POST(self):
            self.rfile.read(int(self.headers.get('Content-Length',0)));seen.append(self.path)
            if self.path=='/api/operator':entered.wait(timeout=4);release.wait(5)
            body=b'{}';self.send_response(503 if self.path=='/api/stop' else 200)
            self.send_header('Content-Length',str(len(body)));self.end_headers();self.wfile.write(body)
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
    serving=threading.Thread(target=server.serve_forever,daemon=True);serving.start()
    monkeypatch.setenv('VISION_OWNER_URL','http://127.0.0.1:'+str(server.server_port))
    monkeypatch.setenv('VISION_WEB_TOKEN','test-device-token-1234');client=VisionClient()
    workers=[threading.Thread(target=lambda:results.append(client.request('POST','/api/operator',{}))) for _ in range(4)]
    try:
        for worker in workers:worker.start()
        entered.wait(timeout=4)
        start=time.monotonic()
        with pytest.raises(RuntimeError):client.request('POST','/api/stop',{})
        assert time.monotonic()-start<1 and seen.count('/api/stop')==1
    finally:
        release.set()
        for worker in workers:worker.join(6)
        client.close();server.shutdown();server.server_close();serving.join(2)
    assert len(results)==4
