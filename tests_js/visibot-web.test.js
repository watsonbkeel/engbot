const test = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const vm = require('node:vm')
const html = fs.readFileSync(require('node:path').join(__dirname,'../web/vision-control/index.html'),'utf8')
const script = html.split('<script>')[1].split('</script>')[0]
const settle = () => new Promise(resolve => setImmediate(resolve))
test('bounded setup uses saved center and never sends movement or invented optics',async()=>{
  const {node,calls}=browser(false,[],{calibrated:true,x:-49,y:2,default_center:{x:-50,y:0}});
  node('token').value='test-vision-token';node('connect').onclick();await settle();await settle();
  for(const [id,value] of Object.entries({left:60,right:60,up:30,down:10,xsign:1,ysign:-1}))node('bound-'+id).value=String(value);
  node('saveBounded').onclick();await settle();
  assert.equal(calls.filter(c=>c.options.method==='POST').length,0,'confirmation required');
  node('boundedConfirmed').checked=true;node('saveBounded').onclick();await settle();
  const posts=calls.filter(c=>c.options.method==='POST');assert.equal(posts.length,1);
  assert.match(posts[0].url,/\/calibration$/);
  const body=JSON.parse(posts[0].options.body);
  assert.deepEqual([body.x_min,body.x_max,body.y_min,body.y_max],[-110,10,-10,30]);
  assert.equal(body.mode,'bounded');assert.equal(body.measured,false);
  assert.equal(body.fov_x,undefined);assert.equal(body.backlash,undefined);
});
function browser(publicMode=false,references=[],status={},taskOverrides={},failures={},runtime={}) {
  const nodes=new Map(), calls=[], moves=[]
  const node=id=>{if(!nodes.has(id))nodes.set(id,{value:'',textContent:'',disabled:false,hidden:false,children:[],appendChild(x){this.children.push(x)}});return nodes.get(id)}
  node('targetKind').value=html.match(/<select id="targetKind"><option value="([^"]+)"/)[1]
  const task={task_id:'a'.repeat(32),generation:1,state:'queued',execution_ready:false,goal:{description:'<img onerror=alert(1)>'},events:[{sequence:1,kind:'created'}],...taskOverrides}
  const context={document:{body:{dataset:{access:publicMode?'parent':'device'}},getElementById:node,querySelectorAll:()=>moves,createElement:tag=>({tagName:tag,textContent:'',children:[],appendChild(child){this.children.push(child)},remove(){}})},
    sessionStorage:{getItem:()=>'',setItem(){}},location:{pathname:publicMode?'/vision/':'/'},window:{confirm:()=>true},
    FileReader:class {readAsDataURL(){this.result='data:image/jpeg;base64,dGVzdA==';this.onload();}},
    URL:{createObjectURL:()=> 'blob:saved-reference',revokeObjectURL(){}},Image:class {},
    fetch:async(url,options)=>{calls.push({url,options});const path=url.split('?')[0];
      if(path.endsWith('/status')&&failures.status>0){failures.status--;throw new Error('测试网络断开');}
      if(path.endsWith('/control')&&failures.control>0){failures.control--;return{ok:false,status:503,json:async()=>({detail:'启动请求暂未确认'})};}
      const key=options.method==='POST'&&(path.endsWith('/references')?'upload':path.endsWith('/tasks')?'create':null);if(key&&failures[key]>0){failures[key]--;return{ok:false,json:async()=>({detail:'主体缺少纹理，不能可靠进行几何外观匹配；请拍清楚有图案的正面'})};}
      let data={device_id:'camera-a',unified_control:true,calibrated:true,x:0,y:0,default_center:null};
      if(path.endsWith('/status'))Object.assign(data,status);
      if(path.endsWith('/tasks'))data=options.method==='POST'?task:{tasks:[task]};
      if(path.endsWith(task.task_id))data=task;
      if(path.endsWith('/operator'))data=JSON.parse(options.body).release?{operator:false,occupied:false}:{operator:true,occupied:true};
      if(path.endsWith('/edit'))data={...task,generation:task.generation+1,state:'queued',goal:JSON.parse(options.body)};
      if(path.endsWith('/control'))data={...task,state:'stopped',generation:2};
      if(path.endsWith('/references')){if(options.method==='POST'){const r={reference_id:'b'.repeat(32),subject:[0,0,1,1],width:100,height:100};references.push(r);data=r;}else data={references};}
      return{ok:true,json:async()=>data,blob:async()=>({})}}}
  Object.assign(context,runtime)
  if(runtime.documentEvents)Object.assign(context.document,runtime.documentEvents)
  vm.runInNewContext(script,context)
  return{node,calls,task,context}
}
test('top readiness notice exposes missing camera and clears when device is ready',async()=>{
 const status={calibrated:true,camera_active:false,camera_fresh:false,execution_ready:true};
 const b=browser(false,[],status);b.node('readiness').hidden=true;
 b.node('token').value='test-token';await b.node('connect').onclick();await settle();
 assert.equal(b.node('readiness').hidden,false);
 assert.match(b.node('readiness').textContent,/现场开启预览/);
 assert.equal(b.calls.filter(c=>c.options.method==='POST').length,0);
 Object.assign(status,{camera_active:true,camera_fresh:true});
 await b.node('refreshTasks').onclick();await settle();
 assert.equal(b.node('readiness').hidden,true);
});
test('free text phone goal defaults to objects without inferring a face target',async()=>{
 const b=browser();b.node('token').value='test-token';await b.node('connect').onclick();await settle();
 b.node('goal').value='找到手机';b.node('quantity').value='all';await b.node('createTask').onclick();
 const body=JSON.parse(b.calls.find(c=>c.url.endsWith('/tasks')&&c.options.method==='POST').options.body);
 assert.equal(body.description,'找到手机');assert.equal(body.target_kind,'other');
 assert.doesNotMatch(html.match(/<textarea id="goal"[^>]*>(.*?)<\/textarea>/s)[1],/人脸/);
});
test('web specified quantity sends all plus bounded integer target_count',async()=>{
 for(const count of ['1','3','64']){
  const b=browser();b.node('token').value='test-token';await b.node('connect').onclick();await settle();
  b.node('goal').value='找到手机';b.node('quantity').value='count';b.node('targetCount').value=count;await b.node('createTask').onclick();
  const body=JSON.parse(b.calls.find(c=>c.url.endsWith('/tasks')&&c.options.method==='POST').options.body);assert.equal(body.quantity,'all');assert.equal(body.target_count,Number(count));
 }
});
test('web invalid specified quantity never uploads or claims control',async()=>{
 for(const count of ['','0','65','2.5','abc','2e1']){
  const b=browser();b.node('token').value='test-token';await b.node('connect').onclick();await settle();
  b.node('goal').value='找到手机';b.node('quantity').value='count';b.node('targetCount').value=count;await b.node('createTask').onclick();
  assert.equal(b.calls.filter(c=>c.options.method==='POST').length,0,count);assert.match(b.node('createInfo').textContent,/1.*64|整数/);
 }
});
test('web invalid specified quantity cannot turn the camera on through save and start',async()=>{
 const b=browser(false,[],{camera_active:false,camera_fresh:false});b.node('token').value='test-token';await b.node('connect').onclick();await settle();b.node('goal').value='找手机';b.node('quantity').value='count';b.node('targetCount').value='65';await b.node('startReference').onclick();assert.equal(b.calls.filter(c=>c.options.method==='POST').length,0);
});
test('web normalized single count edits as one and count input appears only for specified N',async()=>{
 const b=browser(false,[],{}, {state:'completed',goal:{description:'找手机',target_kind:'other',quantity:'single',target_count:1}});b.node('token').value='test-token';await b.node('connect').onclick();await settle();await b.node('taskEdit').onclick();assert.equal(b.node('quantity').value,'single');assert.equal(b.node('targetCountField').hidden,true);b.node('quantity').value='count';b.node('quantity').onchange();assert.equal(b.node('targetCountField').hidden,false);
});
test('web edits preserve requested N and explicitly clear it for all or single',async()=>{
 for(const [selection,expected] of [['count',5],['all',null],['single',1]]){
  const b=browser(false,[],{}, {state:'completed',goal:{description:'找手机',target_kind:'other',quantity:'all',target_count:5}});
  b.node('token').value='test-token';await b.node('connect').onclick();await settle();await b.node('taskEdit').onclick();assert.equal(b.node('quantity').value,'count');assert.equal(b.node('targetCount').value,'5');
  b.node('quantity').value=selection;await b.node('createTask').onclick();const body=JSON.parse(b.calls.find(c=>c.url.endsWith('/edit')).options.body);assert.equal(body.target_count,expected);assert.equal(body.quantity,selection==='single'?'single':'all');
 }
});
test('web requested quantity and shortage remain visible without changing photo or home result',async()=>{
 const b=browser(false,[],{}, {state:'failed',goal:{description:'找手机',target_kind:'other',quantity:'all',target_count:3},result_summary:{requested_count:3,remaining_count:1,succeeded:2,count_satisfied:false,returned_home:true}});
 b.node('token').value='test-token';await b.node('connect').onclick();await settle();assert.match(b.node('taskQuantity').textContent,/3.*尚差.*1/);assert.match(b.node('taskHistory').children[0].children[1].textContent,/3/);
});
test('editing inherited face category asks for category confirmation before saving phone text',async()=>{
 const prompts=[];const b=browser(false,[],{}, {state:'completed',goal:{description:'找人脸',target_kind:'face',quantity:'all'}},{},{window:{confirm:message=>{prompts.push(message);return false}}});
 b.node('token').value='test-token';await b.node('connect').onclick();await settle();await b.node('taskEdit').onclick();b.node('goal').value='找到手机';await b.node('createTask').onclick();
 assert.equal(b.calls.filter(c=>c.options.method==='POST').length,0);assert.match(prompts[0],/人脸/);assert.match(prompts[0],/其他物品/);assert.match(prompts[0],/找到手机/);
});
test('explicit face and body shortcuts preserve the chosen category and confirm it',async()=>{
 const prompts=[];const b=browser(false,[],{}, {},{},{window:{confirm:message=>{prompts.push(message);return true}}});
 b.node('token').value='test-token';await b.node('connect').onclick();await settle();
 for(const [button,kind,label] of [['findFace','face','人脸'],['findPerson','person','人体']]){
  await b.node(button).onclick();await b.node('createTask').onclick();
  const body=JSON.parse(b.calls.filter(c=>c.url.endsWith('/tasks')&&c.options.method==='POST').at(-1).options.body);assert.equal(body.target_kind,kind);assert.match(prompts.at(-1),new RegExp(label));
 }
});
test('queued task shows each missing prerequisite beside start and disables pause/resume',async()=>{
  const status={calibrated:true,camera_active:false,camera_fresh:false,execution_ready:false};
  const {node,calls}=browser(false,[],status);
  node('token').value='test-vision-token';node('connect').onclick();await settle();await settle();
  assert.equal(node('taskStart').disabled,true);
  assert.equal(node('taskPause').disabled,true);
  assert.equal(node('taskResume').disabled,true);
  assert.match(node('taskReadiness').textContent,/预览/);
  assert.match(node('taskReadiness').textContent,/范围/);
  assert.equal(node('prepareTask').hidden,false);
  let focused=false;node('cameraOn').focus=()=>{focused=true};node('prepareTask').onclick();assert.equal(focused,true);
  await node('taskPause').onclick();await node('taskResume').onclick();
  assert.equal(calls.filter(c=>c.options.method==='POST').length,0,'disabled actions must not mutate queued state');
  Object.assign(status,{camera_active:true,camera_fresh:true,execution_ready:true});
  await node('refreshTasks').onclick();await settle();
  assert.equal(node('taskStart').disabled,false,'same saved task becomes ready after preparation');
});
test('start becomes available from live readiness without recreating the queued task',async()=>{
  const {node}=browser(false,[],{calibrated:true,camera_active:true,camera_fresh:true,execution_ready:true});
  node('token').value='test-vision-token';node('connect').onclick();await settle();await settle();
  assert.equal(node('taskStart').disabled,false);
  assert.equal(node('taskPause').disabled,true);
  assert.equal(node('taskResume').disabled,true);
  assert.match(node('taskReadiness').textContent,/可以开始/);
});
test('running permits pause while interrupted explains recovery without enabling resume',async()=>{
  for(const state of ['running','interrupted','stopped']){
    const {node,calls}=browser(false,[],{calibrated:true,camera_active:true,camera_fresh:true,execution_ready:true},{state});
    node('token').value='test-vision-token';node('connect').onclick();await settle();await settle();
    assert.equal(node('taskPause').disabled,state!=='running');
    assert.equal(node('taskResume').disabled,true);
    assert.equal(node('taskStart').disabled,true);
    if(state==='interrupted')assert.match(node('taskReadiness').textContent,/停止旧任务/);
    if(state==='stopped')assert.match(node('taskReadiness').textContent,/已停止/);
    assert.equal(calls.filter(c=>c.options.method==='POST'&&!c.url.endsWith('/lease')).length,0);
  }
});
test('web restores saved smaller bounds and confirms the new ten degree cap explicitly',async()=>{
  const {node,calls}=browser(false,[],{calibrated:true,x:-50,y:0,default_center:{x:-50,y:0},calibration:{mode:'bounded',x_min:-100,x_max:0,y_min:-5,y_max:20,x_sign:1,y_sign:-1}});
  node('token').value='test-vision-token';node('connect').onclick();await settle();await settle();
  assert.deepEqual(['left','right','up','down'].map(k=>String(node('bound-'+k).value)),['50','50','20','5']);
  node('boundedConfirmed').checked=true;node('saveBounded').onclick();await settle();
  const request=calls.find(c=>c.options.method==='POST');assert.equal(JSON.parse(request.options.body).max_step,10);
});
test('web restores a task without creating and stop remains independent of manual busy',async()=>{
  const {node,calls}=browser();node('token').value='test-vision-token';node('connect').onclick();await settle();await settle()
  assert.equal(calls.filter(c=>c.options.method==='POST').length,0)
  assert.match(node('taskState').textContent,/待执行/)
  assert.equal(node('taskDescription').textContent,'<img onerror=alert(1)>')
  node('taskStop').onclick();await settle()
  assert.match(calls.at(-1).url,/\/control$/)
  assert.equal(JSON.parse(calls.at(-1).options.body).action,'stop')
  assert.match(node('taskState').textContent,/已停止/)
  assert.equal(node('center').disabled,true,'缺失中位时不得启用回中按钮')
})
test('public web uses parent credential headers and student/device scope without token query',async()=>{
  const {node,calls}=browser(true);node('token').value='parent-only-test-token';node('studentId').value='s001';node('deviceId').value='camera-a'
  node('connect').onclick();await settle();await settle()
  assert.ok(calls[0].url.startsWith('/api/vision/devices/camera-a/status?student_id=s001'))
  assert.equal(calls[0].options.headers.Authorization,'Bearer parent-only-test-token')
  assert.ok(calls.every(c=>!c.url.includes('parent-only-test-token')))
})
test('saved reference preview restores through an authenticated image request',async()=>{
  const id='b'.repeat(32),{node,calls}=browser(true,[{reference_id:id,width:300,height:200}]);
  node('token').value='parent-only-test-token';node('studentId').value='s001';node('deviceId').value='camera-a';
  node('referenceSelect').value=id;
  node('connect').onclick();await settle();await settle();
  const image=calls.find(c=>c.url.includes('/references/'+id+'/image'));
  assert.ok(image,'restored reference must load its saved image');
  assert.equal(image.options.headers.Authorization,'Bearer parent-only-test-token');
  assert.equal(node('savedReferencePreview').src,'blob:saved-reference');
  assert.equal(node('savedReferencePreview').hidden,false);
})
test('manual capture remains disabled after a task stops when preview is off',async()=>{
  const {node}=browser();node('token').value='test-vision-token';node('connect').onclick();await settle();await settle();
  node('taskStop').onclick();await settle();
  assert.equal(node('capture').disabled,true);
  assert.match(node('captureHint').textContent,/开启预览/);
})

