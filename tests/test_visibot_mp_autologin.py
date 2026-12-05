"""Persistent WeChat identity bindings remain backed by live parent grants."""
import hashlib
import time

import httpx
import pytest

from english_class.vision_mp import MiniSessions
from tests.test_visibot_public import relay


@pytest.fixture
def identity(tmp_path,monkeypatch):
    monkeypatch.setenv('VISIBOT_WECHAT_APP_ID','test-only-app')
    monkeypatch.setenv('VISIBOT_WECHAT_APP_SECRET','test-only-server-secret')
    credentials={'test-parent-secret':{'role':'parent','student_id':'student'},
                 'test-brain-secret':{'role':'brain','student_id':'student'}}
    calls=[]
    def wechat(request):
        calls.append(request)
        return httpx.Response(200,json={'openid':'test-real-exchanged-identity','session_key':'never-store-me'})
    def authenticate_digest(digest):
        return next((dict(who) for token,who in credentials.items()
                     if hashlib.sha256(token.encode()).hexdigest()==digest),None)
    def grant(device,who):
        if device!='camera' or who['student_id']!='student':raise ValueError('not granted')
    manager=MiniSessions(tmp_path,lambda token:credentials.get(token),grant,httpx.MockTransport(wechat))
    manager.credential_valid=authenticate_digest
    return manager,credentials,calls


@pytest.mark.asyncio
async def test_first_login_derives_student_from_credential_and_persists_no_secret(identity):
    manager,credentials,calls=identity
    session=await manager.login({'code':'test-wx-login-code','device_id':'camera','parent_credential':'test-parent-secret'})
    assert session['student_id']=='student' and session['device_id']=='camera'
    assert manager.authenticate(session['token'])['vision_session'] is True
    assert calls[0].url.host=='api.weixin.qq.com'
    assert calls[0].url.params['js_code']=='test-wx-login-code'
    assert set(session)=={'binding_required','token','student_id','device_id','expires_at'}
    assert 86390<session['expires_at']-time.time()<=86400
    contents=manager.path.read_bytes()
    for secret in (b'test-parent-secret',b'test-only-server-secret',b'never-store-me'):
        assert secret not in contents


@pytest.mark.asyncio
async def test_expired_session_silently_refreshes_same_bound_identity_without_password(identity):
    manager,credentials,calls=identity
    first=await manager.login({'code':'test-wx-login-code','device_id':'camera','parent_credential':'test-parent-secret','student_id':'student'})
    with manager.connect() as con:con.execute('UPDATE sessions SET expires=0')
    assert manager.authenticate(first['token']) is None
    second=await manager.login({'code':'test-wx-next-code'})
    assert not second['binding_required'] and second['token']!=first['token']
    assert (second['student_id'],second['device_id'])==('student','camera')
    assert manager.authenticate(second['token'])['vision_session'] is True


@pytest.mark.asyncio
@pytest.mark.parametrize('kind',['direct','code'])
async def test_revoked_parent_credential_revokes_sessions_and_silent_refresh(identity,kind):
    manager,credentials,calls=identity
    if kind=='direct':
        first=await manager.login({'code':'test-wx-login-code','device_id':'camera','parent_credential':'test-parent-secret','student_id':'student'})
    else:
        ticket=await manager.login({'code':'test-wx-login-code'})
        issued=manager.issue_code('camera',credentials['test-parent-secret'],credential='test-parent-secret')
        first=manager.exchange({'login_ticket':ticket['login_ticket'],'device_id':'camera','binding_code':issued['binding_code']})
    del credentials['test-parent-secret']
    assert manager.authenticate(first['token']) is None
    refreshed=await manager.login({'code':'test-wx-next-code'})
    assert refreshed['binding_required'] is True and 'token' not in refreshed


@pytest.mark.asyncio
async def test_binding_code_cannot_outlive_its_issuing_parent_credential(identity):
    manager,credentials,calls=identity
    ticket=await manager.login({'code':'test-wx-login-code'})
    issued=manager.issue_code('camera',credentials['test-parent-secret'],credential='test-parent-secret')
    del credentials['test-parent-secret']
    with pytest.raises(ValueError):
        manager.exchange({'login_ticket':ticket['login_ticket'],'device_id':'camera','binding_code':issued['binding_code']})
    with manager.connect() as con:assert con.execute('SELECT COUNT(*) FROM bindings').fetchone()[0]==0


@pytest.mark.asyncio
async def test_legacy_unanchored_binding_requires_one_explicit_rebind(identity):
    manager,credentials,calls=identity
    first=await manager.login({'code':'test-wx-login-code','device_id':'camera','parent_credential':'test-parent-secret','student_id':'student'})
    with manager.connect() as con:con.execute('UPDATE bindings SET credential_hash=NULL')
    assert manager.authenticate(first['token']) is None
    result=await manager.login({'code':'test-wx-next-code'})
    assert result['binding_required'] and 'token' not in result


