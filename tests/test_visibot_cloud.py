"""Cloud protocol regressions. Provider substitutes exist only in this file."""
import base64
import io
import json

import httpx
import pytest
from PIL import Image
from fastapi.testclient import TestClient
from tests.test_visibot_runtime import execution


def image():
    out=io.BytesIO();Image.new('RGB',(640,360),'white').save(out,format='JPEG')
    return base64.b64encode(out.getvalue()).decode()


def config(monkeypatch):
    for k,v in {'VISIBOT_CLOUD_ENABLED':'1','VISIBOT_CLOUD_BASE_URL':'https://primary.example/v1',
        'VISIBOT_CLOUD_API_KEY':'primary-private-key','VISIBOT_CLOUD_MODEL':'primary-model',
        'VISIBOT_CLOUD_GATEWAY_TOKEN':'gateway-private-token-test',
        'VISIBOT_CLOUD_FALLBACK_BASE_URL':'https://fallback.example/v1',
        'VISIBOT_CLOUD_FALLBACK_API_KEY':'fallback-private-key',
        'VISIBOT_CLOUD_FALLBACK_MODEL':'fallback-model'}.items():monkeypatch.setenv(k,v)


def request():
    return dict(request_id='cloud-request-001',sequence=12,image=image(),action='detect',
                goal={'target_kind':'person','description':'找人','match_mode':'category'})


def test_cloud_fallback_uses_images_and_records_actual_provider_without_leaking_keys(monkeypatch):
    from english_class.vision_cloud import create_app
    config(monkeypatch);seen=[]
    def handle(req):
        body=json.loads(req.content);seen.append((req.url.host,body))
        assert body['stream'] is False
        assert body['messages'][1]['content'][1]['type']=='image_url'
        if req.url.host=='primary.example':return httpx.Response(503,json={'error':'secret primary-private-key'})
        return httpx.Response(200,json={'choices':[{'message':{'content':json.dumps({'detections':[{'box':[.4,.2,.2,.5],'confidence':'high'}]})}}]})
    with TestClient(create_app(transport=httpx.MockTransport(handle))) as c:
        out=c.post('/perceive',json=request(),headers={'Authorization':'Bearer gateway-private-token-test'})
        assert out.status_code==200,out.text
        assert out.json()['provider']['fallback_used']
        assert out.json()['provider']['model']=='fallback-model'
        assert out.json()['sequence']==12
        assert len(seen)==2 and 'private-key' not in out.text
        assert c.get('/openapi.json').status_code==404


def test_cloud_missing_auth_or_disabled_never_calls_provider(monkeypatch):
    from english_class.vision_cloud import create_app
    config(monkeypatch);monkeypatch.setenv('VISIBOT_CLOUD_ENABLED','0')
    with TestClient(create_app(transport=httpx.MockTransport(lambda r:pytest.fail('must not call')))) as c:
        assert c.post('/perceive',json=request()).status_code==401
        assert c.post('/perceive',json=request(),headers={'Authorization':'Bearer gateway-private-token-test'}).status_code==503


@pytest.mark.parametrize('box',[[.9,0,.5,.2],[-.1,0,.2,.2],[0,0,0,.2],[True,0,.2,.2],[0,0,float('nan'),.2]])
def test_bad_provider_boxes_fail_closed(monkeypatch,box):
    from english_class.vision_cloud import create_app
    config(monkeypatch)
    def handle(req):return httpx.Response(200,json={'choices':[{'message':{'content':json.dumps({'detections':[{'box':box,'confidence':'high'}]})}}]})
    with TestClient(create_app(transport=httpx.MockTransport(handle))) as c:
        out=c.post('/perceive',json=request(),headers={'Authorization':'Bearer gateway-private-token-test'})
        assert out.status_code==502
        assert 'private-key' not in out.text


def test_cloud_face_region_is_allowed_but_identity_comparison_is_rejected(monkeypatch):
    from english_class.vision_cloud import create_app
    config(monkeypatch)
    with TestClient(create_app(transport=httpx.MockTransport(lambda r:pytest.fail('identity must not call')))) as c:
        data=request();data['goal']={'target_kind':'reference','match_mode':'face'};data['reference']=image()
        assert c.post('/perceive',json=data,headers={'Authorization':'Bearer gateway-private-token-test'}).status_code==422


def test_worker_never_imports_or_loads_local_model():
    from pathlib import Path
    source=Path('pi/vision_worker.py').read_text()
    assert 'from pi.vision_cv import' not in source
    assert 'vision_embedding' not in source
    assert 'FaceRecognizer' not in source


def test_cloud_stability_requires_real_two_second_sensor_history():
    from pi.vision_geometry import CloudStableGate
    gate=CloudStableGate()
    frame=dict(sequence=12,monotonic=10.,visible=True,error_x=.01,error_y=.01,
               motion=.0,sharpness=100,brightness=100,cloud_stable_seconds=1.9,cloud_stable_frames=29)
    assert not gate.update(frame,10.)['ready']
    frame.update(sequence=13,monotonic=10.1,cloud_stable_seconds=2.1,cloud_stable_frames=33)
    assert gate.update(frame,10.1)['ready']
    assert not gate.update(frame,10.1)['ready']
    frame.update(sequence=14,monotonic=10.2)
    assert not gate.update(frame,11.)['ready']


