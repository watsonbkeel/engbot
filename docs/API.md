> 2026-12-02 音量修正：MCP01的PCM,1是总音量，现按USB描述符关联总音量与左右声道；接口字段不变，旧output_id需刷新。见[音量说明](VISIBOT_VOLUME.md)。

## 2026-12-09 刷新任务兼容增量（Pi已部署，公网可选组合待同步）

`ControlInput.action=stop`可携带已有可选字段`expected_generation`（严格正整数）；该组合不接受`expected_revision`。Pi在写事务内重检语音轮次及任务generation，变化则409，不停止新轮次。原不带条件的停止和`cancel_unstarted`合同保持。源码中的公网家长/小程序鉴权中继使用同一模型验证并透传；公网生产尚未部署这个可选组合，客户端现有停止请求无需变动。

Pi新增`POST /api/startup-check`，无业务正文，沿用设备Bearer、匹配设备及`X-Vision-Client`；要求当前有效operator、无未结束任务/在途动作、启用`pan_tilt_feedback`。成功/检查失败返回现有Runtime状态结构，由`startup_check`和`execution_ready`表示结果；401未授权，409占用/不支持。它只重新读取真实位置，不开相机、运动或改写配置。旧语音、停止、控制端变化、服务关闭时迟到反馈不恢复ready。`GET /status`不触发复查。

该入口只由Pi本机语音刷新使用，不发布公网中继，不注册课堂brain路由，不增加provider权限。两套小程序及网页继续显示已有状态字段，无新增API响应字段。语音刷新是“条件停止→收尾→关灯→复查→安全回中→等待新目标”，不创建历史暂存目标。细节、音频兼容及部署范围见[刷新任务](VISIBOT_REFRESH.md)。

## 2026-12-05 语音空闲20秒收尾（无新增接口字段，已定向部署）

Pi语音客户端在20秒等待窗口到期后，只对自己仍在监控且仍持有控制权的同一任务调用现有`POST /api/tasks/{id}/control` stop；任务或控制端已变化时不发送停止。它用现有任务详情与`GET /api/status`等待终态、`operation_in_progress=false`及灯光收尾确认，再通过普通`POST /api/operator`申请控制权，必要时用现有`POST /api/commands`先关灯、后回保存中位。回中要求`execution_ready/calibrated`可信，当前位置和`default_center`都在现有calibration范围内。没有takeover、任务恢复、动作重放、新路由、新字段或brain/parent权限变化。

Pi端已按上述合同定向部署，仅重启语音服务；接口服务未重启。部署证据见[记录](../output/visibot-idle-timeout-20261205/STATUS.md)。

## 2026-12-01 目标解析连接重试（已定向部署）

> 2026-12-02 音箱音量：网页和防空营长小程序新增 0–100% 调节、实际音量回读与独立鉴权；完整接口、部署和验收说明见[音量控制](VISIBOT_VOLUME.md)。

目标解析仅在ConnectError/ConnectTimeout时自动再试一次，两次共用25秒总时限；其他错误不重试。无API字段变化，不重放任务或设备动作。独立部署范围与测试记录见[连接重试说明](VISIBOT_INTENT_CONNECT_RETRY.md)。

## 2026-11-26 最终照片有限复核（本地开发，未部署）

最终照片未识别、关联不明确、图像质量或服务失败时，原地最多3次新照片复核；两次纠偏上限、45秒总预算、两轴3%居中及亮灯2秒保护保留。模型等待可取消，迟到结果不提交动作且保留真实并发占槽。网页/两套小程序同步具体阶段和“一个”与数量选项冲突拦截，语音明确失败原因。接口增量、brain边界、测试与部署说明见 [最终复核合同](VISIBOT_FINAL_RECHECK.md)。

## 2026-11-24 语音连接复用与单目标就近搜索（本地实现，未部署）

明确目标数量为1的新任务先检查当前朝向及邻近位置，验证成功可提前结束；多个/全部及旧version2恢复仍按六点流程。两轴3%结果照复核、亮灯2秒关灯、保存中位回正及停止/代次保护保留。Pi语音与公网供应商语音连接按进程/应用生命周期复用。输出的version3检查点、阶段、客户端和部署合同见 [VISIBOT_SINGLE_VOICE_SPEED.md](VISIBOT_SINGLE_VOICE_SPEED.md)。

## 2026-11-24 语音条件交接与微信自动连接（已授权部署，微信Secret待配置）

新增严格旧任务ID/代次的交接收据、当前轮次开始时间，以及小程序独立前台双续约。普通目标不抢占；明确取消后仍须等待旧动作及关灯收尾，再做原位置/画面安全检查。微信首次验证已有连接密码后绑定真实微信身份，后续静默续登；撤销原凭证或设备授权即失效。

[完整接口、安全边界、客户端与部署合同](VISIBOT_VOICE_HANDOFF.md)。本轮全量1646项Python＋10子测试、287项Node通过；新增口令与连接隔离修复不新增API字段，课堂brain仍不注册视觉交接或微信会话入口。独立小程序AppID已设置为wx60bd0dd3be4da726，公网对应Secret待配置。最终交付、部署范围和实体验收边界见[11月24日STATUS](../output/visibot-goal-completion-20261124/STATUS.md)，随后已获用户授权完成公网/Pi部署，三服务正常；实体动作/微信真机仍待验收，见[DEPLOYED](../output/visibot-goal-completion-20261124/DEPLOYED.md)。

## 2026-11-23 网页续约调用修复

无新增API字段。前台网页独立使用已有GET status、POST operator `{renew:true}` 和POST active task lease `{expected_generation:N}`，先确认当前有效持有者再续同轮任务，不发送takeover/普通claim或start。查看历史任务不改变续约对象。WS掉线与HTTP状态回退可并存；真正断连或隐藏仍触发原30秒保护。[本轮报告](../output/visibot-return-home-20261122/STATUS.md)。

## 2026-11-22 语音恢复与未启动目标条件清理（已测试并部署）

最终1431项Python＋10子测试、234项Node通过；公网/Pi已定向部署重启，65段本地音频激活，在线条件续约与释放验证通过。[本轮报告](../output/visibot-owner-recovery-20261122/STATUS.md)。

现有设备和授权公网任务控制接口新增内部恢复动作 cancel_unstarted。正文为 `{"request_id":"唯一请求编号","action":"cancel_unstarted","expected_generation":1,"expected_revision":1}`，两个条件取本轮新建响应的 generation 与最后事件 sequence，均为必填严格正整数。仅此动作接受这两个 control 条件；旧控制请求保持兼容，不增加小程序按钮。

仅对 queued、generation=1、全部历史只有一个 created 事件、版本完全匹配且全局无任务/手动在途动作的原始目标生效。在 owner 锁和数据库事务内标 stopped、generation+1，追加 cancel_unstarted 事件并保留目标与历史，不调用硬件停止、不删除数据。任何 started、编辑、暂停/恢复、重启或其他事件均拒绝；用户编辑后即使提供最新版本也不清理。冲突409；同一request_id幂等返回原结果，不会取消后续用户编辑的新一轮。

此动作必须有当前 operator，绝不沿 stop/takeover 紧急停止豁免；锁内再次检查控制端与 Voice-Epoch。语音只能清理本轮成功 POST create 后拿到的新 task_id，不能清理已有待执行或结果不明的任务。公网沿原 parent/mini-session 与 student/device grant 校验，复用 ControlInput；不增加课堂 brain 或内部 provider 权限。

`POST /operator`（设备为 `/api/operator`）新增严格布尔 `renew:true`，与 takeover/idle_takeover/release 的 true 值互斥。只原子延长仍未过期且属于请求者的租约30秒；已过期或他方持有时200返回当前 operator view，不新授予、不延长、不接管。新任务仍用普通 `{}` claim。WebSocket 可发 `{"type":"claim","renew":true}`；任务 heartbeat 使用同一原子 renew，避免先读状态再 claim 的竞态。

`POST /tasks/{id}/lease`（设备加 `/api`、公网沿原设备前缀）支持可选 JSON `{"expected_generation":1}`，严格正整数。带条件时必须代次匹配且任务仍 running，否则409且不延长；省略 body 或 `{}` 兼容原网页/小程序。设备在 owner/operator 锁内重检身份、Voice-Epoch、任务代次与状态再续任务租约，公网透传可选条件。WebSocket heartbeat 也可带 expected_generation。旧监控不得续约同一 task_id 的重启新轮次。

## 2026-11-22 空闲控制权修复（已测试并部署）

观看网页/小程序不自动占用云台。明确操作前才申请控制权；普通操作结束且没有未结束任务或在途硬件动作时释放。正常任务返回保存中位并完成收尾后成为终态，释放任务占用；暂停、停止收尾、返回中或结果待确认不能因当前位置恰好等于中位而伪装成完成。语音继续遵守不抢占真实控制端。

设备及已有授权公网 `/operator` 增加严格布尔 `release`；`release=true`不能与takeover/idle_takeover同时为true。释放仅针对当前请求者自身，无任务/在途动作时才生效；别的客户端请求不能释放现有owner。无额外课堂brain路由或内部provider权限，parent/mini仍按原学生/设备grant鉴权。客户端完成清理只做best-effort，不因释放失败重放拍照、移动或任务写操作；自然过期仍保留。

现场问题与证据见[诊断](../output/visibot-idle-owner-20261122/DIAGNOSIS.md)。最终全量1318项Python＋10子测试、234项Node通过；公网与Pi已定向部署并重启，真实控制权释放/再次申请验证通过。详见[交付报告](../output/visibot-idle-owner-20261122/STATUS.md)。重启后须现场确认位置和安全范围，实体运动未代验。

## 2026-11-22 部署完成

