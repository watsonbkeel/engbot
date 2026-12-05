2026-12-01目标解析连接重试：只更新公网单文件，须使用线上基线独立补丁；详见[本次部署说明](VISIBOT_INTENT_CONNECT_RETRY.md)。

## 2026-11-26 最终复核补丁（尚未部署）

部署范围、独立增量与现场验收要求见 [VISIBOT_FINAL_RECHECK.md](VISIBOT_FINAL_RECHECK.md)。不可将工作区此前未部署的单目标提速修改一起静默上线。

## 2026-11-24 语音连接复用与单目标就近搜索（本地实现，未部署）

明确目标数量为1的新任务先检查当前朝向及邻近位置，验证成功可提前结束；多个/全部及旧version2恢复仍按六点流程。两轴3%结果照复核、亮灯2秒关灯、保存中位回正及停止/代次保护保留。Pi语音与公网供应商语音连接按进程/应用生命周期复用。输出的version3检查点、阶段、客户端和部署合同见 [VISIBOT_SINGLE_VOICE_SPEED.md](VISIBOT_SINGLE_VOICE_SPEED.md)。

## 2026-11-24 语音条件交接与微信自动连接（已授权部署，微信Secret待配置）

新增严格旧任务ID/代次的交接收据、当前轮次开始时间，以及小程序独立前台双续约。普通目标不抢占；明确取消后仍须等待旧动作及关灯收尾，再做原位置/画面安全检查。微信首次验证已有连接密码后绑定真实微信身份，后续静默续登；撤销原凭证或设备授权即失效。

[完整接口、安全边界、客户端与部署合同](VISIBOT_VOICE_HANDOFF.md)。本轮全量1646项Python＋10子测试、287项Node通过；新增口令与连接隔离修复不新增API字段，课堂brain仍不注册视觉交接或微信会话入口。独立小程序AppID已设置为wx60bd0dd3be4da726，公网对应Secret待配置。最终交付、部署范围和实体验收边界见[11月24日STATUS](../output/visibot-goal-completion-20261124/STATUS.md)，随后已获用户授权完成公网/Pi部署，三服务正常；实体动作/微信真机仍待验收，见[DEPLOYED](../output/visibot-goal-completion-20261124/DEPLOYED.md)。

## 2026-11-23 语音丢指令与发音唤醒补丁

本轮Pi定向更新`pi/visibot_voice.py`与`pi/audio.py`，新增纯Python依赖`pypinyin==0.55.0`，通过校验wheel离线安装且不升级其他依赖；只重启`visibot-voice`。先核对无活跃任务/在途动作、基线及依赖摘要，备份原文件和业务状态；视觉服务不重启，保留相机、位置、标定及本地tide音频。新增包在回退旧源码时可保留（旧代码不使用），不回滚数据库/配置/照片。新安装requirements同步固定该依赖。[最终证据与回退](../output/visibot-voice-busy-20261123/STATUS.md)。

## 2026-11-23 回正途中续约中断：静态网页修复

本轮仅两端 `web/vision-control/index.html`。两条页面路由均按请求读取HTML，原子替换文件即可生效；不重启Pi/public/语音服务，不停止/恢复当前paused任务，不写标定或运动坐标，不动图片/业务数据/音频。新网页需刷新加载。安装器核对机器身份、旧/新SHA，备份原HTML，并检查进程PID、配置和任务/位置是否保持。[本轮交付](../output/visibot-return-home-20261122/STATUS.md)。

任务若已在returning_home中因断连暂停，不能把软件更新当成允许自动重放回正；现场明确停止旧任务后再回中。网页前台HTTP仍可用时新增独立续约；真正断网/隐藏/他方控制权仍按30秒保护暂停。

## 2026-11-22 占用恢复部署批次

本轮定向包：Pi 7源文件、公网4源文件，配套tide-owner-recovery-20261122完整65段缓存。公网pi/visibot.py只替换ControlInput并插入LeaseInput，保留其余生产实现；新operator renew与可选task lease generation必须与Pi同步。公网先更新兼容字段，再Pi同批切换代码/音频，备份与回退指针配套保存。安装器拒绝源码漂移或运行任务，不停止用户任务，不改变配置/照片/业务数据，不操作相机/云台/灯光。

全量日志、备份、真实服务验证及最终状态见[本轮报告](../output/visibot-owner-recovery-20261122/STATUS.md)。重启后位置未知，必须现场确认，不用保存坐标冒充真实位置。微信源码合同保持旧请求兼容，本轮不发布微信版本。

## 2026-11-22 空闲控制权修复（已测试并部署）

观看网页/小程序不自动占用云台。明确操作前才申请控制权；普通操作结束且没有未结束任务或在途硬件动作时释放。正常任务返回保存中位并完成收尾后成为终态，释放任务占用；暂停、停止收尾、返回中或结果待确认不能因当前位置恰好等于中位而伪装成完成。语音继续遵守不抢占真实控制端。

设备及已有授权公网 `/operator` 增加严格布尔 `release`；`release=true`不能与takeover/idle_takeover同时为true。释放仅针对当前请求者自身，无任务/在途动作时才生效；别的客户端请求不能释放现有owner。无额外课堂brain路由或内部provider权限，parent/mini仍按原学生/设备grant鉴权。客户端完成清理只做best-effort，不因释放失败重放拍照、移动或任务写操作；自然过期仍保留。

