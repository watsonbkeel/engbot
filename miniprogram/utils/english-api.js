const { validateConnection } = require('./english-view')
const STORAGE_KEY = 'englishClassConnectionV1'
// 仓库只带空模板；本人的 english-env.local.js 可以没有（全新副本、测试环境），此时显示“未配置”。
let initial = Object.assign({}, require('./english-env.example'))
try { initial = Object.assign(initial, require('./english-env.local')) } catch (e) { /* 未放置本地连接文件 */ }
function connection() { return Object.assign({}, initial, wx.getStorageSync(STORAGE_KEY) || {}) }
function isConfigured(c) { return Boolean(c && c.baseUrl && c.studentId && c.token) }
function saveConnection(c) { validateConnection(c); wx.setStorageSync(STORAGE_KEY, Object.assign({}, c)) }
function connectionIdentity() { const c = connection(); return JSON.stringify([c.baseUrl, c.studentId, c.token]) }
function responseError(status, detail, requestId, code) {
  let message = typeof detail === 'string' ? detail : ''
  if (Array.isArray(detail)) {
    message = detail.map(entry => {
      const e = entry && typeof entry === 'object' ? entry : {}
      const field = Array.isArray(e.loc) ? e.loc.filter(x => x !== 'body' && x !== 'query').join('.') : ''
      return `${field ? field + '：' : ''}${typeof e.msg === 'string' ? e.msg : '字段格式不正确'}`
    }).join('；')
  }
  if (!message) message = status === 401 ? '课堂凭证已失效，请到设置重新连接' : `服务器返回 ${status}，请检查配置`
  const id=typeof requestId==='string'&&/^[A-Za-z0-9_-]{8,64}$/.test(requestId)?requestId:''
  const error = new Error(message+(id?'（反馈编号：'+id+'）':'')); error.statusCode = status
  error.requestId=id;error.code=typeof code==='string'?code:'';return error
}
function call(method, path, data, params = {}, timeout = 15000, candidate, includeHeaders = false) {
  return new Promise((resolve, reject) => {
    let c
    try { c = validateConnection(candidate || connection()) } catch (e) { reject(e); return }
    const query = Object.assign({ student_id: c.studentId }, params)
    const qs = Object.keys(query).map(k => `${encodeURIComponent(k)}=${encodeURIComponent(query[k])}`).join('&')
    wx.request({
      url: c.baseUrl.replace(/\/$/, '') + path + '?' + qs, method, data, timeout,
      header: { 'Content-Type': 'application/json', Authorization: 'Bearer ' + c.token },
      success(res) {
        if (res.statusCode >= 200 && res.statusCode < 300) { resolve(includeHeaders?{data:res.data,headers:res.header||{}}:res.data); return }
        reject(responseError(res.statusCode, res.data && res.data.detail,res.data&&res.data.request_id,res.data&&res.data.error_code))
      },
      fail() { reject(responseError(0, '没有连接到公共服务。请检查地址、HTTPS合法域名和网络。')) }
    })
  })
}
// 磨耳朵音频下载用：带凭证的完整 URL（InnerAudioContext 的 src 不能带请求头，
// 所以先 downloadFile 到本地临时文件再播）。
function audioDownloadUrl(path) {
  if (!/^\/api\/listening\/[A-Za-z0-9_-]+\/audio$/.test(path)) throw new Error('音频地址格式不正确，请刷新素材')
  const c = validateConnection(connection())
  return { url: c.baseUrl.replace(/\/$/, '') + path + '?student_id=' + encodeURIComponent(c.studentId), token: c.token }
}
module.exports = {
  connection, saveConnection, isConfigured, connectionIdentity,
  testConnection: candidate => call('GET', '/api/config', undefined, {}, 15000, Object.assign({}, candidate)),
  config: () => call('GET', '/api/config'),
  saveConfig: cfg => call('PUT', '/api/config', cfg),
  words: cfg => call('GET', '/api/words', undefined, { grade: cfg.grade, semester: cfg.semester, unit: cfg.unit }),
  progress: () => call('GET', '/api/progress'),
  status: () => call('GET', '/api/status', undefined, {}, 10000),
  llm: () => call('GET', '/api/llm'),
  // 保存自带模型要先测试调用一次（服务器最多等 20 秒），这里给 30 秒。
  saveLlm: body => call('PUT', '/api/llm', body, {}, 30000),
  clearLlm: () => call('DELETE', '/api/llm'),
  // 场景（P1）：模板/示例只读；AI 生成单次 LLM 调用，放宽到 30 秒。
  sceneTemplates: () => call('GET', '/api/scene/templates'),
  sceneUsage: () => call('GET', '/api/scene/usage'),
  sceneGenerate: (description, grade, includeHeaders=false) => call('POST', '/api/scene/generate', { description, grade }, {}, 30000, undefined, includeHeaders),
  // 磨耳朵：200 空列表表示无素材；HTTP / 网络错误由页面独立提示。
  listening: grade => call('GET', '/api/listening', undefined, { grade }),
  audioDownloadUrl
}