已按用户“重启”授权部署并重启公网API及Pi视觉/语音服务；真实解析接口、USB麦克风连接、56段音频已核验。当前位置仍须现场确认，未自动操作相机、云台或灯光；微信小程序未发布。[部署证据与验收入口](../output/visibot-natural-voice-20261122/DEPLOYED.md)。下方“待部署/未部署”属于本次部署前的软件阶段记录。

## 2026-11-22 软件验证完成：自然语义目标、指定数量与独立语音

**状态：软件测试通过、待确认部署；1266项Python＋10子测试、223项Node通过，21条语义场景通过（18次真实模型调用）。硬件/真实麦克风及微信仍待现场验收。** [本轮交付报告](../output/visibot-natural-voice-20261122/STATUS.md)。 早期“相机关闭时只提示手动开预览”的 camera guidance 方案由本节按需开相机流程取代；开机、GET、登录和打开页面仍不自动开相机或运动。

### 目标数量与完成摘要

现有设备 `POST /api/tasks`、`POST /api/tasks/{task_id}/edit` 及公网 `/api/vision/devices/{device_id}/tasks[/{task_id}/edit]` 共用 `TaskInput/TaskEditInput`，新增可选 `target_count`。编辑仍为完整目标替换，不隐式启动。

| 请求 | 含义 |
|---|---|
| `quantity=all`，省略或 `target_count=null` | 计划范围内全部匹配目标；不能保证采样间隙或遮挡外全覆盖 |
| `quantity=single`，省略、null 或 `target_count=1` | 一个成功目标；新输入规范为1 |
| `quantity=all,target_count=N` | 指定N个成功目标，N为严格整数1～64，仅支持 `framing_version=2,execution_mode=scan_then_align` |

布尔值、数字字符串、小数和越界数量拒绝；single与大于1的数量冲突拒绝。历史缺少count的目标不自动迁移，原single/all和恢复检查点语义保持；编辑从N改为全部可显式传null清除旧上限。明确start/restart使用当前新流程，resume保留旧模式和检查点；控制请求不接受独立数量覆盖。

```json
{"request_id":"find-two-phones-001","description":"桌上的手机","target_kind":"other","quantity":"all","target_count":2,"match_mode":"category","framing_version":2,"execution_mode":"scan_then_align"}
```

所有新流程都先完成六点采样及六路结算：每张拍完立即提交，最多两路真实图像识别与拍摄重叠；六张收齐后统一关联、去重、选择目标，再逐个对准并复核同张结果照片（两轴居中误差各≤3%），逐目标提示灯亮2秒后关闭，正常收尾回已保存 `default_center`。一个或N个均不提前省略六点。指定N以成功完成目标计数，失败候选可继续尝试；成功数不足N时 `state` 不能为completed、`outcome` 不能为success，已有成功保留为部分结果。满足N后不继续处理多余目标。停止、失去控制权或位置不可信不追加回正动作。

`result_summary` 和新流程finished事件新增兼容只读字段：`requested_count`（null表示全部）、`remaining_count`（指定数量时为max(0,N-succeeded)，全部为null）、`count_satisfied`。`failed`仍统计失败尝试，不能用它反推还差几个；满足N可保留此前失败尝试。`count_satisfied`只说明计数满足，不能替代任务终态、灯光或 `returned_home` 证据。完成依据仍为 `paired_verified_photo`，历史 `returned_origin` 不等于新流程返回保存中位。

网页和两套小程序提供全部/一个/指定数量，编辑回填N并可清除；通用文字入口默认other，人脸/人体须明确选择。设备响应的需求、已完成与尚差数量独立于照片失败、灯光状态和回正状态显示。

### 设备专用自然语义接口

`POST /api/vision/devices/{device_id}/speech/intent`，JSON正文仅 `{"text":"帮我看看桌上那两部手机"}`；text为非空字符串1～1000字。认证与现有speech/asr、speech/tts相同：`Authorization: Bearer <该设备映射token>` 加严格匹配的 `X-Vision-Device`。**不使用student_id鉴权，不接受家长、课堂brain或微信会话凭证替代设备token，不代理到Pi。** 服务端只返回结构，不创建目标、开相机、申请控制权或执行动作。

```json
{"intent":{"description":"桌上的手机","target_kind":"other","quantity":"all","target_count":2,"match_mode":"category","framing_version":2,"execution_mode":"scan_then_align"},"provider":{"backend":"server_llm","model":"<服务端已配置模型>"}}
```

普通语音不要求固定“找/寻找”动词；对象、位置、外观与明确对象数量由真实服务端模型抽取。对象数量与“拍两张照片”不同，后者不能变成两个对象；未说数量按all。模型任务只允许other/person/face/bottle/red_balloon，普通找人是匿名人体person，明确人脸才是face；参考图选择沿既有流程。语义层一个规范single/1，多于一个规范all/N；不明确、越界或冲突请求澄清。普通闲聊返回 `intent:null`，需澄清返回固定 `intent.clarification`。否定/取消、显式控制和严格手动角度由确定性原文规则处理；模型不能生成运动角度、控制权/租约、任意URL或动作链，Pi再次严格校验结构。模型故障不回退为本地猜测任务。

模型内部指定数量须返回原文 `count_text`，经严格数词、对象名及照片张数排除校验后剥离，不是公开请求/响应字段。明确数目但证据缺失时澄清，不能放大为全部；未指定对象数量不接受模型擅自单个。引用/假设/元语言句先安全过滤，合法目标词带引号仍可解析。语义请求发送 `thinking={"type":"disabled"}`、max_tokens=800，禁止默认思考耗尽JSON预算；服务商须支持该参数，错误不静默降级。

返回 `Cache-Control: private, no-store`。正文/额外字段校验失败422；缺凭证401、设备不匹配403；沿用每设备2路/服务总4路并发限制，超出429。未配置/调用失败/无效模型结构为503（如 `IntentNotConfigured`、`IntentUnavailable`），不作为“没有找到目标”；服务操作总时限30秒、供应商请求25秒且响应≤16KiB。服务端 `VISIBOT_INTENT_BASE_URL/API_KEY/MODEL` 仅在受保护环境配置；未设置时继承现有Providers的LLM配置，显式空值会使对应配置不可用。

### 独立语音、透传与权限

明确唤醒后：云ASR→语义结构校验→普通operator申请→本次开机位置/方向/安全范围核验→需要时仅一次相机开启请求→有限等待新鲜画面→创建并start。语音自己监控，每轮先续operator再续task lease，不依赖浏览器页面或视频ACK；有效他方owner占用时不发takeover/idle_takeover、不停止旧任务、不抢回。未知位置禁止运动，不自动回中或写标定；显式单次拍照只需相机/新鲜画面与控制权，不伪造运动标定。开启相机明确失败、结果不明或等不到fresh均不继续建任务，不自动重发写请求。停止和会话代次检查优先，迟到ASR/语义/相机回调不能重启旧任务。

Public中继继续使用同一TaskInput/TaskEditInput校验并 `model_dump()` 透传count，响应task/summary原样传回；parent或设备绑定的mini-session仍须核对凭证所属student_id、角色及设备grant。课堂 `english_class/brain_api.py` 没有新增视觉或speech路由，不消费上述状态；brain凭证不能调用设备意图服务，parent仍不能写学习进度或调用 `/internal/`。不公开内部provider路由，不向学生目录/Pi/小程序放供应商密钥。部署顺序与独立语音边界见 [部署说明](VISIBOT_DEPLOYMENT.md) 和 [独立语音合同](VISIBOT_STANDALONE_VOICE.md)。

---

## 2026-11-21 Visibot v1.2 增量合同

2026-11-22侧边模块：普通语音找人新建 `target_kind=person, description=人体`；明确人脸才为 `face/人脸`。Pi解析已部署，网关新增详细提示仅完成本地开发，线上继续使用已有person人体能力。直接复用已有类别和 `scan_then_align`，不增加字段、路由或权限，brain/网页/小程序原样透传；历史目标和手动选择不变。详见[人体判断合同](VISIBOT_PERSON_BODY.md)。

2026-11-22语音会话修复不新增API字段、路由或权限：设备端命令未解析/需澄清，或非纯唤醒的ASR空结果/故障后，提示一次并关闭本轮监听，重新唤醒后再接收命令；纯唤醒空识别仍不重复ACK。精确固定播报回声忽略；空白/低置信尾段不取消待识别命令。新模式、停止及Voice-Epoch合同保持，brain/网页/小程序无需新增字段，原有测试继续覆盖。详情见[语音修复交付](../output/visibot-voice-repeat-20261122/STATUS.md)。

2026-11-22结果照复核补充：公开入口/输入合同不变；内部目标与证据可含region_features/latest_evidence，成功照片可含photo_match_basis。photo_rejected补充reason、quality、matched_candidates和候选几何/外观/像素诊断。网页/两套小程序继续依据原有verified、centering_error与灯光字段显示，brain仍原样透传，无新增授权或动作入口；3%与2秒条件不变。像素证据仅在云端已检测区域之间比较。

2026-11-22最新：`TaskInput.execution_mode` 与 `ControlInput.execution_mode` 新增 `scan_then_align`，要求 `framing_version=2`，默认新 UI/语音为 `quantity=all`。六点逐张提交、最多两路真实识别并行，全部结算后汇总并逐目标居中拍照/开灯2秒，最后回保存中位。`task.paired_scan.version=2,schedule=scan_then_align`；完成证据仍为 `paired_verified_photo`，回正用 `returned_home`。仅显式start/restart可升级，resume不携带升级模式。阶段、事件、范围受限诊断和原子照片恢复元数据见[新接口合同](VISIBOT_SCAN_THEN_ALIGN.md)。没有新增路由或权限。

