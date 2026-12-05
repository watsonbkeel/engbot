const {quantityConflict}=require('../../utils/vision-quantity')
const api = require('../../utils/english-api')
const life = require('../../utils/page-state')
const poller = require('../../utils/status-poller')
const navigation = require('../../utils/english-navigation')
const KINDS = [{value:'red_balloon',label:'红气球'}, {value:'bottle',label:'瓶类'}, {value:'face',label:'人脸区域'}, {value:'reference',label:'参考图外观匹配'},{value:'person',label:'人体（不识别身份）'},{value:'other',label:'其他物品（按描述）'}]
const STATES = {queued:'待执行', running:'执行中', paused:'已暂停', awaiting_confirmation:'等待候选确认',stopping:'正在停止', stopped:'已停止', interrupted:'已中断，须重新确认', completed:'已完成', failed:'失败／部分失败'}
const CALIBRATION={x:'当前位置X',y:'当前位置Y',x_min:'安全X下限',x_max:'安全X上限',y_min:'安全Y下限',y_max:'安全Y上限',fov_x:'实测水平视场度数',fov_y:'实测垂直视场度数',x_sign:'水平响应方向1/-1',y_sign:'垂直响应方向1/-1',min_step:'实测最小有效步长',max_step:'每步上限1～10度',backlash:'实测回差度数',overlap:'重叠比例0.3～0.8'}
const PHASES={photo_recheck_not_detected:'未识别到目标，原地复核',photo_recheck_service:'识别服务暂不可用，原地复核',photo_recheck_quality:'照片质量不合格，原地复核',photo_recheck_association:'目标关联未确认，原地复核',photo_recheck_ambiguous:'多个候选未确认，原地复核',single_sampling:'就近采样寻找一个目标',single_analyzing:'等待当前图像识别',single_targets:'确认单目标',stream_sampling:'六点拍摄并上传',stream_analyzing:'等待六张识别',stream_targets:'汇总目标',stream_supplement:'补充关联视角',stream_aligning:'正在对准目标',stream_verifying:'已到估算位置，正在复核',stream_signal:'提示灯亮2秒后关闭',finished:'本轮处理结束',paired_sampling:'双图分组采样',paired_analyzing:'本组两路识别',paired_supplement:'补充关联视角',paired_aligning:'正在对准目标',paired_verifying:'已到估算位置，正在复核',paired_signal:'提示灯亮2秒后关闭',returning_origin:'正在返回本轮原位',returning_home:'正在回正摄像头',estimated_move:'按六点照片估算角度调整',position_photo:'定位已完成，正在保存附加照片',completion_signal:'目标已确认，提示灯亮2秒后关闭',six_point_sampling:'六点快速采样',six_point_analyzing:'六张采样线上识别',estimated_align:'估算快速定位',searching:'搜索目标',coarse_align:'粗定位',fine_align:'精定位',stabilizing:'稳定确认'}
const EVENTS = {returning_home:'正在回正摄像头',returned_home:'摄像头已回正',snapshot_estimate:'照片角度估算',estimated_position_reached:'估算位置指令已完成',position_confirmed:'实景人脸定位确认',photo_saved:'附加照片已保存（未复核）',photo_capture_failed:'定位完成，附加照片未保存',completion_signal:'完成提示灯',created:'已保存目标', pause:'暂停', resume:'继续等待', stop:'请求停止', takeover:'手动接管', interrupted:'服务中断', stopped:'已停止', started:'开始执行',motion_phase:'定位阶段',restarted:'重新开始，上一轮结果已存档',delete:'任务已移除，照片保留'}
const requestId = () => 'wx-' + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2,14)
function display(task) {
  const roundStart=Math.max(0,...(task.events||[]).filter(e=>['restarted','edited'].includes(e.kind)).map(e=>e.sequence));
  const signal=[...(task.events||[])].reverse().find(e=>['completion_signal','paired_signal_settled'].includes(e.kind)&&e.sequence>roundStart);
  const completionSignalText=signal?(['failed','off_unknown'].includes(signal.data.state)?(signal.data.reason||'提示灯未确认，请现场检查'):signal.data.state==='cancelled'?'提示灯已中断，关闭已确认；照片保留':'完成提示灯指令已发送：开灯2秒后关闭'):'';
  return Object.assign({}, task, {completionSignalText,quantityLabel:task.goal.quantity==='single'?'一个':task.goal.target_count!=null?String(task.goal.target_count)+'个':'全部',stateLabel: STATES[task.state] || '未知状态',
    events: (task.events || []).map(e => Object.assign({}, e, {label: EVENTS[e.kind] || e.kind}))})
}
Page({
  data: {devices:[], deviceId:'', deviceIndex:0, emptyDevices:false, connected:false, error:'', notice:'',authBase:'https://english.bkeel.com',authDevice:'',connectionPassword:'',authBusy:false,
    referenceModes:['物品外观（线上大模型）'],referenceModeIndex:0,description:'', kinds:KINDS, kindIndex:5, quantities:['一个', '全部', '指定数量'], quantityIndex:1,targetCount:'2',
    creating:false, uploading:false, controlling:false, stoppingAll:false, task:null, history:[], status:null,
    preview:'',observation:null,boxes:[],references:[],referenceId:'',referenceIndex:0,referencePreview:'',subject:'0,0,1,1',subjectConfirmed:false,
    calibrationFields:Object.entries(CALIBRATION).map(([key,label])=>({key,label,value:''})),measured:false,manualAngle:'1',boundedConfirmed:false,
    boundedFields:[{key:'left',label:'向左范围',value:'60'},{key:'right',label:'向右范围',value:'60'},{key:'up',label:'向上范围',value:'30'},{key:'down',label:'向下范围',value:'10'},{key:'xsign',label:'水平响应方向1/-1',value:'1'},{key:'ysign',label:'垂直响应方向1/-1',value:'-1'}]},
  onShow() {
    this.stopLeaseLoop()
    life.show(this); this.setData(navigation.pageData())
    const identity = api.visionIdentity()
    if (this._identity !== identity) {
      this._identity = identity; this._releaseFailed=false;this._pending = null; this._controls = {}
      this._referenceFile=null;this._uploadedReference=null;this._boundsForDevice=null
      this.clearImages();this.setData({devices:[], deviceId:'', task:null, history:[], status:null, connected:false, description:'', kindIndex:5, error:'', notice:'',references:[],referenceId:'',referencePreview:'',preview:'',boundedConfirmed:false,measured:false})
    }
    return poller.start(this)
  },
  onHide() { life.hide(this);this.stopLeaseLoop();api.visionInvalidate();poller.stop(this);clearTimeout(this._observationTimer);this._observationRunning=false;this.clearImages(); this.setData({connectionPassword:'',authBusy:false,creating:false, controlling:false, stoppingAll:false, connected:false,preview:'',boundedConfirmed:false,measured:false}) },
  onUnload() { life.hide(this);this.stopLeaseLoop();api.visionInvalidate();poller.stop(this);clearTimeout(this._observationTimer);this._observationRunning=false;this.clearImages();this.setData({connectionPassword:''}) },
  onAuthField(e){const field=e.currentTarget.dataset.field;if(['authBase','authDevice','connectionPassword'].includes(field))this.setData({[field]:e.detail.value})},
  async onBindVision(){if(this.data.authBusy)return;const active=life.begin(this,'vision-bind');this.setData({authBusy:true,error:''});try{await api.visionBind({base:this.data.authBase.trim(),device_id:this.data.authDevice.trim(),parent_credential:this.data.connectionPassword.trim()});if(active())await this.refreshStatus()}catch(e){if(active())this.setData({error:e.message})}finally{this.setData({connectionPassword:'',authBusy:false})}},
  async onUnbindVision(){const accepted=await new Promise(resolve=>wx.showModal({title:'解除微信视觉绑定',content:'撤销本微信身份的视觉会话，不删除照片。请先确认本端正在控制的任务已停止。',success:r=>resolve(r.confirm),fail:()=>resolve(false)}));if(!accepted)return;try{await api.visionUnbind();this.clearImages();this.setData({connected:false,devices:[],deviceId:'',task:null,status:null,history:[],notice:'已解除微信视觉绑定；再次使用需验证连接密码'})}catch(e){this.setData({error:e.message})}},
  async refreshStatus() {
    const active = life.begin(this, 'vision-read')
    try {
      const list = await api.visionDevices()
      if (!active()) return false
      if (!list || !Array.isArray(list.devices)) throw new Error('视觉设备列表格式无效')
      const devices = list.devices
      if (!devices.length) { this.setData({devices:[], deviceId:'', emptyDevices:true, error:'', connected:false, task:null, history:[], status:null}); return true }
      const index = Math.max(0, devices.findIndex(d => d.device_id === this.data.deviceId))
      const deviceId = devices[index].device_id
      this.setData({devices, deviceId, deviceIndex:index, emptyDevices:false})
      this.startLeaseLoop()
      const [status, history] = await Promise.all([api.visionStatus(deviceId), api.visionTasks(deviceId)])
      if (!active() || this.data.deviceId !== deviceId) return false
      if (!history || !Array.isArray(history.tasks) || !status || typeof status.unified_control !== 'boolean') throw new Error('视觉设备返回数据无效')
      this.restoreBoundedRange(status)
      this.setData({status, connected:true, history:history.tasks.map(display), error:'', notice:status.execution_ready?'位置与范围已就绪，可直接下达任务。':(status.not_ready_reason||'未完成现场标定，自动执行尚未启用。')})
      if(status.camera_active)this.startObservationLoop()
      const selected = history.tasks.find(t => t.task_id === (this.data.task && this.data.task.task_id)) || history.tasks[0]
      if (selected) {
        const task = await api.visionTask(deviceId, selected.task_id)
        if (active() && this.data.deviceId === deviceId) this.setTask(task)
      } else this.setData({task:null})
      await this.releaseIdleControl()
      return true
    } catch (e) { if (active()) this.setData({error:e.message || '视觉状态读取失败', emptyDevices:false, ...(e.status===401||e.status===403?{connected:false}:{})}); return false }
  },
  setTask(task) {
    const old = this.data.task
    const sequence = value => ((value.events||[]).slice(-1)[0]||{}).sequence || 0
    if (!task || !task.task_id || (old && old.task_id === task.task_id && (old.generation > task.generation || (old.generation === task.generation && sequence(old) > sequence(task))))) return
    const roundStart=Math.max(0,...(task.events||[]).filter(e=>['restarted','edited'].includes(e.kind)).map(e=>e.sequence));const missed=(task.events||[]).find(e=>e.sequence>roundStart&&['search_failed','finished'].includes(e.kind)&&e.data?.failure_type==='not_found');const key=task.task_id+':'+roundStart;if(missed&&['running','failed'].includes(task.state)&&this._missedKey!==key){this._missedKey=key;wx.showModal({title:'未找到目标',content:'无法找到设定对象，任务结束',showCancel:false})}
    this.setData({task:display(task)})
    this.loadTargetImages(task)
  },
  onDescription(e) { this.setData({description:e.detail.value}) },
  onKind(e) { const index=Number(e.detail.value); if (KINDS[index]) {if(index!==3){this._referenceFile=null;this._uploadedReference=null}this.setData({kindIndex:index})} },
  onTargetCount(e){this.setData({targetCount:e.detail.value})},
  onQuantity(e) { const index=Number(e.detail.value); if ([0,1,2].includes(index)) this.setData({quantityIndex:index}) },
  onDevice(e) {
    const index=Number(e.detail.value), device=this.data.devices[index]
    if (!device || this.data.creating || this.data.controlling) return
    this.stopLeaseLoop()
    life.begin(this, 'vision-read'); this._pending=null; this._controls={}
    clearTimeout(this._observationTimer);this._observationRunning=false;this.clearImages();this._referenceFile=null;this._uploadedReference=null
    this.setData({deviceId:device.device_id, deviceIndex:index, kindIndex:5, task:null, history:[], status:null, connected:false,preview:'',references:[],referenceId:'',referencePreview:'',boundedConfirmed:false,measured:false})
    return this.refreshStatus()
  },
  controlTaskPending(){const tasks=new Map((this.data.history||[]).map(t=>[t.task_id,t]));if(this.data.task)tasks.set(this.data.task.task_id,this.data.task);return [this.data.status?.active_task,...tasks.values()].some(t=>t&&['queued','running','paused','stopping','interrupted','awaiting_confirmation'].includes(t.state))},
  async withControlAction(fn){this._controlActionDepth=(this._controlActionDepth||0)+1;try{return await fn()}finally{this._controlActionDepth--;await this.releaseIdleControl()}},
  async releaseIdleControl(){const s=this.data.status;if(this._releasePending||this._releaseFailed||this._controlActionDepth||this.data.creating||this.data.uploading||this.data.controlling||this.data.stoppingAll||s?.operator?.operator!==true||s.operation_in_progress||this.controlTaskPending())return;const device=this.data.deviceId,active=life.guard(this);const pending=api.visionOperator(device,{release:true});this._releasePending=pending;try{const operator=await pending;if(active()&&device===this.data.deviceId)this.setData({status:{...this.data.status,operator}})}catch(e){if(active()&&device===this.data.deviceId&&e.status!==409){this._releaseFailed=true;this.setData({notice:'控制权释放尚未确认，请刷新状态后再操作'})}}finally{if(this._releasePending===pending)this._releasePending=null}},
  async ensureTaskControl(){if(this._releasePending)await this._releasePending.catch(()=>{});this._releaseFailed=false;const status=this.data.status;if(!status?.operator||status.operator.operator)return;const result=await api.visionOperator(this.data.deviceId,{idle_takeover:true});if(!result.operator)throw new Error('设备正被其他操作占用，未接管');this.setData({status:{...this.data.status,operator:result}})},
  onEdit(){const task=this.data.task;if(!task||!['queued','stopped','completed','failed','interrupted'].includes(task.state))return;this._editing={task_id:task.task_id,expected_generation:task.generation,expected_revision:Math.max(0,...(task.events||[]).map(e=>e.sequence))};this._pending=null;this.setData({editing:true,description:task.goal.description,kindIndex:Math.max(0,KINDS.findIndex(k=>k.value===task.goal.target_kind)),quantityIndex:task.goal.quantity==='single'?0:task.goal.target_count!=null?2:1,targetCount:String(task.goal.target_count??2),referenceId:task.goal.reference_id||'',notice:'正在编辑，保存修改不会执行'})},
  onCancelEdit(){this._editing=null;this._pending=null;this.setData({editing:false})},
  async onCreate() {
    if (this.data.creating || this.data.uploading || !this.data.connected) return
    const description=this.data.description.trim(), device=this.data.deviceId
    if (!description) { this.setData({error:'请填写目标描述'}); return }
    const raw=String(this.data.targetCount||'').trim(),specified=this.data.quantityIndex===2
    if(specified&&(!/^\d+$/.test(raw)||Number(raw)<1||Number(raw)>64)){this.setData({error:'指定数量须为1～64的整数'});return}
    const quantity={quantity:this.data.quantityIndex===0?'single':'all',target_count:this.data.quantityIndex===0?1:specified?Number(raw):null}
    const conflict=quantityConflict(description,quantity);if(conflict){this.setData({error:conflict});return}
    const prepared=life.guard(this);
    this.setData({creating:true,error:''});
    const kind=KINDS[this.data.kindIndex].value,label={face:'人脸',person:'人体'}[kind]
    if(label){const confirmed=await new Promise(resolve=>wx.showModal({title:'确认目标类别',content:'当前类别：'+label+'。目标：'+description+'。将按'+label+'查找；找手机等物品请取消并改选“其他物品”。确认使用此类别？',success:r=>resolve(r.confirm),fail:()=>resolve(false)}));if(!confirmed){if(prepared())this.setData({creating:false,notice:'尚未保存；找物品请改选“其他物品”。'});return}if(!prepared()||device!==this.data.deviceId)return}
    try{if(this._referenceFile)await this.uploadSelectedReference()}catch(e){if(prepared())this.setData({creating:false,error:'保存未完成：'+e.message});return}
    if(!prepared()||device!==this.data.deviceId)return
    const goal={description, target_kind:KINDS[this.data.kindIndex].value, ...quantity, match_mode:'category',framing_version:2,execution_mode:'scan_then_align'}
    if(goal.target_kind==='reference'){const ref=this.data.references.find(r=>r.reference_id===this.data.referenceId);if(!ref){this.setData({creating:false,error:'请先上传或选择参考图'});return}Object.assign(goal,{match_mode:ref.match_mode||'appearance',reference_id:ref.reference_id,subject:ref.subject})}
    const fingerprint=JSON.stringify([device,goal,this._editing])
    if (!this._pending || this._pending.fingerprint !== fingerprint) this._pending={fingerprint, body:Object.assign({request_id:requestId()},goal,this._editing||{})}
    const pending=this._pending, active=life.begin(this,'vision-create')
    this.setData({creating:true,error:''})
    try {
      await this.ensureTaskControl();const task=this._editing?await api.visionEdit(device,this._editing.task_id,(({task_id,...body})=>body)(pending.body)):await api.visionCreate(device,pending.body)
      if (!active() || device!==this.data.deviceId) return
      this._pending=null;this._editing=null;this.setData({editing:false}); this.setTask(task)
      this.setData({notice:this.data.status&&this.data.status.execution_ready?'目标已保存，请点击开始。':'目标已保存；未完成现场标定，自动执行尚未启用。'})
    } catch(e) { if(active())this.setData({error:(e.message||'请求失败')+'；结果未确认，请刷新查看。重试保留原请求编号。'}) }
    finally { if(active()){this.setData({creating:false});await this.releaseIdleControl()} }
  },
  async onControl(e) {
    if (this.data.controlling || !this.data.task) return
    const action=e.currentTarget.dataset.action
    if (!['start','restart','delete','pause','resume','stop','takeover'].includes(action)) return
    if(action==='pause'&&this.data.task.state!=='running')return
    if(action==='resume'&&this.data.task.state!=='paused')return
    if((action==='start'||action==='restart'||action==='resume')&&(!this.data.connected||!this.data.status||!this.data.status.execution_ready||!this.data.status.camera_fresh||(this.data.status.calibration&&this.data.status.calibration.mode==='bounded'&&this.data.task.goal.quantity==='all'&&action==='resume'&&!['paired_scan_as_you_go','scan_then_align'].includes(this.data.task.goal.execution_mode))))return
    if(action==='restart'&&!['stopped','completed','failed','interrupted'].includes(this.data.task.state))return
    if(action==='delete'&&['running','stopping','awaiting_confirmation'].includes(this.data.task.state))return
    if(['restart','delete'].includes(action)){const confirmed=await new Promise(resolve=>wx.showModal({title:action==='restart'?'重新开始任务':'删除任务',content:action==='restart'?'从头重新搜索并执行，旧结果保留到历史；设备将运动并可能拍照。':'从列表移除任务，记录和照片保留。',success:r=>resolve(r.confirm),fail:()=>resolve(false)}));if(!confirmed)return}
    if(action==='start'&&this.data.task.state!=='queued')return
    const task=this.data.task, device=this.data.deviceId, active=life.begin(this,'vision-control')
    if(['pause','stop','takeover'].includes(action))this.stopLeaseLoop()
    this._controls=this._controls||{}
    const key=task.task_id+':'+action
    const body=this._controls[key]||(this._controls[key]={request_id:requestId(),action,...(['start','restart'].includes(action)?{execution_mode:'scan_then_align'}:{})})
    this.setData({controlling:true,error:''})
    try {
      if(!['stop','takeover'].includes(action))await this.ensureTaskControl();const result=await api.visionControl(device,task.task_id,body)
      if(!active()||device!==this.data.deviceId)return
      delete this._controls[key]; this.setTask(result);if(action==='delete')await this.refreshStatus()
      if(['start','restart','resume'].includes(action))this.startLeaseLoop()
      this.setData({notice:result.state==='stopping'?'正在停止，等待当前硬件调用结束。':'任务状态已更新。'})
    } catch(e) { if(active())this.setData({error:(e.message||'控制失败')+'；结果未确认，请刷新状态。'}) }
    finally { if(active()){this.setData({controlling:false});await this.releaseIdleControl()} }
  },
  async onStopAll() {
    if(this.data.stoppingAll||!this.data.deviceId)return
    this.stopLeaseLoop()
    const device=this.data.deviceId,active=life.begin(this,'vision-stop')
    this._stopRequest=this._stopRequest||{request_id:requestId()}
    this.setData({stoppingAll:true,error:''})
    try {
      const result=await api.visionStop(device,this._stopRequest)
      if(!active()||device!==this.data.deviceId)return
      this._stopRequest=null
      this.setData({notice:result.stopping?'正在停止，等待当前硬件调用结束。':'待执行动作已停止。'})
      await this.refreshStatus()
    } catch(e) { if(active())this.setData({error:e.message+'；停止结果未确认，请刷新查看。'}) }
    finally { if(active()){this.setData({stoppingAll:false});await this.releaseIdleControl()} }
  },
  async onHistory(e) {
    if(this.data.creating||this.data.controlling)return
    const id=e.currentTarget.dataset.id, device=this.data.deviceId, active=life.begin(this,'vision-read')
    try { const task=await api.visionTask(device,id); if(active()&&device===this.data.deviceId)this.setTask(task) }
    catch(e) { if(active())this.setData({error:e.message}) }
  },
  rememberImage(path){this._images=this._images||new Set();this._images.add(path);return path},
  removeImage(path){if(!path||!this._images||!this._images.has(path))return;this._images.delete(path);try{wx.getFileSystemManager().unlink({filePath:path,fail(){}})}catch(_){}},
  clearImages(){if(this._images)Array.from(this._images).forEach(p=>this.removeImage(p));this._targetImages={}},
  async loadTargetImages(task){
    const active=life.guard(this),device=this.data.deviceId
    this._targetImages=this._targetImages||{};this._targetPending=this._targetPending||new Set()
    for(const target of task.targets||[]){
      const name=target.photo||target.thumbnail;if(!name)continue
      let path=this._targetImages[name]
      if(!path&&!this._targetPending.has(name)){
        this._targetPending.add(name)
        try{path=await api.visionImage(device,'/assets/'+name);this.rememberImage(path);if(active()&&device===this.data.deviceId)this._targetImages[name]=path;else{this.removeImage(path);return}}
        catch(_){continue}finally{this._targetPending.delete(name)}
      }
      if(path&&active()&&device===this.data.deviceId&&this.data.task&&this.data.task.task_id===task.task_id){const index=(this.data.task.targets||[]).findIndex(t=>t.target_id===target.target_id&&(t.photo||t.thumbnail)===name);if(index>=0)this.setData({['task.targets['+index+'].imagePath']:path})}
    }
  },
  stopLeaseLoop(){
    this._leaseEpoch=(this._leaseEpoch||0)+1
    clearTimeout(this._leaseTimer);this._leaseTimer=null;this._leaseRunning=false
  },
  startLeaseLoop(){
    if(this._leaseRunning||!this.data.deviceId||!life.visible(this))return
    this._leaseRunning=true
    const epoch=this._leaseEpoch||0,device=this.data.deviceId,visible=life.guard(this),identity=api.visionIdentity()
    const active=()=>visible()&&api.visionIdentity()===identity&&device===this.data.deviceId&&(this._leaseEpoch||0)===epoch
    const poll=async()=>{
      if(!active())return
      try{
        // Renewal must not wait for history, observation, or image downloads.
        const snapshot=await api.visionStatus(device,8000)
        if(!active())return
        const task=snapshot.active_task
        if(snapshot.operator?.operator===true&&task?.state==='running'&&Number.isInteger(task.generation)){
          const owner=await api.visionOperator(device,{renew:true},8000)
          if(!active())return
          if(owner.operator===true)await api.visionLease(device,task.task_id,{expected_generation:task.generation},8000)
        }
      }catch(e){
        if(active()&&[401,403].includes(e.status)){this.stopLeaseLoop();this.setData({connected:false,error:'连接授权已失效，请重新连接'})}
      }finally{
        if(active()){this._leaseTimer=setTimeout(poll,5000);this._leaseTimer?.unref?.()}
        else if((this._leaseEpoch||0)===epoch)this._leaseRunning=false
      }
    }
    poll()
  },
  startObservationLoop(){
    if(this._observationRunning)return
    this._observationRunning=true
    const active=life.guard(this),device=this.data.deviceId
    const poll=async()=>{
      if(!active()||device!==this.data.deviceId){this._observationRunning=false;return}
      try{
        const result=await api.visionObservation(device)
        if(!active()||device!==this.data.deviceId)return
        const o=result.observation||{},boxes=(o.detections||[]).map(d=>({style:`left:${d.box[0]*100}%;top:${d.box[1]*100}%;width:${d.box[2]*100}%;height:${d.box[3]*100}%`}));
        this.setData({observation:Object.assign({},o,{phaseLabel:this.data.task?.state==='running'&&o.task_id===this.data.task.task_id&&o.generation===this.data.task.generation?PHASES[o.phase]||'执行中':'待命 / 连续预览',errorLabel:this.data.task&&this.data.task.state==='running'&&o.target_id&&Number.isFinite(o.error_x)&&Number.isFinite(o.error_y)?(o.error_x*100).toFixed(1)+'%, '+(o.error_y*100).toFixed(1)+'%':'尚未锁定目标，待测量',time:o.captured_at?new Date(o.captured_at*1000).toLocaleTimeString():'未知',stable:o.stable_seconds||0}),boxes,status:Object.assign({},this.data.status,result)})
        if(result.camera_fresh){const path=await api.visionImage(device,'/preview.jpg');if(!active()||device!==this.data.deviceId){this.rememberImage(path);this.removeImage(path);return}const old=this.data.preview;this.setData({preview:this.rememberImage(path)});this.removeImage(old)}
        else this.setData({preview:'',error:result.camera_error||'画面已断流或相机未开启'})
      }catch(e){if(active())this.setData({error:e.message,preview:''})}
      finally{if(active()&&device===this.data.deviceId){this._observationTimer=setTimeout(poll,1000);if(this._observationTimer&&this._observationTimer.unref)this._observationTimer.unref()}else this._observationRunning=false}
    };poll()
  },
  async onCamera(e){const active=life.begin(this,'vision-camera'),device=this.data.deviceId;try{await this.withControlAction(async()=>{await this.ensureTaskControl();const result=await api.visionCamera(device,e.currentTarget.dataset.on===true||e.currentTarget.dataset.on==='true');if(active()){this.setData({status:Object.assign({},this.data.status,result),error:''});if(result.camera_active)this.startObservationLoop()}})}catch(e){if(active())this.setData({error:e.message})}},
  onCalibrationField(e){const fields=this.data.calibrationFields.map(f=>f.key===e.currentTarget.dataset.key?Object.assign({},f,{value:e.detail.value}):f);this.setData({calibrationFields:fields})},
  restoreBoundedRange(status){
    const c=status&&status.calibration,h=status&&status.default_center;
    if(!c||c.mode!=='bounded'||!h||this._boundsForDevice===this.data.deviceId)return;
    const values={left:h.x-c.x_min,right:c.x_max-h.x,up:c.y_max-h.y,down:h.y-c.y_min,xsign:c.x_sign,ysign:c.y_sign};
    this.setData({boundedFields:this.data.boundedFields.map(f=>Object.assign({},f,{value:String(values[f.key])}))});this._boundsForDevice=this.data.deviceId;
  },
  onBoundedField(e){this.setData({boundedFields:this.data.boundedFields.map(f=>f.key===e.currentTarget.dataset.key?Object.assign({},f,{value:e.detail.value}):f)})},
  onBoundedConfirmed(e){this.setData({boundedConfirmed:e.detail.value.length>0})},
  async onBoundedSetup(){
    if(!this.data.boundedConfirmed){this.setData({error:'请先在现场确认方向和整个安全范围'});return}
    const s=this.data.status;if(!s||!s.calibrated||!s.default_center){this.setData({error:'请先在现场回中确认当前位置'});return}
    const v={};for(const f of this.data.boundedFields){v[f.key]=Number(f.value);if(f.value===''||!Number.isInteger(v[f.key])){this.setData({error:'范围和方向须填写整数'});return}}
    if(['left','right','up','down'].some(k=>v[k]<0)||![1,-1].includes(v.xsign)||![1,-1].includes(v.ysign)){this.setData({error:'范围不能为负，方向须为1或-1'});return}
    const h=s.default_center,body={mode:'bounded',x:s.x,y:s.y,x_min:h.x-v.left,x_max:h.x+v.right,y_min:h.y-v.down,y_max:h.y+v.up,x_sign:v.xsign,y_sign:v.ysign,min_step:1,max_step:10,measured:false,range_confirmed:true,directions_confirmed:true};
    const active=life.begin(this,'vision-calibration');try{await this.withControlAction(async()=>{await this.ensureTaskControl();const result=await api.visionCalibrate(this.data.deviceId,body);if(active())this.setData({status:Object.assign({},this.data.status,result),error:'',boundedConfirmed:false,notice:'限定范围已确认，设备没有运动；可开始单个目标任务。'})})}catch(e){if(active())this.setData({error:e.message})}
  },
  onMeasured(e){this.setData({measured:e.detail.value.length>0})},
  async onCalibrate(){if(!this.data.measured){this.setData({error:'请在设备前测量并确认'});return}const body={measured:true};for(const f of this.data.calibrationFields){if(f.value===''){this.setData({error:'请填写'+f.label});return}body[f.key]=Number(f.value)}const active=life.begin(this,'vision-calibration');try{await this.withControlAction(async()=>{await this.ensureTaskControl();const result=await api.visionCalibrate(this.data.deviceId,body);if(active())this.setData({status:Object.assign({},this.data.status,result),error:'',measured:false,notice:'标定确认已保存，设备没有运动。'})})}catch(e){if(active())this.setData({error:e.message})}},
  onReferenceMode(e){this._uploadedReference=null;this.setData({referenceModeIndex:Number(e.detail.value)})},
  onSubject(e){this.setData({subject:e.detail.value,subjectConfirmed:false})},
  onSubjectConfirmed(e){this.setData({subjectConfirmed:e.detail.value.length>0})},
  async onChooseReference(){if(this.data.creating||this.data.uploading)return;const active=life.begin(this,'vision-reference');wx.chooseMedia({count:1,mediaType:['image'],success:r=>{const file=r.tempFiles[0];if(!active())return;if(file.size>4000000){this.setData({error:'参考图超过4MB'});return}this._referenceFile=file.tempFilePath;this._uploadedReference=null;this.setData({kindIndex:3,referencePreview:file.tempFilePath,subjectConfirmed:false,error:'',notice:'图片已选择，尚未上传；确认单一主体后保存任务可一并上传。'})},fail:()=>{}})},
  async uploadSelectedReference(){
    if(!this.data.subjectConfirmed||!this._referenceFile)throw new Error('请选择图片并明确选定单一主体');
    const device=this.data.deviceId,file=this._referenceFile,active=life.guard(this),raw=this.data.subject.split(','),subject=raw.map(Number);
    if(raw.length!==4||raw.some(v=>!v.trim())||subject.some(v=>!Number.isFinite(v))||subject[0]<0||subject[1]<0||subject[2]<=0||subject[3]<=0||subject[0]+subject[2]>1||subject[1]+subject[3]>1)throw new Error('主体范围无效，请填写0～1的x,y,宽,高');
    const match_mode='semantic';
    const key=JSON.stringify([device,file,subject,match_mode]);let ref=this._uploadedReference&&this._uploadedReference.key===key?this._uploadedReference.record:null;
    if(!ref){const data=await new Promise((resolve,reject)=>wx.getFileSystemManager().readFile({filePath:file,encoding:'base64',success:r=>resolve(r.data),fail:()=>reject(new Error('图片读取失败'))}));
      if(!active()||device!==this.data.deviceId||file!==this._referenceFile)throw new Error('图片或设备已切换，请重新保存');
      ref=await api.visionUpload(device,{data,subject,match_mode});
      if(!active()||device!==this.data.deviceId||file!==this._referenceFile)throw new Error('图片或设备已切换，请重新保存');
      this._uploadedReference={key,record:ref};
    }
    this.setData({references:[Object.assign({},ref,{label:ref.reference_id.slice(0,8)+' · '+ref.width+'×'+ref.height}),...this.data.references.filter(r=>r.reference_id!==ref.reference_id)],referenceIndex:0,referenceId:ref.reference_id,kindIndex:3,error:'',notice:'主体已上传；物品只匹配外观，不确认人物身份。'});return ref;
  },
  async onUploadReference(){if(this.data.uploading||this.data.creating)return;const active=life.guard(this);this.setData({uploading:true});try{await this.uploadSelectedReference()}catch(e){if(active())this.setData({error:'上传未完成：'+e.message})}finally{if(active())this.setData({uploading:false})}},
  async onLoadReferences(){const active=life.begin(this,'vision-reference-list'),device=this.data.deviceId;try{const result=await api.visionReferences(device);if(active()&&device===this.data.deviceId)this.setData({references:(result.references||[]).map(r=>Object.assign({},r,{label:r.reference_id.slice(0,8)+' · '+r.width+'×'+r.height}))})}catch(e){if(active())this.setData({error:e.message})}},
  async onReference(e){if(this.data.creating||this.data.uploading)return;this._referenceFile=null;this._uploadedReference=null;const index=Number(e.detail.value),reference=this.data.references[index];if(!reference)return;this.setData({referenceIndex:index,referenceId:reference.reference_id});const active=life.begin(this,'vision-reference-image');try{const path=await api.visionImage(this.data.deviceId,'/references/'+reference.reference_id+'/image');this.rememberImage(path);if(active())this.setData({referencePreview:path});else this.removeImage(path)}catch(e){if(active())this.setData({error:e.message})}},
  async onDeleteReference(){if(!this.data.referenceId)return;const active=life.begin(this,'vision-delete-reference');try{await api.visionDeleteReference(this.data.deviceId,this.data.referenceId);if(active()){this.setData({referenceId:'',referencePreview:''});await this.onLoadReferences()}}catch(e){if(active())this.setData({error:e.message})}},
  async onConfirm(e){if(!this.data.task)return;const active=life.begin(this,'vision-confirm'),id=this.data.task.task_id;try{const result=await api.visionConfirm(this.data.deviceId,id,{request_id:requestId(),target_id:e.currentTarget.dataset.id,accept:e.currentTarget.dataset.accept===true||e.currentTarget.dataset.accept==='true'});if(active())this.setTask(result)}catch(e){if(active())this.setData({error:e.message})}},
  async onTargetImage(e){const active=life.begin(this,'vision-target-image');try{const path=await api.visionImage(this.data.deviceId,'/assets/'+e.currentTarget.dataset.name);this.rememberImage(path);if(active())wx.previewImage({urls:[path],current:path});else this.removeImage(path)}catch(e){if(active())this.setData({error:e.message})}},
  async onDeleteArtifacts(){if(!this.data.task)return;const active=life.begin(this,'vision-delete-artifacts');try{await api.visionDeleteArtifacts(this.data.deviceId,this.data.task.task_id);if(active()){this.clearImages();await this.refreshStatus()}}catch(e){if(active())this.setData({error:e.message})}},
  onManualAngle(e){this.setData({manualAngle:e.detail.value})},
  async onManual(e){
    if(!this.data.connected||this.data.controlling)return
    const action=e.currentTarget.dataset.action,direction=e.currentTarget.dataset.direction
    let step
    if(action==='move'){const angle=direction==='center'?0:Number(this.data.manualAngle);if(!Number.isInteger(angle)||angle<0||angle>180){this.setData({error:'角度须为1～180整数'});return}step={action,direction,angle}}
    else if(action==='lights')step={action,on:e.currentTarget.dataset.on==='true'}
    else if(action==='capture'){
      if(!this.data.status.camera_fresh){this.setData({error:'请先在现场开启连续相机预览。'});return}
      step={action}
    }
    else return
    const active=life.begin(this,'vision-manual'),device=this.data.deviceId
    this.setData({controlling:true,error:''})
    try{await this.ensureTaskControl();const result=await api.visionCommand(device,{request_id:requestId(),expires_at:Date.now()/1000+15,steps:[step]});if(!active()||device!==this.data.deviceId)return;this.setData({notice:result.message});if(action==='capture'&&result.name){const path=await api.visionImage(device,'/photos/'+result.name);this.rememberImage(path);if(active()&&device===this.data.deviceId)wx.previewImage({urls:[path],current:path});else this.removeImage(path)}await this.refreshStatus()}
    catch(e){if(active()&&device===this.data.deviceId)this.setData({error:e.message+'；结果未确认，请刷新状态后再操作。',connected:false})}
    finally{if(active()){this.setData({controlling:false});await this.releaseIdleControl()}}
  }
})
