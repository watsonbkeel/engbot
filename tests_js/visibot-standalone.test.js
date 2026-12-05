const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm'),path=require('node:path')
const settle=()=>new Promise(setImmediate)
const root=path.join(__dirname,'../visibot-miniprogram'),protocol=require(root+'/utils/protocol')
function app(wxOverrides={}){let result;vm.runInNewContext(fs.readFileSync(root+'/app.js','utf8'),{require:()=>protocol,App:value=>{result=value},wx:wxOverrides,setTimeout,clearTimeout,setInterval,clearInterval,Map,Set,ArrayBuffer,DataView});result.globalData={config:{base:'https://example.invalid',student_id:'s001',device_id:'camera-a',token:'test-only-parent'},state:{connected:true,status:{execution_ready:true,camera_active:true},operator:{},history:[]}};result.publish=patch=>Object.assign(result.globalData.state,patch);result.epoch=1;result.hidden=false;return result}
test('idle device display does not claim the phone owns its control lease',()=>{
 const state={connected:true,synced:true,status:{},operator:{operator:false,occupied:false}};
 assert.equal(protocol.stateData(state).leaseLabel,'空闲 · 尚未持有控制权');
 assert.equal(protocol.stateData({...state,operator:{operator:true}}).leaseLabel,'当前控制端');
 assert.equal(protocol.stateData({...state,synced:false}).leaseLabel,'控制权待同步');
});
test('preview reports image errors independently of server camera status',()=>{
 const a=app(),p=page('framing',a,{createBufferURL:()=> 'test:jpeg',revokeBufferURL(){}});
 a.pendingFrame=new ArrayBuffer(4); a.ackPreview=()=>{};
 p.canvas={createImage(){return {set src(value){this.onerror()}}}};
 p.drawFrame();
 assert.match(p.data.previewHint,/解码失败/);
 assert.equal(p.frameBusy,false);
});
test('preview binds after first render and rejects callbacks from a hidden visit',()=>{
 const a=app(), queries=[];
 const wx={createSelectorQuery(){return {in(){return this},select(){return this},fields(){return this},exec(fn){queries.push(fn)}}},getWindowInfo:()=>({pixelRatio:1}),env:{USER_DATA_PATH:'/test'},getFileSystemManager:()=>({unlink(){}})};
 a.subscribe=()=>()=>{}; a.connect=()=>{};
 const p=page('framing',a,wx);
 const canvas={getContext:()=>({}),requestAnimationFrame:()=>1,cancelAnimationFrame(){}};
 const node=[{node:canvas,width:320,height:200}];
 p.onShow(); queries.splice(0).forEach(fn=>fn([]));
 p.onReady?.(); assert.equal(queries.length,1,'canvas must be queried after first render');
 const stale=queries.shift(); p.onHide(); p.onShow(); stale(node);
 assert.equal(typeof a.frameListener,'object');
 queries.shift()(node); assert.equal(typeof a.frameListener,'function');
});
test('independent mini websocket watches without claiming control',()=>{
 let open;const sent=[];const a=app({connectSocket:()=>({onOpen:fn=>{open=fn},onMessage(){},onError(){},onClose(){},send:m=>sent.push(JSON.parse(m.data))})});a.refresh=async()=>{};a.connect();open();clearInterval(a.heartbeat);assert.equal(sent[0].control,false);
});
test('mini negotiates compact history and never treats a summary as selected detail',()=>{
 let open,receive;const sent=[];const a=app({connectSocket:()=>({onOpen:fn=>{open=fn},onMessage:fn=>{receive=fn},onError(){},onClose(){},send:m=>sent.push(JSON.parse(m.data))})});
 a.tasks=new Map();a.refresh=async()=>{};a.connect();open();clearInterval(a.heartbeat);
 assert.equal(sent[0].compact_tasks,true);
 receive({data:JSON.stringify({type:'task',payload:{task_id:'old',state:'completed',generation:1,goal:{description:'手机'},live_summary:true}})});
 assert.equal(a.globalData.state.task,undefined);
 assert.equal(a.globalData.state.history[0].task_id,'old');
 a.tasks.set('old',{task_id:'old',generation:3,state:'running',updated_at:10});
 receive({data:JSON.stringify({type:'task',payload:{task_id:'old',state:'stopped',generation:2,goal:{description:'旧轮次'},updated_at:20,live_summary:true}})});
 assert.equal(a.tasks.get('old').generation,3,'late summary must not downgrade a newer HTTP snapshot');
});
test('mini acknowledges discarded duplicate frames so preview credit cannot stall',()=>{
 let receive;const sent=[];const a=app({connectSocket:()=>({onOpen(){},onMessage:fn=>{receive=fn},onError(){},onClose(){},send:m=>sent.push(JSON.parse(m.data))})});
 a.tasks=new Map();a.refresh=async()=>{};a.connect();
 const buffer=new ArrayBuffer(15),view=new DataView(buffer);view.setUint16(0,0x5642);view.setUint8(2,1);view.setUint8(3,1);view.setUint32(4,123);view.setUint32(8,7);view.setUint16(12,0xffd8);
 receive({data:buffer});receive({data:buffer});
 assert.equal(sent.filter(m=>m.type==='preview_ack'&&m.sequence===7).length,2);
});
test('independent mini releases after idle camera action but protects every unfinished task',async()=>{
 for(const taskState of ['completed','queued','running','paused','interrupted','awaiting_confirmation','stopping']){
  const calls=[];const a=app({request:o=>{const path=new URL(o.url).pathname;calls.push({path,body:o.data});o.success({statusCode:200,data:path.endsWith('/operator')?o.data.release?{operator:false,occupied:false}:{operator:true,occupied:true}:{camera_active:true}})}});a.globalData.state.status.operator={operator:false,occupied:false};a.globalData.state.operator={operator:false,occupied:false};a.globalData.state.task={task_id:'t',state:taskState};a.refresh=async()=>{};
  await a.act(()=>a.request('/camera','POST',{on:true}));const releases=calls.filter(c=>c.body?.release);assert.equal(releases.length,taskState==='completed'?1:0,taskState);if(releases.length)assert.ok(calls.indexOf(releases[0])>calls.findIndex(c=>c.path.endsWith('/camera')));
 }
});
test('independent mini serializes pending idle release before the next explicit claim',async()=>{
 const a=app(),calls=[];let finish;let first=true;a.globalData.state.operator={operator:true,occupied:true};a.globalData.state.status.operator=a.globalData.state.operator;a.rawRequest=async(url,method,body)=>{calls.push({url,body});if(body?.release&&first){first=false;return new Promise(resolve=>{finish=()=>resolve({operator:false,occupied:false})})}return url.includes('/operator')?(body?.release?{operator:false,occupied:false}:{operator:true,occupied:true}):{camera_active:false}};
 const released=a.releaseIdleControl();await settle();const camera=a.request('/camera','POST',{on:false});await settle();assert.equal(calls.length,1);finish();await Promise.all([released,camera]);assert.deepEqual(calls.map(c=>new URL(c.url).pathname.split('/').at(-1)),['operator','operator','camera','operator']);
});
test('independent mini create/start chain cannot be released by an idle status refresh',async()=>{
 const a=app(),calls=[];let finishClaim;a.globalData.state.status.operator={operator:false,occupied:false};a.globalData.state.operator={operator:false,occupied:false};a.request=async(path,method,body)=>{calls.push({path,body});if(path==='/operator')return new Promise(resolve=>{finishClaim=()=>resolve({operator:true,occupied:true})});return{task_id:'t',state:path==='/tasks'?'queued':'running',goal:body}};
 const pending=a.startGoal({description:'找手机',target_kind:'other'});await settle();a.publish({operator:{operator:true,occupied:true},status:{...a.globalData.state.status,operator:{operator:true,occupied:true},active_task:null,operation_in_progress:false}});await a.releaseIdleControl();assert.equal(calls.filter(c=>c.body?.release).length,0);finishClaim();await pending;assert.equal(calls.filter(c=>c.body?.release).length,0);assert.equal(a.globalData.state.task.state,'running');
});
test('independent mini terminal websocket status releases owner while other unfinished tasks protect it',async()=>{
 for(const queued of [false,true]){
  let receive;const a=app({connectSocket:()=>({onOpen(){},onMessage:fn=>{receive=fn},onError(){},onClose(){}})});a.tasks=new Map();a.refresh=async()=>{};const releases=[];a.request=async(path,method,body)=>{releases.push(body);return{operator:false,occupied:false}};a.connect();a.globalData.state.task={task_id:'t',state:'completed'};a.tasks.set('t',a.globalData.state.task);if(queued)a.tasks.set('q',{task_id:'q',state:'queued'});receive({data:JSON.stringify({type:'status',payload:{active_task:null,operation_in_progress:false,operator:{operator:true,occupied:true}}})});await settle();assert.equal(releases.length,queued?0:1);
 }
});
test('standalone mini decodes the exact twelve-byte JPEG frame header',()=>{const data=new ArrayBuffer(15),v=new DataView(data);v.setUint16(0,0x5642);v.setUint8(2,1);v.setUint8(3,1);v.setUint32(4,123);v.setUint32(8,42);new Uint8Array(data,12).set([255,216,1]);const result=protocol.decodeFrame(data);assert.equal(result.sequence,42);assert.equal(result.timestamp,123);assert.equal(result.jpeg.byteLength,3);assert.equal(protocol.decodeFrame(new ArrayBuffer(4)),null)})
test('standalone task cannot be created after backgrounding during camera preparation',async()=>{const a=app(),calls=[];a.ensurePreview=async()=>{a.hidden=true;a.epoch++};a.request=async(...args)=>{calls.push(args);return{}};await assert.rejects(a.startGoal({description:'find',target_kind:'person'}),/离开/);assert.equal(calls.length,0)})
test('a rejected start retries the saved task and its request id without uploading or creating twice',async()=>{const a=app(),calls=[];a.ensurePreview=async()=>{};let fail=true;a.request=async(path,method,body)=>{calls.push({path,method,body});if(path==='/tasks')return{task_id:'a'.repeat(32),state:'queued',goal:body};if(fail){fail=false;throw new Error('preflight rejected')}return{task_id:'a'.repeat(32),state:'running'}};const goal={description:'find person',target_kind:'person',quantity:'single',match_mode:'category'};await assert.rejects(a.startGoal(goal));await a.startGoal(goal);assert.equal(calls.filter(c=>c.path==='/tasks').length,1);const controls=calls.filter(c=>c.path.endsWith('/control'));assert.equal(controls.length,2);assert.equal(controls[0].body.request_id,controls[1].body.request_id)})
test('late refresh from another connection cannot populate a newly selected device',async()=>{const a=app(),releases=[];a.request=()=>new Promise(resolve=>releases.push(resolve));const refreshing=a.refresh();a.epoch++;releases[0]({old_device:true});releases[1]({tasks:[]});await refreshing;assert.equal(a.globalData.state.status.old_device,undefined);assert.equal(a.globalData.state.task,undefined)})
test('video drawing never passes JPEGs to setData and bounds rendering to one active decode',()=>{const source=fs.readFileSync(root+'/pages/framing/index.js','utf8');let page;const a={pendingFrame:new ArrayBuffer(20)};vm.runInNewContext(source,{require:()=>protocol,Page:value=>{page=value},getApp:()=>a,wx:{createBufferURL:()=> 'blob:test',revokeBufferURL(){}},Date,Math,Number,Promise});const image={};page.canvas={createImage:()=>image};page.context={drawImage(){}};page.visible=true;page.setData=()=>assert.fail('video must not call setData');page.drawFrame();assert.equal(page.frameBusy,true);assert.equal(a.pendingFrame,null);image.onload();assert.equal(page.frameBusy,false)})
test('independent mini has the three requested tabs and user-provided public AppID',()=>{const config=JSON.parse(fs.readFileSync(root+'/app.json'));assert.deepEqual(config.tabBar.list.map(x=>x.text),['取景','照片','设备']);assert.equal(JSON.parse(fs.readFileSync(root+'/project.config.json')).appid,'wx60bd0dd3be4da726')})
test('uint32 frame sequence wraps and source resets clear prior state',()=>{assert.equal(protocol.newer32(0,0xffffffff),true);assert.equal(protocol.newer32(0xffffffff,0),false);assert.equal(protocol.newer32(3,3),false)})
test('disconnected and idle state never paints old online cloud detections',()=>{const state={connected:false,status:{camera_fresh:true,execution_ready:true,observation:{phase:'fine_align',detections:[{box:[.1,.1,.2,.2]}]}},operator:{},task:null,history:[]};const data=protocol.stateData(state);assert.deepEqual(data.boxes,[]);assert.equal(data.cameraState,'unknown');assert.equal(data.safetyState,'unknown');assert.equal(data.stage,'待命')})
test('state bridge bounds history/events and does not send over 100KB',()=>{const state={connected:true,status:{observation:{detections:[]}},operator:{},task:{task_id:'a',state:'running',events:Array(500).fill({kind:'moved',data:{blob:'x'.repeat(1000)}}),photos:[],targets:[]},history:Array(50).fill({events:Array(100).fill('x'.repeat(1000))})};assert.ok(JSON.stringify(protocol.stateData(state)).length<100000)})
function page(name,a,wx={}){let result;vm.runInNewContext(fs.readFileSync(root+'/pages/'+name+'/index.js','utf8'),{require:p=>p.includes('protocol')?protocol:{},Page:x=>result=x,getApp:()=>a,wx,Date,Math,Number,Promise,Set,Map});result.data={...result.data};result.visible=true;result.setData=patch=>Object.assign(result.data,patch);return result}
test('independent mini primary free text phone goal defaults to other objects',async()=>{
 const a=app();let goal;const prompts=[];a.startGoal=async value=>{goal=value};const p=page('framing',a,{showModal:o=>{prompts.push(o.content);o.success({confirm:true})}});p.run=fn=>fn();
 p.personGoal({detail:{value:'找到手机'}});await p.findPerson();assert.equal(goal.target_kind,'other');assert.equal(goal.description,'找到手机');assert.match(prompts[0],/其他物品/);
});
test('independent mini main and object entries send specified N, reject invalid values',async()=>{
 for(const source of ['person','object'])for(const [count,valid] of [['3',true],['64',true],['',false],['0',false],['65',false],['2.5',false]]){
  const a=app();let goal;const p=page('framing',a,{showModal:o=>o.success({confirm:true})});a.startGoal=async g=>{goal=g};p.run=fn=>fn();p.data.personGoal=p.data.objectGoal='找手机';p.quantity({currentTarget:{dataset:{kind:source}},detail:{value:'2'}});p.data[source+'Count']=count;
  await p[source==='person'?'findPerson':'findObject']();assert.equal(!!goal,valid,source+':'+count);if(valid){assert.equal(goal.quantity,'all');assert.equal(goal.target_count,Number(count))}else assert.match(p.data.error,/1.*64|整数/);
 }
});
test('independent mini editing keeps N and clears it for all with no execution',async()=>{
 for(const [selection,expected] of [[2,5],[1,null],[0,1]]){
  const a=app();let goal;const p=page('framing',a,{showModal:o=>o.success({confirm:true})});p.run=fn=>fn();a.editTask=async(_,g)=>{goal=g};p.data.task={task_id:'t',state:'completed',goal:{description:'找手机',target_kind:'other',quantity:'all',target_count:5}};
  p.editTask();assert.equal(p.data.editQuantity,2);assert.equal(p.data.editCount,'5');p.editQuantity({detail:{value:String(selection)}});await p.saveEdit();assert.equal(goal.target_count,expected);assert.equal(goal.quantity,selection===0?'single':'all');
 }
});
test('independent mini reference request carries the selected count before any task execution',async()=>{
 const a=app();let goal;a.request=async()=>({reference_id:'a'.repeat(32),subject:[0,0,1,1],match_mode:'semantic'});a.startGoal=async g=>{goal=g};const p=page('framing',a,{showModal:o=>o.success({confirm:true})});p.run=fn=>fn();p.referenceData='test-only';p.referenceFile='test-file';p.referenceEpoch=1;p.subject=[0,0,1,1];Object.assign(p.data,{referenceOpen:true,subjectConfirmed:true,referenceQuantity:2,referenceCount:'2'});
 await p.startReference();assert.equal(goal.quantity,'all');assert.equal(goal.target_count,2);
});
test('independent mini invalid reference count cannot upload or create',async()=>{
 const a=app();a.request=a.startGoal=async()=>assert.fail('invalid count must not mutate');const p=page('framing',a,{showModal:()=>assert.fail('invalid count is rejected before consent')});p.run=fn=>fn();p.referenceData='test-only';p.subject=[0,0,1,1];Object.assign(p.data,{subjectConfirmed:true,referenceQuantity:2,referenceCount:'65'});await p.startReference();assert.match(p.data.error,/1.*64|整数/);
});
test('independent mini inherited face edit confirms category before any mutation',async()=>{
 const a=app();let edits=0;const prompts=[];a.editTask=async()=>{edits++};const p=page('framing',a,{showModal:o=>{prompts.push(o.content);o.success({confirm:false})}});p.run=fn=>fn();p.data.task={task_id:'t',state:'completed',goal:{description:'找人脸',target_kind:'face',quantity:'all'}};
 p.editTask();p.editDescription({detail:{value:'找到手机'}});await p.saveEdit();assert.equal(edits,0);assert.match(prompts[0],/人脸/);assert.match(prompts[0],/其他物品/);assert.match(prompts[0],/找到手机/);
});
test('reference auto-proposal failure can still start a manually confirmed subject',async()=>{const a=app();let goal;a.request=async()=>({reference_id:'a'.repeat(32),subject:[.1,.1,.5,.5],match_mode:'semantic'});a.startGoal=async g=>{goal=g;return{state:'running'}};const p=page('framing',a,{showModal:x=>x.success({confirm:true})});p.run=fn=>fn();p.referenceData='test-only';p.referenceFile='test-file';p.referenceEpoch=1;p.subject=[.1,.1,.5,.5];Object.assign(p.data,{referenceOpen:true,subjectConfirmed:true,referenceError:'online proposal failed'});await p.startReference();assert.equal(goal.target_kind,'reference');assert.equal(goal.quantity,'all')})
test('closing reference while upload is pending never creates or starts a task',async()=>{const a=app();let release;let starts=0;a.request=()=>new Promise(r=>{release=r});a.startGoal=async()=>{starts++};const p=page('framing',a,{showModal:x=>x.success({confirm:true})});p.run=fn=>fn();p.referenceData='test-only';p.referenceFile='test-file';p.referenceEpoch=1;p.subject=[.1,.1,.5,.5];Object.assign(p.data,{referenceOpen:true,subjectConfirmed:true});const pending=p.startReference();await new Promise(setImmediate);p.closeReference();release({reference_id:'a'.repeat(32),subject:p.subject,match_mode:'semantic'});await assert.rejects(pending,/取消|改变/);assert.equal(starts,0)})
test('photo filters query server history instead of filtering the first page',async()=>{const a=app(),calls=[];a.request=async p=>{calls.push(p);return{photos:[],next_offset:null}};const p=page('photos',a);p.queryEpoch=1;await p.filter({currentTarget:{dataset:{source:'task',task:'b'.repeat(32),generation:4}}});assert.match(calls[0],/task_id=b{32}/);assert.match(calls[0],/generation=4/);assert.match(calls[0],/source=task/)})
test('starting a new execution discards an uncertain old stop id and old stopped banner',async()=>{const a=app();a.stopRequest={request_id:'old-uncertain-stop'};a.globalData.state.stopState='设备确认停止';a.request=async()=>({task_id:'a'.repeat(32),state:'running',generation:4});await a.control('restart',{task_id:'a'.repeat(32)});assert.equal(a.stopRequest,null);assert.equal(a.globalData.state.stopState,'')})
test('model request count belongs to the selected task round, never another history entry',()=>{const state={connected:true,status:{model_requests:8,model_requests_task_id:'current',model_requests_round:3},task:{task_id:'old',round_generation:1,state:'stopped',events:[]}};assert.equal(protocol.stateData(state).modelRequestsText,'未记录');state.task={...state.task,task_id:'current',round_generation:3};assert.equal(protocol.stateData(state).modelRequestsText,'8');state.task.round_generation=4;assert.equal(protocol.stateData(state).modelRequestsText,'未记录')})
test('binding page can stop an existing authorized connection while new login is unavailable',async()=>{const a=app();let stops=0;a.stop=async()=>{stops++;return {ok:true}};const p=page('bind',a);await p.stop();assert.equal(stops,1);a.globalData.config.token='';await p.stop();assert.equal(stops,1);assert.match(p.data.error,/未连接|未绑定/)})

