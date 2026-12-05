const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm'),path=require('node:path')
const settle=()=>new Promise(setImmediate)
const bound=()=>({base:'https://example.invalid',student_id:'student',device_id:'camera',token:'vmp_test_only_session',expires_at:Date.now()/1000+86400})
for(const project of ['visibot-miniprogram','miniprogram']){
 function setup(connection={},respond){
  let exported;const calls=[],saved=[];let current={base:'https://example.invalid',...connection},logins=0
  const wx={login:o=>{logins++;o.success({code:'test-wx-code'})},request:o=>{calls.push(o);if(respond)respond(o);else o.success({statusCode:200,data:{binding_required:false,...bound()}})}}
  const module={exports:{}};vm.runInNewContext(fs.readFileSync(path.join(__dirname,'../',project,'utils/vision-auth.js'),'utf8'),{module,exports:module.exports,wx,Date,Promise,Error,Number,Object,String,RegExp})
  const auth=module.exports.createAuth({read:()=>current,write:c=>{current=c;saved.push(c)}})
  return {auth,wx,calls,saved,get current(){return current},get logins(){return logins}}
 }
 test(project+' binds exchanged WeChat identity with one credential and saves only scoped session',async()=>{
  const s=setup();await s.auth.bind({base:'https://example.invalid',device_id:'camera',parent_credential:'test-connection-password'})
  assert.equal(s.logins,1);assert.equal(s.calls.length,1)
  assert.deepEqual(JSON.parse(JSON.stringify(s.calls[0].data)),{code:'test-wx-code',device_id:'camera',parent_credential:'test-connection-password'})
  assert.equal(s.current.student_id,'student');assert.ok(s.current.token.startsWith('vmp_'))
  assert.doesNotMatch(JSON.stringify(s.saved),/test-connection-password|session_key|openid/)
 })
 test(project+' silently renews expired session using code only and coalesces concurrent callers',async()=>{
  let finish;const s=setup({...bound(),expires_at:1},o=>{finish=()=>o.success({statusCode:200,data:{binding_required:false,...bound()}})})
  const pending=[s.auth.ensure(),s.auth.ensure(),s.auth.ensure()];await settle();assert.equal(s.calls.length,1)
  assert.deepEqual(JSON.parse(JSON.stringify(s.calls[0].data)),{code:'test-wx-code'});finish();await Promise.all(pending)
  assert.equal(s.saved.length,1)
 })
 test(project+' reuses unexpired scoped session and force refreshes on server revocation response',async()=>{
  const s=setup(bound());await s.auth.ensure();assert.equal(s.logins,0)
  await s.auth.ensure({force:true});assert.equal(s.logins,1)
 })
 test(project+' migrates stored original parent credential through wx and immediately drops password',async()=>{
  const s=setup({base:'https://example.invalid',device_id:'camera',student_id:'student',token:'test-old-parent-password'})
  await s.auth.ensure();assert.equal(s.calls[0].data.parent_credential,'test-old-parent-password')
  assert.ok(s.current.token.startsWith('vmp_'));assert.doesNotMatch(JSON.stringify(s.saved),/test-old-parent-password/)
 })
 test(project+' invalidation fences a late login so hidden or switched app cannot resurrect credentials',async()=>{
  let finish;const s=setup({},o=>{finish=()=>o.success({statusCode:200,data:{binding_required:false,...bound()}})})
  const pending=s.auth.ensure();await settle();s.auth.invalidate();finish()
  await assert.rejects(pending,/变化|取消|离开/);assert.equal(s.saved.length,0)
 })
 test(project+' revoked or legacy binding asks for one credential without saving a fake token',async()=>{
  const s=setup({...bound(),expires_at:1},o=>o.success({statusCode:200,data:{binding_required:true,login_ticket:'test-ticket',expires_in:300}}))
  await assert.rejects(s.auth.ensure(),e=>e.code==='BindingRequired'&&e.loginTicket==='test-ticket')
  assert.equal(s.saved.length,0)
 })
 test(project+' missing real WeChat login never falls back to a saved parent password',async()=>{
  const s=setup({device_id:'camera',token:'test-old-parent-password'});delete s.wx.login
  await assert.rejects(s.auth.ensure(),/微信/);assert.equal(s.calls.length,0)
 })
 test(project+' malformed session and provider network failure cannot overwrite a good binding',async()=>{
  for(const result of [{binding_required:false,token:'parent-secret',student_id:'student',device_id:'camera'},null]){
   const s=setup(bound(),o=>result?o.success({statusCode:200,data:result}):o.fail())
   await assert.rejects(s.auth.ensure({force:true}));assert.equal(s.saved.length,0)
  }
 })
 test(project+' silent refresh cannot apply another devices binding to an in-flight action',async()=>{
  const s=setup(bound(),o=>o.success({statusCode:200,data:{binding_required:false,...bound(),device_id:'other-camera'}}))
  await assert.rejects(s.auth.ensure({force:true}),/设备.*变化/);assert.equal(s.saved.length,0)
 })
 test(project+' ticket exchange remains available without exposing parent password',async()=>{
  const s=setup();await s.auth.exchange({base:'https://example.invalid',login_ticket:'test-ticket',device_id:'camera',binding_code:'test-once-code'})
  assert.equal(s.logins,0);assert.equal(s.calls[0].data.login_ticket,'test-ticket');assert.equal(s.current.device_id,'camera')
 })
}