test('an unstarted saved goal permits manual calibration preparation but never auto-starts',async()=>{
  const {node,calls}=browser();node('token').value='test-vision-token';
  node('connect').onclick();await settle();await settle();
  assert.equal(node('lightOn').disabled,false);
  assert.equal(node('taskStart').disabled,true);
  assert.equal(calls.filter(c=>c.options.method==='POST').length,0);
})

test('preview without a target never reports zero centering error',async()=>{
  const {node}=browser(false,[],{camera_active:true,camera_fresh:true,observation:{captured_at:1,detections:[]}});
  node('token').value='test-vision-token';node('connect').onclick();await settle();await settle();
  assert.match(node('observationInfo').textContent,/未检出|未锁定/);
  assert.doesNotMatch(node('observationInfo').textContent,/误差 0\.0%/);
});
test('terminal task offers explicit restart and safe deletion without enabling resume',async()=>{
  const {node,calls}=browser(false,[],{calibrated:true,camera_active:true,camera_fresh:true,execution_ready:true},{state:'stopped'});
  node('token').value='test-vision-token';node('connect').onclick();await settle();await settle();
  assert.equal(node('taskRestart').disabled,false);
  assert.equal(node('taskDelete').disabled,false);
  await node('taskRestart').onclick();await settle();
  assert.equal(JSON.parse(calls.find(c=>c.options.method==='POST'&&c.url.endsWith('/control')).options.body).action,'restart');
});