现场问题与证据见[诊断](../output/visibot-idle-owner-20261122/DIAGNOSIS.md)。最终全量1318项Python＋10子测试、234项Node通过；公网与Pi已定向部署并重启，真实控制权释放/再次申请验证通过。详见[交付报告](../output/visibot-idle-owner-20261122/STATUS.md)。重启后须现场确认位置和安全范围，实体运动未代验。

## 2026-11-22 部署完成

已按用户“重启”授权部署并重启公网API及Pi视觉/语音服务；真实解析接口、USB麦克风连接、56段音频已核验。当前位置仍须现场确认，未自动操作相机、云台或灯光；微信小程序未发布。[部署证据与验收入口](../output/visibot-natural-voice-20261122/DEPLOYED.md)。下方“待部署/未部署”属于本次部署前的软件阶段记录。

## 当前待部署（2026-11-22）：指定数量、自然语义与独立语音

**软件测试通过、未部署。真实语义接口及音频已验证；硬件/麦克风/微信仍待现场验收，下方此前“已部署”仅是旧包历史。** [本轮交付报告](../output/visibot-natural-voice-20261122/STATUS.md)。精确文件、摘要与回退见[部署审阅清单](../output/visibot-natural-voice-20261122/DEPLOYMENT_REVIEW.md)。 早期camera guidance只要求网页开预览，现由已授权语音操作中的按需开相机流程取代。开机、GET与页面访问仍不自动开相机或运动。

### 同步范围与配置

本轮不能只替换一个网页或只改Pi语音：

| 层 | 合同/依赖 |
|---|---|
| Public/API | 共享pi/visibot.py的TaskInput/TaskEditInput target_count；english_class/vision_relay.py设备speech/intent及原task透传；english_class/visibot_speech.py真实LLM抽取；其调用的pi/vision_client.py结构校验和pi/visibot_prompts.py固定提示依赖也须同版核对 |
| Pi | 语音VisionClient/VisualVoice的自然语义与普通控制权流程、相机等待和双租约；TaskInput/TaskStore计数摘要、ScanThenAlign逐目标计数执行、相关runtime计时；同版提示定义与本地音频包 |
| 客户端 | web/vision-control及两套小程序数量选择/编辑/尚差显示；类别默认other与人脸/人体确认保持，按实际工程重新构建导入，不自动发布微信 |
| 文档/配置 | API、DESIGN、独立语音与本部署说明；deploy/visibot-speech.public.env.example的VISIBOT_INTENT_*配置说明 |

以上是依赖范围，不是已授权部署清单。最终按实际生产基线逐文件生成精确增量与SHA，不整棵复制共享脏工作区。Public现有register_vision使用同一schema model_dump转发目标与原task响应；parent/mini-session仍校验学生与设备grant。课堂brain_api未增加视觉/speech接口，不给brain或parent额外provider权限，不公开/internal/。

服务端语义模型支持可选VISIBOT_INTENT_BASE_URL/API_KEY/MODEL：未设置时继承现有Providers的LLM配置；勿将空示例值盲目合并，因为显式空值会使对应配置不可用。需支持受限JSON输出、HTTPS及thinking disabled参数；本轮当前模型真实调用已验证，替换模型/网关须重新验证，不能只因配置存在就声称可用。供应商Key只留Public受保护env（0600）；Pi持现有设备专用VISIBOT_SPEECH_URL/TOKEN，不把Key发到学生目录或小程序。ASR/TTS、课堂LLM/Melo/Piper及当前USB音频路由不因语义配置而重写。

新增speech/intent仅设备映射token+匹配X-Vision-Device可调用，与ASR/TTS同边界；无任意上游/URL或Pi动作转发。服务未配置或失败应503，不转为本地猜测任务。Public与Pi、schema和客户端必须匹配后再放行新数量请求，不能由旧Public过滤target_count或旧执行器忽略N。

### 行为与维护保护

新流程一个/N个/全部均完整六点逐张提交，最多两路实际图像识别并行；全部结算后逐目标居中并复核结果照（两轴各≤3%）、各亮灯2秒关闭，正常结束回保存default_center。N为1～64成功目标数，不足N不能成功；失败候选、照片、灯光与回正分开报告。

无浏览器时语音先普通operator申请，核验本次位置/方向/安全范围可信，再按需开相机并有限等待fresh，创建/start后自己续operator与task lease。有效他方owner不抢占、不发idle_takeover、不隐式halt；未知位置禁动，不自动回中/伪造标定/扩大范围。停止、丢控制权或未知动作结果不追加返回；相机或任务写请求结果不明不自动重发。仅显式不运动拍照/相机控制不作为运动标定证据。

本轮未部署。若用户后续要求部署，先核对真实路由、机器与当前服务基线，读取实时任务/在途动作和相机/姿态状态；无安全维护条件时不擅自停止用户任务。备份原文件元数据/SHA、保护env、原中位/安全范围/灯光/媒体密钥，以及一致SQLite副本。仅重启最终确认必须加载变更的本项目服务；不覆盖或启停既有aibot，不借本功能隐式切换原麦克风服务。音频新固定短句先本地验证，再按用户授权安装匹配版本；不假定旧39条包已经包含新提示。

回退仅恢复同版兼容代码/配置，保留后续目标、照片、授权和课堂数据，不用旧SQLite覆盖当前状态。新count任务不得交给不认识N的旧执行器继续；保留新版只读查看或明确停止后重新选择，禁止静默当all执行。服务重启仍不恢复物理标定或任务，现场重新确认前未知位置禁动。