def test_worker_revalidates_cloud_snapshot_and_sensor_stability_without_models(monkeypatch):
    import time
    import cv2
    import numpy as np
    from pi.vision_worker import Worker
    w=Worker();now=time.monotonic()
    # Sensor evidence has a controlled clock; OpenCV cold initialization time
    # on a test host must not age the synthetic frame beyond the production gate.
    monkeypatch.setattr('pi.vision_worker.time.monotonic',lambda:now)
    rng=np.random.default_rng(42);raw=rng.integers(0,256,(360,640,3),dtype=np.uint8)
    gray=cv2.resize(cv2.cvtColor(raw,cv2.COLOR_BGR2GRAY),(160,90))
    w.anchor={'sequence':1,'monotonic':now-2.2,'gray':gray}
    for i in range(34):
        sample={'sequence':i+1,'monotonic':now-2.2+i/15,'motion':0,'sharpness':100,'brightness':128}
        w.history.append({**sample,'gray':gray.copy()})
    w.latest_frame={**sample,'image':raw,'jpeg':'image-test','captured_at':time.time()}
    result=w.call({'action':'validate_cloud','sequence':1,'detections':[{'box':[.35,.35,.3,.3],'confidence':'high'}]})
    assert result['cloud_stable_seconds']>=2 and result['cloud_stable_frames']>=30
    assert result['monotonic']==sample['monotonic'] and result['cloud_evaluated_sequence']==1
    assert len(result['detections'][0]['signature'])==96
    with pytest.raises(ValueError,match='替代'):w.call({'action':'validate_cloud','sequence':2,'detections':[]})
    w.latest_frame['image']=np.zeros_like(raw)
    with pytest.raises(ValueError,match='画面或目标已变化'):w.call({'action':'validate_cloud','sequence':1,'detections':[]})


def test_notification_consent_is_task_scoped_and_a_sent_task_cannot_be_resubscribed(tmp_path,monkeypatch):
    import hashlib,time,asyncio
    from english_class.vision_mp import MiniSessions
    for k,v in {'VISIBOT_WECHAT_APP_ID':'test-app','VISIBOT_WECHAT_APP_SECRET':'test-secret',
               'VISIBOT_WECHAT_TEMPLATE_ID':'test-template','VISIBOT_WECHAT_TEMPLATE_FIELDS':'{"thing1":"status","number2":"photos"}'}.items():monkeypatch.setenv(k,v)
    seen=[]
    def handler(r):
        seen.append(r.url.path)
        if r.url.path.endswith('/token'):return httpx.Response(200,json={'access_token':'test-access','expires_in':7200})
        return httpx.Response(200,json={'errcode':0})
    mp=MiniSessions(tmp_path,lambda t:None,lambda *args:None,transport=httpx.MockTransport(handler),
                    credential_valid=lambda digest:{'student_id':'s001','role':'parent'} if digest=='test-anchor' else None)
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from pi.vision_media import PhotoVault
    nonce=b'x'*12;cipher=nonce+AESGCM(PhotoVault(tmp_path).key()).encrypt(nonce,b'test-openid',b'visibot-openid')
    token='vmp_test-secret';task='a'*32
    with mp.connect() as con:
        con.execute('INSERT INTO bindings (openid_hash,student,device,openid_cipher,credential_hash) VALUES (?,?,?,?,?)',('hash','s001','camera',cipher,'test-anchor'))
        con.execute('INSERT INTO sessions VALUES (?,?,?,?,?)',(hashlib.sha256(token.encode()).hexdigest(),'hash','s001','camera',time.time()+100))
    with pytest.raises(ValueError):mp.subscribe('wrong-token',task)
    mp.subscribe(token,task);item=mp.pending_notifications()[0]
    asyncio.run(mp.notify(item,{'state':'completed','photos':[]}))
    mp.subscribe(token,task)
    assert mp.pending_notifications()==[]
    asyncio.run(mp.notify(item,{'state':'completed','photos':[]}))
    assert seen.count('/cgi-bin/message/subscribe/send')==1


def test_new_photo_expiry_removes_encrypted_thumbnail_but_keeps_legacy(execution):
    import time,uuid,hashlib
    runtime,owner,task=execution
    ident=task['task_id'];owner.begin(ident);generation=owner.current(ident)['generation']
    old='task_'+uuid.uuid4().hex+'.jpg';new='task_'+uuid.uuid4().hex+'.jpg'
    legacy=runtime.directory/old;legacy.write_bytes(b'legacy-jpeg-stays')
    current=runtime.directory/new;current.write_bytes(b'new-private-jpeg')
    runtime.vault.seal(current)
    cache=runtime.directory/'thumbnails';cache.mkdir()
    thumb=cache/(hashlib.sha256(b'new-private-jpeg').hexdigest()+'.jpg');thumb.write_bytes(b'encrypted-thumbnail')
    owner.save_photo(ident,'T001',old,{'verified':True},generation)
    owner.save_photo(ident,'T002',new,{'verified':True,'retain_until':time.time()-1},generation)
    owner.record(ident,'finished',{'success':2},state='completed',generation=generation)
    runtime.expire_media()
    assert legacy.read_bytes()==b'legacy-jpeg-stays'
    assert not current.exists() and not thumb.exists()
    photos={p['name']:p['data'] for p in owner.current(ident)['photos']}
    assert photos[old].get('expired') is not True
    assert photos[new]['expired'] is True


def test_scan_observation_is_encrypted_before_becoming_readable(execution):
    runtime,owner,task=execution
    runtime.preview=b'\xff\xd8private-observation'
    runtime.observed_jpeg=(1,runtime.preview)
    name=runtime.record_observation(task['task_id'],{'sequence':1},[0,0])
    path=runtime.directory/name
    assert path.read_bytes().startswith(b'VBE1')
    assert runtime.vault.read(path)==runtime.preview