保留 `execution_mode=paired_scan_as_you_go`（framing_version=2），其 version1 扫描组/点游标及 `returned_origin` 仍表示旧双图即处理流程。旧API默认standard、历史find_and_return及snapshot_estimated不变。照片兼容centering_error/verification_status，并保留分轴centering_error_x/y；paired_signal_settled单独表达提示灯结果。

设备专用 `POST /api/vision/devices/{device_id}/speech/tts` JSON `{text}` 最多16字符；`/speech/asr` 为原始 `audio/wav` 请求体，16kHz/16bit/mono、0.1–20秒、≤640044字节。两者必须使用匹配设备 Bearer 和 `X-Vision-Device`，无需 student_id；家长/微信/课堂brain凭证均无该权限，`/internal/` 继续不公开。ASR响应含 text/provider/request_id/duration_ms/confidence，DeepSeek缺置信度为 null。TTS响应完整16kHz PCM WAV；新配置与课堂年级语速无关。Pi语音写owner请求可带X-Vision-Voice-Epoch，先验证设备凭证，再按同一X-Vision-Client记录单调轮次；在owner状态/硬件队列内重检旧请求，旧命令不能在更新的语音停止后重新启动任务。

蓝牙状态兼容保留 audio_ready，新增 output_ready、microphone_ready（原麦未验证时 null）、active_profile。A2DP不提供输入，monitor不算麦克风。具体数据、边界与配置见 [v1.2说明](VISIBOT_V12.md)。课堂 brain/API、词库、凭证及进度合同不因本次改动扩权或恢复退役语音入口。

## 2026-11-08最新合同：快速查找回正

## 2026-11-09 任务管理补充（优先于历史说明）

- `POST /api/tasks/{id}/edit`，公网对应 `/api/vision/devices/{device}/tasks/{id}/edit?student_id=…`。只允许原有家长或视觉设备鉴权及operator，不开放internal。输入为完整TaskInput加严格正整数 `expected_generation` 与 `expected_revision`（最后事件sequence，不是事件条数）；request_id幂等。只可编辑queued/stopped/completed/failed/interrupted，且没有其他未结束任务或在途动作。冲突返回409；运行任务先停止，编辑不会隐式停止或运动。
- 编辑原子归档previous_goal/targets/photos/state到edited事件，清空本轮目标，generation+1、queued。旧照片、记录不删除；edited和restarted都划分新一轮。删除仍为control.action=delete，逻辑移出列表，图像删除须另行显式操作。
- ControlInput可选 `execution_mode=find_and_return`，仅允许start/restart；单目标显式选择后，执行前验证六点安全条件，原子将目标升级到framing_version=2并记execution_upgraded。网页、两套小程序及语音已选任务启动统一携带；resume不改变当前执行流程。旧任务历史不会在部署时批量改写。
- `/operator`可传严格布尔 `idle_takeover=true`（与takeover不能同时true）。原控制端续约或设备无运行/暂停/中断任务且无在途动作时才允许交接；新建/编辑后尚未执行的queued轮可准备和交接。不自动停止运行任务。
- 执行器退出后清除旧observation的phase/目标/误差及task lease；无未结束任务时释放operator。待命预览保留；完成后新任务须明确启动。停止／失去租约时不追加物理回正。
- brain未增加独立任务编辑入口，继续使用统一owner与parent relay；无额外识别provider调用，也未添加模型或密钥字段。


POST视觉 `/tasks` 的共享 `TaskInput` 新增可选 `execution_mode: standard | find_and_return`，默认standard，旧客户端/历史目标行为不变。find_and_return只允许framing_version=2且quantity=single；所有现有target_kind（包括other和物品reference）支持。无新公开路由；brain相关路由/公共中继通过同一TaskInput同步验证并透传，课堂内部权限不改变，Pi/公共端须一起部署。

新增设备本轮事件 `search_failed{failure_type:not_found|recognition_unavailable|uncertain, reason, success:0}`、`returning_home{destination:[x,y]}`、`returned_home{pose:[x,y]}`。最终finished在回正后记录，包含returned_home=true；返回运动失败仍记失败，不伪称回正。result_summary.returned_home按本轮真实事件派生，snapshot_estimated适用于新模式全部类别；目标pose仍是估算对准位置，与最终中位分开。线上识别失败outcome=failed，不是not_found；只有六张成功分析后没有目标才not_found。低可信快速模式不再进入候选选择，而是明确无法确认并回正。灯失败沿原独立completion_signal报告。

网页和两套小程序同步发送模式并显示回正，未找到弹窗每任务轮次一次；语音播报同一owner事件。单纯保存目标仍不执行；显式“保存并开始”或视觉唤醒目标才启动。设备未就绪明确不开始。

# 接口约定 · v0.3.4

## 2026-11-08：设备端空闲控制权转移

Pi本地`POST /api/operator`增加可选严格布尔idle_takeover，不能与takeover同时为true。默认{}和旧takeover语义保留。idle_takeover只在持owner锁、无在途动作且没有已开始未结束目标时允许切换到X-Vision-Client；从未开始queued可换，运行/暂停/中断/等待确认拒绝409，不自动halt。当前owner同ID可直接续约。返回原operator/occupied/controller/remaining_seconds，不新增响应字段。

此字段仅语音到Pi设备端使用；公网brain/家长中继和小程序不主动发送，原公共operator仅takeover合同保持，网页/两套小程序原观看/接管/准备流程兼容。语音先领取空闲控制权、校验准备、再建同一framing_version=2任务，监控先续operator再续task lease。409播报固定安全指导“设备占用、先停止现有任务”，不回放设备原文/凭证。未就绪明确未开始，结果不确定不自动重发。人脸含“拍照”的口语依旧采用用户最新六点估算流程，不额外改回旧照片复核/最终拍照，播报如实说明。

## 2026-11-08最新：照片估算完成合同

仅v2/face/single六点策略改为照片估算目的角度后直接调整、亮灯2秒关闭。`result_summary.completion_basis`新增`snapshot_estimated`，`estimated`为有本轮事件/目标对应证据的完成数，合计进入succeeded；positioned仍只计历史live_centered_2s，photos_verified不将估算当复核。历史成功/失败保持原依据。输入与公共路由不变；brain/语音/公共中继原样透传，客户端同步展示“估算定位完成、未实景复核”。

目标新增`estimate_verification`，completion_basis=snapshot_estimated、photo_status=not_requested。`six_point_selected.requires_fresh_reobservation=false,completion_basis=snapshot_estimated`；新事件snapshot_estimate和estimated_position_reached（运动指令返回后）同一proof：target_id/sample_index/source_sequence/snapshot_captured_at/snapshot_age/source_pose/source_box/offset/destination/method/fov_measured/projection_degrees/live_verified=false。source_box来自实际六点源照片。snapshot_age限0～120秒，安全范围内只执行推算绝对目的地，按原限制分段，不另行实景对准。phase=estimated_move可带estimated_pose；随后completion_signal沿用2秒开关与独立错误。估算完成不是新鲜实景/连续稳定/照片复核通过。

无实测FOV时使用明确标记的名义水平60/垂直40°线性换算，归一化中心误差*投影角*方向、取整；各轴在3%内不修正。超范围拒绝，不改原标定/范围。原六张采样继续保留受保护观察图，不另拍最终照片，因此照片表可空，不能把空图库当请求失败。本条覆盖下文单个人脸实景连续稳定/照片门；其他目标不变。

## 2026-11-08追加：人脸定位容差3%

单个人脸v2（framing_version=2,target_kind=face,quantity=single）的position_confirmed.centering_error允许≤0.03，两轴分别按画面宽/高归一化，不是角度、对角线或检测框面积百分比。连续2秒/20帧与新鲜度、可信度/关联要求不变，范围内不再微调，通过后completion_signal亮2秒再关。其他目标仍为原2%和照片门。无新增公共字段/路由，brain/语音/公共中继继续原透传；网页和两套小程序同步说明。

仅相机内部validate_cloud协议新增可选centering_tolerance，省略为0.02，仅接受0.02/0.03；由设备按goal生成，不接受公网任意调大。历史证据不重写，旧失败不能仅因新阈值而变成功。本条覆盖下文历史单个人脸2%阈值。

## 2026-11-08追加：单个人脸定位完成合同

仅v2/face/single采用`completion_basis=live_centered_2s`；其他目标与历史已验证照片使用`verified_photo`。`result_summary`新增兼容字段：`completion_basis`、`positioned`（有本轮证据的完成目标数）、`photos_verified`、`photos_saved`。`succeeded/outcome`按相应依据计算，停止/中断优先；旧失败不迁移为成功。任务输入、brain/语音代理和路由不变，客户端可忽略新字段。

目标新增`completion_basis,position_verification,photo_status=pending|saved_unreviewed|failed`。事件`position_confirmed`包含`target_id,source_sequence,cloud_evaluated_sequence,captured_at,frame_age,stable_seconds,stable_frames,centering_error,confidence`；运行期必须新鲜≤0.5秒、连续≥2秒/20帧、两轴误差≤2%、高可信，汇总还须存在本轮匹配事件和完成目标。随后`completion_signal`开灯2秒再关，`observation.phase=position_photo`尝试附加拍照。

附加照片`verified=false,verification_status=not_reviewed,completion_basis=live_centered_2s,position_box,position_centering_error`；最后两个字段是此前实景位置，不是照片复核框/误差。保存事件为`photo_saved`，仅verified=true发`photo_verified`。失败事件`photo_capture_failed:{target_id,reason}`，定位结果可成功，照片状态须独立显示。未复核照片仍沿用原加密/权限/保留期，灯光指令完成不等于传感器实测亮灯。本条覆盖下文旧的人脸照片门要求，其他目标照片合同保留。

## 2026-11-08：区域校验与完成灯光事件

