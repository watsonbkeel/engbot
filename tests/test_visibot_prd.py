"""v1.1 regressions. No production provider or hardware actions."""
import hashlib
import time
from types import SimpleNamespace
import httpx
import pytest
from english_class.vision_mp import MiniSessions
from pi.vision_runtime import ConfirmInput

@pytest.fixture
def sessions(tmp_path, monkeypatch):
    monkeypatch.setenv('VISIBOT_WECHAT_APP_ID','test-app')
    monkeypatch.setenv('VISIBOT_WECHAT_APP_SECRET','test-secret')
    def grant(device,who):
        if device!='camera' or who['student_id']!='student':raise ValueError('no grant')
    return MiniSessions(tmp_path,lambda token: {'role':'parent','student_id':'student'} if token=='parent' else None,grant,
        httpx.MockTransport(lambda r:httpx.Response(200,json={'openid':'real-test-exchange'})),
        credential_valid=lambda digest:{'role':'parent','student_id':'student'} if digest==hashlib.sha256(b'parent').hexdigest() else None)

@pytest.mark.asyncio
async def test_binding_ticket_code_atomic_and_revocation(sessions):
    login=await sessions.login({'code':'wx-code-123'})
    assert login['binding_required'] and 'token' not in login
    issued=sessions.issue_code('camera',{'role':'parent','student_id':'student'},credential='parent')
    assert len(issued['binding_code'])>=20
    bound=sessions.exchange({'login_ticket':login['login_ticket'],'device_id':'camera','binding_code':issued['binding_code']},'test-ip')
    who=sessions.authenticate(bound['token'])
    assert who['vision_device']=='camera' and who['vision_session']
    with pytest.raises(ValueError):sessions.exchange({'login_ticket':login['login_ticket'],'device_id':'camera','binding_code':issued['binding_code']},'test-ip')
    with sessions.connect() as con:
        dump=' '.join(str(r) for r in con.execute('SELECT * FROM binding_codes'))
        assert issued['binding_code'] not in dump
    sessions.revoke(bound['token'],unbind=True)
    assert sessions.authenticate(bound['token']) is None
    assert not sessions.session_valid(who['vision_session_id'])

@pytest.mark.asyncio
async def test_binding_limits_and_expiry(sessions):
    issued=sessions.issue_code('camera',{'role':'parent','student_id':'student'},credential='parent')
    login=await sessions.login({'code':'wx-code-123'})
    for _ in range(5):
        with pytest.raises(ValueError):sessions.exchange({'login_ticket':login['login_ticket'],'device_id':'camera','binding_code':'incorrect'},'ip')
    with pytest.raises(ValueError):sessions.exchange({'login_ticket':login['login_ticket'],'device_id':'camera','binding_code':issued['binding_code']},'ip')
    with sessions.connect() as con:con.execute('UPDATE tickets SET expires=0')
    with pytest.raises(ValueError):sessions.exchange({'login_ticket':login['login_ticket'],'device_id':'camera','binding_code':issued['binding_code']},'another')
    with pytest.raises(ValueError):sessions.issue_code('camera',{'role':'parent','student_id':'student','vision_session':True})


def test_confirm_accepts_explicit_atomic_set():
    body=ConfirmInput(request_id='atomic-123',selection='all',target_ids=['T001','T002'],expected_generation=3)
    assert body.target_ids==['T001','T002']
    with pytest.raises(ValueError):ConfirmInput(request_id='atomic-123',selection='selected',target_ids=['T001','T002'],expected_generation=3)

from tests.test_visibot_runtime import execution
from pi.visibot import TaskError, encode

def test_atomic_confirmation_rejects_stale_without_mutation(execution):
    runtime,owner,task=execution
    ident=task['task_id'];owner.begin(ident);generation=owner.current(ident)['generation']
    targets=[{'target_id':f'T00{i}','status':'pending_confirmation','pose':[0,0],'box':[.4,.4,.2,.2]} for i in [1,2]]
    owner.save_targets(ident,targets,generation)
    owner.record(ident,'confirmation_required',{},state='awaiting_confirmation',generation=generation)
    body=dict(request_id='select-both',selection='all',target_ids=['T001','T002'],expected_generation=generation)
    with pytest.raises(TaskError):runtime.confirm(ident,{**body,'expected_generation':generation-1})
    assert all(t['status']=='pending_confirmation' for t in owner.current(ident)['targets'])
    result=runtime.confirm(ident,body)
    assert result['state']=='paused' and all(t['status']=='confirmed' for t in result['targets'])
    assert runtime.confirm(ident,body)==result