最终验收分层记录软件门禁、真实供应商、部署、USB收放音、相机/云台/实体灯、微信；任何层的成功不替代其他层。本次文档同步不触发真实相机/运动/拍照/灯光或供应商调用。字段与现场流程见 [API](API.md) / [独立语音合同](VISIBOT_STANDALONE_VOICE.md)。

---

## 历史 2026-11-22 v1.2 此前已部署

用户已另行授权立即部署并重启。公网/Pi视觉/Pi语音已重启、39条本地音频已安装，真实Pi→公网TTS/ASR成功，USB耳麦路由和原中位/安全范围保留。备份、精确作用范围与现场验收见[生产交接](../output/visibot-v12-deploy-20261122/STATUS.md)。下节为开发阶段历史交接。

## 2026-11-21 v1.2 增量交接

新模式、tide1.25音频包、设备语音授权及回退说明以 [VISIBOT_V12.md](VISIBOT_V12.md) 为准；[本轮报告](../output/visibot-v12-20261121/STATUS.md) 记录实际测试边界。当前USB耳麦、不切蓝牙；不在本轮部署或重启生产。以下历史部署步骤不覆盖新增模式/话术包，不能直接运行旧安装器替换整棵脏工作区。

## 2026-11-08最新：独立视觉语音与查找回正

## 2026-11-09 增量任务管理部署

本轮只更新Pi的visibot/vision_api/vision_runtime/vision_live/vision_client/visibot_voice及网页；token仅更新relay、schema和网页，保留其独立较旧schema模块其余内容。无运行任务/在途动作才能备份部署；只重启english-vision-web、visibot-voice、english-public，不操作aibot或visibot-cloud。原凭证、中位/安全范围、灯光配置、媒体密钥、数据库和图像保留。可导入小程序另交付，不自动发布微信。

本轮安装器、摘要、备份地址和仅代码回退命令见output/visibot-task-manager-20261108/STATUS.md。回退不恢复DB/媒体，不复活英语语音。视觉服务重启后必须现场恢复位置/预览，安装器不会自动运动或打开相机。


本节覆盖下文旧英语语音/单人脸流程说明。树莓派只运行 `visibot-voice.service`：仅“防空营长”及其视觉会话可授权指令。原 `english-edge.service` 停止、禁自启并归档移除，`pi/english_voice.py` 从生产源码移除；无课堂/聊天/turn/tick路由。历史课堂协议回归夹具仅留在tests，不部署。原课堂数据库和凭证保留，原aibot不操作。播报只复用已有云端 `/voice/speech` 合成，不发课堂回合。

新单目标使用 `framing_version=2, execution_mode=find_and_return`：目标描述或已上传物品参考图 → 六个中位相对位置（Y=+10°，X=-60/-40/-20/0/+20/+40°，仍限于现场确认范围）采样 → 线上最多2路并行分析 → 选高可信最居中目标 → 一次照片估算角度并在安全范围内调整 → 灯亮2秒关闭 → 回到本轮开始时已保存默认中位 → 完成。未找到则发 `search_failed`、提示“无法找到设定对象，任务结束”，回正后结束。线上失败和中可信结果分别标记，不伪称未找到或完成。没有实测FOV时仍显式采用名义投影，不保存为标定，不做最终实景复核/附加照片。

“你能否找到一个很帅的男人”快速映射匿名人脸；“帮我找到房间的花在哪里”保留物品描述交六张识图，不另做语言模型意图请求，不为未说数量追问，默认一个。“停止任务”等明确控制优先；否定查找不启动。头像不确认人物身份，参考图只用于物品。非唤醒状态环境语音不执行。新单目标网页/独立小程序/原视觉页均发送新模式，多目标与旧任务保持原合同，不擅自迁移历史。

空闲PC可转为观看，由语音申请控制权；运行/暂停/中断任务不被隐式停止。后台续控制权与任务双租约，失去控制权不抢回。回正仍受同代次、标定、范围与租约校验；停止、断线暂停、位置不确定或运动失败不追加回正。`returned_home`只表示运动指令完成，无编码器，真实朝向须现场验收。

交付、核验与回退见[本轮记录](../output/visibot-find-return-20261108/STATUS.md)。

# Visibot 增量部署与回退（2026-11-04）

## 2026-11-08：语音任务控制权补丁

只部署Pi的pi/vision_client.py与pi/vision_api.py；分别由english-edge与english-vision-web加载，需备份后重启这两个项目服务。token公共服务/云网关、原aibot不动。保护中位/范围、环境/密钥、灯光profile、照片/课堂库；只在无活动课堂/聊天、无视觉运行/在途动作时维护，不自动停止用户任务。服务重启不恢复相机或动作，现场先恢复准备再说目标。测试/备份/回退见[本轮记录](../output/visibot-voice-face-20261108/STATUS.md)。

## 2026-11-08最新：六点估算灯光收尾补丁

Pi仅部署geometry/runtime/visibot/网页，token仅网页；只重启english-vision-web/english-public。保留环境/密钥/灯光profile/中位-50/0/范围[-110,10]、[-5,20]及全部数据，无远程相机/运动/试灯/任务启动。已暂停/中断且无在途动作才允许维护；运行任务拒绝部署。新字段与网页/两套小程序同步，brain和中继合同原透传。测试/包/回退见[本轮交付](../output/visibot-estimated-finish-20261108/STATUS.md)。

## 2026-11-08追加：3%定位阈值补丁

