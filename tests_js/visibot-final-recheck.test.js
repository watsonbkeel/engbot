const test=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
test('all clients reject explicit one versus all before creating a task',()=>{
 const web=fs.readFileSync('web/vision-control/index.html','utf8');
 const match=web.match(/function quantityConflict\(description,goal\)\{[^\n]+\}/);
 assert.ok(match,'web quantity guard');
 const webGuard=vm.runInNewContext('('+match[0]+')');
 const independent=require('../visibot-miniprogram/utils/protocol.js').quantityConflict;
 const integrated=require('../miniprogram/utils/vision-quantity.js').quantityConflict;
 for(const guard of [webGuard,independent,integrated]){
  assert.match(guard('找到一个充电宝并瞄准',{quantity:'all'}),/数量.*冲突/);
  assert.match(guard('一个充电宝',{quantity:'all'}),/数量.*冲突/);
  assert.equal(guard('找到一个充电宝并瞄准',{quantity:'single'}),'');
  assert.equal(guard('找充电宝拍一张照片',{quantity:'all'}),'');
  assert.equal(guard('找充电宝',{quantity:'all'}),'');
 }
});
test('mini distinguishes provisional positioning and photo recheck',()=>{
 const {phases}=require('../visibot-miniprogram/utils/protocol.js');
 assert.match(phases.stream_verifying,/估算位置/);
 assert.match(phases.photo_recheck_not_detected,/未识别到/);
 assert.match(phases.photo_recheck_service,/服务/);
});
test('canonical mini blocks conflicting create before any HTTP operation',async()=>{
 const {environment,page}=require('./helpers.cjs');
 const state=environment(()=>assert.fail('no conflicting task should be sent'));
 const p=page('visibot');p.setData({connected:true,deviceId:'camera-a',description:'找到一个充电宝并瞄准',quantityIndex:1});
 await p.onCreate();assert.match(p.data.error,/数量.*冲突/);assert.equal(state.requests.length,0);p.onHide();
});
