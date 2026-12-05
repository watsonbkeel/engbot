# 语音任务交接与控制续约（2026-11-23）

本文记录软件合同；部署与硬件验收结果另见交付报告。

2026-11-24续办：支持“取消前面的任务，并立即执行我现在的任务”“取消之前的任务，执行现在的任务”等明确口令，执行本次已暂存目标；也可一句说“取消之前任务，找桌上的手机”。目标暂存120秒，绑定当前设备、服务地址、客户端及凭证摘要；连接变化后不能沿用旧授权。旧描述在分句前规范空白，保留目标及否定词，避免整批短句播报失败。[本轮软件交付](../output/visibot-goal-completion-20261124/STATUS.md)。

## 用户行为

唤醒词按句首四音节识别，忽略声调：`fang/fan + kong + ying/yin + zhang/zhan/zang/zan`。共16种组合，覆盖“防空营长”“反恐营长”等中文近音。句中提及、引用、缺字或多音节不授予控制权。低置信匹配仅作在线确认候选，确认前不执行。

用户指定物体和数量后，仍走已批准的六位置逐图提交、最多两路识别、六张收齐汇总、逐目标复核居中并亮灯2秒关闭、全部处理后回保存中位流程。位置、安全范围、画面、关灯及停止保护保持。

普通新目标遇未结束旧任务，不自动抢占。说明真实旧任务目标和本轮首次开始时间；尚未开始的明确说明“尚未开始”，不把创建时间当开始时间。每个播报段不超过16字，长目标按片段读出而不删除识别主体。

只有原始口令明确取消旧任务并替换时，才允许任务交接。等待旧线程及硬件调用结束、关灯确认后，检查控制权、语音轮次、位置和相机新鲜画面，再开始新目标。用户停止、他方控制变化、重启或等待超时都会撤销待启动授权。普通停止不隐含稍后启动。

## 接口

Pi：`POST /api/task-handoffs`（202接受收据）和 `GET /api/task-handoffs/{request_id}`。公网家长/受限微信视觉会话：`/api/vision/devices/{device_id}/task-handoffs` 及相应GET；沿用 student_id、设备grant和X-Vision-Client校验。

正文为 `{request_id,old_task_id,expected_generation,new_goal}`。旧代次严格正整数；`new_goal` 使用完整TaskInput，带独立request_id。旧ID/代次已改变时409，不停止后来的任务。目标数量、参考图、识别类别均沿用原校验，不添加provider字段。

收据字段：`request_id,phase,old_task_id,old_generation,stopped_generation,new_task_id,new_generation,error_code,detail,created_at,updated_at`；phase为waiting/started/blocked。started仅表示启动，不表示完成或实体动作验收。相同请求重试只读原收据；网络结果未知只查询，不重发动作。服务重启把waiting收据改为blocked，不恢复运动。

任务历史及status.active_task增加 `generation,goal,created_at,started_at,updated_at`；任务详情增加started_at。本轮开始时间取最后一次编辑/重开之后的首次started事件；暂停、继续不重新计开始时间。

brain课堂接口不增加交接入口；公共端沿用同一共享模型，原内部识别路由不公开。原课堂、词库、凭证权限和进度不变。

## 前端及部署

网页已使用独立HTTP续约；两套小程序同步采用独立前台续约，依据设备实际active_task及expected_generation，避免查看历史或预览阻塞导致回正途中过期。普通renew不会重新领取失效控制权；隐藏、停止、失权、换设备或换身份隔离后续请求。

部署须包含Pi任务模型、运行时、控制租约、API、语音客户端/入口与对应固定播报包；公网只同步共享模型、显式中继及微信认证依赖，不覆盖不相干Pi协调器。保留数据库、媒体、配置、凭证及标定文件，备份后按哈希定向安装。视觉服务重启后位置可信性须现场重新确认，禁止自动回中。回退需同时保留/安全拒绝交接收据，不能让waiting恢复运动。

微信首次绑定、静默续登及撤销合同另见 [VISIBOT_WECHAT_AUTOLOGIN.md](VISIBOT_WECHAT_AUTOLOGIN.md)。
