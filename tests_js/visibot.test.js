const test = require('node:test')
const assert = require('node:assert/strict')
const {environment, respond, page} = require('./helpers.cjs')

const goal = {description: '找到一个水瓶', target_kind: 'bottle', quantity: 'single', match_mode: 'category'}
const saved = {task_id: 'a'.repeat(32), device_id: 'camera-a', state: 'queued', goal, generation: 1,
  execution_ready: false, events: [{sequence: 1, kind: 'created'}], targets: []}
const settle = () => new Promise(resolve => setImmediate(resolve))
test('canonical mini claims for an explicit camera action and releases when idle',async()=>{
 const state=environment((o,path)=>respond(o,path.endsWith('/operator')?(o.data.release?{operator:false,occupied:false}:{operator:true,occupied:true}):{camera_active:false}));const p=page('visibot');p.setData({deviceId:'camera-a',connected:true,status:{operator:{operator:false,occupied:false},active_task:null,operation_in_progress:false}});
 await p.onCamera({currentTarget:{dataset:{on:false}}});assert.deepEqual(state.requests.map(r=>[new URL(r.url).pathname.split('/').at(-1),r.data]),[['operator',{idle_takeover:true}],['camera',{on:false}],['operator',{release:true}]]);p.onHide();
});
test('canonical mini status release cannot interrupt an explicit claim and create chain',async()=>{
 let releaseClaim;const calls=[];environment((o,path)=>{calls.push({path,body:o.data});if(path.endsWith('/operator')&&!o.data.release){releaseClaim=()=>respond(o,{operator:true,occupied:true});return}respond(o,path.endsWith('/tasks')?saved:{operator:false,occupied:false})});const p=page('visibot');p.setData({deviceId:'camera-a',connected:true,description:'找手机',status:{operator:{operator:false,occupied:false}}});const pending=p.onCreate();await settle();assert.equal(typeof releaseClaim,'function');assert.equal(typeof p.releaseIdleControl,'function');p.setData({status:{operator:{operator:true,occupied:true},active_task:null,operation_in_progress:false}});await p.releaseIdleControl();assert.equal(calls.filter(c=>c.body?.release).length,0);releaseClaim();await pending;assert.equal(calls.filter(c=>c.body?.release).length,0);p.onHide();
});

test('canonical mini free text phone goal defaults to other objects',async()=>{
 const state=environment((o,path)=>respond(o,saved));const p=page('visibot');p.setData({connected:true,deviceId:'camera-a',description:'找到手机'});
 await p.onCreate();assert.equal(state.requests[0].data.target_kind,'other');assert.equal(state.requests[0].data.description,'找到手机');p.onHide();
});
test('canonical mini specified target count validates and sends the bounded count',async()=>{
 for(const [count,valid] of [['1',true],['3',true],['64',true],['',false],['0',false],['65',false],['2.5',false]]){
  const state=environment((o,path)=>respond(o,saved));const p=page('visibot');p.setData({connected:true,deviceId:'camera-a',description:'找手机',quantityIndex:2,targetCount:count});await p.onCreate();
  assert.equal(state.requests.length,valid?1:0,count);if(valid){assert.equal(state.requests[0].data.quantity,'all');assert.equal(state.requests[0].data.target_count,Number(count))}else assert.match(p.data.error,/1.*64|整数/);p.onHide();
 }
});
test('canonical mini edits preserve N and single normalized count keeps the single selector',async()=>{
 for(const [quantity,count,index] of [['all',5,2],['single',1,0],['all',undefined,1]]){
  const state=environment((o,path)=>respond(o,saved));const p=page('visibot');p.setData({connected:true,deviceId:'camera-a',task:{...saved,goal:{...goal,description:"找到水瓶",quantity,target_count:count}}});p.onEdit();assert.equal(p.data.quantityIndex,index);
  if(index===2)assert.equal(p.data.targetCount,'5');await p.onCreate();assert.equal(state.requests[0].data.target_count,count??null);p.onHide();
 }
});
test('canonical mini editing N to all explicitly clears the saved cap',async()=>{
 const state=environment((o,path)=>respond(o,saved));const p=page('visibot');p.setData({connected:true,deviceId:'camera-a',task:{...saved,goal:{...goal,description:'找到水瓶',quantity:'all',target_count:5}}});p.onEdit();p.onQuantity({detail:{value:'1'}});await p.onCreate();assert.equal(state.requests[0].data.quantity,'all');assert.equal(state.requests[0].data.target_count,null);p.onHide();
});
test('canonical mini inherited face edit requires category confirmation before any mutation',async()=>{
 const state=environment(()=>assert.fail('declining category must not mutate'));const prompts=[];wx.showModal=o=>{prompts.push(o.content);o.success({confirm:false})};
 const p=page('visibot');p.setData({connected:true,deviceId:'camera-a',task:{...saved,state:'completed',goal:{description:'找人脸',target_kind:'face',quantity:'all'}}});
 p.onEdit();p.onDescription({detail:{value:'找到手机'}});await p.onCreate();
 assert.equal(state.requests.length,0);assert.match(prompts[0],/人脸/);assert.match(prompts[0],/其他物品/);assert.match(prompts[0],/找到手机/);p.onHide();
});