Pi部署geometry/cloud/worker/runtime/visibot及网页，token仅网页；只重启视觉/公共服务。启动保护保留，中位-50/0、水平[-110,10]、垂直[-5,20]与灯光profile不改。部署只允许无在途动作且无运行任务；本轮已暂停任务允许安全维护，启动按原恢复逻辑记为已中断，保留目标与全部历史，不自动继续。无相机/运动/试灯/模型调用。备份代码、保护配置与一致数据库后安装，回退只恢复代码，不覆盖用户数据。包/服务/回退见[本轮交付](../output/visibot-three-percent-20261108/STATUS.md)。

## 2026-11-08人脸定位验收补丁

仅增量部署Pi的`pi/vision_runtime.py,pi/visibot.py,web/vision-control/index.html`与token网页；仅重启english-vision-web/english-public，原aibot/语音/云网关不操作。机器/旧代码摘要、空闲状态检查后备份代码、保护配置和一致SQLite副本；不修改中位/范围/凭证/照片/课堂数据库。无新增依赖、无本地模型、无远程运动/拍照/试灯。

规则：单个人脸v2以真实连续居中2秒/20帧完成定位并开灯2秒关闭，附加照片单独未复核；其他目标照片门保持。重启后位置未知，须现场恢复中位/已存范围并开启画面后重新开始旧失败任务。部署包、备份路径、服务核验及仅代码回退命令见[本轮报告](../output/visibot-face-acceptance-20261108/STATUS.md)，禁止旧数据库覆盖现有用户数据。

## 2026-11-08：完成判定/灯光增量

本轮只部署Pi的vision_worker/vision_runtime及网页，token只部署网页，备份/文件摘要保护和回退包位于`output/visibot-completion-20261108/`。不安装本地模型、不调整方向/范围/中位；额外备份原vision-light-profile.json。无活动任务时才重启本项目视觉与公共服务，不碰voice/gateway/aibot。服务重启仍须现场恢复已保存中位及安全范围并开启预览；不通过远程运动或灯光测试代替现场验收。

## 2026-11-08六点增量

本轮Pi更新geometry/runtime/worker及网页；token只更新网页，包和摘要位于`output/visibot-six-point-20261108/`。安装前检查无活动任务/在途动作，核对基线，备份代码、原中位、凭证、标定和一致数据库。水平范围仅因最新现场确认从中位±50改为±60（-110～10°），垂直和方向不变。只重启english-vision-web与english-public，不碰voice/gateway/aibot。重启后相机关闭、位置未知，留待现场恢复，不远程运动/拍照。回退只还原本轮代码及必要时原标定，不还原实时数据库/照片/凭证；路径和验证见本轮STATUS.md。

2026-11-08 Visibot小程序v1.1增量：绑定码、候选原子确认、照片精确管理与媒体生命周期、三页闭环。新增契约／兼容与迁移见 [v1.1说明](VISIBOT_MINI_V11.md)；本轮实现、部署、测试及待验收以 `output/visibot-prd-v11-20261108/STATUS.md` 为准。下文历史版本不覆盖本轮约束。

## 2026-11-07：线上视觉与 v2 页面（最新约束）

**本节为最新约束；下方为历史部署记录，不能照旧步骤新增本地模型。** 当前部署仅源码／服务／最小配置，不含ONNX/Caffe权重、不调用模型下载器或本地推理自检。注意：最后扫描观察图加密补丁已通过软件测试并部署token，Pi临时失联导致该单文件补丁未部署；主备识别版本此前已在Pi上线并核验，详见交付STATUS。

新主／备模型Key位于token `/opt/english-class/visibot-cloud.env`（0600），不替换课堂 `.env` 中原凭证；Pi同名文件只含网关URL与独立网关凭证。systemd drop-in仅给视觉owner加载该文件。私有网关绑定token Tailscale IP:19101，不改nginx、不公开端口路由。

本轮交付目录 `output/visibot-v2-20261107/` 的安装器、SHA256清单和STATUS为实际部署依据。安装前核验两端机器ID、实时任务／操作状态、课堂空闲及逐文件旧摘要；备份原中位、范围、灯光配置、.env、设备授权及任务库一致性快照。仅重启必要的english-vision-web、english-public、english-edge；新增visibot-cloud独立启动／开机自启。不启停原aibot，不自动开相机／回中／开始任务／拍照。重启后位置未知保护保持有效，须用户现场恢复。

回退只恢复本轮源码／服务配置，保留原及新增任务／课堂DB、照片、凭证、原中位与新媒体密钥。**若已产生VBE1加密媒体，禁止直接回退不支持解密的旧媒体读取代码。** 应先通过新版鉴权界面导出需要的照片，或保持新版只读媒体服务；不能把密文当JPEG返回。安装器对已有新密文阻止直接旧代码回退。机器上的历史本地模型未由本轮删除；新版执行链路不会加载它们。

独立微信工程使用touristappid作为导入占位，实际AppID、AppSecret、合法request/socket域名、隐私声明与订阅模板尚待配置。未配置不伪造登录／订阅成功。详见 `visibot-miniprogram/README.md`。

---

2026-11-06增量维护：两条旧相机自启已移除，视觉启动顺序独立于英语语音；缺USB耳麦会等待并自动恢复。网页拍照前须先开预览，详见 [维护与回退](VISIBOT_MAINTENANCE_2026-11-06.md)。以下保留11月4日部署基线。

