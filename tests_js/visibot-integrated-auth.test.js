const test=require('node:test'),assert=require('node:assert/strict')
const key='visibotVisionConnectionV1'
function setup({expired=false,initial=true,responder}={}){
 const storage={englishClassConnectionV1:{baseUrl:'https://class.example',studentId:'classroom',token:'test-classroom-parent-credential'}}
 if(initial)storage[key]={base:'https://vision.example',student_id:'student',device_id:'camera',token:'vmp_scoped_test_session',expires_at:expired?1:Date.now()/1000+86400}
 const calls=[];global.wx={getStorageSync:k=>storage[k],setStorageSync:(k,v)=>storage[k]=v,removeStorageSync:k=>delete storage[k],login:o=>o.success({code:'test-real-wx-code'}),request:o=>{calls.push(o);if(responder)return responder(o);o.success({statusCode:200,data:o.url.endsWith('/api/mp/session')?{student_id:'student',device_id:'camera',token:'vmp_fresh_test_session',expires_at:Date.now()/1000+86400}:o.url.includes('/devices?')?{devices:[{device_id:'camera'}]}:{ok:true}})}}
 delete require.cache[require.resolve('../miniprogram/utils/english-api')];const api=require('../miniprogram/utils/english-api')
 return {api,storage,calls}
}
test('integrated mini keeps classroom credential separate from scoped visual session',async()=>{
 const s=setup();await s.api.visionStatus('camera');await s.api.status()
 assert.equal(s.calls[0].header.Authorization,'Bearer vmp_scoped_test_session');assert.match(s.calls[0].url,/vision.example.*student_id=student/)
 assert.equal(s.calls[1].header.Authorization,'Bearer test-classroom-parent-credential');assert.match(s.calls[1].url,/class.example.*student_id=classroom/)
})
test('integrated visual session silently refreshes without touching classroom settings',async()=>{
 const s=setup({expired:true});await s.api.visionDevices()
 assert.ok(s.calls[0].url.endsWith('/api/mp/session'));assert.deepEqual(s.calls[0].data,{code:'test-real-wx-code'})
 assert.equal(s.storage[key].token,'vmp_fresh_test_session');assert.equal(s.storage.englishClassConnectionV1.studentId,'classroom')
})
test('integrated first visual bind auto derives student and stores no connection password',async()=>{
 const s=setup({initial:false});await s.api.visionBind({base:'https://vision.example',device_id:'camera',parent_credential:'test-first-connection-password'})
 assert.equal(s.storage[key].student_id,'student');assert.doesNotMatch(JSON.stringify(s.storage),/test-first-connection-password/)
 assert.equal(s.calls[0].data.student_id,undefined)
})
test('integrated expired mutation is never automatically replayed after authentication refresh',async()=>{
 let writes=0;const s=setup({responder:o=>{
  if(o.url.endsWith('/api/mp/session'))o.success({statusCode:200,data:{student_id:'student',device_id:'camera',token:'vmp_fresh_test_session',expires_at:Date.now()/1000+86400}})
  else{writes++;o.success({statusCode:401,data:{detail:'expired'}})}
 }})
 await assert.rejects(s.api.visionCommand('camera',{request_id:'test-command-once',steps:[]}));assert.equal(writes,1);assert.equal(s.storage[key].token,'vmp_fresh_test_session')
})
test('explicit visual unbind cannot silently rebind using retained classroom password',async()=>{
 const s=setup({responder:o=>o.success({statusCode:200,data:o.url.endsWith('/api/mp/session')?{binding_required:true,login_ticket:'test-new-ticket'}:{ok:true}})})
 await s.api.visionUnbind();assert.equal(s.storage[key],undefined)
 await assert.rejects(s.api.visionLogin(),e=>e.code==='BindingRequired')
 const login=s.calls.find(o=>o.url.endsWith('/api/mp/session'));assert.deepEqual(login.data,{code:'test-real-wx-code'})
 assert.equal(s.storage.englishClassConnectionV1.token,'test-classroom-parent-credential')
})
test('concurrent integrated 401 reads share renewal and both receive current results',async()=>{
 const pending=[];const s=setup({responder:o=>{
  if(o.url.endsWith('/api/mp/session'))o.success({statusCode:200,data:{student_id:'student',device_id:'camera',token:'vmp_fresh_test_session',expires_at:Date.now()/1000+86400}})
  else if(o.header.Authorization.includes('scoped_'))pending.push(o)
  else o.success({statusCode:200,data:{ok:true}})
 }})
 const reads=[s.api.visionStatus('camera'),s.api.visionTasks('camera')];await new Promise(setImmediate)
 pending.forEach(o=>o.success({statusCode:401,data:{detail:'expired'}}))
 await Promise.all(reads);assert.equal(s.calls.filter(o=>o.url.endsWith('/api/mp/session')).length,1)
})