// Visual WeChat sessions are separate from classroom credentials and can
// never replace the latter in /api/config, progress, LLM or internal calls.
const VISION_STORAGE_KEY='visibotVisionConnectionV1'
let legacyVisionDevice=''
function visionConnection(){
  const saved=wx.getStorageSync(VISION_STORAGE_KEY)
  return saved&&typeof saved.base==='string'?Object.assign({},saved):null
}
const visionAuth=require('./vision-auth').createAuth({
  read:()=>visionConnection()||{base:connection().baseUrl||'https://english.bkeel.com',device_id:legacyVisionDevice,token:wx.getStorageSync('visibotVisionAutoBindDisabled')?'':connection().token||''},
  write:c=>wx.setStorageSync(VISION_STORAGE_KEY,c)
})
const visionIdentity=()=>{const c=visionConnection();return c?JSON.stringify([c.base,c.student_id,c.device_id,c.token]):connectionIdentity()}
async function visionSession(device){
  if(device)legacyVisionDevice=device
  const c=await visionAuth.ensure()
  if(device&&c.device_id!==device)throw new Error('请先绑定该视觉设备，未跨设备授权')
  return c
}
async function visionCall(method,path,data,params={},timeout=15000){
  const match=path.match(/^\/api\/vision\/devices\/([^/?]+)/),device=match?decodeURIComponent(match[1]):undefined
  const c=await visionSession(device),candidate={baseUrl:c.base,studentId:c.student_id,token:c.token}
  const identity=visionIdentity(),owner=JSON.stringify([c.base,c.student_id,c.device_id])
  try{
    const result=await call(method,path,data,params,timeout,candidate)
    if(identity!==visionIdentity())throw new Error('视觉连接已变化，请刷新状态')
    return result
  }catch(e){
    const now=visionConnection()
    if(e.statusCode!==401||!now||JSON.stringify([now.base,now.student_id,now.device_id])!==owner)throw e
    const fresh=await visionAuth.ensure({force:true})
    if(method==='GET'&&c.base===fresh.base&&c.student_id===fresh.student_id&&c.device_id===fresh.device_id)
      return call(method,path,data,params,timeout,{baseUrl:fresh.base,studentId:fresh.student_id,token:fresh.token})
    throw new Error('微信登录已恢复，请先核对状态后重新操作；未自动重复动作')
  }
}
const visionPath = device => '/api/vision/devices/' + encodeURIComponent(device)
Object.assign(module.exports, {
  visionConnection,visionIdentity,
  visionBind:async config=>{const c=await visionAuth.bind(config);wx.removeStorageSync('visibotVisionAutoBindDisabled');return c},
  visionLogin:()=>visionAuth.ensure({force:true}),
  visionInvalidate:()=>visionAuth.invalidate(),
  visionUnbind:async()=>{const c=await visionAuth.ensure();await call('DELETE','/api/mp/session',undefined,{},15000,{baseUrl:c.base,studentId:c.student_id,token:c.token});visionAuth.invalidate();wx.setStorageSync('visibotVisionAutoBindDisabled',true);wx.removeStorageSync(VISION_STORAGE_KEY)},
  visionDevices: async()=>{
    if(!visionConnection()&&!legacyVisionDevice&&isConfigured(connection())){
      const list=await call('GET','/api/vision/devices')
      if(!list||!Array.isArray(list.devices))throw new Error('视觉设备列表格式无效')
      if(!list.devices.length)return list
      legacyVisionDevice=list.devices[0].device_id
    }
    return visionCall('GET','/api/vision/devices')
  },
  visionStatus: (device,timeout) => visionCall('GET', visionPath(device) + '/status',undefined,{},timeout),
  visionTasks: device => visionCall('GET', visionPath(device) + '/tasks'),
  visionStop: (device, body) => visionCall('POST', visionPath(device) + '/stop', body),
  visionTask: (device, id) => visionCall('GET', visionPath(device) + '/tasks/' + encodeURIComponent(id)),
  visionCreate: (device, body) => visionCall('POST', visionPath(device) + '/tasks', body, {}, 30000),
  visionEdit: (device,id,body) => visionCall('POST',visionPath(device)+'/tasks/'+encodeURIComponent(id)+'/edit',body,{},30000),
  visionOperator: (device,body,timeout=30000) => visionCall('POST',visionPath(device)+'/operator',body,{},timeout),
  visionControl: (device, id, body) => visionCall('POST', visionPath(device) + '/tasks/' + encodeURIComponent(id) + '/control', body, {}, 30000),
  visionObservation: device => visionCall('GET',visionPath(device)+'/observation'),
  visionLease: (device,id,body,timeout) => visionCall('POST',visionPath(device)+'/tasks/'+encodeURIComponent(id)+'/lease',body,{},timeout),
  visionConfirm: (device,id,body) => visionCall('POST',visionPath(device)+'/tasks/'+encodeURIComponent(id)+'/confirm',body),
  visionCamera: (device,on) => visionCall('POST',visionPath(device)+'/camera',{on},{},30000),
  visionCalibrate: (device,body) => visionCall('POST',visionPath(device)+'/calibration',body),
  visionCommand: (device,body) => visionCall('POST',visionPath(device)+'/commands',body,{},30000),
  visionReferences: device => visionCall('GET',visionPath(device)+'/references'),
  visionUpload: (device,body) => visionCall('POST',visionPath(device)+'/references',body,{},30000),
  visionDeleteReference: (device,id) => visionCall('DELETE',visionPath(device)+'/references/'+encodeURIComponent(id)),
  visionDeleteArtifacts: (device,id) => visionCall('DELETE',visionPath(device)+'/tasks/'+encodeURIComponent(id)+'/artifacts'),
  visionImage: async(device,path) => {
    if(!/^\/(preview\.jpg|assets\/(task|observation)_[a-f0-9]{32}\.jpg|photos\/[A-Za-z0-9_.-]+\.jpg|references\/[a-f0-9]{32}\/image)$/.test(path))return Promise.reject(new Error('图像地址无效'))
    const session=await visionSession(device),c={baseUrl:session.base,studentId:session.student_id,token:session.token},identity=visionIdentity()
    return new Promise((resolve,reject)=>wx.downloadFile({url:c.baseUrl.replace(/\/$/,'')+visionPath(device)+path+'?student_id='+encodeURIComponent(c.studentId),header:{Authorization:'Bearer '+c.token},timeout:15000,
      success:r=>r.statusCode===200&&identity===visionIdentity()?resolve(r.tempFilePath):reject(new Error('图像加载失败、已删除或连接已变化')),fail:()=>reject(new Error('图像下载失败'))}))
  }
})
