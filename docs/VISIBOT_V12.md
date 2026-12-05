# Visibot v1.2 implementation and acceptance

2026-11-22最新覆盖：用户将双图即处理改为六点逐张提交识别、全部结算后逐目标居中和开灯2秒、最后回保存中位。默认新模式为 `scan_then_align`；旧模式保留，恢复不转换，明确重新开始才升级。下文双图调度及返回初始朝向为历史合同，当前以[六点新调度](VISIBOT_SCAN_THEN_ALIGN.md)和[本轮交付](../output/visibot-stream-scan-20261122/STATUS.md)为准。

2026-11-22更新：用户后续明确授权立即部署并重启，现已上线公网和Pi、安装39条本地音频，真实Pi→公网TTS/ASR均200，USB路由保留。下方“本次不部署”为开发阶段历史约束；当前部署/备份/回退与现场步骤以[生产交接](../output/visibot-v12-deploy-20261122/STATUS.md)为准。未远程操作云台。

2026-11-21: 用户已授权开发与多 Agent 并行，选择 **DeepSeek tide 男声、1.25 倍保音高变速**。当前输入和输出均为 Pi 上的 USB 耳麦；蓝牙设备已下单，现场验收等待到货。本次不部署、不重启、不自动执行相机/运动/灯光测试。

## 扫描合同

2026-11-22现场修复：扫描/返回复用原六点模式已使用的≤20°分段快移，结果照纠偏仍≤10°；中置信首图直接保留待确认，不做无法组成两张high证据的补拍。云端授权框内新增有界ORB像素对应证据（最多64点、双向唯一、分布及平移校验），只作当前任务局部图像关联，无本地识别模型或人物身份判断；旧直方图门限保留。结果照要求两张原图的几何支持和唯一目标外观/像素证据，背景视差仅作诊断；结果照仍须两轴各≤3%、清晰度通过，才保存并亮灯2秒。成功结果照成为后续去重的新鲜证据。photo_rejected事件增加reason、quality、候选框/置信度、每张源图的几何/外观/背景/像素诊断，不包含图像字节或密钥。

新网页、独立小程序、原小程序视觉页和语音新建目标使用 `framing_version=2, execution_mode=paired_scan_as_you_go`。未指明数量默认 `all`，用户明确选择一个时使用 `single`。API 旧客户端默认 `standard` 保留，历史 `find_and_return` 不被静默改成新流程；历史 `snapshot_estimated` 仍表示估算而非照片复核。

每两张新采样立即发两路独立识别，可靠同目标证据关联后处理本组，再推进下一组。所有扫描/补图/照片检查共享运行时的最多两个在途识别槽位；超时后的真实在途调用仍占槽，迟到结果不触发动作。两张不同照片不是深度测量，已知姿态、外观与局部背景、唯一互配共同约束关联；不足时最多补一张独立曝光，仍不明确就保留待确认。

目标经估算粗调后拍结果照，只用该照片缩略图检查目标、清晰度、曝光和两轴各≤3%的居中误差；至多两次纠偏。每目标仅保留一张验证成功的结果照，再开灯2秒、关灯，继续扫描。新照片同时保留 centering_error、centering_error_x/y、verification_status，兼容已有相册的误差显示。照片成功与灯光结果独立；关灯未确认时暂停后续扫描。停止和失去控制权不自动返回。

任务开始保存可信的 `return_pose`，正常结束返回一次至该姿态，区别于存储的默认中位。`all` 只表示完成当前安全计划，不表示360°或空间无漏检。`single` 首个成功后结束。`task.paired_scan` 包含组/点游标、已检查数、返回位置和持久化阶段；新 `result_summary.completion_basis=paired_verified_photo`、`returned_origin` 明确结果来源。数据库新增 `task_progress`，不改词库、课堂凭证或学习证据。

## 语音合同

2026-11-22现场补丁：支持“识别房间全部人”“找出所有的人”；“识别/特别”中的“别”不算否定，明确“别识别/别拍照”仍整句阻止。“找出/找出来/识别一下”等缺少目标的残句只提示重说，不取得控制权或创建任务。后续侧边模块将普通找人新任务改为可见人体，明确说“人脸”才找匿名脸部，不确认人物身份；Pi解析已部署，网关新增详细提示未部署，详见[判断与兼容说明](VISIBOT_PERSON_BODY.md)。

USB/蓝牙管道任意短读先累积为3200字节（16kHz/16bit/单声道100ms）再交VAD，六块静音保持真实0.6秒；切换音源、断流、终态丢弃残帧。本地Vosk只解出唤醒词时也上传原整段WAV，避免同句后半命令丢失；只有唤醒词的云回复不重复ACK，取消ACK不取消终态播报。任务受理后关闭普通连续命令窗口，运行中本地明确停止仍直接执行；其他新指令先重新唤醒。没有任务且未唤醒时不上传环境录音。

有效供应商响应的空转写返回422/`NoSpeechDetected`，与503/`ASRUnavailable`分开；Pi使用原本地“没听清，请再说一遍”，纯唤醒无需追加错误。图像失败使用“任务未完成/部分完成，请查看页面”，不复用ASR故障语音。新增日志仅记录任务ID、类别、数量、文本长度及失败类型/HTTP状态，不保存原始录音、完整转写或密钥；因此旧轮“出”目标不能反向还原当时完整话语。

