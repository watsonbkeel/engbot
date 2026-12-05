// Local memory contains the parent connection credential. The server still checks
// the credential, student and device grant on every request.
function createRemembered({read,write}){
 let revision=0
 function invalidate(){revision++}
 function ensure(){const c=read()||{};if(c.auth_mode==='remembered'&&c.token&&c.student_id&&c.device_id)return Promise.resolve(c);return Promise.reject(new Error('请先输入连接信息'))}
 async function connect(input){
  invalidate();const generation=revision,base=(input.base||'').trim(),student_id=(input.student_id||'').trim(),device_id=(input.device_id||'').trim(),token=(input.credential||'').trim()
  if(!/^https:\/\/[^\s/?#:@]+(?::\d+)?$/.test(base))throw new Error('请填写HTTPS服务地址')
  if(!/^[a-z][a-z0-9_-]{1,31}$/.test(student_id)||!/^[A-Za-z0-9_-]{1,64}$/.test(device_id)||!token)throw new Error('请填写正确的用户编号、设备编号和连接密码')
  const result=await new Promise((resolve,reject)=>wx.request({url:base+'/api/vision/devices?student_id='+encodeURIComponent(student_id),method:'GET',timeout:15000,header:{Authorization:'Bearer '+token},success:r=>{if(r.statusCode===200)resolve(r.data);else{const e=new Error(r.statusCode===401||r.statusCode===403?'连接信息无效或没有设备权限，请检查后重试':'验证失败，请稍后重试');e.status=r.statusCode;reject(e)}},fail:()=>reject(new Error('网络连接失败，请检查网络后重试'))}))
  if(generation!==revision)throw new Error('页面或连接已变化，本次连接已取消')
  if(!result||!Array.isArray(result.devices)||!result.devices.some(d=>d.device_id===device_id))throw new Error('该账号没有此设备的访问权限，请检查设备编号')
  const saved={base,student_id,device_id,token,auth_mode:'remembered'};write(saved);return saved
 }
 return {connect,ensure,invalidate}
}
module.exports={createRemembered}
