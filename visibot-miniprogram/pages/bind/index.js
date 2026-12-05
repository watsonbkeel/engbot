Page({
 data:{base:'https://english.bkeel.com',student_id:'s001',device_id:'camera',credential:'',error:'',working:false},
 onLoad(){this.visible=true;const c=getApp().globalData.config||{};this.setData({base:c.base||this.data.base,student_id:c.student_id||'s001',device_id:c.device_id||'camera'})},
 onUnload(){this.visible=false;getApp().auth.invalidate();this.setData({credential:''})},
 field(e){this.setData({[e.currentTarget.dataset.field]:e.detail.value})},
 async connect(){if(this.data.working)return;this.setData({working:true,error:''});try{const app=getApp();await app.auth.connect({base:this.data.base,student_id:this.data.student_id,device_id:this.data.device_id,credential:this.data.credential});if(this.visible){this.setData({credential:''});app.connect();wx.switchTab({url:'/pages/framing/index'})}}catch(e){if(this.visible)this.setData({error:e.message})}finally{this.setData({credential:'',working:false})}},
 async stop(){const app=getApp();if(!app.globalData.config.token){this.setData({error:'尚未连接设备，无法确认停止；请通过已授权控制端停止设备'});return}this.setData({stopState:'正在请求停止，等待设备确认'});const result=await app.stop();if(this.visible)this.setData({stopState:result?(result.stopping?'正在停止，在途动作尚未结束':'设备确认停止，当前无在途动作'):'停止尚未确认，请使用其他已连接控制端核对'})}
})