本地 Vosk 仍负责唤醒与明确停止；云 ASR 只接收已唤醒会话的完整短命令 WAV，保留同句唤醒后的命令。DeepSeek 整句转写不提供置信度，返回 `confidence:null`；复杂命令云端失败不会静默退成本地猜测。播放回声、音频源切换、停止、终态与旧回调使用轮次隔离。

所有最终播报≤16字符，计标点与中文数量展开。固定话术使用验证完整的 Pi 本地 WAV 包，固定提示缺失会明确报错，不复用内容已变的旧 `vision_ack.wav`。数量句使用同音色/版本/速度的本地数字和前后缀拼接，1—10片段可组成当前最多64候选所需的1—64数量句。清单之外的动态短句才调用设备语音网关，不按学生年级选语速。

用户原示例“扫描结束，共拍到N个，正在返回原位”超过16字，实际使用更短的完整句；具体话术清单以 `python scripts/visibot_prompt_pack.py catalog` 输出为准。数字拼接会产生独立片段间的停顿，韵律仍需现场听验。

公共服务新增 `POST /api/vision/devices/{device_id}/speech/asr` 与 `/speech/tts`，只接受该设备专用 Bearer 凭证及匹配的 `X-Vision-Device`。家长、微信会话、课堂 brain 凭证均不因此获得语音供应商调用权。Pi 语音的 owner 写请求还携带 `X-Vision-Voice-Epoch`，按同一 `X-Vision-Client` 单调递增；设备只在认证后登记，并在真实状态/动作队列内再校验，停止不等待旧ASR或旧队列。ASR 入站为 `audio/wav` 原始请求体（项目上限20秒/640044字节），公共服务向 DeepSeek 转为 multipart `file`；TTS JSON 仅 `{text}`，最多16字符。接口不接任意 URL、模型或密钥，不转发 `/internal/`。

服务器保管 `VISIBOT_ASR_API_KEY`、`VISIBOT_TTS_API_KEY`，Pi 只拿本设备网关凭证。新增配置与现有课堂 `TTS_*` / `ASR_*` 分离；不修改或删除 Melo/Piper。TTS 原始 WAV 须完整，通过校验后执行 `atempo=1.25` 并转16kHz单声道PCM，不向 DeepSeek 发送虚构 speed 参数。

## 蓝牙与当前音频

保留当前 USB 耳麦输入输出和应用专用路由。蓝牙软件返回连接、实际 `active_profile`、`output_ready` 和 `microphone_ready`；原麦克风未由蓝牙接口检查时为 `null`，不误报已验证。A2DP仅外放，HFP须真实非 monitor 输入。到货后单独检查 Linux USB 蓝牙适配器、profile、收音/外放、回声、停止与断连恢复，不改云台 UART 或系统全局默认音频。

## 增量交接与回退

1. 部署前另获授权，核对实际运行路径、设备映射、服务账户、环境和每个变更文件摘要。备份作用文件与配置；一致性检查保留任务、图片、参考图、原中位/标定和课堂数据。不要把当前脏工作区整体覆盖到生产。
2. 公共服务增量涉及 `english_class/vision_relay.py`、`english_class/visibot_speech.py`、`pi/visibot_prompts.py`；其现有 relay 导入的 `pi/visibot.py`、`pi/vision_runtime.py`、`pi/vision_paired_scan.py` 等依赖也须按当前文件版本核验。配置参考 `deploy/visibot-speech.public.env.example`，确认 DeepSeek 语音权限，真实 Key 只写服务端0600文件。
3. Pi 增量涉及 `pi/visibot.py`、`pi/vision_runtime.py`、`pi/vision_paired_scan.py`、`pi/vision_client.py`、`pi/visibot_voice.py`、`pi/visibot_prompts.py`、`pi/visibot_speech_cache.py`、`pi/vision_bluetooth.py`，及本地缓存校验依赖 `english_class/visibot_speech.py`、`scripts/visibot_prompt_pack.py`。保持既有音频服务命名和 Pulse namespace 映射，不能使用会重启退役课堂语音的历史安装器。
4. 先核对公共服务已支持设备专用 speech 路径，再在 Pi 合并 `deploy/visibot-speech.pi.env.example` 所需变量。精确匹配现有 device id，设备凭证留在Pi受限配置，不写小程序。不要通过课堂 brain `/voice/speech` 绕回年级语速。
5. 将已生成且验证通过的完整话术目录复制到 Pi 暂存目录；以语音服务账户执行 `python scripts/visibot_prompt_pack.py verify --bundle <目录>`，再执行 `install --bundle <目录> --cache /var/lib/english-class-edge/visibot-prompts`。工具按版本保存、校验hash/格式/文本/来源/速度后原子激活。缓存回退使用 `rollback --cache <缓存目录>`；不删除旧包或修改全局音色。
6. 网页、独立微信小程序与原视觉集成页一起更新；微信开发者工具/手机真机另验。服务重启后按既有流程现场确认位置和安全范围，不自动开启相机或运动。
7. 软件回退精确恢复本次代码/配置备份，保留新增数据库表和所有媒体；缓存可独立回退。回退新模式代码前停止新任务，由维护者检查其状态，不将新照片复核结果重解释成旧估算模式。

完整测试、音频清单、局限和现场待验项见 `output/visibot-v12-20261121/STATUS.md`。本地测试替身均在 tests；不代表真实 ASR 准确率、蓝牙或云台验收。