test('terminal failure shows its cause beside a visible restart instead of stale running status',async()=>{
  const {node}=browser(false,[],{calibrated:true,camera_active:true,camera_fresh:true,execution_ready:true},{state:'failed',events:[{sequence:1,kind:'created'},{sequence:2,kind:'failed',data:{reason:'等待云端期间画面或目标已变化'}}]});
  node('token').value='test-token';await node('connect').onclick();await settle();
  assert.match(node('taskOutcome').textContent,/画面或目标已变化/);
  assert.equal(node('taskOutcome').hidden,false);
  const html=fs.readFileSync(require('node:path').join(__dirname,'../web/vision-control/index.html'),'utf8');
  const controls=html.split('class="more"')[0];assert.match(controls,/id="taskRestart"/,'restart must not be hidden in More');
  assert.doesNotMatch(node('status').textContent,/^执行中$/);
});

test('find person configures a visible goal without immediately starting hardware',async()=>{
  const {node,calls}=browser(false,[],{calibrated:true,camera_active:true,camera_fresh:true,execution_ready:true},{state:'failed'});
  node('token').value='test-token';await node('connect').onclick();await settle();
  await node('findPerson').onclick();
  assert.equal(node('newTask').open,true);assert.equal(node('targetKind').value,'person');
  assert.match(node('goal').value,/人/);assert.equal(calls.filter(c=>c.options.method==='POST').length,0);
});

test('save and start works for a face goal and retries its saved task without duplicate creation',async()=>{
  const {node,calls}=browser(false,[],{calibrated:true,camera_active:true,camera_fresh:true,execution_ready:true},{goal:{description:'找到人脸',target_kind:'face',quantity:'single'},state:'queued'},{control:1});
  node('token').value='test-token';await node('connect').onclick();await settle();
  node('goal').value='找到人脸';node('targetKind').value='face';node('quantity').value='single';
  await node('startReference').onclick();await settle();
  assert.equal(calls.filter(c=>c.url.endsWith('/control')).length,1,'category goals must reach start');
  await node('startReference').onclick();await settle();
  assert.equal(calls.filter(c=>c.url.endsWith('/tasks')&&c.options.method==='POST').length,1);
  const controls=calls.filter(c=>c.url.endsWith('/control'));
  assert.equal(controls.length,2);assert.equal(controls[0].options.body,controls[1].options.body,'uncertain start reuses request ID');
});

test('automatic subject removes the checkbox requirement while save never starts motion',async()=>{
  const {node,calls}=browser();node('token').value='test-token';node('connect').onclick();await settle();await settle();
  node('goal').value='查找参考图中的物品';node('referenceFile').files=[{size:123}];node('referenceFile').onchange();
  await node('createTask').onclick();
  assert.match(node('createInfo').textContent,/已保存/);
  assert.equal(calls.filter(c=>c.url.endsWith('/control')).length,0);
  const upload=calls.find(c=>c.url.endsWith('/references')&&c.options.method==='POST');assert.deepEqual(JSON.parse(upload.options.body).subject,[0,0,1,1]);
});
test('confirmed local reference is uploaded before task save and start never auto-fires',async()=>{
  const {node,calls}=browser();node('token').value='test-token';node('connect').onclick();await settle();await settle();
  node('goal').value='查找参考图中的物品';node('quantity').value='single';node('subjectBox').value='0,0,1,1';
  node('referenceFile').files=[{size:123}];node('referenceFile').onchange();node('subjectConfirmed').checked=true;
  await node('createTask').onclick();await settle();
  const posts=calls.filter(c=>c.options.method==='POST');
  assert.deepEqual(posts.map(c=>c.url),['/api/references/propose','/api/references','/api/tasks']);
  const body=JSON.parse(posts[2].options.body);assert.equal(body.target_kind,'reference');assert.equal(body.reference_id,'b'.repeat(32));
  assert.match(node('createInfo').textContent,/已保存/);
});
test('local validation and rejected reference upload keep device connected',async()=>{
  const {node}=browser(false,[],{camera_active:true,camera_fresh:true,execution_ready:true},{state:'stopped'});
  node('token').value='test-token';node('connect').onclick();await settle();await settle();
  await node('uploadReference').onclick();await settle();
  assert.match(node('referenceStatus').textContent,/请选择/);
  assert.equal(node('createTask').disabled,false);
  assert.equal(node('taskRestart').disabled,false);
  assert.equal(node('taskStart').hidden,true);
});


test('rejected upload explains the reason inline and does not post a task or disconnect',async()=>{
  const {node,calls}=browser(false,[],{camera_active:true,camera_fresh:true,execution_ready:true},{state:'stopped'},{upload:1});
  node('token').value='test-token';node('connect').onclick();await settle();await settle();
  node('referenceFile').files=[{size:123}];node('referenceFile').onchange();node('subjectConfirmed').checked=true;node('subjectBox').value='0,0,1,1';
  await node('uploadReference').onclick();await settle();
  assert.match(node('referenceStatus').textContent,/缺少纹理/);assert.equal(node('taskRestart').disabled,false);
  assert.equal(calls.filter(c=>c.options.method==='POST'&&c.url.endsWith('/tasks')).length,0);
});

test('task save retry reuses an uploaded subject without duplicating the reference',async()=>{
  const {node,calls}=browser(false,[],{},{},{create:1});
  node('token').value='test-token';node('connect').onclick();await settle();await settle();
  node('goal').value='参考物品';node('quantity').value='single';node('subjectBox').value='0,0,1,1';
  node('referenceFile').files=[{size:123}];node('referenceFile').onchange();node('subjectConfirmed').checked=true;
  await node('createTask').onclick();await settle();assert.match(node('createInfo').textContent,/保存未完成/);
  await node('createTask').onclick();await settle();
  const refs=calls.filter(c=>c.options.method==='POST'&&c.url.endsWith('/references'));assert.equal(refs.length,1);
  const tasks=calls.filter(c=>c.options.method==='POST'&&c.url.endsWith('/tasks'));assert.equal(tasks.length,2);
  assert.equal(JSON.parse(tasks[0].options.body).request_id,JSON.parse(tasks[1].options.body).request_id);
  assert.match(node('createInfo').textContent,/已保存/);
});