@pytest.mark.asyncio
@pytest.mark.parametrize('credential,student',[('test-brain-secret','student'),('wrong-secret','student'),('test-parent-secret','different')])
async def test_bind_cannot_use_brain_unknown_or_forged_student(identity,credential,student):
    manager,credentials,calls=identity
    with pytest.raises(ValueError):
        await manager.login({'code':'test-wx-login-code','device_id':'camera','parent_credential':credential,'student_id':student})
    with manager.connect() as con:assert con.execute('SELECT COUNT(*) FROM bindings').fetchone()[0]==0


@pytest.mark.asyncio
async def test_wechat_error_with_injected_openid_never_establishes_identity(identity):
    manager,credentials,calls=identity
    manager.transport=httpx.MockTransport(lambda request:httpx.Response(200,json={'errcode':40029,'openid':'bogus-openid'}))
    with pytest.raises(ValueError):
        await manager.login({'code':'test-wx-login-code','device_id':'camera','parent_credential':'test-parent-secret','student_id':'student'})


@pytest.mark.asyncio
async def test_unbind_prevents_silent_restore_without_new_proof(identity):
    manager,credentials,calls=identity
    first=await manager.login({'code':'test-wx-login-code','device_id':'camera','parent_credential':'test-parent-secret','student_id':'student'})
    manager.revoke(first['token'],unbind=True)
    assert manager.authenticate(first['token']) is None
    result=await manager.login({'code':'test-wx-next-code'})
    assert result['binding_required'] and 'token' not in result


@pytest.mark.asyncio
async def test_revocation_prevents_new_subscription_and_pending_notification(identity,monkeypatch):
    manager,credentials,calls=identity
    monkeypatch.setenv('VISIBOT_WECHAT_TEMPLATE_ID','test-template')
    monkeypatch.setenv('VISIBOT_WECHAT_TEMPLATE_FIELDS','{"thing1":"status"}')
    first=await manager.login({'code':'test-wx-login-code','device_id':'camera','parent_credential':'test-parent-secret'})
    task='a'*32;manager.subscribe(first['token'],task);item=manager.pending_notifications()[0]
    del credentials['test-parent-secret'];calls.clear()
    with pytest.raises(ValueError):manager.subscribe(first['token'],'b'*32)
    await manager.notify(item,{'state':'completed','photos':[]})
    assert calls==[]


def test_public_first_bind_and_silent_refresh_are_scoped_and_no_store(relay,monkeypatch):
    client,seen=relay
    monkeypatch.setenv('VISIBOT_WECHAT_APP_ID','test-only-app')
    monkeypatch.setenv('VISIBOT_WECHAT_APP_SECRET','test-only-secret')
    calls=[]
    def wechat(request):calls.append(request);return httpx.Response(200,json={'openid':'test-only-live-identity'})
    manager=client.app.state.vision_mp_auth.__self__;manager.transport=httpx.MockTransport(wechat)
    first=client.post('/api/mp/session',json={'code':'test-wx-code','device_id':'camera-a','parent_credential':'Parent_A_very_long_token'})
    assert first.status_code==200,first.text
    assert first.headers['cache-control']=='private, no-store'
    token=first.json()['token'];headers={'Authorization':'Bearer '+token}
    assert first.json()['student_id']=='s001'
    assert client.get('/api/vision/devices/camera-a/status?student_id=s001',headers=headers).status_code==200
    assert client.get('/api/vision/devices/camera-a/status?student_id=s002',headers=headers).status_code==403
    assert client.get('/api/vision/devices/camera-b/status?student_id=s001',headers=headers).status_code==403
    for path in ['/api/config','/api/progress','/api/llm','/internal/tts']:
        method=client.post if path.startswith('/internal/') else client.get
        assert method(path+'?student_id=s001',headers=headers).status_code in (401,403)
    assert client.post('/api/vision/devices/camera-a/binding-codes?student_id=s001',headers=headers).status_code==403
    with manager.connect() as con:con.execute('UPDATE sessions SET expires=0')
    renewed=client.post('/api/mp/session',json={'code':'test-wx-next-code'})
    assert renewed.status_code==200 and renewed.json()['token']!=token
    fresh={'Authorization':'Bearer '+renewed.json()['token']}
    assert client.delete('/api/mp/session?student_id=s001',headers=fresh).status_code==200
    assert client.get('/api/vision/devices/camera-a/status?student_id=s001',headers=fresh).status_code==401
    assert client.post('/api/mp/session',json={'code':'test-wx-last-code'}).json()['binding_required']
    assert len(calls)==3