test('safe feedback ids can be copied without copying credentials or raw provider payloads',async()=>{let copied;const a=app({request:x=>x.success({statusCode:409,data:{detail:'安全准备未完成',request_id:'feedback-12345'}}),setClipboardData:x=>{copied=x.data}});await a.act(()=>a.rawRequest('https://example.invalid/status'));assert.equal(a.globalData.state.feedbackId,'feedback-12345');a.copyFeedback();assert.equal(copied,'feedback-12345')})
test('tapping a result photo opens that exact photo in the round gallery viewer',async()=>{const a=app();a.subscribe=()=>()=>{};a.request=async path=>path.includes('groups')?{groups:[],next_offset:null}:{photos:[{photo_id:'first',url:'/1',thumbnail_url:'/1'},{photo_id:'chosen',url:'/2',thumbnail_url:'/2'}],next_offset:null};const framing=page('framing',a,{switchTab(){}});framing.data.task={task_id:'a'.repeat(32),round_generation:5};framing.viewResult({currentTarget:{dataset:{id:'chosen'}}});assert.equal(a.globalData.photoFilter.generation,5);const gallery=page('photos',a);await gallery.onShow();assert.equal(gallery.data.viewerOpen,true);assert.equal(gallery.data.current,1)})
test('mini sends preview consumption ack only when decoding finishes on the same socket',()=>{const a=app(),sent=[],socket={send:x=>sent.push(JSON.parse(x.data))};a.socket=socket;a.pendingFrame=new ArrayBuffer(20);a.pendingFrameSequence=7;a.pendingFrameSocket=socket;const image={};const p=page('framing',a,{createBufferURL:()=> 'blob:test',revokeBufferURL(){}});p.canvas={createImage:()=>image};p.context={drawImage(){}};p.drawFrame();assert.equal(sent.length,0);image.onload();assert.deepEqual(sent,[{type:'preview_ack',sequence:7}]);a.socket={};a.ackPreview(8,socket);assert.equal(sent.length,1)})

