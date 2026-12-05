# Visibot 小程序 v1.1（2026-11-08）

这是在原独立小程序、原公共中继和 Pi owner 上的增量实现。依据用户提供的 [完整需求文本](VISIBOT_MINI_V11_REQUIREMENTS.txt)；原 HTML 八张参考图提取于 `output/visibot-mini-prd-20261108/`。Web 视觉、课堂词库和教学权限不在本轮重构范围。软件、部署、微信和硬件分别核验，实际证据见 `output/visibot-prd-v11-20261108/STATUS.md`。

## 接口与兼容

沿用 `/api/vision/devices/{device_id}`、父凭证和 `X-Vision-Client`。课堂 brain 不消费新增字段；未扩张课堂、provider、internal 权限。Web／英语集成页保留旧候选 `target_id/accept`、旧手动命令与参考图契约；语音共用 owner。独立小程序的新流程如下。

- `POST /api/mp/session {code}`：真实微信交换。已绑定返回原 `token/student_id/device_id/expires_at`；未绑定返回 `binding_required:true,login_ticket,expires_in:300`，没有视觉 token。
- `POST …/binding-codes`：原授权家长凭证发行，视觉会话不能再派生绑定码；学生／设备由既有授权决定。返回 `device_id,binding_code,expires_at,qr_payload`，扫码载荷为 JSON `{version:1,device_id,binding_code}`。代码仅存 SHA256，10 分钟、单次；每发行者和设备10分钟最多5个，设备活跃最多5个。
- `POST /api/mp/session {login_ticket,device_id,binding_code}`：与 `{code,parent_credential,student_id,device_id}` 维护兼容分支互斥。原子消耗票据和绑定码、写绑定并撤销旧会话。失败5次/身份/10分钟；另有20次/设备及30次/IP。成功会话视觉限定24小时。
- `DELETE /api/mp/session`：撤销此身份所有会话、票据和绑定。WebSocket每秒复查授权并关闭失效连接；HTTP和签名媒体每次复查。视觉session不能访问课堂接口。
- `POST …/tasks/{id}/confirm`：旧请求保持；新请求 `{request_id,selection:'selected'|'all',target_ids:[…],expected_generation}`。selected严格一个，all须精确当前可选集合。事务校验状态／代次／集合，过期409无动作；一次更新所有候选，进入paused。独立端明确确认后发resume重新定位、稳定与同张照片复核。all覆盖原single目标时仍执行全部明确选择。
- task增加 `result_summary:{outcome,succeeded,failed,skipped,generation}` 与 `round_generation`。outcome为success/partial/not_found/failed/stopped/interrupted或执行中null。成功只统计本轮verified照片。仅明确扫描完成、无候选且finished事件才为not_found；模型或网络失败不能冒充未发现。没有历史轮次证据时round_generation=null。
- task原 `generation` 继续作为动作隔离代次，暂停／停止／确认也可能递增。新增 `round_generation` 是本轮初始执行代次，resume保留，restart换轮；相册generation按该轮值筛选。旧无轮次记录保持null，不猜值。
- v2候选增加 `snapshot_captured_at`、`source_sequence`，对应经过线上框有效性校验的观测快照。快照保存使用该次observe的JPEG，不能借用独立预览线程后来更新的画面；模型最初输入帧由 `cloud_evaluated_sequence` 另行记录，两者不混称。旧快照缺时间／序号时明确未知。
- status增加 `model_requests,model_requests_task_id,model_requests_round,task_timeout_seconds`。计数为本进程当前轮发往视觉网关的检测／最终照片复核请求，不是供应商计费次数，不含独立参考图提案；resume保留、restart清零，重启不伪造历史计数。小程序仅当任务ID和轮次都匹配时显示数字，否则“未记录”。观测 `cloud_result_age` 为原始帧到结果校验的耗时，包含网络与模型等待，不等于纯模型推理时长。900秒为每次start/resume执行段时限，暂停后继续重新计时，不是跨暂停累计总时限。
- `GET …/gallery?offset=0&source=all|manual|task&task_id=…&generation=…`：服务器每页20张，`next_offset`。稳定 `photo_id`、name、collection、source、task_id（手动为null）、generation、captured_at、retain_until、url、thumbnail_url。
- `GET …/gallery/groups?offset=0`：全历史按source/task/轮次分组，20组分页。与最近50条任务列表及相册首屏无关。
- `DELETE …/photos/{photo_id}`：幂等精确单张＋衍生图；不需要运动租约，不扩大到整个任务。
- `POST …/photos/delete-all {request_id,confirmed:true}`：活动任务或在途动作409；事务冻结设备照片及观察图集合后禁止读取，包含手动与旧数据，不含参考图。重放同一request_id不吞掉后来拍摄的新照片。
- 删除返回 `cleanup_pending`。禁止读取先于文件操作，失败保留墓碑并后台重试；不以成功标记伪称彻底擦除。
- 原 `media-link` 保留，5分钟可复用。签名只带摘要引用，长期凭证不进入URL；服务端RAM保存短期引用，读取重新认证＋设备grant＋对象到期／删除检查。公共服务重启使旧签名链接失效，小程序最多刷新一次。