任务输入和脑端/语音代理合同不变，不新增公开路由。`status.observation`可增加`live_validation=target_region|unchanged_scene`、`scene_motion`（原整幅画面运动值）；`motion`在区域验证模式反映目标区域稳定证据，`cloud_stable_seconds/frames`只累计连续居中、位置和曝光稳定的独立传感器帧。检测行可含`live_match_score`，框已更新为当前帧位置；仍保留云端源帧sequence/age和最新传感器帧monotonic。图片不进入普通事件/日志。

照片真实复核后`observation.phase=completion_signal`，随后新增事件`completion_signal:{target_id,state:done|failed,seconds:2,reason?:安全错误}`。成功表示开/关灯指令执行完成；不声称独立测量物理亮灯。灯光失败是独立提示，已验证取景仍可completed。收到停止/暂停时清理关灯，不把停止任务改为完成。网页/两套小程序只显示当前执行轮次的灯光结果。

## 2026-11-08：六点人脸兼容字段

`GET /status`新增可选`face_search_plan`：`{strategy:"six_point_face",home:{x,y},requested:[[x,y],...],positions:[[x,y],...],limited:boolean,samples:6,search_step_limit:20,coverage_percent:null}`，不适用时为`{reason:string}`。均为绝对角度，home用于转相对中位；只读不触发相机/模型/运动。输入不变：`framing_version=2,target_kind=face,quantity=single`触发六点；脑端代理、语音旧合同不变，无新增公开内部路由。

`observation.phase`新增`six_point_sampling/six_point_analyzing/estimated_align`。前两阶段带当前`task_id,generation,scan_index,scan_total=6`；index分别为已采样/已识别数，不是覆盖率。事件新增`six_point_plan`（完整计划）、`search_sample`（sample_index/pose/thumbnail/source_sequence/captured_at）、`sample_analyzed`（sample_index/analyzed/total）、`six_point_selected`（sample_index/pose/center_distance/thumbnail/analysis_failures/requires_fresh_reobservation）。`scan_complete`可含strategy和analysis_failures；targets可含sample_index/snapshot_pose/search_strategy。旧权限不变；三端兼容未知字段，仅同任务同generation显示进度。快照仍经原鉴权媒体入口，不在事件存base64。

## 2026-11-08：目标配置与启动路径修复

网页主界面展开目标配置，默认“人脸区域”，明确区别人体取景；填写要求后“保存并开始”适用于所有支持类别及参考物品图。“仅保存”不运动；快捷“找人”只填入人体目标。启动／继续／重新开始前确认现场安全，失败原因与重新开始放在主界面。相同已保存待执行目标复用，启动结果未确认时复用原控制请求编号，不重复创建或自动重放。准备入口会展开所需区域；重启后未知位置仍阻止运动，可由现场人员明确回中并复用原已确认范围。

线上结果因画面变化／超过40秒而失效时，仅在同一任务代次、姿态、标定和控制租约仍有效时，原地重新取新的传感器帧，单次观察最多3次请求尝试（含首次）；每次仍逐项执行原画面变化和时效校验。停止、暂停、租约到期、姿态变化、相机故障及供应商错误均不走这一重试；供应商原有一次主／备策略保留。连续失效则明确失败，不放宽居中、连续稳定2秒或最终照片复核条件。任务事件新增 `observation_retry`；observation可选 `recognition_attempt` / `recognition_attempt_limit`，`phase=reobserving`，仅表示重新观察，不能据此算完成。兼容原客户端；网页和独立小程序消费新提示，英语课堂brain不消费视觉帧或这些字段，原课堂API不变。

缩略图运行依赖Pillow归入requirements.txt；Pi主服务虚拟环境与相机子进程环境分别核对。增量部署和现场步骤以 `output/visibot-task-flow-20261108/STATUS.md` 为准。

2026-11-08 Visibot小程序v1.1增量：绑定码、候选原子确认、照片精确管理与媒体生命周期、三页闭环。新增契约／兼容与迁移见 [v1.1说明](VISIBOT_MINI_V11.md)；本轮实现、部署、测试及待验收以 `output/visibot-prd-v11-20261108/STATUS.md` 为准。下文历史版本不覆盖本轮约束。

## 2026-11-08：公网预览防积压补丁

`/vision/ws` 的hello可增加 `preview_ack:true`（新网页／独立小程序已使用）。公网中继持续读取Pi，视频只保留最新一帧；确认模式下至多一帧已发送未确认＋一帧待发。客户端绘制或明确丢弃后发送 `{type:"preview_ack",sequence:<uint32>}`，仅匹配当前在途序号的整数确认有效，不续控制租约、不调用设备动作；主协议12字节头不变。中继10秒未确认关闭4504，新连接只取最新帧；状态/停止不等视频确认。旧客户端仍兼容但需刷新升级才具备端到端消费限制。任务/状态队列按对象合并且有总大小上限。

网页观看预览与控制续约分离：其他控制端任务的续约拒绝不能阻断观看或WS建立。HTTP回退在相机开启时以约1秒间隔读取，不自动开相机、不启动识别；旧HTTP图不能覆盖新WS画面。帧序号uint32回绕及相机源重启可恢复，旧连接迟到解码不能覆盖新画面。显示真实绘制帧序号/采集时间，不用模型观测时间冒充视频时间。brain与旧英语小程序未消费本可选WS字段，HTTP契约无变化。

## 2026-11-07：线上视觉与 v2 页面（最新约束）

新增／扩展视觉契约（parent或仅限视觉的微信session；student_id本身不是鉴权）：

- `TaskInput` 增加 `target_kind=person`、`framing_version=2`；物品参考图支持 `match_mode=semantic`，旧appearance兼容地转线上物品匹配。旧face参考图任务保留数据但不允许以头像识别人物身份。
- `POST /api/vision/devices/{id}/references/propose`：data为base64 JPEG/PNG，subject可省略，由线上模型选择非人物物品主体；上传保存接口返回reference_id、实际subject及match_mode。保存目标绝不启动。
- `/operator`（POST，takeover布尔），mutation携带 `X-Vision-Client`。WebSocket `/vision/ws` 首包hello携带token、student_id、device_id、client_id、control；禁止把凭证放query。10秒heartbeat只为当前operator续约；观看不启动／抢占。stop不受其他端占用限制。
- 预览二进制头 `!2sBBII`（12字节，VB/version1/JPEG1/epoch-ms uint32/sensor sequence uint32），随后JPEG。状态与任务变更通过JSON。非流式只指模型调用，不影响实时预览流。
- status.capabilities新增 backend=cloud、configured、model、fallback_configured、fallback_model；observation.provider与photo.data.provider标明实际model、fallback_used、backend。cloud_evaluated_sequence／monotonic保留原识别帧，最新帧仍用真实传感器时间；cloud_result_age及cloud_stable_seconds／frames区分识别等待和稳定证据。
- `GET .../gallery?offset=0` 每页20；`POST .../media-link`（collection,name,thumbnail）签发5分钟精确对象链接；`GET /vision/media?st=...` 不接受未签名任意路径；Pi缩略图支持ETag/304。
- `/api/mp/session` 真实wx.login交换、家长首次绑定；`/api/mp/config`报告真实可用性；`/api/mp/subscription`仅微信session且本任务明确accept；会话24小时，仅可使用视觉／MP路由，不能调用课堂或internal。通知每任务至多尝试一次，失败不假报成功或自动反复发送。

私有网关仅Tailscale：`GET /health`、`POST /perceive`，均需独立Bearer。请求字段request_id、sequence、action(detect/subject)、image、reference可选、goal；返回对应编号与序列、provider，及归一化 `[x,y,width,height]` 目标框／主体。网关主备均失败502，未启用503，无凭证401，非法框拒绝；供应商错误原文／Key不回显。不公开内部或供应商代理接口。本次不改变brain课堂契约。

---

公共层数据接口要求查询参数 `student_id` 和 `Authorization: Bearer <本人课堂凭证>`。服务端核对凭证绑定的学生；不能用修改 student_id 的方式访问别人的数据。角色分 parent（家长）和 brain（本人脑端）；Pi 使用独立 EDGE_TOKEN 访问自己的脑端。

## 1. 公共层

| 路径 | 角色 | 功能 |
|---|---|---|
| GET `/health` | 无鉴权 | 服务、版本、词库数；不代表供应商可用 |
| GET `/api/capabilities` | parent | 配置版本、四模式、features、voice_protocol=2 |
| GET `/api/words` | parent / brain | 年级学期词表和练习组 |
| GET / PUT `/api/config` | parent / brain | 配置读写，下一轮生效 |
| GET / PUT / DELETE `/api/llm` | parent | 自带模型、保存前测试、清除回平台 |
| GET `/api/progress` | parent / brain | 本人逐词记录 |
| POST `/api/progress` | brain | 幂等追加学习证据 |
| GET `/api/status` | parent | Pi、脑端心跳与可选 SSH 探测 |
| POST `/api/status/heartbeat` | brain | 脑端报活，pi=true 时同时报 Pi 活跃 |
| GET `/api/scene/usage` | parent | 当日尝试、成功、上限与剩余次数 |
| GET `/api/scene/templates` | parent | 场景模板、示例、复制给外部模型的提示 |
| POST `/api/scene/generate` | parent | 根据学生／家长描述生成可编辑场景草稿 |
| GET `/api/listening` | parent | 指定 1—9 年级的预生成素材列表 |
| GET `/api/listening/{id}/audio` | parent | 鉴权下载 MP3，Cache-Control private/no-store |

### 词表

`grade=1..12`，`semester=1|2`，`unit=0` 全学期，正整数按原顺序每 10 个词分组。返回 words、units、available_terms 和 `unit_kind=ordered_group_not_textbook`。非法范围或无此练习组返回 422，不偷偷回退年级。

### 学习配置