test('a failed status refresh retains prepared controls and explains stale state',async()=>{
  const failures={}, {node}=browser(false,[],{calibrated:true,camera_active:true,camera_fresh:true,execution_ready:true},{},failures);
  node('token').value='test-vision-token';await node('connect').onclick();await settle();await settle();
  failures.status=1;await node('refreshTasks').onclick();await settle();
  assert.equal(node('taskStart').disabled,false);
  assert.match(node('status').textContent,/上次|未确认/);
});

function videoBrowser(){
 const sockets=[],draws=[],decodes=[];class Socket{constructor(){this.sent=[];this.readyState=1;sockets.push(this)}send(data){this.sent.push(JSON.parse(data))}close(){this.readyState=3}}
 const result=browser(true,[],{camera_active:true,camera_fresh:true}, {}, {}, {WebSocket:Socket,ArrayBuffer,DataView,Blob,createImageBitmap:()=>new Promise(resolve=>decodes.push(resolve)),requestAnimationFrame:fn=>fn(),setInterval:()=>1,clearInterval(){},setTimeout:()=>1,clearTimeout(){}})
 result.node('previewCanvas').getContext=()=>({drawImage:()=>draws.push(true)})
 return {...result,sockets,draws,decodes}
}
function leaseBrowser(status={},taskOverrides={},fetchHook){
 let sequence=0;const timers=new Map(),intervals=new Map(),sockets=[],events={};
 class Socket{constructor(){this.sent=[];this.readyState=0;sockets.push(this)}send(data){this.sent.push(JSON.parse(data))}close(){this.readyState=3}}
 const b=browser(true,[],{camera_active:true,camera_fresh:true,operator:{operator:true,occupied:true},active_task:{task_id:'a'.repeat(32),state:'running'},...status},{state:'running',...taskOverrides},{},{WebSocket:Socket,AbortController,window:{confirm:()=>true,addEventListener:(name,fn)=>{events[name]=fn}},documentEvents:{addEventListener:(name,fn)=>{events[name]=fn}},setTimeout:(fn,ms)=>{timers.set(++sequence,{fn,ms});return sequence},clearTimeout:id=>timers.delete(id),setInterval:(fn,ms)=>{intervals.set(++sequence,{fn,ms});return sequence},clearInterval:id=>intervals.delete(id)});
 const original=b.context.fetch;b.context.fetch=async(url,options)=>fetchHook?fetchHook(url,options,original):original(url,options);
 return {...b,timers,intervals,sockets,events,async connect(){b.node('token').value='test-parent-token';b.node('studentId').value='s001';b.node('deviceId').value='camera-a';await b.node('connect').onclick()},async tick(){const entry=[...timers].find(([,t])=>t.fn.name==='controlLeaseTick');assert.ok(entry,'foreground control lease timer must run independently of the socket');timers.delete(entry[0]);return entry[1].fn()}};
}
test('web foreground renews both leases when a websocket is connecting, silent-open, or closed',async()=>{
 for(const socketState of ['connecting','silent-open','closed']){
  const b=leaseBrowser();await b.connect();const socket=b.sockets[0];if(socketState!=='connecting'){socket.readyState=1;socket.onopen()}if(socketState==='closed'){socket.readyState=3;socket.onclose({code:1006})}b.calls.length=0;await b.tick();
  const posts=b.calls.filter(c=>c.options.method==='POST');assert.deepEqual(posts.map(c=>c.url.split('?')[0].split('/').at(-1)),['operator','lease'],socketState);assert.deepEqual(JSON.parse(posts[0].options.body),{renew:true});assert.deepEqual(JSON.parse(posts[1].options.body),{expected_generation:1});assert.equal(posts.some(c=>/takeover|claim/.test(c.options.body)),false);
 }
});
test('web websocket and HTTP lease target active task even when a different historical task is selected',async()=>{
 const active={task_id:'b'.repeat(32),state:'running',generation:3,goal:{description:'当前任务'},events:[]};const b=leaseBrowser({active_task:{task_id:active.task_id,state:'running'}},{state:'completed'},async(url,options,original)=>url.split('?')[0].endsWith('/tasks/'+active.task_id)?{ok:true,json:async()=>active}:original(url,options));await b.connect();const socket=b.sockets[0];socket.readyState=1;socket.onopen();socket.onmessage({data:JSON.stringify({type:'task',payload:active})});for(const t of b.intervals.values())t.fn();const heartbeat=socket.sent.filter(m=>m.type==='heartbeat').at(-1);assert.equal(heartbeat.task_id,active.task_id);assert.equal(heartbeat.expected_generation,3);b.calls.length=0;await b.tick();const leased=b.calls.find(c=>c.url.includes('/lease'));assert.ok(leased.url.includes(active.task_id));assert.equal(b.node('taskId').textContent.includes('a'.repeat(32)),true,'viewing selection stays on historical task');
});
test('web close starts HTTP polling and a connecting replacement does not suppress it',async()=>{
 const b=leaseBrowser();await b.connect();const socket=b.sockets[0];socket.readyState=1;socket.onopen();const initial=[...b.timers].find(([,t])=>t.fn.name==='poll');if(initial){b.timers.delete(initial[0]);await initial[1].fn()}socket.readyState=3;socket.onclose({code:1006});assert.ok([...b.timers.values()].some(t=>t.fn.name==='poll'));const reconnect=[...b.timers].find(([,t])=>t.fn.name==='openLive');b.timers.delete(reconnect[0]);reconnect[1].fn();assert.ok([...b.timers.values()].some(t=>t.fn.name==='poll'));
});
test('web lease timer never renews another owner, an idle page, paused task, or hidden page',async()=>{
 for(const mode of ['viewer','expired','paused','idle','hidden']){
  const status=mode==='viewer'?{operator:{operator:false,occupied:true}}:mode==='expired'?{operator:{operator:false,occupied:false}}:mode==='idle'?{active_task:null}:mode==='paused'?{active_task:{task_id:'a'.repeat(32),state:'paused'}}:{};const b=leaseBrowser(status,{state:mode==='paused'?'paused':mode==='idle'?'completed':'running'});await b.connect();b.calls.length=0;if(mode==='hidden')b.context.document.hidden=true;await b.tick();assert.equal(b.calls.some(c=>c.options.method==='POST'),false,mode);
 }
});
test('web expired renew response cannot reacquire control or renew task',async()=>{
 const b=leaseBrowser({}, {},async(url,options,original)=>url.split('?')[0].endsWith('/operator')&&JSON.parse(options.body).renew?{ok:true,json:async()=>({operator:false,occupied:false})}:original(url,options));await b.connect();b.calls.length=0;await b.tick();assert.equal(b.calls.some(c=>c.url.includes('/lease')),false);assert.equal(b.calls.some(c=>c.url.endsWith('/control')),false);
});
for(const statusCode of [401,403])test('web HTTP '+statusCode+' disables task heartbeats on an already open websocket',async()=>{
 let unauthorized=false;const b=leaseBrowser({}, {},async(url,options,original)=>unauthorized&&url.split('?')[0].endsWith('/status')?{ok:false,status:statusCode,json:async()=>({detail:'认证已失效'})}:original(url,options));await b.connect();const socket=b.sockets[0];socket.readyState=1;socket.onopen();const before=socket.sent.filter(m=>m.type==='heartbeat').length;unauthorized=true;await b.tick();for(const interval of b.intervals.values())interval.fn();assert.equal(socket.sent.filter(m=>m.type==='heartbeat').length,before,'HTTP rejection must stop both lease transports');
});
test('web stop or pagehide invalidates a pending renewal before any task lease',async()=>{
 for(const action of ['stop','pagehide']){
  let finish;const b=leaseBrowser({}, {},async(url,options,original)=>url.split('?')[0].endsWith('/operator')&&JSON.parse(options.body).renew?new Promise(resolve=>{finish=()=>resolve({ok:true,json:async()=>({operator:true,occupied:true})})}):original(url,options));await b.connect();b.calls.length=0;const tick=b.tick();await settle();assert.equal(typeof finish,'function');if(action==='stop')await b.node('stopAll').onclick();else b.events.pagehide();finish();await tick;assert.equal(b.calls.some(c=>c.url.includes('/lease')),false,action);
 }
});
test('web stuck lease HTTP request times out without overlap or a late task renewal',async()=>{
 let finish,renewals=0;const b=leaseBrowser({}, {},async(url,options,original)=>{if(url.split('?')[0].endsWith('/operator')&&JSON.parse(options.body).renew){renewals++;return new Promise(resolve=>{finish=()=>resolve({ok:true,json:async()=>({operator:true,occupied:true})})})}return original(url,options)});await b.connect();b.calls.length=0;const tick=b.tick();await settle();const deadline=[...b.timers].find(([,t])=>t.fn.name==='controlLeaseTimeout');assert.ok(deadline,'renewal cycle needs a bounded timeout');b.timers.delete(deadline[0]);deadline[1].fn();await tick;finish();await settle();assert.equal(renewals,1);assert.equal(b.calls.some(c=>c.url.includes('/lease')),false);
});
test('web known task generation renews without waiting for slow history or large task detail',async()=>{
 let slow=false,finish,details=0;const b=leaseBrowser({}, {},async(url,options,original)=>{if(slow&&/\/tasks(?:\/[a-f0-9]{32})?$/.test(url.split('?')[0])){details++;return new Promise(resolve=>{finish=()=>resolve(original(url,options))})}return original(url,options)});await b.connect();slow=true;b.calls.length=0;const tick=b.tick();await settle();const blockingDetails=details;if(finish)finish();await tick;assert.equal(blockingDetails,0,'known generation must not request slow history or detail');assert.equal(b.calls.filter(c=>c.url.includes('/lease')).length,1);
});
test('web lease tick does not start a second full poll while history is still loading',async()=>{
 let slow=false,finish;const b=leaseBrowser({}, {},async(url,options,original)=>slow&&url.split('?')[0].endsWith('/tasks')?new Promise(resolve=>{finish=()=>resolve(original(url,options))}):original(url,options));await b.connect();slow=true;const poll=[...b.timers].find(([,t])=>t.fn.name==='poll');b.timers.delete(poll[0]);const pending=poll[1].fn();await settle();assert.equal(typeof finish,'function');await b.tick();const secondPoll=[...b.timers.values()].some(t=>t.fn.name==='poll');finish();await pending;assert.equal(secondPoll,false,'slow history must not accumulate overlapping fallback polls');
});
test('web newer active task generation replaces an older lease snapshot',async()=>{
 const b=leaseBrowser();await b.connect();await b.tick();const socket=b.sockets[0];socket.readyState=1;socket.onopen();socket.onmessage({data:JSON.stringify({type:'task',payload:{...b.task,generation:3,state:'running'}})});b.calls.length=0;await b.tick();assert.equal(JSON.parse(b.calls.find(c=>c.url.includes('/lease')).options.body).expected_generation,3);
});
test('web pending pause cannot be undone by ensureControl or a late lease tick',async()=>{
 let finish;const b=leaseBrowser({}, {},async(url,options,original)=>url.split('?')[0].endsWith('/control')?new Promise(resolve=>{finish=()=>resolve({ok:true,json:async()=>({...b.task,state:'paused',generation:2})})}):original(url,options));await b.connect();const pause=b.node('taskPause').onclick();await settle();b.calls.length=0;await b.tick();assert.equal(b.calls.some(c=>c.options.method==='POST'),false);finish();await pause;
});
test('web rejected generation lease stops repeating owner renewals until an explicit new action',async()=>{
 const b=leaseBrowser({}, {},async(url,options,original)=>url.split('?')[0].endsWith('/lease')?{ok:false,status:409,json:async()=>({detail:'任务代次或状态已变化，未续约'})}:original(url,options));await b.connect();await b.tick();b.calls.length=0;await b.tick();assert.equal(b.calls.some(c=>c.options.method==='POST'),false);
});
test('web terminal release invalidates a late renew response and the next explicit action claims again',async()=>{
 let finish;const b=leaseBrowser({}, {},async(url,options,original)=>url.split('?')[0].endsWith('/operator')&&JSON.parse(options.body).renew?new Promise(resolve=>{finish=()=>resolve({ok:true,json:async()=>({operator:true,occupied:true})})}):original(url,options));await b.connect();const socket=b.sockets[0];socket.readyState=1;socket.onopen();const tick=b.tick();await settle();assert.equal(typeof finish,'function');socket.onmessage({data:JSON.stringify({type:'task',payload:{...b.task,state:'completed',generation:2}})});socket.onmessage({data:JSON.stringify({type:'status',payload:{operator:{operator:true,occupied:true},active_task:null,operation_in_progress:false}})});await settle();assert.ok(b.calls.some(c=>c.url.split('?')[0].endsWith('/operator')&&JSON.parse(c.options.body).release));finish();await tick;b.calls.length=0;await b.node('cameraOn').onclick();const posts=b.calls.filter(c=>c.options.method==='POST');assert.deepEqual(JSON.parse(posts[0].options.body),{idle_takeover:true});assert.ok(posts.some(c=>c.url.split('?')[0].endsWith('/camera')));
});
test('web foreground HTTP continuation survives beyond thirty seconds, then hiding allows both leases to expire',async()=>{
 let now=0,ownerUntil=30000,taskUntil=30000;const b=leaseBrowser({}, {},async(url,options,original)=>{
  const path=url.split('?')[0],owner={operator:now<ownerUntil,occupied:now<ownerUntil};
  if(path.endsWith('/status'))return{ok:true,json:async()=>({unified_control:true,camera_active:true,camera_fresh:true,operator:owner,active_task:{task_id:'a'.repeat(32),state:now<taskUntil?'running':'paused'}})};
  if(path.endsWith('/operator')&&JSON.parse(options.body).renew){if(owner.operator)ownerUntil=now+30000;return{ok:true,json:async()=>owner}};
  if(path.endsWith('/lease')){assert.equal(owner.operator,true);assert.equal(JSON.parse(options.body).expected_generation,1);taskUntil=now+30000;return{ok:true,json:async()=>({ok:true,lease_seconds:30})}};
  return original(url,options);
 });await b.connect();for(now=5000;now<=45000;now+=5000)await b.tick();assert.ok(ownerUntil>45000&&taskUntil>45000,'a visible owner still has both permissions during returning_home after 45 seconds');b.context.document.hidden=true;b.events.visibilitychange();now+=31000;assert.ok(now>ownerUntil&&now>taskUntil);assert.equal([...b.timers.values()].some(t=>t.fn.name==='controlLeaseTick'),false,'a hidden page does not keep motion permission alive');
});
function packet(sequence){const data=new ArrayBuffer(15),v=new DataView(data);v.setUint16(0,0x5642);v.setUint8(2,1);v.setUint8(3,1);v.setUint32(4,123);v.setUint32(8,sequence);v.setUint16(12,0xffd8);return data}
test('web negotiates preview credit and acknowledges only after actual drawing',async()=>{
 const b=videoBrowser();b.node('token').value='test-parent-token';b.node('studentId').value='s001';b.node('deviceId').value='camera-a';await b.node('connect').onclick();const socket=b.sockets[0];socket.onopen();assert.equal(socket.sent[0].preview_ack,true)
 socket.onmessage({data:packet(0xfffffffe)});assert.equal(socket.sent.filter(m=>m.type==='preview_ack').length,0);b.decodes.shift()({close(){}});await settle();assert.equal(b.draws.length,1);assert.equal(socket.sent.at(-1).sequence,0xfffffffe)
 socket.onmessage({data:packet(0)});assert.equal(b.decodes.length,1,'uint32 wrap must not freeze image');b.decodes.shift()({close(){}});await settle();assert.equal(socket.sent.at(-1).sequence,0)
})
test('web watching websocket never claims control or renews an idle owner',async()=>{
 const b=videoBrowser();b.node('token').value='test-token';b.node('studentId').value='s001';b.node('deviceId').value='camera-a';await b.node('connect').onclick();const socket=b.sockets[0];socket.onopen();
 assert.equal(socket.sent[0].control,false);assert.equal(socket.sent.filter(m=>m.type==='heartbeat').length,0);
});
test('web negotiates compact history without replacing selected detail',async()=>{
 const b=videoBrowser();b.node('token').value='test-parent-token';b.node('studentId').value='s001';b.node('deviceId').value='camera-a';await b.node('connect').onclick();const socket=b.sockets[0];socket.onopen();
 assert.equal(socket.sent[0].compact_tasks,true);
 const before=b.node('taskDescription').textContent;
 socket.onmessage({data:JSON.stringify({type:'task',payload:{task_id:'b'.repeat(32),generation:1,state:'completed',goal:{description:'另一条历史任务'},live_summary:true}})});
 assert.equal(b.node('taskDescription').textContent,before);
});
test('web late history summary cannot downgrade or remove a newer HTTP task',async()=>{
 const b=videoBrowser();b.task.generation=3;b.task.updated_at=10;b.task.state='running';b.node('token').value='test-parent-token';b.node('studentId').value='s001';b.node('deviceId').value='camera-a';await b.node('connect').onclick();const socket=b.sockets[0];socket.onopen();
 socket.onmessage({data:JSON.stringify({type:'task',payload:{...b.task,generation:2,state:'stopped',updated_at:20,live_summary:true}})});
 socket.onmessage({data:JSON.stringify({type:'history',payload:[b.task.task_id]})});
 assert.equal(b.node('taskCount').textContent,'显示 1 / 1 个任务');
 assert.equal(b.node('taskState').textContent,'执行中');
});
test('web history keeps a refreshed HTTP generation over an older stream cache',async()=>{
 const b=videoBrowser();b.node('token').value='test-parent-token';b.node('studentId').value='s001';b.node('deviceId').value='camera-a';await b.node('connect').onclick();const socket=b.sockets[0];socket.onopen();
 socket.onmessage({data:JSON.stringify({type:'task',payload:{...b.task,generation:1,state:'stopped',updated_at:10,live_summary:true}})});
 Object.assign(b.task,{generation:3,state:'running',updated_at:20});await b.node('refreshTasks').onclick();
 socket.onmessage({data:JSON.stringify({type:'task',payload:{...b.task,generation:2,state:'stopped',updated_at:30,live_summary:true}})});
 socket.onmessage({data:JSON.stringify({type:'history',payload:[b.task.task_id]})});
 assert.equal(b.node('taskCount').textContent,'显示 1 / 1 个任务');
 assert.equal(b.node('taskHistory').children[0].children[2].textContent,'执行中');
 assert.equal(b.node('taskState').textContent,'执行中');
});
test('web camera action releases idle ownership after completion, keeping queued tasks protected',async()=>{
 for(const taskState of ['completed','queued']){
  const b=browser(false,[],{operator:{operator:false,occupied:false},active_task:null,operation_in_progress:false},{state:taskState});b.node('token').value='test-token';await b.node('connect').onclick();await b.node('cameraOn').onclick();
  const posts=b.calls.filter(c=>c.options.method==='POST');const releases=posts.filter(c=>c.url.endsWith('/operator')&&JSON.parse(c.options.body).release===true);
  assert.equal(releases.length,taskState==='completed'?1:0);assert.ok(posts.find(c=>c.url.endsWith('/camera')));if(releases.length)assert.ok(posts.indexOf(releases[0])>posts.findIndex(c=>c.url.endsWith('/camera')));
 }
});
test('web releases after the last task terminal update and idle status, preserving operation and history guards',async()=>{
 for(const blocker of ['none','queued','operation']){
  const b=videoBrowser();b.node('token').value='test-token';await b.node('connect').onclick();const socket=b.sockets[0];socket.onopen();
  const task={...b.task,state:'completed',generation:2};socket.onmessage({data:JSON.stringify({type:'task',payload:task})});
  if(blocker==='queued')socket.onmessage({data:JSON.stringify({type:'task',payload:{...task,task_id:'b'.repeat(32),state:'queued'}})});
  socket.onmessage({data:JSON.stringify({type:'status',payload:{operator:{operator:true,occupied:true},active_task:null,operation_in_progress:blocker==='operation'}})});await settle();
  assert.equal(b.calls.filter(c=>c.url.split('?')[0].endsWith('/operator')&&JSON.parse(c.options.body).release).length,blocker==='none'?1:0,blocker);
 }
});
test('web an explicit action waits for an already dispatched idle release before claiming again',async()=>{
 const b=browser(false,[],{operator:{operator:false,occupied:false}},{state:'completed'});b.node('token').value='test-token';await b.node('connect').onclick();const fetch=b.context.fetch;let finishRelease;let deferred=true;
 b.context.fetch=async(url,options)=>{if(url.endsWith('/operator')&&JSON.parse(options.body).release&&deferred){deferred=false;return new Promise(resolve=>{finishRelease=()=>resolve({ok:true,json:async()=>({operator:false,occupied:false})})})}return fetch(url,options)};
 const first=b.node('cameraOn').onclick();await settle();assert.equal(typeof finishRelease,'function');const cameraCount=b.calls.filter(c=>c.url.endsWith('/camera')).length;const second=b.node('cameraOff').onclick();await settle();assert.equal(b.calls.filter(c=>c.url.endsWith('/camera')).length,cameraCount);finishRelease();await Promise.all([first,second]);
 assert.equal(b.calls.filter(c=>c.url.endsWith('/camera')).length,cameraCount+1);
});
test('decoding an old connection cannot paint over the new preview or ack its socket',async()=>{
 const b=videoBrowser();b.node('token').value='test-parent-token';b.node('studentId').value='s001';b.node('deviceId').value='camera-a';await b.node('connect').onclick();const old=b.sockets[0];old.onopen();old.onmessage({data:packet(7)});await b.node('connect').onclick();b.decodes.shift()({close(){}});await settle();assert.equal(b.draws.length,0);assert.equal(old.sent.filter(m=>m.type==='preview_ack').length,0)
})
test('a running task owned by another controller cannot block viewer preview or websocket setup',async()=>{
 const b=videoBrowser(); // Regression used to POST a protected task lease before opening the websocket.
 const sourceStatus={camera_active:true,camera_fresh:true,operator:{operator:false,occupied:true,controller:'other'}}
 const sockets=[];class Socket{constructor(){sockets.push(this)}close(){}}
 const v=browser(true,[],sourceStatus,{state:'running'}, {}, {WebSocket:Socket,setTimeout:()=>1,clearTimeout(){}})
 v.node('token').value='test-parent-token';v.node('studentId').value='s001';v.node('deviceId').value='camera-a';await v.node('connect').onclick();assert.equal(v.calls.filter(c=>c.url.includes('/lease')).length,0);assert.equal(sockets.length,1)
})

