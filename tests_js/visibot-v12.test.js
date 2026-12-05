const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm'),path=require('node:path')
const root=path.join(__dirname,'../visibot-miniprogram'),protocol=require(root+'/utils/protocol')
function app(){let a;vm.runInNewContext(fs.readFileSync(root+'/app.js','utf8'),{require:()=>protocol,App:x=>a=x,wx:{},setTimeout,clearTimeout,setInterval,clearInterval,Map,Set,ArrayBuffer,DataView});a.epoch=1;a.hidden=false;a.globalData={config:{},state:{status:{execution_ready:true,camera_active:true},operator:{}}};a.publish=x=>Object.assign(a.globalData.state,x);a.ensurePreview=async()=>{};a.subscribeTask=async()=>{};return a}
test('new mini goal defaults to all scan-then-align and start preserves that mode',async()=>{
 const a=app(),calls=[];a.request=async(path,method,body)=>{calls.push({path,body});return{task_id:'task',state:path==='/tasks'?'queued':'running',goal:body}};
 await a.startGoal({description:'找花',target_kind:'other'});
 assert.equal(calls[0].body.quantity,'all');assert.equal(calls[0].body.execution_mode,'scan_then_align');
 assert.notEqual(calls[1].body.execution_mode,'find_and_return');
});
test('explicit single scan task does not downgrade to historical estimated-only execution',async()=>{
 const a=app(),calls=[];a.request=async(path,method,body)=>{calls.push({path,body});return{task_id:'task',state:'queued',goal:body}};
 await a.startGoal({description:'只拍一朵花',target_kind:'other',quantity:'single'});
 assert.equal(calls[0].body.quantity,'single');assert.equal(calls[0].body.execution_mode,'scan_then_align');
 assert.notEqual(calls[1].body.execution_mode,'find_and_return');
});
test('paired progress survives state bridge without exposing raw sample payloads',()=>{
 const raw={task_id:'t',generation:2,state:'running',goal:{execution_mode:'paired_scan_as_you_go'},paired_scan:{cursor:2,group:1,stage:'paired_verifying',return_pose:[10,5],samples:[{jpeg:'private'}]},events:[]};
 const data=protocol.stateData({connected:true,task:raw,status:{observation:{task_id:'t',generation:2,phase:'paired_verifying'}}});
 assert.match(data.stage,/结果照|复核/);assert.equal(data.task.paired_scan.cursor,2);assert.equal(data.task.paired_scan.samples,undefined);
 const stale=protocol.stateData({connected:true,task:{...raw,state:'completed'},status:{observation:{task_id:'t',generation:2,phase:'paired_verifying'}}});assert.equal(stale.stage,'待命');
});
test('paired lamp failure remains visible beside a successful photo',()=>{
 const task={task_id:'t',generation:1,state:'paused',goal:{execution_mode:'paired_scan_as_you_go'},photos:[{name:'photo',data:{verified:true}}],events:[{sequence:1,kind:'paired_signal_settled',data:{target_id:'T001',state:'off_unknown',off_confirmed:false,reason:'提示灯关闭未确认'}}]};
 const data=protocol.stateData({connected:true,task,status:{}});assert.match(data.completionSignalText,/关闭未确认/);assert.equal(data.task.photos[0].data.verified,true);
});
test('explicit start/restart upgrades old modes while resume preserves paired checkpoints',async()=>{
 const a=app(),calls=[];a.request=async(path,method,body)=>{calls.push({path,body});return{task_id:'old',state:'running'}};
 for(const mode of ['standard','find_and_return','paired_scan_as_you_go']){
  const task={task_id:'old',goal:{quantity:'all',execution_mode:mode}};
  await a.control('start',task);assert.equal(calls.at(-1).body.execution_mode,'scan_then_align');
  await a.control('restart',task);assert.equal(calls.at(-1).body.execution_mode,'scan_then_align');
  await a.control('resume',task);assert.equal(calls.at(-1).body.execution_mode,undefined);
 }
});
test('edited goals use the new schedule without executing',async()=>{
 const a=app(),calls=[];a.request=async(path,method,body)=>{calls.push({path,body});return{task_id:'old',state:'queued'}};
 await a.editTask({task_id:'old',state:'completed',generation:1,events:[]},{description:'找花',quantity:'all',execution_mode:'paired_scan_as_you_go'});
 assert.equal(calls.length,1);assert.equal(calls[0].body.execution_mode,'scan_then_align');
});
test('new scan phases and saved-center return are visible while paired history keeps its origin',()=>{
 const task={task_id:'t',state:'running',generation:2,goal:{execution_mode:'scan_then_align'},events:[]};
 for(const [phase,label] of [['stream_sampling','六点拍摄并上传'],['stream_analyzing','等待六张识别'],['stream_targets','汇总目标'],['stream_aligning','正在对准目标'],['stream_verifying','已到估算位置，正在复核'],['stream_signal','提示灯'],['returning_home','回正']]){
  const data=protocol.stateData({connected:true,task,status:{observation:{task_id:'t',generation:2,phase}}});assert.ok(data.stage.includes(label),phase+': '+data.stage);
 }
 const legacy=protocol.stateData({connected:true,task:{...task,goal:{execution_mode:'paired_scan_as_you_go'}},status:{observation:{task_id:'t',generation:2,phase:'returning_origin'}}});assert.match(legacy.stage,/本轮原位/);
});
test('stream progress keeps its schedule and saved-center confirmation without raw samples',()=>{
 const raw={task_id:'t',generation:2,state:'running',goal:{execution_mode:'scan_then_align'},paired_scan:{version:2,schedule:'scan_then_align',cursor:6,checked:4,total:6,returned_home:true,samples:[{jpeg:'private'}]},events:[]};
 const data=protocol.stateData({connected:true,task:raw,status:{}});
 assert.equal(data.task.paired_scan.version,2);assert.equal(data.task.paired_scan.schedule,'scan_then_align');assert.equal(data.task.paired_scan.returned_home,true);assert.equal(data.task.paired_scan.samples,undefined);
});
test('framing summary never labels a failed verified-photo run successful',()=>{
 const source=fs.readFileSync(root+'/pages/framing/index.wxml','utf8');
 const expression=source.match(/class="summary"[^>]*>\{\{(.*?)\}\}/s)[1];
 const label=vm.runInNewContext('('+expression+')',{task:{result_summary:{outcome:'failed',completion_basis:'paired_verified_photo'}}});
 assert.doesNotMatch(label,/成功|完成/);assert.match(label,/结果/);
});