test('mini exposes failure reason and fresh observation retry progress on the main task',()=>{
 const state={connected:true,status:{observation:{task_id:'task',generation:3,phase:'recognizing',recognition_attempt:2,recognition_attempt_limit:3}},task:{task_id:'task',generation:3,state:'failed',events:[{sequence:1,kind:'failed',data:{reason:'画面变化'}}]}};
 assert.equal(protocol.stateData(state).failureReason,'画面变化');
 state.task.state='running';assert.equal(protocol.stateData(state).recognitionAttemptText,'2/3');
 state.status.observation.phase='reobserving';assert.match(protocol.stateData(state).stage,/重新观察/);
});
test('mini can explicitly choose face framing and keeps a custom target description',async()=>{
 const a=app();let goal;a.startGoal=async g=>{goal=g};
 const p=page('framing',a,{showModal:x=>x.success({confirm:true})});p.run=fn=>fn();
 p.data.personKindIndex=0;p.data.personGoal='找到戴眼镜的人脸并对准脸部';await p.findPerson();
 assert.equal(goal.target_kind,'face');assert.equal(goal.description,p.data.personGoal);
 p.data.personKindIndex=1;p.data.personGoal='';await p.findPerson();assert.equal(goal.target_kind,'person');
});

test('six point stage and analysis progress remain distinct and ignore stale observations',()=>{
 const state={connected:true,status:{observation:{task_id:'t',generation:2,phase:'six_point_analyzing',scan_index:3,scan_total:6}},task:{task_id:'t',generation:2,state:'running',events:[]}};
 let data=protocol.stateData(state);assert.match(data.stage,/六张.*识别/);assert.equal(data.status.observation.scan_index,3);assert.equal(data.status.observation.scan_total,6);
 state.status.observation={task_id:'old',generation:1,phase:'six_point_sampling',scan_index:6,scan_total:6};
 data=protocol.stateData(state);assert.equal(data.status.observation.scan_index,undefined);assert.equal(data.stage,'执行中');
});
test('single search keeps its checkpoint and actual seven-position progress',()=>{
 const state={connected:true,status:{observation:{task_id:'t',generation:2,phase:'single_analyzing',scan_index:2,scan_total:7}},
  task:{task_id:'t',generation:2,state:'running',events:[],paired_scan:{version:3,total:7,cursor:2,checked:2}}};
 const data=protocol.stateData(state);
 assert.equal(data.task.paired_scan.version,3);assert.equal(data.task.paired_scan.total,7);
 assert.equal(data.status.observation.scan_total,7);assert.match(data.stage,/当前图像识别/);assert.doesNotMatch(data.stage,/六张/);
 const wxml=fs.readFileSync(root+'/pages/framing/index.wxml','utf8');
 const hint=wxml.match(/<view class="hint" wx:if="{{task.goal.execution_mode==='scan_then_align'}}">([^<]*)<\/view>/)[1];
 const render=task=>hint.replace(/{{(.*?)}}/g,(_,expression)=>vm.runInNewContext(expression,{task}));
 assert.match(render(data.task),/提前结束/);assert.doesNotMatch(render(data.task),/收齐|六点/);
 assert.match(render({paired_scan:{version:2}}),/六点/);
});