def test_manual_gallery_expiry_single_delete_and_legacy(execution,tmp_path,monkeypatch):
    runtime,owner,task=execution
    monkeypatch.setenv('VISION_IMAGE_DIR',str(tmp_path/'manual'))
    path=runtime.manual_capture()
    gallery=runtime.media.gallery(source='manual')
    assert len(gallery['photos'])==1
    item=gallery['photos'][0]
    assert item['task_id'] is None and item['source']=='manual'
    assert item['retain_until']-item['captured_at']==pytest.approx(7*86400,abs=2)
    assert runtime.media.path(path.name).is_file()
    runtime.media.delete(item['photo_id'])
    with pytest.raises(TaskError):runtime.media.path(path.name)
    assert runtime.media.delete(item['photo_id'])['ok']
    assert runtime.media.gallery()['photos']==[]
    # Legacy explicit deadline reads are fenced even in an unfinished task.
    name='task_'+'a'*32+'.jpg';(runtime.directory/name).write_bytes(b'old')
    owner.begin(task['task_id']);generation=owner.current(task['task_id'])['generation']
    owner.save_photo(task['task_id'],'T001',name,{'verified':True,'retain_until':time.time()-1},generation)
    with pytest.raises(TaskError):runtime.media.path(name)
    assert runtime.media.gallery()['photos']==[]


def test_delete_all_freezes_snapshot_and_refuses_active(execution,tmp_path,monkeypatch):
    runtime,owner,task=execution
    monkeypatch.setenv('VISION_IMAGE_DIR',str(tmp_path/'manual'))
    runtime.manual_capture()
    with pytest.raises(TaskError):runtime.media.delete_all({'request_id':'delete-all-1','confirmed':True})
    owner.halt({'request_id':'stop-media-1'})
    result=runtime.media.delete_all({'request_id':'delete-all-1','confirmed':True})
    later=runtime.manual_capture()
    assert runtime.media.delete_all({'request_id':'delete-all-1','confirmed':True})==result
    assert [p['name'] for p in runtime.media.gallery()['photos']]==[later.name]

def test_expired_operator_cannot_dispatch_and_takeover_waits():
    from pi.vision_live import OperatorLease
    clock=[0.]
    lease=OperatorLease(lambda:clock[0]);lease.claim('client-old')
    clock[0]=31
    with pytest.raises(TaskError):lease.require('client-old')

def test_media_groups_paging_expiry_legacy_and_result_facts(execution):
    runtime,owner,task=execution
    owner.begin(task['task_id']);g=owner.current(task['task_id'])['generation']
    for i in range(25):
        name='task_'+f'{i:032x}'+'.jpg';(runtime.directory/name).write_bytes(b'legacy')
        owner.save_photo(task['task_id'],f'T{i:03}',name,{'verified':True,'captured_at':time.time()+i},g)
    first=runtime.media.gallery(task_id=task['task_id'],generation=g)
    assert len(first['photos'])==20 and first['next_offset']==20
    assert len(runtime.media.gallery(offset=20)['photos'])==5
    assert all(p['retain_until'] is None for p in first['photos'])
    assert runtime.media.groups()['groups'][0]['count']==25
    owner.record(task['task_id'],'finished',{'success':25},state='completed',generation=g)
    assert owner.current(task['task_id'])['result_summary']['succeeded']==25
    owner.begin(task['task_id'],restart=True)
    assert owner.current(task['task_id'])['result_summary']['succeeded']==0
    assert len(runtime.media.gallery(generation=g)['photos'])==20


def test_reference_draft_expiry_and_thumbnail_cleanup(execution):
    runtime,owner,task=execution
    import json
    ident='c'*32;folder=runtime.assets.directory
    (folder/(ident+'.jpg')).write_bytes(b'legacy')
    (folder/(ident+'.json')).write_text(json.dumps({'reference_id':ident,'draft':True,'retain_until':time.time()-1}))
    with pytest.raises(TaskError):runtime.assets.get(ident)
    runtime.assets.expire_drafts()
    assert not (folder/(ident+'.jpg')).exists()

@pytest.mark.asyncio
async def test_code_scope_revocation_is_rechecked(sessions):
    issued=sessions.issue_code('camera',{'role':'parent','student_id':'student'},credential='parent')
    login=await sessions.login({'code':'wx-code-123'})
    bound=sessions.exchange({'login_ticket':login['login_ticket'],'device_id':'camera','binding_code':issued['binding_code']})
    sessions.grant=lambda *a:(_ for _ in ()).throw(ValueError('grant revoked'))
    assert sessions.authenticate(bound['token']) is None

def test_missing_media_key_does_not_generate_replacement(execution):
    runtime,_,_=execution
    path=runtime.directory/'task_eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee.jpg';path.write_bytes(b'private')
    runtime.vault.seal(path);runtime.vault.key_path.unlink()
    with pytest.raises(ValueError):runtime.vault.read(path)
    assert not runtime.vault.key_path.exists()

from tests.test_visibot_public import relay, PARENT

