const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm'),path=require('node:path')
const root=path.join(__dirname,'../visibot-miniprogram'),protocol=require(root+'/utils/protocol')
const settle=()=>new Promise(setImmediate)
function app({token='vmp_old_test_session',expires_at=1,responder}={}){
 const calls=[],saved=[],sockets=[];let instance,logins=0
 const wx={getStorageSync:()=>({base:'https://example.invalid',student_id:'student',device_id:'camera',token,expires_at}),setStorageSync:(key,c)=>saved.push({key,...c}),
  login:o=>{logins++;o.success({code:'test-wx-login-code'})},
  request:o=>{calls.push(o);if(responder)return responder(o)
   if(o.url.endsWith('/api/mp/session'))o.success({statusCode:200,data:{binding_required:false,student_id:'student',device_id:'camera',token:'vmp_fresh_test_session',expires_at:Date.now()/1000+86400}})
   else o.success({statusCode:200,data:o.url.includes('/tasks')?{tasks:[]}:{operator:{operator:false},active_task:null}})
  },connectSocket:()=>{const socket={onOpen(){},onMessage(){},onError(){},onClose(){},close(){}};sockets.push(socket);return socket}}
 const authModule={exports:{}};vm.runInNewContext(fs.readFileSync(root+'/utils/vision-auth.js','utf8'),{module:authModule,wx,Date,Promise,Error,Number,Object,String,RegExp})
 const rememberedModule={exports:{}};vm.runInNewContext(fs.readFileSync(root+'/utils/remember-connection.js','utf8'),{module:rememberedModule,wx,Date,Promise,Error,Number,Object,String,RegExp,encodeURIComponent})
 vm.runInNewContext(fs.readFileSync(root+'/app.js','utf8'),{require:p=>p.includes('vision-auth')?authModule.exports:p.includes('remember-connection')?rememberedModule.exports:protocol,App:value=>instance=value,wx,setTimeout,clearTimeout,setInterval,clearInterval,Map,Set,ArrayBuffer,DataView,Date,Promise,Error,Number,Object,String,RegExp})
 instance.onLaunch();return {a:instance,wx,calls,saved,sockets,get logins(){return logins}}
}
test('opening bound mini silently renews before read/socket connection without issuing control',async()=>{
 const s=app();try{await s.a.onShow();await settle();assert.equal(s.logins,1);assert.ok(s.sockets.length)
  assert.ok(s.calls[0].url.endsWith('/api/mp/session'));assert.equal(s.saved.at(-1).token,'vmp_fresh_test_session')
  assert.equal(s.calls.filter(o=>o.method==='POST'&&!o.url.endsWith('/api/mp/session')).length,0)
 }finally{s.a.onHide()}
})
test('foreground renewal does not expose old saved parent password after successful migration',async()=>{
 const s=app({token:'test-original-parent-password'});try{await s.a.onShow();await settle()
  assert.equal(s.calls[0].data.parent_credential,'test-original-parent-password')
  assert.doesNotMatch(JSON.stringify(s.saved),/test-original-parent-password/)
 }finally{s.a.onHide()}
})
test('late login after app hides cannot restore state or connect a socket',async()=>{
 let finish;const s=app({responder:o=>{finish=()=>o.success({statusCode:200,data:{student_id:'student',device_id:'camera',token:'vmp_fresh_test_session',expires_at:Date.now()/1000+86400}})}})
 const pending=s.a.onShow();await settle();s.a.onHide();finish();await pending
 assert.equal(s.saved.length,0);assert.equal(s.sockets.length,0)
})
test('401 mutation renews authentication but never replays the action',async()=>{
 let actions=0;const s=app({expires_at:Date.now()/1000+86400,responder:o=>{
  if(o.url.endsWith('/api/mp/session'))o.success({statusCode:200,data:{student_id:'student',device_id:'camera',token:'vmp_fresh_test_session',expires_at:Date.now()/1000+86400}})
  else if(o.url.includes('/commands')){actions++;o.success({statusCode:401,data:{detail:'expired'}})}
  else o.success({statusCode:200,data:o.url.includes('/tasks')?{tasks:[]}:{operator:{operator:false},active_task:null}})
 }})
 try{await assert.rejects(s.a.rawRequest('https://example.invalid/api/vision/devices/camera/commands?student_id=student','POST',{request_id:'test-action-once'}))
  assert.equal(actions,1);assert.equal(s.logins,1);assert.equal(s.a.globalData.config.token,'vmp_fresh_test_session')
 }finally{s.a.onHide()}
})
test('401 read retries once after silent refresh while concurrent reads share login',async()=>{
 let reads=0;const s=app({expires_at:Date.now()/1000+86400,responder:o=>{
  if(o.url.endsWith('/api/mp/session'))o.success({statusCode:200,data:{student_id:'student',device_id:'camera',token:'vmp_fresh_test_session',expires_at:Date.now()/1000+86400}})
  else if(o.url.endsWith('/probe')){reads++;o.success({statusCode:o.header.Authorization.includes('old_')?401:200,data:{ok:true}})}
  else o.success({statusCode:200,data:o.url.includes('/tasks')?{tasks:[]}:{operator:{operator:false},active_task:null}})
 }})
 try{await Promise.all([s.a.rawRequest('https://example.invalid/probe'),s.a.rawRequest('https://example.invalid/probe')]);assert.equal(reads,4);assert.equal(s.logins,1)}finally{s.a.onHide()}
})
test('remembered connection opens without WeChat login or automatic device actions',async()=>{
 const s=app();s.a.globalData.config={base:'https://example.invalid',student_id:'student',device_id:'camera',token:'test-parent-secret',auth_mode:'remembered'}
 try{await s.a.onShow();await settle();assert.equal(s.logins,0);assert.ok(s.sockets.length);assert.equal(s.calls.filter(o=>o.method==='POST').length,0)}finally{s.a.onHide()}
})
test('revoked remembered credential reports failure without replaying or WeChat login',async()=>{
 let actions=0;const s=app({responder:o=>{actions++;o.success({statusCode:401,data:{detail:'expired'}})}});s.a.globalData.config={base:'https://example.invalid',student_id:'student',device_id:'camera',token:'test-parent-secret',auth_mode:'remembered'}
 try{await assert.rejects(s.a.rawRequest('https://example.invalid/commands','POST',{}),/密码已失效/);assert.equal(actions,1);assert.equal(s.logins,0)}finally{s.a.onHide()}
})