test('completion lamp status is scoped to the current execution round',()=>{
 const state={task:{state:'completed',events:[{sequence:1,kind:'completion_signal',data:{state:'failed',reason:'灯光故障'}}]}};
 assert.match(protocol.stateData(state).completionSignalText,/灯光故障/);
 state.task.events.push({sequence:2,kind:'restarted'});assert.equal(protocol.stateData(state).completionSignalText,'');
 state.task.state='running';state.task.task_id='t';state.task.generation=2;state.status={observation:{task_id:'t',generation:2,phase:'completion_signal'}};
 assert.match(protocol.stateData(state).stage,/提示灯/);
});

test('mini terminal clears historical phase and next explicit action may acquire idle control',()=>{
 const d=protocol.stateData({connected:true,synced:true,operator:{operator:false,occupied:true},status:{active_task:null,observation:{phase:'fine_align',task_id:'t',generation:1}},task:{task_id:'t',generation:1,state:'completed'}});
 assert.equal(d.stage,'待命');assert.equal(d.status.observation.phase,undefined);assert.equal(d.hasControl,true);
});
test('mini edits without executing and explicitly upgrades legacy single restart',async()=>{
 const a=app(),calls=[];a.request=async(path,method,body)=>{calls.push({path,method,body});return{task_id:'t',state:'queued',generation:2,goal:body}};
 const task={task_id:'t',state:'completed',generation:1,goal:{description:'找人脸',target_kind:'face',quantity:'single'},events:[{sequence:9,kind:'finished'}]};
 await a.editTask(task,{...task.goal,description:'找花',target_kind:'other'});assert.equal(calls[0].path,'/tasks/t/edit');assert.equal(calls[0].body.expected_revision,9);assert.equal(calls.length,1);
 await a.control('restart',task);assert.equal(calls.at(-1).body.execution_mode,'scan_then_align');
});

