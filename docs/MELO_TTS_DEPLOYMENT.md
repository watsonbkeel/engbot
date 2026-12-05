# Melo 中文语音接口部署与回退

本文记录接口设计和部署、回退步骤；具体上线结果以当次部署记录为准。文中的机器地址和路径来自本次环境，执行前应重新核对实际服务、目录、权限和监听地址。

## 2026-11-08 授权切换记录

- 办公室独立服务 `english-melo-tts.service` 已启用，使用 `100.74.3.56:8101`、独立随机令牌和持久模型目录；原 `english-tts.service` 及 8100、Piper 模型保持运行。中文和中英混读走 Melo，纯英文固定路由 Piper，不设静默失败回退。
- 公网 `english-public` 只变更 `TTS_BASE_URL` 和 `TTS_API_KEY`，原配置受保护备份为 `/etc/english-class/backups/melo-switch-20261108/public.env`（root、0600）；已重启公网服务，未重启学生脑端或 Pi 语音服务。恢复时若公网配置有后续变更，应只从备份恢复这两个字段并保持其他字段，避免覆盖后续修改。
- Pi 视觉唤醒缓存已替换为用户试听的 Melo 版本，原文件备份 `/opt/english-class/backups/melo-voice-20261108/vision_ack.original.wav`，SHA-256 `a3ea61725c41240a16a8b571be7ec3d5e2b673c9539e16a398f338ea1f2fdba4`；新文件 SHA-256 `fb7f011899112c425eb3b8a91fb6014df57e0ee3a8c073d1a696eac293d83b75`，16kHz、16位、单声道。其他固定提示缓存未更换。
- 统一门禁 Python 812通过、7子用例通过；Node 177通过；1条第三方弃用警告。办公室接口真实中、英文及混读 WAV 可解码，未授权401；公网真实 Providers 可返回16kHz WAV。Pi 经真实脑端 `/voice/speech` 返回中文200（单次2.15秒）及英文200（单次1.24秒），无实际扬声器播放；HTTPS health200、公开 `/internal/tts`404。三个服务均active/running、NRestarts=0。用户现场唤醒、听感及操作反馈验收尚未进行。

## 语音路径

公网 `english-public` 的内部 TTS 提供者向办公室服务器发送 HTTP `/audio/speech` 请求。独立的 `english-melo-tts` 接口只在办公室服务器 Tailscale 地址 `100.74.3.56:8101` 监听，使用 Bearer 令牌认证，不代理到公网，也不发布 `/internal/`。

现有上游合同只传文本、音色和语速，不传语言标识。接口按文本固定路由：包含中文字符的文本（包括中英混读）由 Melo 合成；不包含中文字符的文本由现有 Piper `100.74.3.56:8100` 合成。纯数字和标点也属于后一类。英文转发是固定路由，并非失败回退：Melo、Piper 或转发失败时返回错误，不自动切换音色或返回替身内容。

接口返回 WAV；公网提供者按实际内容解码并转换为 16 kHz、16 位单声道 WAV，再通过学生脑端传给树莓派。树莓派接收完整音频后播放。动态接口切换会影响经过该公网服务的所有学生，因此上线前应确认影响范围。

## 办公室服务器准备

- 保留运行中的 `english-tts.service`、端口 8100、原 Piper 程序、配置和模型。`8101` 必须在启动前确认空闲，不能直接开放公网端口。
- 新程序来自 `english_class/melo_tts_service.py`，服务模板为 `deploy/english-melo-tts.service`。计划独立安装在 `/opt/english-melo-tts/`，使用该目录下的 Python 虚拟环境和 `sherpa-onnx==2.0.1`，不能依赖可能被清理的 `/tmp` 测试目录。
- 模型使用 sherpa-onnx 的 `vits-melo-tts-zh_en` 固定版本；将模型、词典和规则文件一并放到 `/opt/english-melo-tts/model/`。本次测试的 `model.onnx` SHA-256 为 `bf30582eb1b012250a35b1a4a80e7dfbcf8485e7bb9de0d95efbbeef0e4ad86d`。模型完整性、许可证及其他文件应在安装时核验。
- systemd 模板使用 `DynamicUser=yes`；模型及虚拟环境须允许该用户读取和遍历，程序不应要求写入模型目录。服务环境文件 `/etc/english-class/melo-tts.env` 由 systemd 读取，至少包含 `MELO_TTS_BIND`、`MELO_TTS_PORT`、`MELO_TTS_MODEL_DIR`、`MELO_TTS_THREADS`、`PIPER_TTS_BASE_URL` 和新生成的随机 `MELO_TTS_TOKEN`。环境文件由 root 持有、权限 0600，令牌不写入仓库、学生目录、树莓派或命令输出。
- 安装并启动新服务后先做隔离验证：健康检查、无凭证请求拒绝、真实令牌请求返回可解码 WAV；分别验证中文、中英混读、英文及不同语速。确认失败会返回错误，且没有偷偷切换语音；核对现有 Piper 仍在运行。测试结果必须分别记录，不以 `/health` 代替真实合成检查。

## 公网切换

1. 确认公网服务实际读取 `/etc/english-class/public.env`，并记录 `english-public` 当前状态。文件含凭证，先复制到仅 root 可访问的、唯一且不覆盖的备份目录；核对备份权限、内容摘要和恢复路径。不要将文件内容或令牌打印到终端、文档或日志。
2. 仅将 `TTS_BASE_URL` 改为新私有接口地址，并将 `TTS_API_KEY` 改为新接口的随机令牌；同时保留原文件中其他配置、所有权和权限。两个值应作为同一次受保护的原子更新，不能只更改其中一个。
3. 按实际 service 配置重启 `english-public` 以加载新配置，核对服务状态与新接口健康状态，再以真实提供者链路测试中文、中英混读和英文 WAV。学生脑端通常不需要更改或重启；实际须按运行中的 service 和代码确认。
4. 保持 Piper 服务在线。部署期间不改变树莓派电机、摄像头或课堂配置，不因服务检查执行任何硬件动作。服务器联调、真实设备收音／播放及用户听感是不同验收项；未完成的项目记为未验收。

## 视觉唤醒固定应答

动态接口更换不会自动更新树莓派上的固定录音。视觉唤醒应答优先读取 `/opt/english-class/data/replies/vision_ack.wav`，应先备份原文件并校验摘要，再将经用户试听确认的 Melo 文件转换成 **16 kHz、16 位、单声道 WAV**，检查非静音与时长、权限和摘要后原子替换。程序每次播报时读取该文件，替换通常不需要重启 `english-edge`；需先核实运行版本和实际读取路径。

其他已缓存的启动、聊天唤醒或错误提示文件不会自动变声，除非另有明确更换范围。更换文件和接口检查不代表已完成真实设备听感验收。

## 回退

- 公网动态语音：从本次记录的受保护备份恢复原来的 `TTS_BASE_URL` 和 `TTS_API_KEY`，保留其他配置、原所有权和 0600 权限；重启 `english-public` 并核验原 Piper 链路。只有确认当前文件没有后续改动时才可整体恢复备份；回退时不得把令牌输出到日志或客户端。
- 视觉唤醒：从本次备份恢复原 `vision_ack.wav`，校验摘要和权限；无需为恢复缓存自动转动设备。
- 独立 Melo 接口与模型是否停止或删除，应按后续维护决定执行。不要删除或覆盖原 Piper 服务与模型，也不要在恢复时改动不属于此次切换的其他配置。