def test_public_binding_scope_and_signed_link_revocation(relay,monkeypatch):
    client,seen=relay
    monkeypatch.setenv('VISIBOT_WECHAT_APP_ID','test-app');monkeypatch.setenv('VISIBOT_WECHAT_APP_SECRET','test-secret')
    mp=client.app.state.vision_mp_auth.__self__
    mp.transport=httpx.MockTransport(lambda r:httpx.Response(200,json={'openid':'wx-test-user'}))
    login=client.post('/api/mp/session',json={'code':'wx-code-test'}).json()
    assert login.get('binding_required'),login
    prefix='/api/vision/devices/camera-a'
    assert client.post(prefix+'/binding-codes?student_id=s001').status_code==401
    issue=client.post(prefix+'/binding-codes?student_id=s001',headers=PARENT).json()
    session=client.post('/api/mp/session',json={'device_id':'camera-a','login_ticket':login['login_ticket'],'binding_code':issue['binding_code']}).json()
    headers={'Authorization':'Bearer '+session['token']}
    assert client.get(prefix+'/status?student_id=s001',headers=headers).status_code==200
    assert client.post(prefix+'/binding-codes?student_id=s001',headers=headers).status_code==403
    assert client.get('/api/config?student_id=s001',headers=headers).status_code in (401,403)
    link=client.post(prefix+'/media-link?student_id=s001',headers=headers,json={'collection':'assets','name':'task_'+'a'*32+'.jpg'}).json()['url']
    assert session['token'] not in link
    # Upstream test endpoint is JSON, so successful authorization reaches it (503 format), twice.
    before=len(seen)
    client.get(link);client.get(link)
    assert len(seen)==before+2
    assert client.delete('/api/mp/session?student_id=s001',headers=headers).status_code==200
    before=len(seen)
    assert client.get(link).status_code==403
    assert len(seen)==before
    assert client.get(prefix+'/status?student_id=s001',headers=headers).status_code in (401,403)

def test_all_confirmation_captures_entire_explicit_set_even_single_goal(execution,monkeypatch):
    runtime,owner,task=execution
    ident=task['task_id'];owner.begin(ident);g=owner.current(ident)['generation']
    with owner.store.connect() as con:
        goal=owner.store.view(con,ident)['goal'];goal.update(quantity='single',framing_version=2)
        con.execute('UPDATE tasks SET payload=? WHERE id=?',(encode(goal),ident))
    targets=[{'target_id':f'T00{i}','status':'pending_confirmation','pose':[0,0],'box':[.4,.4,.2,.2]} for i in (1,2)]
    owner.save_targets(ident,targets,g);owner.record(ident,'scan_complete',{'covered':1,'total':1},generation=g)
    owner.record(ident,'confirmation_required',{},state='awaiting_confirmation',generation=g)
    result=runtime.confirm(ident,dict(request_id='all-single-123',selection='all',target_ids=['T001','T002'],expected_generation=g))
    owner.control(ident,{'request_id':'resume-all-123','action':'resume'});owner.begin(ident)
    runtime.started=time.monotonic();runtime.lease_until=time.monotonic()+30;runtime.self_check={'state':'cached'}
    captures=[]
    monkeypatch.setattr(runtime,'align',lambda *args:captures.append(args[-1]['target_id']))
    runtime.run_visual(owner.current(ident),None)
    assert captures==['T001','T002']

def test_safe_mode_blocks_actions_but_keeps_stop_and_status(tmp_path,monkeypatch):
    from fastapi.testclient import TestClient
    from pi.vision import Vision
    from pi.vision_api import create_app
    monkeypatch.setenv('VISION_UNIFIED_CONTROL','1');monkeypatch.setenv('VISION_TASK_DB',str(tmp_path/'tasks.sqlite'))
    monkeypatch.setenv('VISIBOT_SAFE_MODE','1')
    with TestClient(create_app(Vision(runner=lambda *a,**k:pytest.fail('no hardware')), 'test-only-device-token')) as client:
        auth={'Authorization':'Bearer test-only-device-token'}
        assert client.get('/api/status',headers=auth).status_code==200
        rejected=client.post('/api/camera',headers=auth,json={'on':True})
        assert rejected.status_code==503 and rejected.json()['detail']=='安全维护模式：仅允许读取、停止与媒体删除'
        assert client.post('/api/stop',headers=auth,json={'request_id':'safe-stop-123'}).status_code==200

def test_background_index_cannot_strip_deadline_during_capture(execution):
    runtime,owner,task=execution
    name='task_'+'d'*32+'.jpg';path=runtime.directory/name;path.write_bytes(b'inflight capture')
    # Maintenance sees the file before final verification/transaction.
    with owner.store.connect() as con:runtime.media.sync(con)
    owner.begin(task['task_id']);g=owner.current(task['task_id'])['generation'];captured=time.time()
    owner.save_photo(task['task_id'],'T001',name,{'verified':True,'captured_at':captured,'retain_until':captured+7*86400},g)
    item=runtime.media.gallery()['photos'][0]
    assert item['task_id']==task['task_id'] and item['retain_until']==captured+7*86400

def test_observation_snapshot_uses_exact_observed_frame_not_newer_preview(execution):
    runtime,owner,task=execution
    runtime.preview=b'newer-live-frame'
    runtime.observed_jpeg=(7,b'exact-observed-frame')
    name=runtime.record_observation(task['task_id'],{'sequence':7,'captured_at':time.time()},[0,0])
    assert runtime.vault.read(runtime.directory/name)==b'exact-observed-frame'