test('mini bluetooth read never mutates and HFP selection claims control after confirmation',async()=>{
 const calls=[];let p;const a={globalData:{config:{}},subscribe:()=>()=>{},withControlAction:fn=>fn(),ensureControl:async()=>calls.push('claim'),request:async(...args)=>{calls.push(args);return args[1]==='POST'?{ok:true,message:'已选择'}:{adapter:{available:true},devices:[{address:'11:22:33:44:55:66',name:'Headset',connected:true}],route:{output:'system'},message:'ready'}}};
 vm.runInNewContext(fs.readFileSync(root+'/pages/device/index.js','utf8'),{require:()=>protocol,Page:x=>p=x,getApp:()=>a,wx:{showModal:opts=>opts.success({confirm:true})}});
 p.data=JSON.parse(JSON.stringify(p.data));p.setData=patch=>Object.assign(p.data,patch);p.visible=true;
 await p.bluetoothRefresh();assert.equal(calls.length,1);assert.equal(calls[0][0],'/bluetooth');assert.equal(calls[0][1],undefined);
 p.data.bluetoothProfileIndex=1;await p.bluetoothAction({currentTarget:{dataset:{action:'select'}}});assert.equal(calls[1],'claim');assert.equal(calls[2][1],'POST');assert.equal(calls[2][2].profile,'hfp');assert.equal(calls[2][2].microphone,true);assert.equal(p.data.bluetoothBusy,false);
});

