# 开机位置自检

正常启动或视觉服务重启后，已安装并配置好的设备可直接语音使用。位置来源是舵机实际反馈，不是软件初始零位，也不是上次退出时保存的坐标。自检不转动、不亮灯、不打开相机；收到语音任务后沿用现有相机准备流程。

## 检查逻辑

1. 显式启用 `VISION_STARTUP_CHECK=pan_tilt_feedback`。仅适用于已核实的 Waveshare PT 固件及固定安装；默认 `disabled`，未知值明确报配置错误。
2. 校验已有 `vision-calibration.json` 与 `vision-home.json`。首次安装仍须实际设置中位、方向及允许的范围；缺失、无效或中位越界时拒绝就绪。不重写或扩大这些配置。
3. 使用现有 `VISION_PYTHON` / `VISION_BASE_DIR` / `VISION_SERIAL` 和统一硬件锁。在 RAM 中关闭云台稳定模式（T137），启用诊断与命令回显（T605、T143），打开云台反馈模块（T4），读取 T130/T1001 的 `pan`、`tilt`。没有移动、灯光或 Flash 写入命令。`r/p/y` 是 IMU 姿态，不能代替云台角度。
4. 要看到启用诊断后的命令回显；读取完整 2 秒窗口，预热后至少 3 个有效样本，跨越至少 0.5 秒、双轴波动不超过 0.5°、最后样本距结束不超过 0.3 秒。收到任一轴 T1005 故障、缺轴、非有限数字、超时或抖动则失败。结束恢复默认诊断/回显设置，反馈模块保留在 RAM 中。
5. 精确反馈值必须在已保存范围内，通过后才四舍五入更新现有整数坐标及本次就绪状态。停止代次或关闭状态变化后，迟到结果不得恢复就绪。旧任务不会自动恢复、重启或取消。

相机与视觉方向检查仍按原有任务流程执行。此项自检校验舵机位置与配置，不检测周边新障碍物或设备底座搬动；改变安装方式/允许范围后需重新设置。

## 状态与语音

鉴权 `GET /api/status` 及 WebSocket status 增加 `startup_check`：

```json
{"state":"ready","code":"ready","message":"开机自检通过，可直接对话。","position_source":"servo_feedback","position":{"pan":-49.58,"tilt":0.09}}
```

`state` 为 `disabled/checking/ready/failed`；`position_source`、`position` 仅成功时提供，是本次启动测量值，非持续遥测。`code` 还包括 `no_profile/no_home/outside_range/servo_error/unavailable/unstable/cancelled/configuration/maintenance`。原 `execution_ready` 仍是当前任务的就绪依据；原 `self_check` 是任务视觉方向检查，两者独立。

公网已有鉴权中继原样转发该字段，不增加接口或权限；brain 无新增视觉接口。语音前置检查最多等待 8 秒，并响应停止；失败按错误码播报短句，不朗读任意服务端错误。未启用时兼容原手动准备流程。保持现有固定提示音包与“到，请指示”录音；新错误短句走既有真实 TTS 通道。网页、小程序显示检查中/通过/具体失败原因。

## 部署

只对已核实的 PT 设备，在视觉 owner 服务配置中设置 `VISION_STARTUP_CHECK=pan_tilt_feedback`，不要给不兼容板型启用。可将下列内容保存到视觉服务的 systemd drop-in（原环境 `english-vision-web.service.d/50-startup-check.conf`；独立发行版 `airforce-vision.service.d/50-startup-check.conf`）：

```ini
[Service]
Environment=VISION_STARTUP_CHECK=pan_tilt_feedback
```

同步 Pi 的 `vision_startup.py`、`vision_runtime.py`、`vision_api.py`、`vision_client.py` 及网页；公网仅更新网页，现有状态中继原样转发新增字段；本次没有共享输入模型变更，不升级公网旧版的其他 Pi 模块。独立小程序同步 utils/protocol.js 和设备页。备份被改源码、任务库、原配置与中位/范围/媒体密钥，先检查没有在途操作/活跃任务，再 daemon-reload 并仅重启本项目视觉和语音服务。保持原始麦克风/音量/提示音、无关服务不变。

验收 `/health`、未授权拒绝、`startup_check.state=ready`、`execution_ready=true`、相机保持关闭；现场再说“防空营长”及任务验证。失败请根据错误码检查接线/供电/配置，不改为软件假就绪。回退时恢复本次备份文件与原 drop-in，仅重启受影响服务；旧版本恢复手动准备流程。自动自检成功不代表完成微信真机或端到端语音验收。


## 2026-12-03 冷启动临时读取失败恢复

实机冷启动后首次读取返回unavailable，旧实现立即保留failed状态；数分钟后同一读取程序已能取得真实反馈，但不会自动重新检查。这使第一个任务仍被旧的失败状态拒绝，服务active并不代表位置自检成功。

现只对unavailable（暂时不可读）和unstable（暂未稳定）增加有限重试：总计最多3次，间隔0.5秒、1秒。每次都是重新读取完整诊断/稳定窗口，不复用上次坐标；每次读取子进程原有6秒超时保留，最坏约19.5秒加少量调度开销。硬件故障、范围越界、配置缺失、维护和取消不重试。准备阶段继续显示checking；最终成功仍须满足原真实反馈、保存范围和代次条件，全部失败才返回failed。首次失败的具体底层原因旧日志没有保留，不能断定为某一条串口报文丢失。

新增startup_feedback日志记录尝试次数、重试原因及最终ready/failed，不记录凭证。停止或服务关闭会终止等待，禁止下一次读取或迟到就绪。语音原有8秒等待预算不扩大，若自检仍未完成，提示正在自检，用户稍后重说；不会悄悄排队执行旧口令。

本批无公开API字段、配置或音频改动，只更新Pi的vision_runtime.py；不移动、不亮灯、不打开相机，不自动恢复刚才未受理的任务。回退恢复单文件备份并重启视觉服务即可；语音、音量和提示音保持。冷启动重试、故障不重试、停止取消及复读越界由测试替身验证，真实开机体验仍须另行验收。

本补丁已在既有Pi定向部署，服务重新读取实际双轴位置后startup_check=ready、execution_ready=true。仅视觉服务重启，语音PID、音频状态、任务历史及708个配置/提示音文件保持。原工程完整门禁1797 Python＋10子测试、308 Node；独立仓库1258 Python＋3子测试、158 Node通过，线上基线候选59项定向测试通过。新增9项回归覆盖临时故障恢复、重试耗尽、硬故障不重试、停止及越界。本次尚未再做整机冷启动验收，不宣称故障概率已归零。
