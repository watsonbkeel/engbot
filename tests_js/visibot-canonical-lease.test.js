const test=require('node:test')
const assert=require('node:assert/strict')
const {environment,respond,page}=require('./helpers.cjs')
const settle=()=>new Promise(resolve=>setImmediate(resolve))
const live={task_id:'a'.repeat(32),generation:7,state:'running',goal:{},events:[]}
const status={operator:{operator:true,occupied:true},active_task:live,camera_active:false,unified_control:true}
function fixture(responder){const state=environment(responder);const p=page('visibot');p.setData({deviceId:'camera-a',status,task:{...live,task_id:'b'.repeat(32),state:'completed'}});return {state,p}}
test('canonical lease renews actual running task and generation independently of preview/history',async()=>{
 const {state,p}=fixture((o,path)=>respond(o,path.endsWith('/status')?status:path.endsWith('/operator')?{operator:true}:{ok:true}));
 try{p.startLeaseLoop();await settle();assert.deepEqual(state.requests.map(r=>new URL(r.url).pathname.split('/').at(-1)),['status','operator','lease']);assert.deepEqual(state.requests[1].data,{renew:true});assert.ok(state.requests[2].url.includes(live.task_id));assert.equal(state.requests[2].data.expected_generation,7);assert.ok(state.requests.every(r=>r.timeout<=8000))}finally{p.onHide()}
});
test('canonical lease cannot send second mutation after hide, device switch or stop',async()=>{
 for(const event of ['hide','device','stop']){
  let finish;const {state,p}=fixture((o,path)=>{if(path.endsWith('/operator'))finish=()=>respond(o,{operator:true});else respond(o,status)});
  try{p.startLeaseLoop();await settle();assert.equal(typeof finish,'function');if(event==='hide')p.onHide();else if(event==='device')p.setData({deviceId:'camera-b'});else p.stopLeaseLoop();finish();await settle();assert.equal(state.requests.filter(r=>r.url.includes('/lease')).length,0)}finally{p.onHide()}
 }
});
test('canonical lease refuses foreign, paused or expired control without reacquiring',async()=>{
 for(const snapshot of [{...status,operator:{operator:false,occupied:true}},{...status,active_task:{...live,state:'paused'}},status]){
  const {state,p}=fixture((o,path)=>respond(o,path.endsWith('/status')?snapshot:{operator:false}));
  try{p.startLeaseLoop();await settle();assert.equal(state.requests.filter(r=>r.url.includes('/lease')).length,0);assert.ok(state.requests.every(r=>!r.data?.idle_takeover&&!r.data?.takeover))}finally{p.onHide()}
 }
});
