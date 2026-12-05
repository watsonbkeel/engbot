const protocol=require('../../utils/protocol')
const consent=(message,title='开始取景')=>new Promise(resolve=>wx.showModal({title,content:message,success:r=>resolve(r.confirm),fail:()=>resolve(false)}))
Page({
 data:{connected:false,status:{},task:null,viewer:false,error:'',notice:'',stage:'待命',boxes:[],results:[],candidates:[],working:false,errorPercent:'待测量',personAll:true,quantityOptions:['一个','全部','指定数量'],personQuantity:1,personCount:'2',objectQuantity:1,objectCount:'2',referenceQuantity:1,referenceCount:'2',personKinds:['人脸：对准脸部','人体：对准整个人','其他物品：按描述查找'],personKindIndex:2,personGoal:'',objectGoal:'',referenceAll:true,subjectConfirmed:false,selectedTarget:'',referenceOpen:false,referenceModes:['物品外观（线上大模型）'],referenceMode:0,referenceHeight:400,handles:[]},
 onShow(){this.visible=true;this.setData({working:false});if(!getApp().globalData.config.token){wx.navigateTo({url:'/pages/bind/index'});return}this.unsubscribe=getApp().subscribe(data=>{if(!this.visible)return;const o=data.status.observation||{},patch={...data,previewInput:this.inputCount||0,previewDrawn:this.drawCount||0,errorPercent:o.target_id&&Number.isFinite(o.error_x)&&Number.isFinite(o.error_y)?(100*Math.max(Math.abs(o.error_x),Math.abs(o.error_y))).toFixed(1):'待测量'};this.setData(patch);if(data.task){const roundStart=Math.max(0,...(data.task.events||[]).filter(e=>['restarted','edited'].includes(e.kind)).map(e=>e.sequence));const missed=(data.task.events||[]).find(e=>e.sequence>roundStart&&['search_failed','finished'].includes(e.kind)&&e.data?.failure_type==='not_found');const key=data.task.task_id+':'+roundStart;if(missed&&['running','failed'].includes(data.task.state)&&this.missedKey!==key){this.missedKey=key;wx.showModal({title:'未找到目标',content:'无法找到设定对象，任务结束',showCancel:false})}}if(data.task&&this.resultKey!==data.task.task_id+':'+data.task.state+':'+data.task.generation+':'+data.task.revision){this.resultKey=data.task.task_id+':'+data.task.state+':'+data.task.generation+':'+data.task.revision;this.loadResults()}});getApp().connect();this.initCanvas()},
 onHide(){this.visible=false;this.referenceEpoch=(this.referenceEpoch||0)+1;if(this.unsubscribe)this.unsubscribe();this.stopCanvas()},onUnload(){this.onHide()},
 onReady(){
  this.viewReady=true;
  if(this.visible&&getApp().globalData.config.token)this.initCanvas();
 },
 initCanvas(){
  if(!this.viewReady||!this.visible)return;
  const visit=this.referenceEpoch||0;
  wx.createSelectorQuery().in(this).select('#preview').fields({node:true,size:true}).exec(result=>{
   if(!this.visible||visit!==(this.referenceEpoch||0))return;
   const box=result&&result[0];
   if(!box?.node||!(box.width>0&&box.height>0)){
    this.setData({previewHint:'取景画布未就绪，请切换到设备页后再返回'});
    return;
   }
   const ratio=(wx.getWindowInfo?wx.getWindowInfo():wx.getSystemInfoSync()).pixelRatio||1;
   this.canvas=box.node;
   this.canvas.width=Math.round(box.width*ratio);
   this.canvas.height=Math.round(box.height*ratio);
   this.context=this.canvas.getContext('2d');
   this.setData({previewHint:''});
   getApp().frameListener=()=>this.scheduleFrame();
   this.scheduleFrame();
  });
 },
 scheduleFrame(){if(!this.canvas||this.frameScheduled||this.frameBusy||!this.visible)return;this.frameScheduled=true;this.animation=this.canvas.requestAnimationFrame(()=>{this.frameScheduled=false;this.drawFrame()})},
 drawFrame(){
  const app=getApp(), jpeg=app.pendingFrame, canvas=this.canvas;
  if(!jpeg||!canvas||!this.visible)return;
  const sequence=app.pendingFrameSequence, socket=app.pendingFrameSocket;
  app.pendingFrame=null;
  this.frameBusy=true;
  this.inputCount=(this.inputCount||0)+1;
  let released=false, bufferUrl=null;
  const done=(hint='',painted=false)=>{
   if(released)return;
   released=true;
   this.releaseFrame=null;
   this.frameBusy=false;
   try{if(bufferUrl)wx.revokeBufferURL?.(bufferUrl)}catch(e){}
   if(painted)this.drawCount=(this.drawCount||0)+1;
   if(this.visible&&hint!==(this.data.previewHint||''))this.setData({previewHint:hint});
   app.ackPreview?.(sequence,socket);
   if(app.pendingFrame&&this.visible)this.scheduleFrame();
  };
  this.releaseFrame=()=>done();
  try{
   const image=canvas.createImage();
   image.onerror=()=>done('图片解码失败');
   image.onload=()=>{
    if(released||!this.visible||this.canvas!==canvas)return done();
    try{
     const cw=canvas.width||640,ch=canvas.height||360,iw=image.width||640,ih=image.height||360;
     const scale=Math.min(cw/iw,ch/ih);
     this.context.drawImage(image,(cw-iw*scale)/2,(ch-ih*scale)/2,iw*scale,ih*scale);
    }catch(e){return done('画布绘制失败')}
    done('',true);
   };
   if(typeof wx.createBufferURL==='function'){
    bufferUrl=wx.createBufferURL(jpeg);
    image.src=bufferUrl;
   }else{
    const path=wx.env.USER_DATA_PATH+'/visibot-live-'+((this.frameIndex=(this.frameIndex||0)+1)%2)+'.jpg';
    wx.getFileSystemManager().writeFile({filePath:path,data:jpeg,success:()=>{
     if(released)return;
     try{image.src=path}catch(e){done('图片加载失败')}
    },fail:()=>done('预览临时文件写入失败')});
   }
  }catch(e){done('图片加载失败')}
 },
 stopCanvas(){const app=getApp();app.frameListener=null;if(this.canvas&&this.animation)this.canvas.cancelAnimationFrame(this.animation);if(this.releaseFrame)this.releaseFrame();this.canvas=null;this.context=null;this.frameScheduled=false;for(const i of [0,1])wx.getFileSystemManager().unlink({filePath:wx.env.USER_DATA_PATH+'/visibot-live-'+i+'.jpg',fail(){}})},
 copyFeedback(){getApp().copyFeedback()},viewResult(e){this.photos(e.currentTarget.dataset.id)},
 device(){wx.switchTab({url:'/pages/device/index'})},photos(photoId){if(this.data.task)getApp().globalData.photoFilter={source:'task',task_id:this.data.task.task_id,generation:this.data.task.round_generation||null,photo_id:typeof photoId==='string'?photoId:null};wx.switchTab({url:'/pages/photos/index'})},stop(){return getApp().stop()},
 async run(fn){if(this.data.working)return;this.setData({working:true});try{return await getApp().act(fn)}finally{if(this.visible)this.setData({working:false})}},
 bind(){wx.navigateTo({url:'/pages/bind/index'})},openPreview(){return this.run(()=>getApp().request('/camera','POST',{on:true}))},quantity(e){const kind=e.currentTarget.dataset.kind,index=Number(e.detail.value);if(['person','object','reference'].includes(kind)&&[0,1,2].includes(index))this.setData({[kind+'Quantity']:index})},
 targetCount(e){const kind=e.currentTarget.dataset.kind;if(['person','object','reference','edit'].includes(kind))this.setData({[kind+'Count']:e.detail.value})},
 quantityGoal(kind){const index=this.data[kind+'Quantity'];if(index===0)return {quantity:'single',target_count:1};if(index!==2)return {quantity:'all',target_count:null};const raw=String(this.data[kind+'Count']||'').trim();if(!/^\d+$/.test(raw)||Number(raw)<1||Number(raw)>64){this.setData({error:'指定数量须为1～64的整数'});return null}return {quantity:'all',target_count:Number(raw)}},
 personKind(e){this.setData({personKindIndex:Number(e.detail.value)})},personGoal(e){this.setData({personGoal:e.detail.value})},
 onObjectGoal(e){this.setData({objectGoal:e.detail.value})},
 async findObject(){const quantity=this.quantityGoal('object');if(!quantity)return;const description=(this.data.objectGoal||'').trim();if(!description){this.setData({error:'请填写要找的物品，例如房间里的花'});return}if(!await consent('查找：'+description+'。将在已确认范围内寻找：一个目标就近检查，多个或全部目标六点识别汇总。逐目标拍照复核、亮灯2秒，最后回到已保存中位。请确认现场安全。'))return;return this.run(()=>getApp().startGoal({description,target_kind:'other',...quantity,match_mode:'category'},()=>{if(!this.visible)throw new Error('页面已离开，未继续启动')}))},
 async findPerson(){const quantity=this.quantityGoal('person');if(!quantity)return;const kind=['face','person','other'][this.data.personKindIndex]||'other',label={face:'人脸',person:'人体',other:'其他物品'}[kind],description=(this.data.personGoal||'').trim();if(kind==='other'&&!description){this.setData({error:'请填写要找的物品，例如手机；找人请明确选择人脸或人体。'});return}const goal={description:description||('找到'+(quantity.quantity==='single'?'一个':quantity.target_count?String(quantity.target_count)+'个':'采样范围内的')+label+'并居中拍照'),target_kind:kind,...quantity,match_mode:'category'};if(!await consent('当前类别：'+label+'。查找数量：'+(quantity.target_count==null?'全部':quantity.target_count+'个')+'。执行目标：'+goal.description+'。'+(kind==='other'?'':'将按'+label+'查找；找手机等物品请取消并改选“其他物品”。')+'将在已确认范围内转动、居中并拍照；识别画面发送到线上主模型，失败时转备用模型。不确认人物身份。请确认周围安全并征得现场人员同意。'))return;if(!this.visible)return;return this.run(()=>getApp().startGoal(goal,()=>{if(!this.visible)throw new Error('页面已离开，未继续启动')}))},
 editTask(){const task=this.data.task;if(!task||!['queued','stopped','completed','failed','interrupted'].includes(task.state)){this.setData({error:'请先停止任务再编辑'});return}this.editBase={...task};const kinds=['face','person','bottle','red_balloon','other','reference'];this.setData({editOpen:true,editDescription:task.goal.description,editKind:Math.max(0,kinds.indexOf(task.goal.target_kind)),editQuantity:task.goal.quantity==='single'?0:task.goal.target_count!=null?2:1,editCount:String(task.goal.target_count??2),editKinds:['人脸','人体','瓶类','红气球','其他物品','原参考图'],editQuantities:['一个','全部','指定数量']})},
 editDescription(e){this.setData({editDescription:e.detail.value})},editKind(e){this.setData({editKind:Number(e.detail.value)})},editQuantity(e){this.setData({editQuantity:Number(e.detail.value)})},cancelEdit(){this.setData({editOpen:false});this.editBase=null},
 async saveEdit(){const task=this.editBase;if(!task||!this.data.editDescription.trim())return;const quantity=this.quantityGoal('edit');if(!quantity)return;const target_kind=['face','person','bottle','red_balloon','other','reference'][this.data.editKind],goal={description:this.data.editDescription.trim(),target_kind,...quantity,match_mode:'category'};if(['face','person'].includes(target_kind)){const label=target_kind==='face'?'人脸':'人体';if(!await consent('当前类别：'+label+'。目标：'+goal.description+'。将按'+label+'查找；找手机等物品请取消并改选“其他物品”。确认保存此类别？','确认目标类别'))return;if(!this.visible||this.editBase!==task)return}if(target_kind==='reference'){if(!task.goal.reference_id){this.setData({error:'请使用给图找它上传参考图；当前任务没有参考图'});return}Object.assign(goal,{reference_id:task.goal.reference_id,subject:task.goal.subject,match_mode:task.goal.match_mode})}const result=await this.run(()=>getApp().editTask(task,goal));if(result)this.cancelEdit()},
 async deleteTask(){if(!await consent('从列表移除任务，保留照片与记录？'))return;return this.run(()=>getApp().control('delete'))},
 async restart(){if(!await consent('重新搜索并执行当前目标，旧结果保留；设备将运动并拍照。确认现场安全？'))return;if(this.visible)return this.run(()=>getApp().control('restart'))},
 start(){return this.run(()=>getApp().control('start'))},pauseResume(){return this.run(()=>getApp().control(this.data.task.state==='paused'?'resume':'pause'))},
 async capture(){return this.run(async()=>{const app=getApp();if(!app.globalData.state.status.camera_active)throw new Error('请先点击开启预览，确认画面正常');if(!this.visible)throw new Error('页面已离开，未继续拍照');const result=await app.request('/commands','POST',{request_id:protocol.id(),expires_at:Date.now()/1000+15,steps:[{action:'capture'}]});if(result.ok===false)throw new Error('设备未确认拍照成功，请检查相机和存储');if(result.name){const link=await app.request('/media-link','POST',{collection:'photos',name:result.name});wx.previewImage({urls:[app.globalData.config.base+link.url]})}return result})},
 more(){const task=this.data.task,history=this.data.history||[],actions=task?['重新开始','删除任务','删除本任务图像','切换历史任务']:['切换历史任务'];wx.showActionSheet({itemList:actions,success:async r=>{const choice=actions[r.tapIndex],app=getApp();if(choice==='切换历史任务'){if(!history.length)return;wx.showActionSheet({itemList:history.slice(0,6).map(t=>(t.goal.description+' · '+(protocol.states[t.state]||t.state)).slice(0,35)),success:result=>this.run(async()=>{const selected=await app.request('/tasks/'+history[result.tapIndex].task_id);app.publish({task:selected});return selected})});return}if(!await consent(choice==='重新开始'?'将重新扫描并可能拍照；旧结果保留。确认现场安全？':choice==='删除任务'?'移除任务，保留照片和记录？':'删除本任务全部照片与观察图？此操作无法恢复。'))return;return this.run(()=>choice==='删除本任务图像'?app.request('/tasks/'+task.task_id+'/artifacts','DELETE'):app.control(choice==='重新开始'?'restart':'delete'))}})},
 async loadResults(){const app=getApp(),task=this.data.task;if(!task)return;const key=task.task_id+':'+task.generation;try{let query='/gallery?task_id='+task.task_id;if(task.round_generation)query+='&generation='+task.round_generation;const result=await app.request(query);if(!this.visible||this.data.task.task_id+':'+this.data.task.generation!==key)return;this.setData({results:(result.photos||[]).map(p=>({...p,target_id:(task.photos||[]).find(photo=>photo.name===p.name)?.target_id||'',qualityText:p.verification_status==='not_reviewed'?'照片已保存，未复核':Number.isFinite(p.centering_error)?'照片居中误差 '+(p.centering_error*100).toFixed(1)+'%':'照片误差未记录',errorText:Number.isFinite(p.centering_error)?(p.centering_error*100).toFixed(1)+'%':'待测量',thumbnail_url:app.globalData.config.base+p.thumbnail_url}))});const candidates=await Promise.all((task.state==='awaiting_confirmation'?task.targets||[]:[]).filter(t=>!['rejected','completed','failed','lost'].includes(t.status)&&t.thumbnail).map(async t=>{const link=await app.request('/media-link','POST',{collection:'assets',name:t.thumbnail,thumbnail:true});return {...t,snapshotTime:t.snapshot_captured_at?new Date(t.snapshot_captured_at*1000).toLocaleString():'时间未知（旧快照）',url:app.globalData.config.base+link.url}}));if(this.visible&&this.data.task.task_id+':'+this.data.task.generation===key)this.setData({candidates,selectedTarget:''})}catch(e){if(this.visible)this.setData({error:'结果图加载失败，请重试照片页；任务状态不受影响'})}},
 selectCandidate(e){const id=e.currentTarget.dataset.id;this.setData({selectedTarget:this.data.selectedTarget===id?'':id})},
 confirmCandidate(e){const all=e.currentTarget.dataset.selection==='all',task=this.data.task;if(!task||task.state!=='awaiting_confirmation')return;const ids=all?this.data.candidates.map(t=>t.target_id):[this.data.selectedTarget];if(!ids.length||!ids[0])return;const epoch=getApp().epoch;return this.run(async()=>{const app=getApp(),body={request_id:protocol.id(),selection:all?'all':'selected',target_ids:ids,expected_generation:task.generation};const fingerprint=JSON.stringify([task.task_id,task.generation,ids,all]);if(!this.candidateRequest||this.candidateRequest.fingerprint!==fingerprint)this.candidateRequest={fingerprint,body};const result=await app.request('/tasks/'+task.task_id+'/confirm','POST',this.candidateRequest.body);this.candidateRequest=null;app.publish({task:result});if(!this.visible||epoch!==app.epoch)throw new Error('页面已离开，候选已保存；请返回后明确继续');return app.control('resume',result)})},
 chooseReference(e){const source=e&&e.currentTarget&&e.currentTarget.dataset.source;wx.chooseMedia({count:1,mediaType:['image'],sourceType:source?[source]:['album','camera'],success:r=>{const file=r.tempFiles[0];if(file.size>4000000){this.setData({error:'图片超过4MB，请先缩小'});return}const epoch=this.referenceEpoch=(this.referenceEpoch||0)+1;this.referenceFile=file.tempFilePath;this.uploadedReference=null;this.referenceData=null;this.setData({referenceOpen:true,referencePath:this.referenceFile,referenceError:'',subjectConfirmed:false});this.setSubject([.1,.1,.8,.8]);wx.getImageInfo({src:this.referenceFile,success:image=>{if(this.visible&&epoch===this.referenceEpoch)this.setData({referenceHeight:Math.min(620,702*image.height/image.width),referenceWidth:Math.min(702,620*image.width/image.height)})}});wx.getFileSystemManager().readFile({filePath:this.referenceFile,encoding:'base64',success:async result=>{if(!this.visible||epoch!==this.referenceEpoch)return;this.referenceData=result.data;if(await consent('主体自动框选会把这张参考图片发送到线上主模型，失败时转备用模型。也可以取消后手动框选；外观相似不能确认物品或人物身份。'))if(this.visible&&epoch===this.referenceEpoch)this.propose()},fail:()=>this.setData({referenceError:'图片读取失败，请重新选择'})})}})},
 mode(){return 'semantic'},changeMode(e){this.setData({referenceMode:Number(e.detail.value)});this.uploadedReference=null;return this.propose()},
 async propose(){if(!this.referenceData)return;const epoch=this.referenceEpoch,request=this.proposalRequest=(this.proposalRequest||0)+1,appEpoch=getApp().epoch;this.setData({proposing:true,referenceError:''});try{const result=await getApp().request('/references/propose','POST',{data:this.referenceData,match_mode:this.mode()});if(!this.visible||!this.data.referenceOpen||epoch!==this.referenceEpoch||request!==this.proposalRequest||appEpoch!==getApp().epoch)return;this.uploadedReference=null;this.setSubject(result.subject);this.setData({subjectConfirmed:false})}catch(e){if(this.visible&&epoch===this.referenceEpoch)this.setData({referenceError:'自动框选未完成，可拖动四角手动选定主体，或重新自动框选'})}finally{if(this.visible&&epoch===this.referenceEpoch)this.setData({proposing:false})}},
 confirmSubject(){if(!this.subject||this.subject[2]<.03||this.subject[3]<.03){this.setData({referenceError:'主体框太小，请重新框选'});return}this.proposalRequest=(this.proposalRequest||0)+1;this.setData({subjectConfirmed:true,proposing:false,referenceError:''})},
 setSubject(box){this.subject=box;const [x,y,w,h]=box;this.setData({subjectStyle:`left:${x*100}%;top:${y*100}%;width:${w*100}%;height:${h*100}%`,handles:[{x:x*100,y:y*100},{x:(x+w)*100,y:y*100},{x:x*100,y:(y+h)*100},{x:(x+w)*100,y:(y+h)*100}]})},
 closeReference(){this.referenceEpoch=(this.referenceEpoch||0)+1;this.proposalRequest=(this.proposalRequest||0)+1;this.setData({referenceOpen:false,proposing:false,working:false})},
 dragStart(e){if(!this.subject||this.data.working)return;const touch=e.touches[0];wx.createSelectorQuery().in(this).select('#referenceBox').boundingClientRect(rect=>{if(!rect)return;this.referenceRect=rect;const p=this.refPoint(touch),[x,y,w,h]=this.subject,corners=[[x,y],[x+w,y],[x,y+h],[x+w,y+h]],index=corners.findIndex(c=>Math.hypot(c[0]-p[0],c[1]-p[1])<.1);this.dragOrigin=index<0?p:corners[3-index]}).exec()},
 refPoint(touch){const r=this.referenceRect;return[Math.max(0,Math.min(1,(touch.clientX-r.left)/r.width)),Math.max(0,Math.min(1,(touch.clientY-r.top)/r.height))]},
 dragMove(e){if(!this.dragOrigin||Date.now()-(this.lastDrag||0)<200)return;this.lastDrag=Date.now();const p=this.refPoint(e.touches[0]),a=this.dragOrigin;this.uploadedReference=null;this.proposalRequest=(this.proposalRequest||0)+1;this.setData({referenceError:'',subjectConfirmed:false,proposing:false});this.setSubject([Math.min(p[0],a[0]),Math.min(p[1],a[1]),Math.abs(p[0]-a[0]),Math.abs(p[1]-a[1])])},dragEnd(){this.dragOrigin=null},
 async startReference(){if(!this.referenceData||!this.subject||!this.data.subjectConfirmed)return;const quantity=this.quantityGoal('reference');if(!quantity)return;const epoch=this.referenceEpoch,appEpoch=getApp().epoch;const valid=()=>{if(!this.visible||!this.data.referenceOpen||epoch!==this.referenceEpoch||appEpoch!==getApp().epoch)throw new Error('参考选择已取消或改变，未继续启动')};if(!await consent('将按所选主体转动扫描、居中并拍照，暗处会开启补光。识别图片发送到线上主备模型。请确认现场安全且已获得拍摄同意。'))return;return this.run(async()=>{valid();const app=getApp(),key=JSON.stringify([this.referenceFile,this.mode(),this.subject]);if(!this.uploadedReference||this.uploadedReference.key!==key){const record=await app.request('/references','POST',{data:this.referenceData,subject:this.subject,match_mode:this.mode()});valid();this.uploadedReference={key,record}}valid();const record=this.uploadedReference.record;const result=await app.startGoal({description:'根据参考图找到物品并居中拍照',target_kind:'reference',...quantity,match_mode:record.match_mode,reference_id:record.reference_id,subject:record.subject},valid);if(this.visible)this.setData({referenceOpen:false});return result})}
})
