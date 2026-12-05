import json
from unittest.mock import Mock

import pytest

from pi.vision import Vision


def test_default_center_persists_without_motion(tmp_path, monkeypatch):
    monkeypatch.setenv('VISION_HOME_FILE', str(tmp_path / 'home.json'))
    v = Vision()
    v._hardware = Mock()
    v.x, v.y, v.web_calibrated = -50, 0, True
    c = TestClient(create_app(v, 'vision-test-token-123456'))
    h = {'Authorization': 'Bearer vision-test-token-123456'}
    body = {'x': -50, 'y': 0, 'confirmed': True}
    assert c.post('/api/default-center', json=body).status_code == 401
    assert c.post('/api/default-center', headers=h, json=body).status_code == 200
    v._hardware.assert_not_called()
    assert json.loads((tmp_path / 'home.json').read_text()) == {'x': -50, 'y': 0}
    restarted = Vision()
    restarted._hardware = Mock()
    assert not restarted.web_calibrated
    c = TestClient(create_app(restarted, 'vision-test-token-123456'))
    assert c.get('/api/status', headers=h).json()['default_center'] == {'x': -50, 'y': 0}
    assert c.post('/api/center', headers=h).json()['x'] == -50
    restarted._hardware.assert_called_once_with('move', x=-50, y=0)


def test_default_center_rejects_stale_unconfirmed_or_unknown(tmp_path, monkeypatch):
    monkeypatch.setenv('VISION_HOME_FILE', str(tmp_path / 'home.json'))
    v = Vision()
    v._hardware = Mock()
    c = TestClient(create_app(v, 'vision-test-token-123456'))
    h = {'Authorization': 'Bearer vision-test-token-123456'}
    body = {'x': 0, 'y': 0, 'confirmed': True}
    assert c.post('/api/default-center', headers=h, json=body).status_code == 409
    v.web_calibrated = True
    assert c.post('/api/default-center', headers=h, json={**body, 'x': 1}).status_code == 409
    assert c.post('/api/default-center', headers=h, json={**body, 'confirmed': False}).status_code == 422
    v._hardware.assert_not_called()
    assert not (tmp_path / 'home.json').exists()

from fastapi.testclient import TestClient

from pi.vision_api import create_app


class FakeVision:
    x = y = 0
    latest = None
    lights_on = False
    web_calibrated = False
    last_error = None

    def execute(self, command):
        self.last_error = None
        if command['direction'] == 'center':
            self.x = self.y = 0
        elif command['direction'] in ('left', 'right'):
            self.x += command['angle'] * (-1 if command['direction'] == 'left' else 1)
        else:
            self.y += command['angle'] * (1 if command['direction'] == 'up' else -1)
        return '完成。'

    def set_lights(self, on):
        self.lights_on = on

    def capture(self):
        from pathlib import Path
        self.latest = Path('capture_test.jpg')
        return self.latest


def client(tmp_path, monkeypatch):
    monkeypatch.setattr('pi.vision_api.WEB_ROOT', tmp_path)
    (tmp_path / 'index.html').write_text('<h1>vision</h1>', encoding='utf-8')
    return TestClient(create_app(FakeVision(), 'vision-test-token-123456'))


@pytest.mark.parametrize('value', [181, -181, True, 1.5, '1'])
def test_default_center_strict_coordinates(tmp_path, monkeypatch, value):
    monkeypatch.setenv('VISION_HOME_FILE', str(tmp_path / 'home.json'))
    v = Vision()
    v.web_calibrated = True
    c = TestClient(create_app(v, 'vision-test-token-123456'))
    h = {'Authorization': 'Bearer vision-test-token-123456'}
    assert c.post('/api/default-center', headers=h,
                  json={'x': value, 'y': 0, 'confirmed': True}).status_code == 422
    assert not v.home_file.exists()


def test_missing_or_deleted_home_never_moves(tmp_path, monkeypatch):
    monkeypatch.setenv('VISION_HOME_FILE', str(tmp_path / 'home.json'))
    v = Vision()
    v._hardware = Mock()
    c = TestClient(create_app(v, 'vision-test-token-123456'))
    h = {'Authorization': 'Bearer vision-test-token-123456'}
    assert c.get('/api/status', headers=h).json()['default_center'] is None
    assert c.post('/api/center', headers=h).status_code == 503
    v.x, v.y = -50, 0
    v.save_default_center()
    v.home_file.unlink()
    assert c.post('/api/center', headers=h).status_code == 503
    v._hardware.assert_not_called()


def test_home_write_failure_preserves_previous_center(tmp_path, monkeypatch):
    monkeypatch.setenv('VISION_HOME_FILE', str(tmp_path / 'home.json'))
    v = Vision()
    v.x, v.y, v.web_calibrated = -50, 0, True
    v.save_default_center()
    v.x = 20
    monkeypatch.setattr('pi.vision.os.replace', Mock(side_effect=OSError('private path')))
    c = TestClient(create_app(v, 'vision-test-token-123456'))
    h = {'Authorization': 'Bearer vision-test-token-123456'}
    response = c.post('/api/default-center', headers=h, json={'x': 20, 'y': 0, 'confirmed': True})
    assert response.status_code == 503
    assert 'private path' not in response.text
    assert v.default_center == {'x': -50, 'y': 0}
    assert list(tmp_path.iterdir()) == [v.home_file]