```json
{
  "grade": 1,
  "semester": 1,
  "unit": 0,
  "duration_minutes": 10,
  "practice_words": 3,
  "chinese_help": true,
  "difficulty": "basic",
  "mode": "full",
  "scene": null
}
```

时长允许 5/10/15/20/30，practice_words 为 1—10，难度 basic/standard/challenge，mode 为 full/en2zh/zh2en/scene。严格拒绝未知字段。旧配置缺 mode、scene 时补 full、null。

场景对象必须完整包含以下五个字段：

```json
{
  "name": "在商店",
  "robot_role": "店员",
  "student_role": "顾客",
  "goal": "问候店员，询问商品，说明想买什么并道谢",
  "opening": "Hello!"
}
```

name、robot_role、student_role 各 1—40 字，goal 1—200 字，opening 1—60 字且为英文短句。去除首尾空白后校验。mode=scene 且 scene=null 兼容旧端强制提交；前端提示选择场景，脑端按通用场景处理。

### 自带模型

PUT 正文 `{base_url,model,api_key?,thinking:false,allow_platform_fallback:false}`。thinking 和 allow_platform_fallback 为严格布尔值；GET 只回 key_hint，不回真实密钥。旧行与省略回退字段均为false。GET还返回last_status、last_error、last_used_at，错误原因已脱敏。空 api_key 可沿用同地址已保存密钥；换地址必须提供新密钥。

保存前执行一次真实 JSON 判题格式测试，整个保存验证（含 DNS）最多 20 秒。成功才覆盖旧设置；失败 422，旧设置保留。地址仅允许公网 HTTPS，拒绝用户名密码、查询串、锚点和任何内网／本机解析结果，不跟随重定向。DNS 使用有限工作池，取消请求不会立即放出仍在执行的工作槽。

v0.3.2 的每次自带模型请求把实际连接固定到当次检查通过的公网 IP，不允许 HTTP 客户端再次解析域名；保留原域名 Host、TLS SNI 和证书主机名校验。连接失败可在同一总时限内尝试下一个已验证 IP。自带模型不读取环境代理，须由公共服务直接访问有有效证书的公网 HTTPS 服务；老师在服务器配置的平台模型保留原有网络配置行为。

运行时使用学生已保存模型；请求失败或JSON不是对象时，只有allow_platform_fallback=true才尝试平台模型，否则503/CustomModelUnavailable。无自带配置时使用平台模型。chat返回content、provider、fallback_used；实际回退还带fallback_code与脱敏fallback_reason。两次尝试共享总等待时限，超时更新最近状态并返回Timeout。模型JSON的具体业务语义仍由调用者验证，不合格不能算学习成功。Key按学生绑定认证加密保存在公共库，主密钥不发给脑端或小程序；删除设置明确选择平台模式。

v0.3.3 保持首次请求的 `thinking` 扩展。仅当 HTTP 400 明确拒绝整个 `thinking` 参数、且当前设置为 false 时，移除这一字段并在同一目标和总时限内重试一次；不重新解析域名、不换凭证、不扩大时限。嵌套字段、错误取值、其他参数、鉴权或限流错误不触发此重试。开启深度推理而参数不被支持时，明确提示关闭或换支持的模型，不静默丢弃已开启的偏好。省略扩展后的模型按服务商自身默认行为运行，不等于强制关闭其内置推理。官方协议差异及边界见 [兼容复核](verification/llm-optional-thinking.md)。

### 进度与证据

POST 示例（示例 word_id 并非预置学习结果）：

```json
{
  "word_id":"1a_021",
  "status":1,
  "unclear":false,
  "evidence":{"answer_valid":true,"used_word":false,"imitated":false}
}
```

status 0/1/2/null：已练尚需继续／曾听懂／曾独立说出／不改变档位。数据库保存历史最大档，不因这次答错而降低已达到的档位，不代表当前熟练度或本次考试分数。unclear=true 时 status 必须 null，不能带有效证据。

answer_valid、used_word、imitated 为本次增量，分别累加 valid_count、used_word_count、imitated_count。示范后重复和独立输出分开；没听清单独累计。只有实际练到的词更新。

v0.3.2 仅把符合当前跟读任务的整句／整词匹配或有正确证据的示范后回答计为成功跟读；明确单词跟读匹配刚示范的原词，不自动推导词尾。包含目标词的猜词列表、伪词、示范后的错误使用不增加 imitated_count。valid_count 仍是有效回答次数，不等于独立说出次数；used_word_count 仍是非复制回答含词的次数，不等于正确次数。旧累计记录不重新判定，结果页将历史 imitated_count 中性表述为“累计跟读／模仿记录”。

脑端传 `Idempotency-Key`。同学生、同 key、同内容返回首次结果；同 key 不同内容返回 409。脑端稳定的回合日志保证重试沿用同一判断及写入意图。默认角色校验阻止 parent 伪造进度。

GET 返回 today（按 CLASS_TIMEZONE）、words；每词包括状态、累计次数和 last_practiced_date。不存在的词视作未练，不能把整个服务请求失败当成“全部 0 分”。

结果页“今日记录词”只按 last_practiced_date 筛选词条，其档位和次数仍为历史累计。场景交流可能没有出现选定词，因此无逐词记录不能推出没有完成对话。引擎给模型的本轮 word observations 与求助标记属于内部短期上下文，不增加数据库字段，不向家长宣称新测得的口语等级。

### 心跳与状态

POST 正文 `{"pi":false}` 仅更新 brain_last_seen；`true` 同时更新 pi_last_seen。GET 返回：

```json
{
  "pi_last_seen":null,
  "brain_last_seen":"2026-10-21T12:00:00+08:00",
  "pi_ssh_ok":null,
  "pi_ssh_checked_at":null,
  "server_time":"2026-10-21T12:00:01+08:00"
}
```

前端以 server_time 计算年龄：脑端心跳在 60 秒内、Pi 心跳在 30 秒内才算新鲜；未来时间不当在线。SSH 只使用 60 秒内的明确结果辅助判断，未配置／过期显示未知。多学生 SSH 必须明确映射设备。

### 场景

GET templates 返回 `{templates:[{key,...五字段}],examples:[...],copy_for_parent:"..."}`。所有提示词来自服务端 `prompts/scenes.md`，家长描述只放 user 数据，不拼进 system 规则。

POST generate 正文 `{"description":"孩子想练的具体场景","grade":1}`。description 去空白后 5—200 字，grade 1—12。每学生、按公共层时区每天最多 20 次尝试（失败尝试也计入）；超额 429。总时限 20 秒，超时 503；模型 error 字段以 422 明确显示；不合格五字段格式也返回 422。生成后家长仍可编辑并保存配置。成功响应仍只含原五字段，X-Model-Provider及X-Model-Fallback响应头说明实际路由。

GET usage返回`{day,attempts,successes,limit,remaining,successes_since_version:"0.3.4"}`。successes只在完整场景验证通过后增加，跨午夜归原预留日期；旧尝试保持，成功统计从本版开始，因此不返回不可靠的失败数。手动保存场景不消耗生成尝试。

生成、随后角色对话及结束点评都优先使用该学生保存的同一套模型设置；有效的学生模型可以在平台没有模型 Key 时工作。配置仍保存一个当前场景，生成草稿本身不写配置。小程序“保存并去安排练习”保存场景后选中今日页的场景模式草稿；学生还需保存今日安排，避免自动覆盖其他未保存选项。

v0.3.3 不改场景五字段和上述公共接口。脑端发送给模型的内部上下文新增 `dialogue_budget`，场景模型输出新增可选严格布尔值 `scene_complete`。`completed_turns` 包括当前回答，`remaining_turns` 是本回答后的余量。只有配置场景、至少两轮学生交流、`relevant=true` 且 `scene_complete=true` 时才提前收尾；缺省 false，错误类型拒绝，仍有 6/8/10 轮上限。结束信号不写掌握记录，词汇证据仍按原规则处理。

### 听力

GET `/api/listening?student_id=s001&grade=1`：

```json
{"grade":1,"items":[{"id":"g1_story_01","grade":1,"type":"story","title":"...","duration_seconds":82.416,"transcript":"...","audio_url":"/api/listening/g1_story_01/audio"}]}
```

type 为 story 或 dialogue；duration_seconds 为实测秒数。小程序以带 Authorization 的 downloadFile 下载音频，链接也需 student_id。播放不创建学习记录。缺少索引、文件或非法路径返回 503，不返回伪装正常的空素材。

## 2. 脑端内部能力

`POST /internal/chat`、`/internal/asr?language=en|zh`、`/internal/tts` 只接受 brain 凭证，部署时不公开代理。

- chat 输入 messages 和 json_output，返回 content/provider/fallback_used；实际回退另带安全原因与错误码。
- ASR 输入16kHz、单声道、16bit PCM WAV，0.01—30秒、完整PCM帧、不超过2MB；显式Content-Type接受audio/wav、audio/x-wav、audio/wave、application/octet-stream，缺省兼容旧端，其他类型415。上传最多10秒；每公共服务进程最多4次云端／本地处理，满载503。云端ASR_TIMEOUT默认8秒、本地ASR_LOCAL_TIMEOUT默认30秒；取消或超时不提前释放仍运行的本地工作槽。返回 text、confidence/null、unclear、provider 及可用的供应商 request_id/fallback_reason。静音、错误响应、没有听清分别处理；不伪造置信度。
- TTS 输入 `{segments:[{text,language}],slow:false,speed:"middle"}`，speed 为 elementary/middle/high；返回 WAV。小学/初中/高中有对应基础语速，再叠加 slow。

## 3. Pi → 学生脑端（voice_protocol=2）

`Authorization: Bearer <EDGE_TOKEN>`，不用公共层 brain 或 parent 凭证。