test('canonical mini creates scan goals and explicit restart upgrades old modes while resume keeps them',async()=>{
 const calls=[];environment((o,path)=>{calls.push({path,body:o.data});respond(o,{...saved,goal:o.data,events:[]})});
 const p=page('visibot');p.setData({connected:true,deviceId:'camera-a',description:'找花',kindIndex:5,quantityIndex:1,
  status:{execution_ready:true,camera_fresh:true,calibration:{mode:'bounded'}}});
 await p.onCreate();assert.equal(calls[0].body.execution_mode,'scan_then_align');
 for(const action of ['start','restart','resume']){
  p.setData({controlling:false,task:{...saved,state:action==='start'?'queued':action==='restart'?'interrupted':'paused',goal:{quantity:'all',execution_mode:'paired_scan_as_you_go'}}});
  await p.onControl({currentTarget:{dataset:{action}}});
  assert.equal(calls.filter(c=>c.path.endsWith('/control')).at(-1).body.execution_mode,action==='resume'?undefined:'scan_then_align');
 }
 p.onHide();
});

test('canonical mini edits a historical task into the new schedule without executing',async()=>{
 const calls=[];environment((o,path)=>{calls.push({path,body:o.data});respond(o,{...saved,goal:o.data,events:[]})});
 const p=page('visibot');p.setData({connected:true,deviceId:'camera-a',task:{...saved,goal:{...goal,execution_mode:'paired_scan_as_you_go'}}});
 p.onEdit();await p.onCreate();
 assert.equal(calls.length,1);assert.ok(calls[0].path.endsWith('/edit'));assert.equal(calls[0].body.execution_mode,'scan_then_align');
 p.onHide();
});

test('queued mini program goal cannot be paused or resumed before start',async()=>{
  const state=environment(()=>assert.fail('queued control must not be sent'));
  const p=page('visibot');p.setData({connected:true,deviceId:'camera-a',task:saved,status:{calibrated:true,camera_fresh:false,execution_ready:false}});
  await p.onControl({currentTarget:{dataset:{action:'pause'}}});
  await p.onControl({currentTarget:{dataset:{action:'resume'}}});
  assert.equal(state.requests.length,0);
});

test('mini program restores saved safety limits before enabling faster search',()=>{
  environment(()=>assert.fail('must not send requests'));
  const p=page('visibot');p.setData({deviceId:'camera-a'});
  p.restoreBoundedRange({default_center:{x:-50,y:0},calibration:{mode:'bounded',x_min:-100,x_max:0,y_min:-5,y_max:20,x_sign:1,y_sign:-1}});
  assert.deepEqual(p.data.boundedFields.slice(0,4).map(f=>f.value),['50','50','20','5']);
});

