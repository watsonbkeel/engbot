// WeChat proves identity; the server alone validates the device grant.
// Connection passwords exist only in the first bind request, never storage.
function createAuth({read,write}) {
 let revision=0,flight=null
 const invalidated=()=>new Error('连接或页面已变化，登录已取消')
 function baseURL(value){
  if(typeof value!=='string'||!/^https:\/\/[^\s/?#:@]+(?::\d+)?$/.test(value))throw new Error('请填写HTTPS服务地址')
  return value
 }
 function invalidate(){revision++;flight=null}
 function request(base,body){return new Promise((resolve,reject)=>wx.request({
  url:base+'/api/mp/session',method:'POST',data:body,timeout:15000,
  header:{'Content-Type':'application/json'},
  success:r=>{
   if(r.statusCode===200){resolve(r.data);return}
   const data=r.data||{},e=new Error(typeof data.detail==='string'?data.detail:'微信登录暂不可用，请稍后重试')
   e.status=r.statusCode;e.feedbackId=/^[A-Za-z0-9_-]{8,80}$/.test(data.request_id||'')?data.request_id:'';reject(e)
  },fail:()=>reject(new Error('微信登录网络请求未确认，请稍后重试'))
 }))}
 async function perform(config,body,needsLogin){
  const generation=revision,base=baseURL(config.base),previous=read()||{}
  if(needsLogin){
   if(typeof wx.login!=='function')throw new Error('微信登录不可用，请在微信小程序中打开')
   const value=await new Promise((resolve,reject)=>wx.login({success:resolve,fail:()=>reject(new Error('微信登录未成功，请重试'))}))
   if(generation!==revision)throw invalidated()
   if(!value||typeof value.code!=='string'||!value.code)throw new Error('微信登录未成功，请重试')
   body={code:value.code,...body}
  }
  const value=await request(base,body)
  if(generation!==revision)throw invalidated()
  if(value&&value.binding_required){
   const e=new Error('请首次验证连接密码或一次性绑定码，之后自动登录')
   e.code='BindingRequired';e.loginTicket=value.login_ticket||'';throw e
  }
  if(!value||typeof value.token!=='string'||!/^vmp_[A-Za-z0-9_-]{8,}$/.test(value.token)||
     !/^[a-z][a-z0-9_-]{1,31}$/.test(value.student_id||'')||
     !/^[A-Za-z0-9_-]{1,64}$/.test(value.device_id||'')||
     !Number.isFinite(value.expires_at)||value.expires_at<=Date.now()/1000||
     (body.device_id&&body.device_id!==value.device_id))throw new Error('微信登录会话无效，请重新登录')
  const saved={base,student_id:value.student_id,device_id:value.device_id,token:value.token,expires_at:value.expires_at}
  if(!body.device_id&&previous.token&&(previous.base!==saved.base||previous.student_id!==saved.student_id||previous.device_id!==saved.device_id))
   throw new Error('微信绑定设备已变化，请重新确认设备连接')
  write(saved)
  return saved
 }
 function ensure({force=false}={}){
  const current=read()||{}
  if(!force&&typeof current.token==='string'&&current.token.startsWith('vmp_')&&
     current.student_id&&current.device_id&&Number(current.expires_at)>Date.now()/1000+60)return Promise.resolve(current)
  if(flight)return flight
  const body={}
  // One-time migration of an existing parent connection is a real binding,
  // never a fallback authorization route when wx.login fails.
  if(current.token&&!current.token.startsWith('vmp_')){
   body.parent_credential=current.token;body.device_id=current.device_id
  }
  const pending=perform(current,body,true)
  flight=pending
  pending.then(()=>{if(flight===pending)flight=null},()=>{if(flight===pending)flight=null})
  return pending
 }
 function bind(config){
  invalidate()
  if(!config.device_id||!config.parent_credential)return Promise.reject(new Error('请填写设备编号和连接密码'))
  return perform(config,{device_id:config.device_id.trim(),parent_credential:config.parent_credential.trim()},true)
 }
 function exchange(config){
  invalidate()
  return perform(config,{login_ticket:config.login_ticket,device_id:config.device_id,binding_code:config.binding_code},false)
 }
 return {ensure,bind,exchange,invalidate}
}
module.exports={createAuth}