### POST /voice/turn

```json
{
  "request_id":"每次新动作的唯一编号",
  "action":"answer",
  "text":"learner answer",
  "confidence":null,
  "unclear":false,
  "session_id":"上一轮响应中的会话编号",
  "question_id":"上一轮响应中的题目编号"
}
```

action 支持 answer/start/stop/pause/resume/repeat/slow/explain/howtosay/help/tick/played。help 保留为 explain 的旧协议别名。session_id 与 question_id 同时传或同时省；新 Pi 的答案必须带题位。兼容旧文字桥可省题位，不能享有录音题位校验。

开始、停止等会话控制不能因已丢失响应留下的旧题号而被锁住；答案仍严格按当前题位处理。控制词仅在识别可靠时解析，低置信度的“停止”等不改变会话。

跨版本恢复：pending 记录执行版本；v0.3.1 无版本标记的未确认回合或不同版本回合，在原 request_id 重试时只确认原有未确认 record 意图，不重新 ASR／判题。确认完成后返回 `active=false,phase=done` 及明确的升级结束话术，并缓存原编号；再次开始生成新会话。确认失败 503 且保留原 pending。显式 stop 可放弃尚未确认意图并直接结束，已写进度不删除；原编号和 stop 编号各自回放匹配 request_id 的结束回复。无 pending 的旧状态可继续，旧完成回复不改写。

### POST /voice/audio

查询必须包含 request_id、session_id、question_id，正文原始 WAV，不超过 1 MB。相同请求重试先查已完成结果；新的旧题请求返回 409 stale_question，拒绝发生在 ASR 和写入之前。未确认回合尚存时，先恢复原请求或明确停止，不将新的回答混入半完成回合。

当前题位的新录音在创建未确认回合前验证 WAV 格式；不合格返回 422，保持当前题目，Pi 清除这次失败提交后提示重新回答。已完成请求的回放与旧题拒绝仍先于音频校验。

响应包含：ok、active、phase、session_id、question_id、request_id、expected_language、segments、slow、speed、word_index、word_count、dialog_count、help_stage、help_turn、scene_opening_pending、evidence_incomplete。录音另有 recognized_text、asr_provider。

模型缺少可靠的逐词证据时，evidence_incomplete=true，正常交流可以继续，缺失证据的词不升级。此标志只属于当前回合。

### POST /voice/speech

输入 segments/slow/speed，返回 WAV。脑端依据实际学生配置确定学段语速，不能靠客户端伪造语速档。重播只合成已生成文本，不重新提交答案或写进度。

### 心跳、沉默与恢复

脑端独立每 5 秒报活；Pi 空闲时约每 5 秒 tick。played 在播放结束后报告，用于从“问完”开始计算重问时间。20 秒、40 秒沉默分别简短重问一次，约 3 分钟无响应则休息收尾。tick、played 不计为回答。

脑端 `turn-recovery.json` 保存短期恢复状态：首次判题、按顺序完成的 IO、稳定的进度写入 key/正文、最近最多 128 个响应。有效期最长 6 小时，私有原子写入；结束后清除活动会话的完整对话历史。它不是永久对话档案，也不把原始录音写到公共库。

Pi `pending-turn.json` 仅保存当前未确认请求及必要的短期原录音，以同编号跨重启恢复；完成或明确放弃后清理，最长 6 小时。没有配置可写状态目录时只能进程内恢复。systemd 单元已经配置 0700 目录、0600 文件。

词汇续学断点 `resume.json` 是另一层：同配置下 7 天内可从词汇阶段继续；配置变化、过期、完成或成功进入对话后清除。进入下一阶段的请求失败时，不提前删除有用断点。

旧 `/voice/push` 文字桥仍支持。不同消息即使文本相同也产生不同事件；桥如果重试同一投递，应显式提供原 request_id。推荐使用新版 Pi 插件。

## 摄像头网页独立接口

以下是 `pi.vision_api` 独立服务接口，不是课堂公共层 `/api/status`。均沿用 `Authorization: Bearer <VISION_WEB_TOKEN>`。

- GET `/api/status`：返回软件 `x/y`、`calibrated`、灯光和照片状态，以及 `default_center: {x,y}`。坐标不是编码器实测；重启后 `calibrated=false`，不会自动运动。
- POST `/api/default-center`：正文 `{x:-50,y:0,confirmed:true}`（坐标仅示例）。只保存当前软件位置、不运动。严格整数范围 X -180..180、Y -30..90；未知字段/未确认422、未校准或与当前坐标不符409、写入失败503，旧文件保留。未授权401。
- POST `/api/center`：回到已保存中位，成功后标记软件参考位置已确认。未设置、文件丢失、损坏或越界均返回503，不运动；GET状态在文件缺失时返回 `default_center:null`，网页提示恢复已确认配置，不默认为机械0。
- 网页请求在单进程内串行化，保存与移动不能交错；中位文件原子替换，语音实例回中时也重新读取。不同进程的当前角度仍不是共享状态，不能把本改动当成统一硬件调度器；不得并发使用语音与网页操作来校准中位。

默认文件为 `${STATE_DIRECTORY:-/var/lib/english-class-edge}/vision-home.json`，可用 `VISION_HOME_FILE` 显式指定。服务运行用户须有父目录写权限；文件按0600创建。启动不自动创建目录、不移动摄像头；保存失败不会回退成仅内存成功。部署与迁移步骤见 README“默认中位上线注意”。

## 4. 错误语义

v0.3.4公共接口统一提供`X-Request-ID`；失败正文为`{detail,error_code,request_id}`。参数校验的detail保留loc/type/msg列表，去除会包含提交Key或正文的input/ctx。其他预期错误的detail为可操作字符串。未知运行异常返回安全500/InternalError，不透传栈或供应商细节。脑端原有题位协议错误结构保持。

典型码：InvalidRequest、UnsupportedAudioType、InvalidAudio、AudioUploadTimeout、CustomModelUnavailable、Timeout、SceneAttemptLimit。未知供应商错误码规范到安全字符范围。日志含请求编号、路由模板、学生散列、实际模型类别、回退标记、耗时、结果与错误码，不记录认证头、Key或完整对话。


401 凭证无效；403 学生／角色不符；409 请求冲突、旧题或未确认回合；413 音频过大；422 输入／模型格式不符；429 场景生成配额；503 当前服务或素材无法完成。界面应展示可操作错误，不以成功、0 分或“素材准备中”掩盖鉴权／网络问题。

## 5. Visibot 连续视觉任务（2026-11-04）

公网前缀 `P=/api/vision/devices/{device_id}`，Pi前缀 `/api`。公网沿用原parent Bearer与student_id查询参数，另查管理员设备授权；student_id/device_id本身不是认证。设备Bearer只在Public与Pi间使用，不下发客户端。所有图像、任务、参考图、控制与删除接口均受相同授权保护。公网页面 `/vision/` 仅提供静态外壳。

| 方法与P下路径 | 正文／结果 |
|---|---|
| GET `/status`、`/observation` | 校准、能力、相机新鲜度、最近观测、执行就绪原因；查询不打开相机、不运动 |
| POST `/camera` | `{on:bool}`；仅明确开启时启动持久相机会话；未结束任务占用时拒绝 |
| GET `/preview.jpg` | 当前有效640×360 JPEG；断流／未开启503，不能把旧图当实时画面 |
| POST `/calibration` | 现场测量确认，见下；不运动、不覆盖默认中位 |
| GET/POST `/tasks` | 最近50任务／保存目标，创建201 queued，不启动、不算完成 |
| GET `/tasks/{id}` | 目标、代次、事件、候选、照片及状态 |
| POST `/tasks/{id}/control` | `{request_id,action:start/pause/resume/stop/takeover/restart/delete}` |
| POST `/tasks/{id}/lease` | 无正文；运行任务续约30秒。客户端隐藏／失联后到期暂停后续动作 |
| POST `/tasks/{id}/confirm` | `{request_id,target_id:T001,accept:bool}`，只处理等待确认候选；最后一个处理后paused，须明确resume |
| POST `/commands` | `{request_id,expires_at,steps:[...]}`，仅手动接管后的空闲设备 |
| POST `/stop` | `{request_id}`，撤销任务代次及已排队手动指令，在途调用结束后禁止下一步 |
| GET/POST `/references` | 列表／上传 `{data:base64,subject:[x,y,w,h]}`，201；主体必须显式选择 |
| GET `/references/{id}/image` | 选中主体的私有JPEG |
| DELETE `/references/{id}` | 活跃任务仍引用则409；否则明确删除 |
| GET `/assets/{name}` | 任务观察图／合格留证照片，受鉴权保护 |
| DELETE `/tasks/{id}/artifacts` | 任务须已结束；删除该任务图像，保留事件及编号记录 |
| GET `/photos/{name}` | 原手动照片，沿用原目录与保护 |

GET `/api/vision/devices?student_id=...` 只列当前家长获授权设备，不返回上游地址或设备凭证。Pi可用X-Vision-Device核对设备范围，不匹配403；Bearer始终必需。无凭证401、角色／设备授权不足403、无资源404、冲突／未标定409、过大413、格式／参数422、设备故障503。Public不转发内部错误／秘密；上游拒绝使用安全提示，并保留404/409/413/415/422状态。

任务示例：

```json
{"request_id":"client-create-123","description":"找到全部红气球并对准拍照","target_kind":"red_balloon","quantity":"all","match_mode":"category"}
```

reference任务须同时提供 `target_kind:reference, match_mode:appearance, reference_id, subject`；subject必须与设备上已上传记录一致。坐标为0～1的左、上、宽、高，须完全在原图内。上传上限4MB、1000万像素、JPEG/PNG，真实解码后保存选定主体的规范JPEG；无纹理或主体过小明确拒绝，不按颜色降级匹配。目标类别支持red_balloon、bottle（瓶类，不确认内装水）、face（仅区域）和reference（ORB/RANSAC几何外观）；other保留记录兼容，但执行返回不支持。分数不是概率，相似不确认同一实体或人物身份。