test('bounded setup in mini program shares signed range and confirmation contract',async()=>{
  const state=environment((o,path)=>{assert.ok(path.includes('/calibration'));return respond(o,{execution_ready:true})});
  const p=page('visibot');p.setData({connected:true,deviceId:'camera-a',status:{calibrated:true,x:-49,y:2,default_center:{x:-50,y:0}}});
  await p.onBoundedSetup();assert.equal(state.requests.length,0);
  p.setData({boundedConfirmed:true});await p.onBoundedSetup();
  const body=state.requests[0].data;
  assert.deepEqual([body.x_min,body.x_max,body.y_min,body.y_max],[-110,10,-10,30]);
  assert.equal(body.mode,'bounded');assert.equal(body.measured,false);
  assert.equal(body.fov_x,undefined);
});

test('manual photo without fresh preview gives guidance and sends no command', async () => {
  const state=environment(()=>assert.fail('must not send a camera command'))
  const p=page('visibot');p.setData({connected:true,deviceId:'camera-a',status:{camera_fresh:false}})
  await p.onManual({currentTarget:{dataset:{action:'capture'}}})
  assert.match(p.data.error,/开启连续相机预览/)
  assert.equal(state.requests.length,0)
})

test('Visibot distinguishes no device from a failed request and never creates on show', async () => {
  let fail = false
  const state = environment((o, path) => {
    if (fail) return respond(o, {detail: '设备服务不可用'}, 503)
    if (path.endsWith('/devices')) return respond(o, {devices: []})
    assert.fail('空设备列表不得派发命令')
  })
  const p = page('visibot'); await p.onShow()
  assert.equal(p.data.emptyDevices, true); assert.equal(p.data.error, '')
  fail = true; await p.refreshStatus()
  assert.equal(p.data.emptyDevices, false); assert.match(p.data.error, /不可用/)
  assert.equal(state.requests.filter(o => o.method === 'POST').length, 0)
  p.onHide()
})

test('Visibot retries the same uncertain create id and records queued as not ready', async () => {
  const bodies = []
  let first = true
  const state = environment((o, path) => {
    if (path.endsWith('/devices')) return respond(o, {devices: [{device_id: 'camera-a'}]})
    if (path.endsWith('/status')) return respond(o, {device_id: 'camera-a', unified_control: true, execution_ready: false})
    if (path.endsWith('/tasks') && o.method === 'GET') return respond(o, {tasks: []})
    if (path.endsWith('/tasks') && o.method === 'POST') {
      bodies.push(o.data)
      if (first) { first = false; o.fail(); return }
      return respond(o, saved, 201)
    }
    assert.fail(path)
  })
  const p = page('visibot'); await p.onShow(); p.setData({description: goal.description, kindIndex: 1, quantityIndex: 0})
  await p.onCreate(); assert.match(p.data.error, /未确认/)
  await p.onCreate(); assert.equal(bodies[0].request_id, bodies[1].request_id)
  assert.equal(p.data.task.task_id, saved.task_id)
  assert.match(p.data.task.stateLabel, /待执行/)
  assert.match(p.data.notice, /尚未启用/)
  assert.ok(state.requests.every(o => !o.url.includes('100.73.')))
  p.onHide()
})

test('Visibot ignores responses after hiding or changing classroom', async () => {
  let pending
  const state = environment((o, path) => { if (path.endsWith('/devices')) pending = o })
  const p = page('visibot'); const load = p.onShow()
  await settle()
  p.onHide(); respond(pending, {devices: [{device_id: 'camera-a'}]}); await load
  assert.deepEqual(p.data.devices, [])
  const reload = p.onShow()
  await settle()
  state.storage.studentId = 's002'
  respond(pending, {devices: [{device_id: 'camera-a'}]}); await reload
  assert.deepEqual(p.data.devices, [])
  assert.equal(state.requests.length, 2)
  p.onHide(); await settle()
})

