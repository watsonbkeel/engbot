// Refresh an expired bearer once. Credentials never enter image URLs.
async function refresh(photo,thumbnail=false){const app=getApp(),result=await app.request('/media-link','POST',{collection:photo.collection||'assets',name:photo.name,thumbnail});return app.globalData.config.base+result.url}
function download(url){return new Promise((resolve,reject)=>wx.downloadFile({url,success:r=>r.statusCode===200?resolve(r.tempFilePath):reject(new Error('照片已到期、删除或链接失效')),fail:()=>reject(new Error('照片下载失败，请检查网络'))}))}
async function save(photo){let path;try{path=await download(photo.url)}catch(_){path=await download(await refresh(photo))}try{await new Promise((resolve,reject)=>wx.saveImageToPhotosAlbum({filePath:path,success:resolve,fail:()=>reject(new Error('保存未完成，请检查手机相册授权'))}))}finally{wx.getFileSystemManager().unlink({filePath:path,fail(){}})}}
module.exports={refresh,save}
