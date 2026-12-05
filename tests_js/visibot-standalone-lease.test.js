const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm'),path=require('node:path')
const root=path.join(__dirname,'../visibot-miniprogram'),protocol=require(root+'/utils/protocol')
const settle=()=>new Promise(setImmediate)
const live={task_id:'a'.repeat(32),generation:4,state:'running'}
const snapshot={operator:{operator:true,occupied:true},active_task:live}
function fixture(responder){let a;const calls=[];vm.runInNewContext(fs.readFileSync(root+'/app.js','utf8'),{require:()=>protocol,App:x=>{a=x},wx:{request:o=>{calls.push(o);responder(o,new URL(o.url).pathname)},vibrateLong(){}},setTimeout,clearTimeout,setInterval,clearInterval,Map,Set});a.epoch=1;a.hidden=false;a.globalData={config:{base:'https://example.invalid',student_id:'s001',device_id:'camera',token:'vmp_testing'},state:{status:snapshot,operator:snapshot.operator,task:{task_id:'history',state:'completed'},history:[]}};a.publish=p=>Object.assign(a.globalData.state,p);return {a,calls}}
const respond=(o,data)=>o.success({statusCode:200,data})
test('standalone HTTP lease survives absent WS and renews actual generation with bounded requests',async()=>{
 const {a,calls}=fixture((o,p)=>respond(o,p.endsWith('/status')?snapshot:p.endsWith('/operator')?{operator:true}:{ok:true}));
 try{a.startLeaseLoop();await settle();assert.deepEqual(calls.map(x=>new URL(x.url).pathname.split('/').at(-1)),['status','operator','lease']);assert.equal(calls[1].data.renew,true);assert.ok(calls[2].url.includes(live.task_id));assert.equal(calls[2].data.expected_generation,4);assert.ok(calls.every(o=>o.timeout<=8000));assert.equal(a.socket,undefined)}finally{a.stopLeaseLoop()}
});
test('standalone lease cannot continue after hide, identity change or stop',async()=>{
 for(const kind of ['hide','identity','stop']){let finish;const {a,calls}=fixture((o,p)=>{if(p.endsWith('/operator'))finish=()=>respond(o,{operator:true});else respond(o,snapshot)});
 try{a.startLeaseLoop();await settle();assert.equal(typeof finish,'function');if(kind==='hide')a.onHide();else if(kind==='identity')a.epoch++;else a.stopLeaseLoop();finish();await settle();assert.equal(calls.filter(o=>o.url.endsWith('/lease?student_id=s001')).length,0)}finally{a.stopLeaseLoop()}}
});
test('standalone lease never claims expired or foreign control and ignores selected history',async()=>{
 for(const status of [{...snapshot,operator:{operator:false,occupied:true}},{...snapshot,active_task:{...live,state:'paused'}},snapshot]){const {a,calls}=fixture((o,p)=>respond(o,p.endsWith('/status')?status:{operator:false}));try{a.startLeaseLoop();await settle();assert.equal(calls.filter(o=>o.url.includes('/lease')).length,0);assert.ok(calls.every(o=>!o.data?.takeover&&!o.data?.idle_takeover))}finally{a.stopLeaseLoop()}}
});