test('save and start after refresh reuses an identical queued goal without reserving a second task',async()=>{
 const goal={description:'找到人脸',target_kind:'face',quantity:'single',match_mode:'category',framing_version:2,execution_mode:'paired_scan_as_you_go'};
 const {node,calls}=browser(false,[],{calibrated:true,camera_active:true,camera_fresh:true,execution_ready:true},{goal,state:'queued'});
 node('token').value='test-token';await node('connect').onclick();await settle();node('goal').value=goal.description;node('targetKind').value='face';node('quantity').value='single';
 await node('startReference').onclick();assert.equal(calls.filter(c=>c.url.endsWith('/tasks')&&c.options.method==='POST').length,0);assert.equal(calls.filter(c=>c.url.endsWith('/control')).length,1);
 assert.equal(JSON.parse(calls.find(c=>c.url.endsWith('/control')).options.body).execution_mode,'scan_then_align');
});

test('declining save and start leaves the task and camera untouched',async()=>{
 const {node,calls}=browser(false,[],{camera_active:false},{state:'failed'},{},{window:{confirm:()=>false}});
 node('token').value='test-token';await node('connect').onclick();await settle();node('goal').value='找到人脸';node('targetKind').value='face';node('quantity').value='single';await node('startReference').onclick();
 assert.equal(calls.filter(c=>c.options.method==='POST').length,0);
});