@pytest.mark.parametrize('content', ['broken', '{"x":181,"y":0}', '{"x":true,"y":0}'])
def test_corrupt_home_never_moves(tmp_path, monkeypatch, content):
    monkeypatch.setenv('VISION_HOME_FILE', str(tmp_path / 'home.json'))
    v = Vision()
    v.home_file.write_text(content)
    v._hardware = Mock()
    v.execute({'direction': 'center', 'angle': 0, 'actions': ['move']})
    assert v.last_error
    v._hardware.assert_not_called()


def test_default_center_serializes_with_move(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    monkeypatch.setenv('VISION_HOME_FILE', str(tmp_path / 'home.json'))
    v = Vision()
    v.web_calibrated = True
    entered, release = Event(), Event()
    def hardware(*args, **kwargs):
        entered.set()
        assert release.wait(5)
    v._hardware = hardware
    c = TestClient(create_app(v, 'vision-test-token-123456'))
    h = {'Authorization': 'Bearer vision-test-token-123456'}
    with ThreadPoolExecutor(max_workers=2) as pool:
        movement = pool.submit(c.post, '/api/move', headers=h, json={'direction':'right', 'angle':20})
        assert entered.wait(5)
        saving = pool.submit(c.post, '/api/default-center', headers=h, json={'x':0, 'y':0, 'confirmed':True})
        release.set()
        assert movement.result().status_code == 200
        assert saving.result().status_code == 409
    assert not v.home_file.exists()


def test_center_plan_validates_saved_offset(tmp_path, monkeypatch):
    monkeypatch.setenv('VISION_HOME_FILE', str(tmp_path / 'home.json'))
    v = Vision()
    v.x, v.y = 180, 90
    v.save_default_center()
    v._hardware = Mock()
    v.execute({'actions':['move', 'move'], 'steps':[
        {'action':'move', 'direction':'center'},
        {'action':'move', 'direction':'right', 'angle':1}]})
    assert v.last_error
    v._hardware.assert_not_called()


def test_web_default_center_button_and_partial_responses():
    import subprocess
    from pathlib import Path
    page = (Path(__file__).parents[1] / 'web/vision-control/index.html').read_text()
    script = page.split('<script>')[1].split('</script>')[0]
    harness = r'''
const vm = require('node:vm');
const assert = require('node:assert/strict');
const nodes = new Map();
const node = id => {if (!nodes.has(id)) nodes.set(id,{value:'',textContent:'',disabled:true,appendChild(){}}); return nodes.get(id);};
let result = {x:-50,y:0,calibrated:true,default_center:{x:0,y:0},lights_on:false};
const calls = [];
let confirmed = false;
const context = {document:{getElementById:node,querySelectorAll:()=>[],createElement:()=>({appendChild(){}})},sessionStorage:{getItem:()=>'',setItem:()=>{}},location:{pathname:'/'},window:{confirm:()=>confirmed},fetch:async (path, options)=>{calls.push({path,options});return {ok:true,json:async()=>result};}};
vm.runInNewContext(SCRIPT,context);
const settle = () => new Promise(resolve=>setImmediate(resolve));
(async()=>{
  assert.equal(node('saveCenter').disabled,true);
  node('token').value='test-token'; node('connect').onclick(); await settle();
  assert.equal(node('saveCenter').disabled,false);
  node('saveCenter').onclick(); assert.equal(calls.filter(c=>c.options.method==='POST').length,0,'unconfirmed center save must not mutate; status and volume reads are allowed');
  result={ok:true,lights_on:true}; node('lightOn').onclick(); await settle();
  assert.equal(node('position').textContent,'X -50° · Y 0°');
  confirmed=true; result={ok:true,default_center:{x:-50,y:0},message:'已保存'};
  node('saveCenter').onclick(); assert.equal(node('saveCenter').disabled,true); await settle();
  assert.equal(calls.at(-1).path,'/api/default-center');
  assert.deepEqual(JSON.parse(calls.at(-1).options.body),{x:-50,y:0,confirmed:true});
  assert.equal(node('defaultCenter').textContent,'默认中位：X -50° · Y 0°');
  assert.equal(node('saveCenter').disabled,false);
})().catch(error=>{console.error(error);process.exitCode=1;});
'''
    subprocess.run(['node', '-e', harness.replace('SCRIPT', json.dumps(script))], check=True)


def test_requires_bearer_token(tmp_path, monkeypatch):
    c = client(tmp_path, monkeypatch)
    assert c.get('/api/status').status_code == 401
    assert c.get('/api/status', headers={'Authorization': 'Bearer wrong'}).status_code == 401


def test_center_is_required_before_move(tmp_path, monkeypatch):
    c = client(tmp_path, monkeypatch)
    h = {'Authorization': 'Bearer vision-test-token-123456'}
    assert c.post('/api/move', headers=h, json={'direction': 'right', 'angle': 30}).status_code == 409
    centered = c.post('/api/center', headers=h)
    assert centered.status_code == 200
    moved = c.post('/api/move', headers=h, json={'direction': 'right', 'angle': 30})
    assert moved.status_code == 200 and moved.json()['x'] == 30


def test_angle_validation_lights_and_capture(tmp_path, monkeypatch):
    c = client(tmp_path, monkeypatch)
    h = {'Authorization': 'Bearer vision-test-token-123456'}
    assert c.post('/api/move', headers=h, json={'direction': 'right', 'angle': 0}).status_code == 422
    assert c.post('/api/lights', headers=h, json={'on': True}).json()['lights_on'] is True
    captured = c.post('/api/capture', headers=h)
    assert captured.status_code == 200
    assert captured.json()['url'] == '/api/photos/capture_test.jpg'