本次已按用户授权完成软件开发、统一测试和增量部署。硬件运动、拍照和物理标定未执行；本次开机仍未标定，相机关闭。原始待确认计划中的逐阶段等待已被本轮明确授权替代。现场按 [测试清单](VISIBOT_FIELD_TEST.md) 操作，验收层次见 [交付报告](VISIBOT_DELIVERY_2026-11-04.md)。

## 1. 已核对的入口

| 用途 | 实际地址／服务 |
|---|---|
| 正式网页 | https://english.bkeel.com/vision/ |
| 家长范围 | 学生 `s001`、设备 `camera`，沿用原课堂家长凭证 |
| Tailscale设备备用页 | http://100.73.202.93:8765/ ，使用原设备控制凭证，与家长凭证不同 |
| 用户管理入口 | Mac连接 token：`ssh root@100.117.92.13`，然后在token执行 `ssh pi` |
| token的 `ssh pi` | `chs@100.117.92.13:6022` 的已有frp转发，已与Pi机器ID交叉核验 |
| Pi维护直连 | `ssh chs@100.73.202.93`，与上述转发为同一设备 |
| Public | token `/opt/english-class`，`english-public`，127.0.0.1:9100 |
| 学生brain | token `english-brain@s001`，127.0.0.1:9101；保留学生独立代码与数据 |
| Pi视觉／英语语音 | `/opt/english-class`，`english-vision-web`／`english-edge`，User=chs |

Mac本机同名 `ssh pi` 的配置经jason，是另一份配置；不能据此推断用户在token上的入口。jason未部署、未修改。token上另一个18090的 `english-brain.service` 也不是当前公网Public，本次未替换或重启它。

网页和小程序走现有HTTPS域名→Public→Tailscale Pi；手机正常使用不要求安装Tailscale。不新增公网8765监听。

## 2. 文件和配置范围

交付包为仓库 `output/visibot-20261104/visibot-deployment.tar.gz`，内部 `SHA256.json` 列出精确运行文件摘要，附 `install_visibot_incremental.py`。两端部署后的文件摘要核验见同目录 `pi-deployment-checks.json` 与 `token-deployment-checks.json`。

Pi运行文件：`pi/visibot.py`、`vision_geometry.py`、`vision_cv.py`、`vision_worker.py`、`vision_runtime.py`、`vision_assets.py`、`vision_client.py`、`vision.py`、`vision_lights.py`、`vision_api.py`、`english_voice.py`，以及网页HTML。Public安装 `english_class/public_api.py`、`vision_relay.py`、无硬件导入的 `pi/visibot.py`、`vision_geometry.py`、`vision_runtime.py`、`vision_assets.py` 和网页HTML。Public不运行摄像头worker。

实际Pi `.env`保留原凭证、BRAIN_URL及其他业务配置，仅扩展：

```dotenv
VISION_UNIFIED_CONTROL=1
VISION_DEVICE_ID=camera
VISION_OWNER_URL=http://100.73.202.93:8765
VISION_PYTHON=/opt/english-class/.vision-venv/bin/python
```

`.env`归属chs:chs、0600；音频继续使用原 `.venv`。未启用付费图像分析。

Public私有 `/etc/english-class/public.env` 增加 `VISION_DEVICES_FILE` 和专用设备凭证环境变量；凭证不进入包、网页、小程序或学生目录。`/etc/english-class/vision-devices.json` 为0600，只授权 `camera` 给 `s001`，上游固定 `http://100.73.202.93:8765`。同一授权设备的视觉资料由获权课堂共享，当前不是每个家长独立照片空间。

原s001脑端曾经通过公网域名调用Public `/internal/`，且服务器自身HTTPS回环握手超时。本次将其 `/etc/english-class/students/s001.env` 中 `PUBLIC_URL` 改为 `http://127.0.0.1:9100`，保留原brain/edge凭证，必要重启该脑端。Nginx目标域名配置增加 `/internal/` 返回404；原其他站点不变。家长凭证仍不能写进度或调用内部provider路由，brain凭证不能使用视觉中继。

## 3. 免费视觉依赖与真实模型

Pi系统Python3.13的OpenCV5已经移除本次原厂Caffe模型所需接口，不能只检查模型文件存在就报告瓶类可用。已独立安装：

```sh
sudo /usr/bin/python3 -m venv --system-site-packages /opt/english-class/.vision-venv
sudo /opt/english-class/.vision-venv/bin/python -m pip install 'opencv-python-headless>=4.10,<5'
```

本次实际为OpenCV4.14.0（wheel4.14.0.94），复用系统Picamera2/Pillow/numpy，未改原音频环境。未来重装先检查下列无硬件导入，不要用打开相机代替依赖核验：

```sh
cd /opt/english-class
.vision-venv/bin/python -c 'import cv2,numpy,PIL,picamera2; assert callable(getattr(cv2.dnn,"readNetFromCaffe",None)); print(cv2.__version__)'
```

原厂 `/home/chs/ugv_rpi/models/` 三份现有模型已校验复制到服务沙箱可读的 `/opt/english-class/models/vision/`：`deploy.prototxt`、`mobilenet_iter_73000.caffemodel`、`haarcascade_frontalface_default.xml`。保留厂商原文件。已用生产检测器和真实模型在全黑合成图上执行推理，均返回0；这只证明加载和推理通路，不能证明实物识别准确率。

## 4. 状态与数据保护