详情字段 `{task_id,device_id,state,generation,goal,created_at,updated_at,execution_ready,not_ready_reason,targets,photos,events}`。时间Unix秒；事件含sequence/kind/data/created_at。target含target_id、归一化box、bearing、pose、views、signature/context_signature、evidence、association_evidence、status、thumbnail、成功时photo及失败reason。编号扫描完成后冻结。photo含target_id/name/data，其中data有verified、box、sharpness、captured_at、stable_seconds。observation含sequence、monotonic、sensor_timestamp、captured_at、motion、detections、width/height、sharpness；居中阶段增加target_id、error_x/y、stable_seconds。monotonic仅设备本进程比较，不用客户端时钟证明2秒稳定。

状态：queued明确start且本次开机标定就绪、相机有效、检测能力可用后running；pause撤销代次；resume重新进入执行器，已冻结目标保留编号，不重拍completed目标。低可信候选awaiting_confirmation且不运动；全部确认后paused，用户resume。停止／接管为stopped，在途先stopping。重启使已开始等未结束执行任务interrupted，清除位置及本次标定确认，不自动运动；从未执行的queued目标保留为待执行。兼容旧版本仅有创建和service_restarted历史的中断目标恢复到queued并记录preparation_restored；其他中断任务须现场重新准备后明确restart；准备受占用阻止时先stop，无需新建目标。completed只由真实执行器在目标连续居中稳定2秒且高分辨率照片重新检出同目标、中心及清晰度合格、持久化成功后产生。没有公开“标为完成”接口。全范围无目标、部分目标失败等如实failed，汇总有success/failed/rejected及遮挡盲区说明。

完整标定（`mode`默认为`measured`）正文必填：x/y当前位置、x_min/x_max/y_min/y_max安全范围、fov_x/fov_y实测视场、x_sign/y_sign（1或-1）、min_step、max_step、backlash、overlap（0.3～0.8）、measured:true（严格布尔）。x[-180,180]、y[-30,90]为软件绝对上限，不能代替实际机械边界。最小步长1～5度、每步上限1～10度且不小于最小步长；回差0～5度。每次开机须现场确认。扫描不超过200位置，最多64候选；每目标最多90秒／40次校正／3次照片尝试，任务总时限15分钟。默认中心误差各3%、有效连续2秒、帧间隔不超过0.6秒、帧龄不超过0.5秒、归一化画面变化不超过0.035。照片Laplacian方差门限40均为待现场验证参数。

request_id为8～80位ASCII字母数字下划线短横线；同编号相同正文回放首次已确认结果，不重做动作，不同正文409。持久化意图无结果时409，禁止不确定动作自动重放。expires_at有限Unix秒，未来且不超过30秒；steps为1～8项：move（left/right/up/down角度严格整数1～180，center角度0）、capture、lights（严格bool on）。移动范围先全计划检查，每步重查停止代次及有效期；未知位置禁止相对转动，移动失败使位置失效。停止不等硬件锁，不宣称物理急停。统一模式旧无编号动作接口409，手动拍照也使用同一持久相机会话，未开启预览则拒绝。

独立任务库及assets位于Pi状态目录，不改课堂数据库／学习证据。参考图及新任务观察／照片为设备共享私有资源（同设备获授权家长可见），保留至用户明确删除；无人脸身份库，不发送第三方分析。旧手动照片不会自动清理。数据库、默认中位和物理标定文件相互独立；保存默认中位的原维护接口仅Pi直连可用，不运动。

视觉关联补充（2026-11-04）：候选出现过关联歧义后保持 pending_confirmation，不因后续单次高可信检测自行转confirmed；须有权用户明确确认／排除。语音“开始参考图任务”会核对当前任务为reference，暂停则resume，执行中不重复start。

帧时间补充：monotonic由SensorTimestamp的实际采集年龄换算，不以取帧返回时刻重置；图像处理耗时继续计入帧龄门限。captured_at同样反映采集时刻。

2026-11-06提示修复：Public的VisionRejected仅对白名单固定detail透传“请先在现场开启连续相机预览。”与“设备由任务占用，请先停止或明确手动接管”；其他设备错误仍隐藏。响应字段／权限不变。网页与小程序预览未新鲜时禁止手动拍照，自动任务的标定要求不变。

灯光硬件适配补充（2026-11-06）：服务端状态目录可用 `vision-light-profile.json` 明确选择 `{"protocol":"ugv"}`（T132/IO5头灯）或 `{"protocol":"pan_tilt"}`（T41/SA头灯）。未配置保持既有UGV兼容；配置无效在打开串口前拒绝。客户端仍仅提交布尔on，不可下发串口payload或选择协议。串口发送成功不表示实灯已点亮；物理效果由现场确认，不自动轮流试发两种协议。


灯光最终现场适配（2026-11-06）：profile另支持 `pan_tilt_v09`（官方PT v0.9的T132/IO5，固件内映射到A1/A2）以及本机已验证的 `pan_tilt_a1a2_positive`（固定T11/L255/R0开、L0关）。`pan_tilt`仅保留旧主机T41协议，不能按云台外形推断适用。本机用户确认正向测试及持续点亮，采用positive profile；该配置禁止复制给带轮设备。开灯子进程经同一UART锁每0.4秒维持，关灯使旧进程失效；串口错误不继续重试，服务退出／重启不恢复旧开灯意图，控制板超时保护未改。API字段与鉴权不变，客户端仍只传布尔on；lights_on表示最近指令状态，不是硬件亮灯反馈。详情及真实验收见灯光交付记录。


2026-11-06准备顺序修复：从未开始的queued目标可显式POST `/camera`、`/calibration` 并进行带期限的手动准备命令，任务保持queued且不自动执行。已运行、暂停、等待确认、停止中或有执行历史的队列继续占用保护。`/default-center`仍要求无未结束目标；准备功能不更改默认中位。手动动作在途时start409。请求／响应字段、凭证权限和家长边界不变。


### 2026-11-06：限定范围单目标模式

原 `/calibration`（Pi `/api/calibration`、公网设备前缀下同名路径）新增可选 `mode`，默认`measured`兼容完整标定。`mode:"bounded"`为不同准备方式：必须带`measured:false`、`range_confirmed:true`、`directions_confirmed:true`（严格布尔）、真实当前`x/y`、绝对安全`x_min/x_max/y_min/y_max`、现场验证的`x_sign/y_sign`、`min_step:1`及`max_step:1～10`。`fov_x/fov_y/backlash/overlap`在该模式必须缺省或null，不能将估测冒充实测。保存不会运动或覆盖原默认中位；当前位置未知返回409，x/y与owner当前值不符返回409。范围仍须满足机械绝对上限、包含当前位置且扫描点不超过200。

示例范围以已保存中位(-50,0)为基准：左右各60°对应X[-110,10]；下10°、上30°对应Y[-10,30]。x/y须从本次状态读取，不能把默认中位当成当前姿态。网页和小程序在现场确认后提交，服务重启使本次确认失效；仅存有配置不会放行自动运动。

限定范围模式仅允许`quantity:single`，`all`在begin前422拒绝；启动时当前位置必须在确认范围内。先观察确认时的当前位置，再蛇形采样每轴最多10°间隔，各次物理移动不超过max_step，65～66个采样点覆盖上述角度网格。每个点须3个不同序号的新鲜帧连续检出可信目标，随后以局部图像位置、面积及外观连续性追踪，歧义不强行选择。居中使用分阶段图像反馈（下方2026-11-06优化规则）、最多80次/120秒；丢失15帧、越界、断流、停止或失联不拍照。维持原连续稳定2秒及最终照片复核、最多3次照片尝试、15分钟总时限、30秒租约。没有实测视场时不保证采样间隙覆盖、任意物体检测或现实人物身份；完成结果只表示一个目标闭环成功。`scan_progress/scan_complete/finished`事件data中的`mode:"bounded"`与`scope`说明这一限制。状态`calibration.mode`区分两种准备方式，旧完整标定与多目标流程保留。

Public与Pi同步加载`CalibrationInput`，字段经同一鉴权设备中继；课堂脑端不消费此视觉配置，课堂/provider接口和权限不变。网页、小程序及语音启动仍共用同一owner，语音不隐式确认范围。


### 2026-11-06：搜索、粗定位和精定位分阶段速度

限定模式配置字段不增加；`max_step`校验上限由2放宽到原硬件上限10。网页/小程序新确认正文为`max_step:10`，已有配置的max_step不会被部署改写：旧值2仍限制所有阶段为最多2°，须用户现场重新确认才启用10°搜索。范围与方向同样不自动扩大或重写，客户端重连优先恢复已保存的较小范围。

搜索时单次指令最多`min(10,max_step)`度，在去往首个网格点的途中也插入每轴不超过10°的观察点，每个点3帧确认。找到目标后切换图像反馈：单轴中心误差超过画面对应尺寸18%时最多5°粗定位；6%～18%最多2°精定位；3%～6%最多1°；各轴误差均不超过3%才进入连续稳定计时。反馈每次仅调整一个轴，随后取新画面；每轴进入小步后不再自动加速，越过中心再降档，任何阶段仍不超过配置max_step。接近边界截短步长，到边界仍无法居中则失败，无照片冒充成功。

