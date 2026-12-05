# 2026-11-06 摄像头报错与开机启动维护

用户授权本项目优先，清理冲突相机脚本及自启。实际排查显示：**摄像头无其他程序占用，本次拍照报错是连续预览未开启。** 树莓派请求历史中两次手动拍照结果均为“请先在现场开启连续相机预览。”。此前公网中继把具体提示统一改成“设备未确认操作”，导致无法从界面判断原因。

## 已完成

- 核对Pi machine-id、所有 `/dev/video*`、`/dev/media*`、`/dev/v4l-subdev*` 的进程文件描述符，没有占用进程。未按猜测杀进程或停止其他业务。
- `/home/chs/ugv_rpi/app.py`、`/home/chs/pt_rpi/app.py` 已在11月4日停止且自启被注释。本次先备份，再将这两条已停用的自启条目从chs crontab移除；Jupyter开机项保留。没有删除厂商程序／模型目录。
- `english-vision-web`、`english-edge` 已确认并再次enable为开机自启。视觉增加对network-online与tailscaled的启动顺序，保留on-failure自动恢复；从现有视觉unit中仅移除 `After=english-edge.service`，使视觉不被缺失耳麦阻塞。systemd不支持用空After清除旧依赖，因此对实际unit做精确一项删除，未用模板整份覆盖设备特有配置。
- 同时发现原配置 `plughw:CARD=Audio,DEV=0` 的USB声卡缺失，arecord无录音设备，导致英语语音服务不断自动重启。添加只读设备枚举等待入口，不修改音频设备选择、不用模拟音频。缺耳麦时服务停留start-pre；枚举到原配置设备后自动启动。现场USB耳麦随后出现，实际日志已确认从等待自动进入“小陈同学已就绪”，无需再手动重启。
- 网页未开预览／预览断流时禁用拍照并显示先开启预览的提示；小程序同步防止发送该请求。Public只允许两条已审核固定提示（预览未开启、任务占用）透传，不向前端传递任意设备异常或秘密。
- 没有重启视觉进程：PID1679保持，当前位置X=-50/Y=0及calibrated标志保留；原默认中位文件摘要仍为 `8519f26418e588f55d10983684983e92ee5cf1dbada4c90da35c33f25c6a38ae`。原凭证、课堂库、照片未更改。本次重启了必要的Public与英语语音服务，未停止其他aibot／smart-guardian／Jupyter业务。

## 测试与实机核验

统一执行 `PYTHON=/tmp/vision-home-tests/bin/python bash scripts/test_all.sh`：**Python639项＋7子用例、Node122项通过，零失败**；编译、实际JS与shell语法通过。先复现两项Public具体提示被遮蔽、网页停任务后仍可在未开相机时点击拍照，再修复并通过回归。音频等待以单元测试验证只调用arecord/aplay的 `-l` 枚举，不打开设备。

systemd-analyze verify通过；实际生效依赖无english-edge阻塞，两个服务enabled；视觉active/running。英语语音先实测等待缺失设备，随后USB Audio出现后自动active/running，NRestarts=0（这是显式restart后的计数，之前缺耳麦的重启历史仍保留）。原视觉服务NRestarts=1是本次开机早期历史，维护过程没有重启该进程。

使用**原家长凭证、真实公网HTTPS**只读核验成功：设备列表200、camera状态200、更新网页200、/internal/tts404。相机仍关闭，execution_ready=false，尚未填写物理标定。没有发送拍照、运动、照明、自动任务或打开相机指令。

没有重启整台Pi，因此本次证明开机配置已启用且依赖生效，**未声称实际重启后验收通过**。真实预览和拍照仍由用户在设备前操作。

证据：`output/visibot-20261106/tests.txt`、`pi-checks.json`、`public-checks.json`；增量运行包 `visibot-boot-fix.tar.gz`。更新小程序为同目录 `visibot-miniprogram.zip`，不含凭证。

## 您现在操作

1. 刷新 https://english.bkeel.com/vision/ ，连接s001／camera。
2. 向上找到“连续观察”，点 **现场开启预览**，确认连续画面正常。
3. 再点“拍一张照片”。手动拍照不要求完成自动扫描的14项物理标定；自动任务仍必须先完成实测标定。
4. 若开启预览仍报错，保留界面提示和时间。当前无占用不代表未来任何程序都不能再抢占；本次清理的是已核验的旧开机入口，没有禁用无关程序。

## 备份与回退

两端各自原始备份 `/opt/english-class/backups/visibot-20261106-boot`，root0700；Pi另有启动依赖修正备份 `/opt/english-class/backups/visibot-20261106-boot-order`。备份文件带原SHA256、mode和owner，chs原crontab独立保存。

需要回退时，先确认现场无任务，再把交付包中的 `deployment/rollback.py` 放到对应机器，以root执行 `python3 rollback.py public`（token）／`sudo python3 rollback.py pi`（Pi）。脚本只回退本次维护；Pi先还原启动依赖修正，再还原网页、helper、drop-in和crontab，daemon-reload并重启英语语音；token恢复两个文件并重启Public。视觉不重启，任务／照片／课堂库／默认中位／凭证保留。回退会取消缺耳麦等待保护，USB耳麦缺失时原语音重启问题可能再次出现。

交付包的apply.py是针对维护前已知摘要的一次性安装器，已安装设备不要重复执行；不是通用首次安装脚本。