test('mini cannot configure a different device after connection changes during control claim',async()=>{
 let p;const calls=[];const a={epoch:1,ensureControl:async()=>{a.epoch++},request:async(...args)=>calls.push(args)};
 vm.runInNewContext(fs.readFileSync(root+'/pages/device/index.js','utf8'),{require:()=>protocol,Page:x=>p=x,getApp:()=>a,wx:{showModal:o=>o.success({confirm:true})}});p.visible=true;p.data=JSON.parse(JSON.stringify(p.data));p.setData=x=>Object.assign(p.data,x);await p.bluetoothAction({currentTarget:{dataset:{action:'system'}}});assert.equal(calls.length,0);
});

test('mini speaker volume can change during a task without acquiring camera control',async()=>{
 const a=app(),calls=[];a.ensureControl=async()=>assert.fail('volume must not claim camera');
 a.request=async(path,method,body)=>{calls.push({path,method,body});return{available:true,volume:method==='POST'?body.volume:40,muted:false,device:'MCP01',output_id:'a'.repeat(64)}};
 const p=page('device',a);p.data.connected=true;p.data.status={active_task:{state:'running'}};
 await p.volumeRefresh();assert.equal(p.data.volumeValue,40);
 p.volumeChanging({detail:{value:85}});assert.equal(calls.length,1,'drag only previews');
 await p.volumeChange({detail:{value:85}});
 assert.equal(calls.length,2);assert.equal(calls[1].path,'/audio/volume');assert.equal(calls[1].body.volume,85);assert.equal(p.data.volumeValue,85);
});
test('mini speaker failure preserves confirmed value and requires refresh; stale read cannot change new device',async()=>{
 const a=app(),p=page('device',a);p.data.connected=true;a.request=async()=>({available:true,volume:40,output_id:'a'.repeat(64)});await p.volumeRefresh();
 let calls=0;a.request=async()=>{calls++;throw new Error('设备未连接')};await p.volumeChange({detail:{value:90}});
 assert.equal(calls,1);assert.equal(p.data.volumeValue,40);assert.equal(p.data.volumeStale,true);assert.match(p.data.volumeMessage,/未确认|刷新/);
 let finish;a.request=()=>new Promise(resolve=>finish=resolve);const pending=p.volumeRefresh();a.epoch++;finish({available:true,volume:95,output_id:'b'.repeat(64)});await pending;assert.equal(p.data.volumeValue,40);
});
test('mini exposes startup feedback without asking to repeat range confirmation',()=>{
 for(const state of ['checking','ready','failed']){
  const message=state==='ready'?'开机自检通过，可直接对话。':state==='failed'?'舵机反馈异常，请检查接线。':'正在开机自检，请稍候。';
  const d=protocol.stateData({connected:true,synced:true,status:{execution_ready:state==='ready',camera_active:true,camera_fresh:true,startup_check:{state,message}},operator:{},history:[]});
  assert.equal(d.startupMessage,message);
  if(state!=='ready')assert.ok(d.readiness.includes(message));
 }
});