观察`observation`可增加`phase`（searching/coarse_align/fine_align/stabilizing）、`step_limit`（搜索）、`step_x/step_y`（定位拟执行步长）。`motion_phase`事件data记录phase及步长；网页/小程序将阶段显示为搜索目标/粗定位/精定位/稳定确认。原课堂脑端不消费这些视觉字段，语音仍经同一执行器，鉴权/设备授权不变。连续稳定2秒、身份连续性、帧龄、照片复核/重试、停止、租约、总时限规则不变。实际速度与收敛仍需现场验收，未调用付费模型或加入生产替身。


2026-11-06界面状态修复：协议/字段/服务端状态机不变。queued为已保存未开始，与设备执行准备分开显示。网页在开始按钮旁逐项列出连接、回中、实时预览、本次范围确认、检测能力/设备动作条件；提供仅滚动并聚焦的“前往准备”入口，不自动调用摄像头/运动/确认/开始。前端仅running可暂停、仅paused且设备就绪可继续；interrupted需先停止旧任务，终态不显示为可再次开始。小程序同步准备提示及暂停/继续前端校验。服务端仍为最终执行边界，界面校验不替代鉴权或安全检查。部署只更新静态网页，不重启设备服务，不清除位置或已有确认，不自动改变任务状态。


### 2026-11-06：重新开始、删除与人脸检测

同一个control端点新增action:restart/delete，沿用request_id幂等与parent/设备授权，脑端课堂凭证仍无权限。restart只允许stopped/completed/failed/interrupted，须相机新鲜、本次标定/范围确认及当前位置均有效，不得抢占另一任务或在途动作；递增代次，将本轮targets/photos元数据写入restarted事件previous_targets/previous_photos，清空当前targets并重新搜索。旧照片文件及数据库记录保留，当前photos不含已存档轮次。完整标定模式只复用本轮scan_complete，不能用旧扫描跳过重新搜索。已暂停任务用resume保留当前轮进度；停止后不能假作继续。

delete为软删除（state:deleted），运行/停止中/待候选确认或有在途动作时409，先停止并等待。任务从最近50列表移除，原事件/照片不删除，不可restart；仍可按已知id读取记录或显式调用原artifacts接口删除图像。delete不运动。仅准备检查拒绝且状态/代次未变的start/restart可使用同request_id在准备后重试；启动结果不确定仍不自动重发。

新增可选本地模型models/vision/face_detection_yunet_2023mar.onnx（OpenCV Zoo YuNet，MIT）；安装后人脸类别使用YuNet，固定320宽输入，分数门限0.85，框归一化用于预览和最终照片；evidence.adapter=yunet_face_region，score是模型分数，不确认身份。无新模型的旧安装仍显式使用原Haar正脸模型；配置了损坏模型时明确失败，不用假结果兜底。查询/仅预览不会执行检测，缺失居中误差在客户端显示待测量，不能默认0%。

网页/小程序已同步管理动作及显示；公共中继复用ControlInput新枚举。英语脑端路由/凭证不变。语音既有开始/暂停/继续/停止保留；本轮重新开始和删除入口在网页/小程序，不新增语音删除指令。


### 2026-11-07：参考图保存流程与明确错误

API字段/任务状态不变。网页和小程序选择文件后仅本地预览，明确勾选单一主体后，保存任务可顺序调用原POST /references、POST /tasks；仍不调用start或运动，保存成功即选中新任务。无描述/未确认主体/范围无效在保存按钮附近显示原因，上传失败不再将连接标为断线。已停止等终止任务只显示重新开始入口，queued显示开始，现场就绪门槛不变。

上传成功后保留返回的reference_id与主体记录；同一图片/主体在任务保存失败后重试复用上传结果，改图/主体/设备须重新上传。Public的固定安全detail白名单增加主体范围、纹理不足、尺寸/格式/4MB限制及未完成现场准备等已审阅文本，未知错误仍隐藏。课堂brain权限和路由不变。

头像外观匹配不代表人物身份识别；人脸类别仍是任意人脸区域检测。未实现按头像只找本人的能力，不能用ORB纹理匹配代替。

### Bluetooth audio (2026-11-09)

Local device: `GET /api/bluetooth`, `POST /api/bluetooth`. Parent/mini session relay: `GET/POST /api/vision/devices/{device_id}/bluetooth?student_id=...`. Same parent/device grant and `X-Vision-Client` operator scope as visual control; student ID alone grants nothing. No brain/internal Bluetooth endpoint. GET has no scan, pairing, capture or playback side effects. POST409 when another operator owns control or a visual task/inflight action is active;422 for invalid/extra fields. No automatic POST retries.

POST JSON: `{ "action":"select", "address":"11:22:33:44:55:66", "profile":"hfp", "microphone":true }`. `action` is one of `power_on`, `scan`, `pair`, `connect`, `disconnect`, `select`, `system`, `test_output`. MAC required only for pair/connect/disconnect/select and forbidden otherwise. `profile` a2dp(default)/hfp; `microphone` strict boolean(default false), true allowed only for select+hfp. Scan is8s; pairing up to28s. `pair` also trusts after paired verification; connect does not select audio. `system` restores application original routing. `test_output` explicitly plays0.5s quiet tone; success confirms process only, not actual hearing or microphone.

GET object: `adapter:{available,powered,address?}`, `devices:[{address,name,paired,connected,trusted,audio,error?}]`, `route:{output:system|bluetooth|invalid,address?,profile?,microphone}`, `audio_ready?`, `route_error`, `message`. No adapter returns `available:false` with USB-adapter guidance, not fake connected state. `audio_ready` checks real Pulse nodes only. POST returns `{ok:true,message}` after operation/state verification; GET after mutation for final UI status. Bluetooth failures retain previously saved route. User must refresh/reconnect after restart or disconnect; no automatic pairing.
## 2026-11-22 语音现场修复补充

设备专用 `POST /api/vision/devices/{device_id}/speech/asr` 的成功字段保持不变。供应商返回结构及请求ID/时长均合法、但`text`为空白时，返回HTTP422、`error_code:NoSpeechDetected`，表示未检测到有效指令；真正的网络/供应商/格式失败仍HTTP503、`ASRUnavailable`，不转为空结果。Pi对前者使用已有本地重说话术，对纯唤醒不追加故障播报；不重放本地复杂命令。所有凭证/设备头/并发限制保持原合同。

语音客户端支持“识别房间全部人”，目标残句不产生owner请求。任务受理后结束普通连续会话，本地明确停止仍可用，其他控制先重新唤醒；网页/小程序/API任务字段及状态不变。

## 2026-11-22 手机目标与识别排队修复

创建/编辑接口字段不变。三个通用文字入口默认 `target_kind=other`，明确人脸/人体入口保留对应类型，编辑旧任务不会自动纠正既有类别。ASR 408仅表示上传超时，Pi在同一worker内最多重传原WAV一次，重传前检查停止/epoch。422/401/503等不重试。

`scan_then_align` 的 `paired_scan` 可选诊断字段新增 `scan_started_at`、`scan_deadline_at`（Unix秒）、`scan_timeout_seconds`（90）。samples新增 `worker_started_at`、`request_started_at`、`request_finished_at`（Unix秒）、`queue_wait_ms`、`request_duration_ms`，超时有 `timeout_phase=request|scan`；`scan`包括整轮或源图期限。请求状态额外有 `inflight`、`response_ready`，最终仍为done/failed。`stream_sample_submitted`事件追加 `timeout_basis=actual_request_start`、`scan_deadline_at`，旧字段 `timeout_seconds=50`改为真实请求预算。旧检查点缺少这些字段仍可读，恢复不会延长已记录90秒预算。

网页及两套小程序继续用既有checked/total、阶段与失败原因显示结果，不要求诊断字段存在，不将部分成功当作未找到；新字段只读，不接受控制端写入。公共中继原样传递既有task对象；课堂brain不接收这些字段、不增加路由或权限。完整行为见 `VISIBOT_PHONE_VOICE_FIX.md`。

## 历史 2026-11-22 相机未开启时的语音准备提示（已由按需开相机取代）

无新增API字段或动作。语音创建前仍读取既有execution_ready、camera_active、camera_fresh：位置/范围未确认优先阻止，其次区分相机关闭与无新鲜画面。未就绪不创建任务，不自动打开相机或移动。返回16字内本地固定话术，结束本次普通监听并记录匿名reason日志。网页准备提示随既有状态显示，不以空任务列表表示系统已准备。两套小程序既有准备合同和brain路由保持；本段仅记录早期camera guidance；当前集成已由本文顶部独立语音按需开相机流程取代，尚未部署。
## 2026-11-24：预览发送许可与任务摘要（服务器已部署，小程序待发布）

WebSocket hello 新增可选严格布尔 `compact_tasks`；既有 `preview_ack` 贯通公网到 Pi。Pi 单连接只发一帧等待有效消费确认，初始5fps、慢网降至1～2fps、5秒无确认关闭4504。摘要消息包含 `live_summary:true`，当前任务精简快照包含 `live_compact:true` 和最新 `revision`；完整详情仍按原HTTP接口读取。网页和独立小程序同步支持；原英语小程序、语音及brain的HTTP合同不变。完整兼容、时序和部署约束见 [VISIBOT_PREVIEW_FLOW.md](VISIBOT_PREVIEW_FLOW.md)。


## 2026-12-02 开机位置自检

已配置且启用位置反馈自检的 PT 云台，重启后自动读取实际舵机角度并校验已保存范围，通过后可直接语音使用；不自动运动或恢复旧任务。新增 `startup_check` 状态字段、故障语音及两端显示，配置与验收边界见[开机自检](VISIBOT_STARTUP.md)。


### 语音上传恢复（2026-12-02）

ASR 上传由专属 Nginx 路径完整接收后再送入应用，Pi 转写/解析/动态播报复用连接；仅连接失败或明确上传 408 共用最多两次尝试，不重试不确定上传或物理动作。配置、故障区分及验收见[语音上传与连接恢复](VISIBOT_ASR_UPLOAD.md)。