test('save and start with unknown pose gives an inline preparation reason without creating a stuck task',async()=>{
 const {node,calls}=browser(false,[],{calibrated:false,camera_active:true,camera_fresh:true,execution_ready:false},{state:'failed'});
 node('token').value='test-token';await node('connect').onclick();await settle();node('goal').value='找到人脸';node('targetKind').value='face';node('quantity').value='single';await node('startReference').onclick();
 assert.equal(calls.filter(c=>c.options.method==='POST').length,0);assert.match(node('createInfo').textContent,/回中|范围/);
});

test('face goal displays six home-relative sample poses and safe clipping before start',async()=>{
 const plan={home:{x:-50,y:0},positions:[[-110,10],[-90,10],[-70,10],[-50,10],[-30,10],[-10,10]],samples:6,limited:false};
 const {node}=browser(false,[],{face_search_plan:plan},{goal:{target_kind:'face',quantity:'single',framing_version:2}});
 node('token').value='test-token';await node('connect').onclick();await settle();
 assert.match(node('faceSearchPlan').textContent,/6|六/);assert.match(node('faceSearchPlan').textContent,/-60/);assert.match(node('faceSearchPlan').textContent,/40/);
});

test('verified completion and lamp failure are reported separately on the current round',async()=>{
 const {node}=browser(false,[],{camera_active:true,camera_fresh:true},{state:'completed',events:[{sequence:1,kind:'completion_signal',data:{state:'failed',reason:'提示灯关闭未确认'}}]});
 node('token').value='test-token';await node('connect').onclick();await settle();
 assert.match(node('taskState').textContent,/完成/);assert.equal(node('taskOutcome').hidden,true);assert.match(node('taskSignal').textContent,/提示灯关闭未确认/);
});