- 原默认中位 `/var/lib/english-class-edge/vision-home.json` 仍为X=-50、Y=0。部署前后SHA256：`8519f26418e588f55d10983684983e92ee5cf1dbada4c90da35c33f25c6a38ae`。
- 物理标定单独保存为同目录 `vision-calibration.json`，不会覆盖默认中位；服务每次启动都要求重新现场确认。
- 新任务库 `visibot.sqlite3` 与 `visibot-assets/` 独立于课堂库；原 `/home/chs/vision_images` 未清理。图像保留至有权限用户明确删除，不自动上传第三方。结束任务才可删除其图像，任务记录保留；活跃引用的参考图不可删。
- 单所有者与UART、相机锁分离。启动、健康检查、查询及恢复不运动、不拍照、不打开相机；不自动续跑。不要用多worker启动相同设备。
- 本次未停止原aibot，没有发送真实云台、拍照或灯光指令。重启范围只有视觉、英语语音、Public、s001脑端和必要Nginx reload；现场与微信验收单独记录。

## 5. 再部署方式

此安装器只针对已核验的这两台机器及现有拓扑，不是通用首次安装工具。先核对机器、服务、原中位、依赖与env可读性，确保备份路径尚不存在；不要整目录覆盖。Pi已核验machine-id写在安装器内，Public须显式提供token实际machine-id。

```sh
# 在Pi上，已安全解包至暂存目录后执行；备份路径必须全新。
sudo /usr/bin/python3 /path/to/visibot-deployment/install_visibot_incremental.py \
  --role pi --stage /path/to/visibot-deployment \
  --backup /opt/english-class/backups/visibot-NEW

# 在token上以root执行；使用token上的既有ssh pi读取原设备凭证。
python3 /path/to/visibot-deployment/install_visibot_incremental.py \
  --role public --machine-id 400ee9b212754b518d66f3ace394ee84 \
  --stage /path/to/visibot-deployment \
  --backup /opt/english-class/backups/visibot-NEW
```

安装器逐文件摘要校验、备份原内容/owner/mode/是否存在，env增量写保留owner，检查服务账户可读，失败恢复已备份文件。部署包不含模型权重、venv、原凭证或数据库；本机依赖/模型按第3节准备。不得把设备token或SSH登录信息复制到小程序。

## 6. 原始备份与回退

**两台机器各自的原始备份均为 `/opt/english-class/backups/visibot-20261104-r2`，root0700，含私有配置，不得公开下载。** 后续r3/r4/r5/r6是中间版本或单文件增量备份，不能当成部署前原始基线。原始备份manifest保存逐文件SHA256、owner和mode。

回退会重启相关服务；应在设备前先停止任务、关闭预览，等正在执行的硬件调用结束后再进行。使用交付安装器回退，**先token、后Pi**，使依赖新接口的公网入口先退出：

```sh
# token（root），使用当前已解包的安装器
python3 /tmp/visibot-deploy-20261104-r4/visibot-deployment/install_visibot_incremental.py \
  --rollback --backup /opt/english-class/backups/visibot-20261104-r2

# Pi（chs，sudo）
sudo /usr/bin/python3 /tmp/visibot-deploy-20261104-r4/visibot-deployment/install_visibot_incremental.py \
  --rollback --backup /opt/english-class/backups/visibot-20261104-r2
```

暂存目录如已清理，可从交付包重新解出安装器；回退函数本身只读取backup manifest。回退保留新任务库、照片、课堂库、当前默认中位和标定资料；新venv保留但原env恢复后不再引用。不会删除用户数据。回退后恢复旧手动控制版本，网页／语音可能分别维护位置，不应同时运动；需要现场确认后再回中。回退不会自动运动或自动拍照。

回退后检查 `systemctl is-active english-public english-brain@s001`（token）、`english-vision-web english-edge`（Pi）、HTTPS健康、原凭证和中位。此备份支持本次代码／配置回退，不是全机灾难恢复备份。

## 7. 部署期间问题记录

r2初次增量写Pi `.env` 时曾将owner变为root，导致英语语音服务读取失败并自动重启16次。已从备份恢复chs:chs/0600，修复安装器保留owner、增加以chs读取预检和失败回归。恢复后及后续必要版本重启后均再次核验就绪、active/running；最终快照见机器报告。未执行 `reset-failed` 清除历史，最终NRestarts=0是后续显式服务restart后的计数，不表示中间故障未发生。

硬件、真人收音与播报、微信手机端、生产家长凭证完整链路仍待现场验收；不能用本地替身或上述健康检查替代。


## 8. 2026-11-06 Pan-Tilt头灯增量修复

现场用户已确认硬件为独立双轴Pan-Tilt。本次仅部署 `pi/vision.py` 及状态目录 `vision-light-profile.json`（chs:chs、0600，内容 `{"protocol":"pan_tilt"}`）；头灯使用T41/SA，辅助通道SB保持0。UGV的T132/IO5仅适用于明确配置的UGV或原兼容默认。不要向未知设备轮流试发两种协议。配置无效时串口发送前拒绝。

灯光硬件子进程每次重新加载源码和profile，本次无需重启视觉或语音服务，因此现场当前位置不丢失。备份 `/opt/english-class/backups/visibot-light-20261106-095807`（root0700）记录旧源码、owner/mode和原profile不存在。真实统一owner开灯请求200/ok=true，物理亮灯待现场确认。证据见 [灯光状态](../output/visibot-light-20261106/STATUS.md)。