test('Visibot stop remains available during a pending create request', async () => {
  let creating
  const state = environment((o, path) => {
    if (path.endsWith('/devices')) return respond(o, {devices: [{device_id: 'camera-a'}]})
    if (path.endsWith('/status')) return respond(o, {unified_control: true})
    if (path.endsWith('/tasks') && o.method === 'GET') return respond(o, {tasks: []})
    if (path.endsWith('/tasks') && o.method === 'POST') { creating = o; return }
    if (path.endsWith('/control')) return respond(o, {...saved, state: 'stopped', generation: 2})
    assert.fail(path)
  })
  const p = page('visibot'); await p.onShow()
  p.setData({description: goal.description, quantityIndex:0, task: saved})
  const request = p.onCreate()
  await p.onControl({currentTarget: {dataset: {action: 'stop'}}})
  assert.equal(p.data.task.state, 'stopped')
  respond(creating, saved, 201); await request
  // A late lower-generation snapshot cannot undo a stop.
  assert.equal(p.data.task.state, 'stopped')
  assert.equal(state.requests.filter(o => o.url.includes('/control')).length, 1)
  p.onHide()
})

test('mini program restarts stopped tasks and removes a task without deleting photos',async()=>{
  const state=environment((o,path)=>{
    if(path.endsWith('/control'))return respond(o,{...saved,state:o.data.action==='delete'?'deleted':'running'});
    if(path.endsWith('/devices'))return respond(o,{devices:[]});
    if(path.endsWith('/tasks'))return respond(o,{tasks:[]});
    if(path.endsWith('/status'))return respond(o,{});
    assert.fail(path);
  });
  const p=page('visibot');p.setData({connected:true,deviceId:'camera-a',task:{...saved,state:'stopped'},status:{execution_ready:true,camera_fresh:true}});
  await p.onControl({currentTarget:{dataset:{action:'restart'}}});
  assert.equal(state.requests[0].data.action,'restart');
  p.setData({task:{...saved,state:'stopped'}});
  await p.onControl({currentTarget:{dataset:{action:'delete'}}});
  assert.equal(state.requests.filter(o=>o.url.includes('/control')).at(-1).data.action,'delete');
  assert.ok(state.requests.every(o=>!o.url.includes('/artifacts')));
  p.onHide();
});

test('save uploads a confirmed selected reference once and never starts hardware',async()=>{
  const ref={reference_id:'b'.repeat(32),subject:[0,0,1,1],width:100,height:100};
  const state=environment((o,path)=>{
    if(path.endsWith('/references')&&o.method==='POST')return respond(o,ref);
    if(path.endsWith('/tasks'))return respond(o,saved);
    assert.fail(path);
  });
  wx.getFileSystemManager=()=>({readFile:o=>o.success({data:'dGVzdA=='})});
  const p=page('visibot');p.setData({connected:true,deviceId:'camera-a',description:'查找参考图中的物品',subjectConfirmed:true});p._referenceFile='/test-only/image.jpg';
  await p.onCreate();assert.deepEqual(state.requests.map(o=>new URL(o.url).pathname.split('/').at(-1)),['references','tasks']);
  assert.equal(state.requests[1].data.target_kind,'reference');assert.equal(state.requests[1].data.reference_id,ref.reference_id);
  assert.ok(state.requests.every(o=>!o.url.includes('/control')));
  p.onHide();
});

test('English mini visual template conditions contain valid expression syntax',()=>{
  const fs=require('node:fs'),vm=require('node:vm');
  const source=fs.readFileSync(require('node:path').join(__dirname,'../miniprogram/pages/visibot/index.wxml'),'utf8');
  for(const [,expression] of source.matchAll(/\{\{(.*?)\}\}/gs))assert.doesNotThrow(()=>new vm.Script('('+expression+')'),expression);
});