test('face positioning success is not mislabeled as photo verification success',async()=>{
 const {node}=browser(false,[],{}, {state:'completed',goal:{target_kind:'face',quantity:'single',framing_version:2},result_summary:{outcome:'success',completion_basis:'live_centered_2s'},targets:[{target_id:'T001',status:'completed',photo_status:'saved_unreviewed'}]});
 node('token').value='test-token';await node('connect').onclick();await settle();
 assert.match(node('taskCompletionBasis').textContent,/定位.*完成/);assert.match(node('taskPhotoStatus').textContent,/未复核/);
});

test('face scan with no target cannot display positioning completed',async()=>{
 const {node}=browser(false,[],{}, {state:'completed',goal:{target_kind:'face',quantity:'single',framing_version:2},result_summary:{outcome:'not_found',succeeded:0,completion_basis:'live_centered_2s'},targets:[]});
 node('token').value='test-token';await node('connect').onclick();await settle();
 assert.doesNotMatch(node('taskCompletionBasis').textContent,/定位已完成/);
});

test('snapshot estimate completion is explicit and does not claim live centering verification',async()=>{
 const {node}=browser(false,[],{}, {state:'completed',goal:{target_kind:'face',quantity:'single',framing_version:2},result_summary:{outcome:'success',completion_basis:'snapshot_estimated',estimated:1,succeeded:1},targets:[{photo_status:'not_requested'}]});
 node('token').value='test-token';await node('connect').onclick();await settle();
 assert.match(node('taskCompletionBasis').textContent,/估算定位.*完成/);
 assert.doesNotMatch(node('taskCompletionBasis').textContent,/连续稳定|复核通过/);
 assert.match(node('taskPhotoStatus').textContent,/不另拍/);
});

test('new single object uses scan-then-align while legacy not-found alerts once per round',async()=>{
 const task={state:'failed',generation:2,goal:{description:'找花',target_kind:'other',quantity:'single',framing_version:2,execution_mode:'find_and_return'},events:[{sequence:1,kind:'started'},{sequence:2,kind:'returned_home',data:{pose:[0,0]}},{sequence:3,kind:'finished',data:{failure_type:'not_found',reason:'无法找到设定对象，任务结束'}}],result_summary:{returned_home:true,outcome:'not_found'}};
 const alerts=[];const {node,calls}=browser(false,[],{execution_ready:true,calibrated:true,camera_active:true,camera_fresh:true},task,{}, {window:{confirm:()=>true,alert:t=>alerts.push(t)}});
 node('token').value='test-token';await node('connect').onclick();await settle();await node('refreshTasks').onclick();await settle();
 assert.deepEqual(alerts,['无法找到设定对象，任务结束']);assert.match(node('taskCompletionBasis').textContent,/已回正/);
 node('goal').value='找到房间的花';node('targetKind').value='other';node('quantity').value='single';await node('createTask').onclick();
 const create=calls.find(c=>c.url.endsWith('/tasks')&&c.options.method==='POST');assert.equal(JSON.parse(create.options.body).execution_mode,'scan_then_align');
});