回退时先等待正在执行的硬件调用结束，并核对当前源码仍为本次部署摘要；将备份vision.py以原owner/mode原子恢复到 `/opt/english-class/pi/vision.py`，仅删除本次新建的 `/var/lib/english-class-edge/vision-light-profile.json`。无需重启，下次灯光调用恢复旧UGV行为。此回退是撤销适配，不承诺Pan-Tilt实灯能工作；不自动发灯光或运动指令。不要恢复旧整包或删除home、照片、数据库、.env。附可审查的单次回退脚本 [rollback_light.py](../output/visibot-light-20261106/rollback_light.py)，上传Pi后以sudo运行；遇到源码或profile已变化会拒绝覆盖。


## 9. 最新灯光配置：现场验证的A1/A2正向输出

第8节的T41尝试未点亮，属于历史记录。官方PT v0.9采用T132，但本机出现关灯短闪；用户已验证A1/A2正向输出能点亮。最终本机状态目录profile为 `{"protocol":"pan_tilt_a1a2_positive"}`（chs:chs、0600）。只可用于明确把该输出接到灯的独立云台，禁止应用于带轮底盘。

必须同时部署 `pi/vision.py` 与 `pi/vision_lights.py`，再写profile；硬件子进程每次加载，无须重启。显式开灯启动维持进程，关灯退出；不添加开机自动点灯任务。原视觉／语音开机启动配置保留，重启后仍要求现场标定，不自动运动。控制板原超时保护（官方默认3秒）保留，没有T136关闭保护或T900修改底盘配置。通用增量安装器PI_FILES已同步包含新helper；Public和客户端无新字段，无须更新客户端凭证。

本次备份与最终SHA、真实开关灯／进程退出核验、现场持续亮灯确认及可执行回退脚本见 [最终灯光交付](../output/visibot-light-positive-20261106/STATUS.md)。回退先通过owner关灯并确认灯光进程退出，再恢复这次备份的代码/profile，仅删除本次新增helper；无须重启。不要使用第8节脚本强制覆盖后续源码，它的摘要保护应拒绝不匹配版本。若再次发生串口竞争，先读取日志，不通过停止原aibot或全量重启解决。


## 10. 2026-11-06：待执行目标下的预览／标定准备修复

同步Pi `pi/visibot.py`、`pi/vision_runtime.py`、`web/vision-control/index.html` 与Public静态HTML。运行中的Python需要仅重启视觉服务；先快照当前位置、原中位、任务及数据库，保留原文件owner/mode和SHA。重启不自动恢复软件位置或物理标定。未开始目标保持queued，旧shutdown造成的纯保存／中断历史由迁移规则只恢复待执行；不自动开始。不要手工篡改数据库为running或completed。

实际Pi备份 `visibot-preview-20261106-111217`，Public备份 `visibot-preview-web-20261106-111148`；首轮备份 `visibot-preview-20261106-110916` 保留旧进程shutdown造成中断及自动源码回退的证据。回退只恢复对应代码及静态文件，不用SQLite快照覆盖后续用户操作。完整SHA、真实相机验证、局限与回退见 [本次交付](../output/visibot-preview-20261106/STATUS.md)。


## 11. 限定范围单目标模式增量部署（2026-11-06）

Pi同步`pi/vision_runtime.py`、`pi/vision_geometry.py`和网页；Public也须同步这三份文件（中继进程使用同一个CalibrationInput），只重启english-vision-web与english-public。部署前保存实时姿态、原中位摘要、任务快照；备份原文件元数据及Pi任务库一致性快照。保留.env、设备授权、原照片、课堂库和灯光profile，不重启英语语音/原aibot。部署不自动开启相机、回中、确认配置或执行任务。

交付目录`output/visibot-bounded-20261106/`提供独立构建的小程序、精确摘要与`install_bounded.py`。安装器在对应主机用`--role pi|public`验证机器ID和旧摘要，增量备份后安装；`--rollback <本机备份绝对目录>`仅恢复本轮三份源码，并重启对应服务，不恢复数据库快照。恢复旧版后限定模式配置不再有效，完整标定保护仍在；必须现场重新确认，不用运动验证回退。实际备份目录、服务及摘要结果以同目录部署核验JSON为准。


## 12. 分阶段速度增量优化（2026-11-06）

交付`output/visibot-motion-phases-20261106/`。两端仅同步vision_runtime.py、vision_geometry.py和HTML，分别重启english-vision-web/english-public；语音不重启。部署前快照暂停任务、实时姿态、范围配置与原中位；暂停任务重启后按既有规则标中断，不自动续跑，不删除观察图/照片。原范围profile保留max_step2；用户回中和重新现场确认后才采用max_step10。提供同目录install_phases.py及SHA256.json，回退只恢复本轮三份源码、不恢复数据库、不写中位/标定，具体绝对备份路径以STATUS.md和两端deployment-checks为准。


## 13. 任务准备提示与按钮状态（2026-11-06）

交付目录output/visibot-readiness-ui-20261106。本轮Pi和Public只替换web/vision-control/index.html；路由按请求读静态文件，无需重启任何服务。安装器逐文件摘要/机器ID核对并备份owner/mode，再原子替换；只读核验PID与Pi姿态、范围、本次确认不变，不发送硬件或任务写请求。小程序重新独立构建，API不变。回退仅恢复对应HTML，不重启、不还原任务库或设备配置；实际备份绝对路径见同目录STATUS.md。


## 14. 人脸检测及任务管理增量更新（2026-11-06）