## 媒体迁移与数据保护

原任务SQLite内新增media索引，**没有第二套任务库**。首次索引旧照片、手动照片和观察图，仅保留原期限；旧无期限不按文件时间追溯加期限。新写任务照片原子入索引，手动照片有稳定ID而不伪造任务。后台每分钟补索引与清理，断电期间不承诺准时执行；恢复后目标1小时内补清。列表与原图／缩略图读取即时拦截到期，不等任务结束。索引墓碑保留避免重新发现已删旧文件。

本轮之后所有最终／手动照片：真实拍摄时间＋7天；新观察图：保存时间＋7天，先AES-GCM加密后登记。已保存参考图显式删除，活跃引用409；未被任务保存的上传草稿24小时。旧参考图缺draft字段视为已保存。新原图和缩略图加密；旧明文保持兼容。缺原密钥时加密读取失败，不创建替代密钥伪装读取成功。手机副本、供应商及备份副本的删除不在设备本地删除承诺内。

回退不能把旧媒体接口恢复后绕过到期、墓碑和授权撤销。保留现有数据和密钥；优先启用本轮安全维护模式，停止后续动作并保留鉴权读取／停止／删除，详见部署包 `install_prd.py --safe-mode`。解除维护使用 `--resume-service`，只恢复接收显式请求，不开相机／不回中／不恢复任务。不得恢复旧DB或删除新媒体规避兼容检查。

## 小程序与恢复

固定取景／照片／设备三Tab＋首次绑定页，真实native导航、安全区，原生图标位图；无分享、变焦、头像身份识别。预览、回中、开始均由明确操作触发。相册管理与运动权限分离，观看者可停止／接管／读删媒体。接管先停止旧任务，硬件在途未结束则拒绝转交；控制端解绑先请求停止，未确认时如实提示；观看端解绑不停止他人。

候选为有编号快照，不把旧云框贴在新直播上。误差缺测量显示待测量；真实云路径两轴2%、连续2秒稳定和最终原照片复核没有降低。参考提案失败可手选、重新提案，确认主体和开始分离；上传重试缓存，取消／换图／换设备／页面离开隔离旧响应。全屏图片可滑动、保存手机、删本张，停止保持可达。

WebSocket保持12字节`!2sBBII`协议，不更换为新命令总线。uint32序号回绕及源重启处理；重连1/2/4/8/16/30秒＋抖动，认证失效停止盲重试。前台恢复先全量同步，不重放启动／拍照。最新帧单槽、RAF、一个解码、DPR和等比例留黑；帧不进setData。状态200ms合并，历史／事件／目标投影限量，错误／停止优先。观察人数来自实际连接，非示例常数。

自动测试、编译和静态布局截图不证明微信真机渲染、微信后台配置或硬件效果。10FPS/800ms、提案2秒、找人15秒／找物35秒、固定场景10次≥90%及iOS/Android各30分钟资源测试，均需按现场清单另行测量。

本轮保留现有云网关主／备策略。核对发现超时为**每个供应商**默认12秒（配置上限20秒），主一次＋备用最多一次；Pi网关HTTP等待43秒，不是两家共享一个12秒截止时间。没有增加无限重试。本轮未实现共享总截止时间或跨暂停累计15分钟；以此差异报告为准，不宣称这两项已达成。