test('manager edits the selected ended task without starting and uses optimistic revision',async()=>{
 const b=browser(false,[],{}, {state:'completed',goal:{description:'旧人脸目标',target_kind:'face',quantity:'single'},events:[{sequence:7,kind:'finished'}]});
 b.node('token').value='test-token';await b.node('connect').onclick();await settle();
 assert.equal(typeof b.node('taskEdit').onclick,'function');await b.node('taskEdit').onclick();
 assert.equal(b.node('goal').value,'旧人脸目标');b.node('goal').value='找到桌上的花';b.node('targetKind').value='other';b.node('quantity').value='single';await b.node('createTask').onclick();
 const edit=b.calls.find(c=>c.url.endsWith('/edit'));assert.ok(edit);const body=JSON.parse(edit.options.body);assert.equal(body.description,'找到桌上的花');assert.equal(body.expected_generation,1);assert.equal(body.expected_revision,7);assert.equal(body.execution_mode,'scan_then_align');assert.equal(b.calls.filter(c=>c.url.endsWith('/control')).length,0);
});
test('editing an unchanged queued historical goal still upgrades its schedule',async()=>{
 const goal={description:'找到人脸',target_kind:'face',quantity:'single',match_mode:'category',framing_version:2,execution_mode:'paired_scan_as_you_go'};
 const b=browser(false,[],{}, {state:'queued',goal});
 b.node('token').value='test-token';await b.node('connect').onclick();await settle();
 await b.node('taskEdit').onclick();await b.node('createTask').onclick();
 const edit=b.calls.find(c=>c.url.endsWith('/edit'));assert.ok(edit);assert.equal(JSON.parse(edit.options.body).execution_mode,'scan_then_align');assert.equal(b.calls.filter(c=>c.url.endsWith('/control')).length,0);
});
test('web explicit restart changes a historical paired round but resume preserves its checkpoint',async()=>{
 for(const [action,state] of [['restart','paused'],['resume','paused']]){
  const b=browser(false,[],{calibrated:true,camera_active:true,camera_fresh:true,execution_ready:true},
   {state:action==='restart'?'interrupted':state,goal:{quantity:'all',target_kind:'face',framing_version:2,execution_mode:'paired_scan_as_you_go'}});
  b.node('token').value='test-token';await b.node('connect').onclick();await settle();
  await b.node(action==='restart'?'taskRestart':'taskResume').onclick();
  const body=JSON.parse(b.calls.find(c=>c.url.endsWith('/control')).options.body);
  assert.equal(body.execution_mode,action==='restart'?'scan_then_align':undefined);
 }
});
test('web new scan explains saved-center return and never calls failed photos a confirmed location',async()=>{
 const b=browser(false,[],{}, {state:'failed',goal:{description:'找花',execution_mode:'scan_then_align'},
  targets:[{photo_status:'failed'}],result_summary:{completion_basis:'paired_verified_photo',returned_home:true}});
 b.node('token').value='test-token';await b.node('connect').onclick();await settle();
 assert.match(b.node('taskCompletionBasis').textContent,/六点.*识别/);assert.match(b.node('taskCompletionBasis').textContent,/已回正/);
 assert.match(b.node('taskPhotoStatus').textContent,/未完成/);assert.doesNotMatch(b.node('taskPhotoStatus').textContent,/已确认/);
});
test('web single checkpoint explains early completion and preserves verified-photo requirements',async()=>{
 const b=browser(false,[],{}, {state:'completed',goal:{description:'一个杯子',execution_mode:'scan_then_align',target_count:1},
  paired_scan:{version:3,total:7,cursor:2,checked:2},result_summary:{completion_basis:'paired_verified_photo',returned_home:true}});
 b.node('token').value='test-token';await b.node('connect').onclick();await settle();
 const text=b.node('taskCompletionBasis').textContent;
 assert.match(text,/单目标.*提前/);assert.match(text,/3%/);assert.match(text,/2秒/);assert.match(text,/已回正/);
 assert.doesNotMatch(text,/收齐六张/);
});
test('finished task immediately clears stale finishing phase and permits idle ownership on restart',async()=>{
 const status={calibrated:true,camera_active:true,camera_fresh:true,execution_ready:true,active_task:null,operator:{operator:false,occupied:true},observation:{phase:'fine_align',task_id:'a'.repeat(32),generation:1}};
 const b=browser(false,[],status,{state:'completed',goal:{target_kind:'face',quantity:'single'}});b.node('token').value='test-token';await b.node('connect').onclick();await settle();
 assert.equal(b.node('stage').textContent,'待命');assert.equal(b.node('taskRestart').disabled,false);await b.node('taskRestart').onclick();
 const claim=b.calls.find(c=>c.url.endsWith('/operator'));assert.ok(claim);assert.equal(JSON.parse(claim.options.body).idle_takeover,true);
 const body=JSON.parse(b.calls.find(c=>c.url.endsWith('/control')).options.body);assert.equal(body.execution_mode,'scan_then_align');
});

test('task history is a table with per-row actions, text-safe goal, state and timestamp',async()=>{
 const b=browser(false,[],{}, {state:'completed',goal:{description:'<img onerror=alert(1)>',quantity:'single',target_kind:'face'},updated_at:1794154000});
 b.node('token').value='test-token';await b.node('connect').onclick();await settle();
 const row=b.node('taskHistory').children[0];assert.equal(row.tagName,'tr');
 assert.ok(row.children.some(cell=>cell.textContent==='<img onerror=alert(1)>'));
 const actions=row.children.at(-1).children;assert.ok(actions.some(a=>a.textContent==='编辑'));assert.ok(actions.some(a=>a.textContent==='删除'));assert.ok(actions.some(a=>a.textContent==='重新开始'));
});
test('bluetooth settings are loaded only on explicit refresh and never pair automatically',async()=>{
 const b=browser();b.node('token').value='test-token';await b.node('connect').onclick();await settle();
 assert.equal(b.calls.filter(c=>c.url.includes('/bluetooth')).length,0);
 assert.equal(typeof b.node('bluetoothRefresh').onclick,'function');await b.node('bluetoothRefresh').onclick();
 assert.equal(b.calls.filter(c=>c.url.endsWith('/bluetooth')&&c.options.method==='POST').length,0);
});

test('table reserves selection while loading and cannot act on a second row concurrently',async()=>{
 const {node,calls,context}=browser();node('token').value='test';await node('connect').onclick();await settle();
 const original=context.fetch;let release;context.fetch=async(...args)=>{if(args[0].split('?')[0].endsWith('a'.repeat(32)))await new Promise(r=>release=r);return original(...args)};
 const baseline=calls.filter(c=>c.url.split('?')[0].endsWith('a'.repeat(32))).length;const row=node('taskHistory').children[0],view=row.children[4].children[0];const pending=view.onclick();await settle();
 assert.equal(view.disabled,true);view.onclick();release();await pending;
 assert.equal(calls.filter(c=>c.url.split('?')[0].endsWith('a'.repeat(32))).length,baseline+1);
});

test('web speaker volume uses actual readback and never takes motion control',async()=>{
 const b=browser(false,[],{active_task:{state:'running'}});b.node('token').value='test-token';await b.node('connect').onclick();await settle();
 const calls=[];b.context.fetch=async(url,options)=>{calls.push({url,options});return{ok:true,json:async()=>({available:true,volume:options.method==='POST'?84:40,muted:false,device:'MCP01',output_id:'a'.repeat(64)})}};
 await b.node('volumeRefresh').onclick();assert.equal(b.node('speakerVolume').value,'40');
 b.node('speakerVolume').value='85';b.node('speakerVolume').oninput();assert.equal(calls.length,1);
 await b.node('speakerVolume').onchange();assert.equal(calls.length,2);assert.match(calls[1].url,/\/audio\/volume$/);assert.equal(JSON.parse(calls[1].options.body).volume,85);assert.equal(b.node('speakerVolume').value,'84');
 assert.equal(calls.filter(c=>c.url.includes('/operator')).length,0);
});
test('web volume errors never display a requested value as confirmed or retry mutations',async()=>{
 const b=browser();b.node('token').value='test-token';await b.node('connect').onclick();await settle();
 b.context.fetch=async()=>({ok:true,json:async()=>({available:true,volume:40,output_id:'a'.repeat(64)})});await b.node('volumeRefresh').onclick();
 let count=0;b.context.fetch=async()=>{count++;throw new Error('offline')};b.node('speakerVolume').value='90';await b.node('speakerVolume').onchange();
 assert.equal(count,1);assert.equal(b.node('speakerVolume').value,'40');assert.equal(b.node('speakerVolume').disabled,true);assert.match(b.node('volumeStatus').textContent,/未确认|刷新/);
});
test('startup feedback replaces manual recovery guidance while checking and after success',async()=>{
 for(const phase of ['checking','ready','failed']){
  const b=browser(false,[],{calibrated:phase==='ready',execution_ready:phase==='ready',camera_active:true,camera_fresh:true,default_center:{x:-50,y:0},startup_check:{state:phase,message:phase==='checking'?'正在开机自检，请稍候。':phase==='ready'?'开机自检通过，可直接对话。':'舵机反馈异常，请检查接线。'}});
  b.node('token').value='test-token';await b.node('connect').onclick();await settle();
  assert.match(b.node('startupStatus').textContent,phase==='failed'?/舵机反馈异常/:/开机自检/);
  assert.doesNotMatch(b.node('manualReadiness').textContent,/请先在现场点击|仍须.*确认安全范围/);
  assert.equal(b.calls.filter(c=>c.options.method==='POST').length,0);
 }
});