交付目录output/visibot-face-feedback-20261106。Pi仅更新visibot.py、vision_runtime.py、vision_api.py、vision_cv.py、HTML及YuNet ONNX/MIT许可；Public只更新共享契约visibot.py、vision_runtime.py与HTML。先校验两端旧摘要、备份任务库与当前姿态/原中位/范围/.env/灯光配置，再只重启english-vision-web、english-public，原aibot与英语语音不重启。新增模型不需要下载/调用付费服务，固定SHA见交付目录SHA256.json。

重启清除位置就绪和本次范围确认，不自动回中/开相机/续任务。现场重新回中、开预览、确认原较小安全范围后，已停止任务可直接重新开始。安装器install_feedback.py支持--role pi|public和--rollback绝对备份目录；回退仅恢复本轮文件并移除本轮新增模型/许可，重启对应服务，不恢复旧数据库/照片/凭证。实际备份路径与核验见同目录STATUS.md。


## 15. 参考图保存与就近反馈（2026-11-07）

交付output/visibot-reference-flow-20261107。Pi只原子替换HTML，不重启，不改变现场相机/位置/范围确认；Public同步HTML及vision_relay.py固定安全提示白名单，只重启english-public。部署前校验机器ID与旧SHA，备份原文件元数据并保存Pi只读姿态/任务/参考图状态，保留原凭证/照片/课堂库。小程序独立重新构建，无客户端凭证。回退只恢复本轮文件，Public相应重启；Pi不重启，实际备份路径与核验见本轮STATUS.md。

## 2026-11-08公网预览防积压

只增量部署 `english_class/vision_relay.py` 与 `web/vision-control/index.html` 到token，并备份后重启english-public。无需重启Pi视觉/语音或云网关，Pi相机和当前位置保留；独立小程序消费确认更新另行导入。没有改nginx超时或凭证。回退只能还原本补丁前同版v1.1两文件，不还原旧媒体/授权库；具体核验和恢复脚本见 `output/visibot-preview-lag-20261108/STATUS.md`。

## 2026-11-08目标启动增量

本轮Pi仅部署vision_cloud.py、vision_worker.py、vision_runtime.py及直接网页；token仅部署取景网页。部署前校验机器ID、文件基线、无活动任务／在途动作，保存中位与原配置、任务库和原文件，补装主服务虚拟环境Pillow（requirements.txt运行依赖），仅重启english-vision-web和english-public。原aibot、英语语音与网关保留。视觉服务重启不打开相机、不恢复任务或软件姿态：现场使用主界面“恢复中位与已保存安全范围”，随后配置目标并开始。安装器、摘要、备份和核验见本轮STATUS。

### 2026-11-09 Bluetooth/table incremental update

Pi scope: `pi/vision_bluetooth.py`, `pi/vision_api.py`, `pi/visibot_voice.py`, `scripts/wait_english_audio.py`, web HTML. Token scope: `pi/vision_bluetooth.py` (strict shared schema import), `english_class/vision_relay.py`, web HTML. Existing BlueZ, PipeWire, wireplumber, libspa-0.2-bluetooth, pulseaudio-utils are required; use same user runtime `/run/user/1000/pulse/native` as chs. User linger was already enabled. Enable/start bluetooth.service for USB hotplug; do not alter disable-bt/UART configuration or reboot. Generic installations must run voice/web with access to the same user Pulse server.

Keep global ALSA defaults and original USB selection. No new API keys. New vision-audio.json mode0600 belongs in StateDirectory. No audio routing is selected at deployment. Validate daemon and authenticated GET only, never scan/pair/play remotely. Read the output/visibot-bluetooth-table-20261109 report for scoped backups, hashes and rollback. Rollback restores code and prior BlueZ service state only, not classroom databases/media. If a Bluetooth route was selected later, restore original audio from the new UI before rolling back.

现有服务ProtectHome会隐藏/run/user，必须应用 `deploy/visibot-bluetooth-audio.conf` 到两个服务的drop-in（当前chs UID1000），daemon-reload后重启；新装环境请按实际UID调整并确保同用户PipeWire服务/linger。增量包audio-bridge目录提供本机受保护安装与回退。部署后nsenter真实挂载环境pactl枚举通过，不以SSH环境可用代替服务可用。
## 2026-11-24：预览限流已部署（小程序待发布）

本轮预览优化已按用户“立即部署”上线，Pi更新3文件、公网更新2文件，仅重启视觉/API服务；语音服务、业务数据和配置保持。[部署证据与备份](../output/visibot-preview-flow-20261124/DEPLOYED.md)。协议、兼容顺序和回退步骤见 [VISIBOT_PREVIEW_FLOW.md](VISIBOT_PREVIEW_FLOW.md)。刷新网页后需重新开启预览，运动任务前现场确认位置与安全范围；本轮未自动操作设备，微信版本尚未发布。


## 2026-12-02 开机位置自检

已配置且启用位置反馈自检的 PT 云台，重启后自动读取实际舵机角度并校验已保存范围，通过后可直接语音使用；不自动运动或恢复旧任务。新增 `startup_check` 状态字段、故障语音及两端显示，配置与验收边界见[开机自检](VISIBOT_STARTUP.md)。


### 语音上传恢复（2026-12-02）

ASR 上传由专属 Nginx 路径完整接收后再送入应用，Pi 转写/解析/动态播报复用连接；仅连接失败或明确上传 408 共用最多两次尝试，不重试不确定上传或物理动作。配置、故障区分及验收见[语音上传与连接恢复](VISIBOT_ASR_UPLOAD.md)。
