# Visibot 红气球自主巡检｜方案与部署交接

> 交接日期：2026-11-04（北京时间）  
> 项目负责人：watson；助手称呼：小B。  
> 用途：新开对话后，直接读取本文接续产品设计与开发。  
> 状态：手动网页控制已部署；自主红气球任务仅完成方案，尚未开发。本文不是上线授权。  
> 安全：仅摄像头观察、云台移动、居中与拍照，不包含发射、击破、激光或其他破坏装置。本文不含任何密钥或控制凭证明文。

## 1. 新对话先看这几条

1. 用户要的是：语音下达任务 → 扫描可见区域的红气球 → 跨画面去重并编号 → 逐个访问 → 图像闭环居中 → 稳定停留2秒 → 拍照 → 网页可视化记录。
2. 目前能做手动云台移动、网页灯光开关、拍照、照片鉴权显示；不能把这些现成功能当作已实现自主巡检。
3. 正确设备为 `chs@100.73.202.93`，网页为 `http://100.73.202.93:8765/`。不要使用 Mac 上的 `ssh pi` 别名，之前曾连到另一台设备。
4. 本地工作区有大量未提交和未跟踪文件；只克隆仓库或只查看 HEAD 会丢失本轮视觉功能。不要 reset、clean 或覆盖整个目录。
5. 灯光控制的换行符错误已经修复并部署，开关接口成功，但物理灯是否亮起仍未收到用户确认。
6. 付费图像分析必须保持 `VISION_ANALYSIS_ENABLED=0`；之前的一次付费测试授权不等于持续或批量授权。
7. 新对话先只读核对、明确下一步范围；不得因交接而自动移动、回中、拍照、开灯、重启、部署或调用付费 API。

## 2. 用户需求与产品边界

### 2.1 原始目标

用户描述“类似智能防空系统”的体验，可语音说“帮我消灭这个房间里的全部红气球”。其明确要求的实际动作是：寻找红气球、标上1/2/3等编号、逐个让气球在摄像头画面中居中、拍照、停留2秒，并通过页面可视化记录过程。

方案将其定义为“红气球自主巡检系统”。如后续保留演示口令，其执行语义仍只允许定位与拍照，结果使用“定位完成／拍照完成”，不声称气球被消灭。

### 2.2 首版推荐范围（尚待用户确认）

- 固定机位、稳定照明、3—5只相互分开的静止或轻微摆动红气球。
- 扫描范围由用户设定，并经过机械边界与视场标定，不默认全角度扫满。
- “全部”只表示本次设定区域内可见并确认的气球，不能保证家具后方、遮挡处或机械盲区无遗漏。
- 不承诺快速飞行气球跟踪、任意场景绝对去重、距离估计或真实三维房间定位。
- 网页展示扫描方向／覆盖情况，不制作看似精确但无测距依据的房间三维坐标。

### 2.3 推荐验收流程

| 阶段 | 行为 | 完成证据 |
|---|---|---|
| 准备 | 获取独占控制权、确认参考位置和扫描边界 | 任务已创建，校准条件满足 |
| 扫描 | 按有重叠的蛇形网格移动并观察 | 每个扫描位置有真实观察记录 |
| 建档 | 检测红气球，多帧确认、跨画面关联去重 | 目标档案、缩略图、关联依据 |
| 编号 | 扫描结束后冻结本任务编号 | 同一气球后续不随排序改变编号 |
| 访问 | 移动至目标大致方向，再重新识别同一目标 | 当前图像确认目标身份 |
| 居中 | 依据图像中心误差小步修正 | 连续画面中中心误差满足阈值 |
| 保持 | 同一目标连续稳定居中2秒 | 单调时钟计时及有效观察记录 |
| 留证 | 保存照片并复核目标仍居中 | 编号关联的有效最终照片 |
| 汇总 | 继续下一编号，最后汇总 | 成功、丢失、失败、未覆盖分别统计 |

### 2.4 居中与停留的判定

- “居中”指气球轮廓中心接近画面中心，不要求气球占满照片。
- 初始建议阈值：横向、纵向中心偏差分别不超过画面宽、高的3%；这是拟定参数，需现场验收后调整。
- 连续2秒内目标应可见、身份一致、位置达标且画面稳定；目标偏离、丢失或再次移动后重置计时。
- 不能仅在一次检测后 sleep(2) 就宣布稳定完成；不能拿现有0.8秒串口等待或1秒曝光等待代替。
- 最终高分辨率照片应再次复核；照片失焦、遮挡、拍偏或保存失败不得标记完成。
- 每个目标设最大调整次数、寻找超时和任务总时限；无法完成时记录原因，避免无限追逐。

## 3. 页面与交互方案（未实现）

### 3.1 页面三个区域

1. **观察区**：当前画面、更新时间、气球框和编号、画面中心标记、当前处理编号、阶段、居中误差、2秒稳定计时。旧画面或断流要明确提示，不能伪装为实时画面。
2. **气球档案区**：编号、发现缩略图、待处理／处理中／完成／丢失／失败状态、估算观察方向、完成照片、时间与异常。编号是在网页／照片上叠加，不投射到实体气球。
3. **任务记录区**：扫描开始、发现、疑似重复、合并、访问、调整、稳定、拍照、失败等事件时间线；刷新后能恢复，支持查看历史任务。

### 3.2 控制规则

- 提供开始、暂停、继续、停止任务，以及明确的手动接管。
- 自动任务期间禁止其他网页或语音入口悄悄改变云台；接管必须改变任务状态并停止旧任务的后续动作。
- 停止要撤销排队动作，避免停止后仍继续执行下一目标；原生硬件调用不一定能瞬间中断，应诚实显示“正在停止”。
- 断网、失去控制权、相机失效、越界、任务超时均进入可解释的暂停／失败状态。
- 重启后记录“任务中断”，重新核对参考位置后才能恢复，不自动重放历史动作。

## 4. 技术架构建议（未实现）

```text
语音入口 / 网页入口
        ↓
统一任务控制服务（单设备所有者、串行队列、取消与接管）
        ├─ 任务相机会话 → 低分辨率连续帧 → 本地检测与关联
        ├─ 云台移动 → 图像复核 → 微调 → 连续稳定2秒
        ├─ 高分辨率最终照片 → 复核 → 归档
        └─ 本地数据库：任务 / 目标 / 观测 / 事件 / 照片
                                  ↓
                   网页状态、编号档案、可追溯时间线
```

- **检测**：首版建议本地红色分割、形态学处理、轮廓／椭圆与面积筛选、多帧确认。红色不自动等于气球，必须用红色家具、衣物、反光等做负样本验收。尚未安装或选定检测依赖。
- **去重**：联合重叠图像、背景特征、外观、观察方向关联，方向只能是弱线索。身份不确定时标记，不强行合并，也不反复新增正式编号。静止首版不保证任意相似目标重新出现后仍可唯一识别。
- **相机**：任务期间一个所有者保持相机会话，低分辨率帧用于检测，最终高分辨率照片留证；不能继续把每次相机冷启动当作高频闭环。
- **标定**：先实测镜头视场、像素误差与转角关系、转动方向、回差、最小有效步长和可达边界。分辨率不等于视场角。
- **存储**：拟用树莓派本地SQLite，保存任务、目标、事件、照片关系；与英语课堂数据库分离，具体路径和迁移方式待设计。
- **身份字段**：建议至少 task_id、target_id、observation_id、event_sequence。目标编号仅保证任务内稳定；记录关联置信度、估算角度、检测框、时间、结果和失败原因。
- **接口**：未来任务创建／查询／暂停／继续／停止／事件／档案路由均尚未实现；不要把方案字段当成现有API契约。需同步测试和接口文档。
- **模型费用**：先走本地视觉，不默认接付费模型；如不足，再说明预计调用次数与预算，获明确确认后测试。现有文字场景描述模型接口不等同于检测器。

## 5. 当前部署拓扑

### 5.1 工作区与版本

| 项目 | 位置／状态 |
|---|---|
| Mac工作区 | `/Users/watson/Downloads/miniprogram/english-class-assistant` |
| 仓库 | `https://github.com/watsonbkeel/engbot`（项目既有资料所载，本次未访问远端核验） |
| 本地HEAD | `78a259f`，`docs: 更新 DEPLOYMENT.md - 推荐本地 Piper TTS 并明确 2核8G 资源评估` |
| 树莓派代码 | `/opt/english-class`，非git解压／逐文件部署 |
| 云端代码 | `/opt/english-class`，另有学生运行副本 |

**重要版本风险：**仓库是约定的最终真相源，但当前视觉工作尚有未提交改动。不能假定远端仓库HEAD已经包含现有视觉功能。应在新对话先核对工作区、运行文件和提交差异，再决定如何回流；未经要求不提交、不推送。

本次文档准备时本地 `git status --short` 显示：

- 已修改：`README.md`、`docs/TEST_REPORT.md`、`pi/audio.py`、`pi/english_voice.py`、`requirements-voice.txt`、`tests/test_v3_reliability.py`。
- 未跟踪：`pi/vision.py`、`pi/vision_api.py`、`web/`、四份视觉专项测试、`scripts/vendor_camera_control.py`、`deploy/english-edge-vision.conf`、`deploy/english-vision-web.service`、`deploy/vision-web.nginx.example`。
- 另有 `.pytest-light-before/`、`.pytest-light-verified/` 测试输出；不要当源码打包或擅自清理。
- 本交接文件创建后也会是新增文件；以上列表不是以后永远有效的工作区快照。

### 5.2 树莓派访问与目录

| 用途 | 当前已知配置 |
|---|---|
| SSH | `ssh chs@100.73.202.93`，Mac密钥直连 |
| 网页 | `http://100.73.202.93:8765/`，访问端需具备Tailscale连通性 |
| 网页监听 | 仅 `100.73.202.93:8765`，不是公网 `0.0.0.0` |
| 环境文件 | `/opt/english-class/.env` |
| 网页凭证 | 上述文件中的 `VISION_WEB_TOKEN`，不在本文展示 |
| 照片目录 | `/home/chs/vision_images` |
| 串口 | `/dev/serial0`，此前解析为 `/dev/ttyAMA0` |
| 硬件库 | `/opt/english-class/hardware/ugv_rpi`，依赖BaseController与serial |
| 系统硬件Python | `/usr/bin/python3`，含picamera2和serial |
| 网页／音频venv | `/opt/english-class/.venv/bin/python`；不要假设含系统硬件库 |
| 硬件锁 | `/var/lib/english-class-edge/vision-hardware.lock` |

网页使用HTTP是因为目前仅在Tailscale保护网络内访问；不要因此放宽英语业务公网HTTPS要求。不得顺手开放公网端口或改成所有网卡监听。

### 5.3 树莓派服务

| 服务 | 启动入口 | 备注 |
|---|---|---|
| `english-vision-web.service` | `/opt/english-class/.venv/bin/python -m pi.vision_api` | FastAPI网页与控制API，User/Group=chs，读取 `.env` |
| `english-edge.service` | `/opt/english-class/.venv/bin/python -m pi.english_voice --env /opt/english-class/.env` | 原语音／课堂入口，不能随意停掉 |
| edge视觉drop-in | `/etc/systemd/system/english-edge.service.d/vision.conf` | 照片目录与系统硬件Python配置 |

网页本地模板：`deploy/english-vision-web.service`，含 `ProtectHome=tmpfs`、照片目录bind、`dialout video render`组及受限写目录。此前设备模板 `ReadOnlyPaths` 与本地模板存在差异，接手时以 `systemctl cat` 实测，不能直接整份覆盖。

网页运行依赖记录为FastAPI 0.162.0、uvicorn 0.54.0、Pydantic 2.14.1；这是此前安装结果，不代表以后所有环境版本。`requirements-voice.txt` 已添加FastAPI/uvicorn范围。

### 5.4 云端与语音依赖（既有部署记录，本次未重新连接核验）

| 项目 | 已知位置／配置 |
|---|---|
| 业务公网入口 | `https://english.bkeel.com`；学生脑端通过 `/students/s001` |
| 云端SSH | `root@100.117.92.13`，Tailscale可达；公网22已关；偶发认证闪断可用ControlMaster复用 |
| 公共服务 | `english-public.service`；配置 `/etc/english-class/public.env` |
| 学生脑端 | `english-brain@s001`；配置 `/etc/english-class/students/s001.env` |
| 运行副本 | public运行 `/opt/english-class/english_class/`；脑端运行 `/opt/english-class/students/s001/english_class/`，相关修改需同步 |
| TTS | `/opt/english-tts`，`english-tts.service`，`100.117.92.13:8100`，仅Tailscale隔离 |
| 音色 | 英文 `en_US-lessac-high`；中文 `zh_CN-huayan-medium`；备用 `en_US-amy-medium` |
| ASR | Qwen3-ASR-1.7B，`100.74.3.56:3102/v1/audio/transcriptions`，语言用English/Chinese；Vosk兜底 |

普通聊天复用小程序中用户配置的DeepSeek地址、模型和Key，凭证留服务器，不另设聊天Key、不下发Pi。普通聊天完整端到端验收此前仍未完成。

**网络边界：**英语课堂业务让手机、小程序、Pi各自联网，通过公网HTTPS通信，不依赖同一局域网或Tailscale；当前独立视觉网页是用户选择的Tailscale直连入口，两者不能混淆。

## 6. 当前代码与API索引

| 文件 | 职责 |
|---|---|
| `pi/vision.py` | 视觉口令解析、移动预校验、硬件子进程、灯光、拍照、受开关约束的图像分析 |
| `pi/vision_api.py` | 网页服务、Bearer鉴权、移动／回中／灯光／拍照／照片下载 |
| `web/vision-control/index.html` | 手动控制台，凭证存在标签页sessionStorage，照片带鉴权fetch后用Blob显示 |
| `pi/english_voice.py`、`pi/audio.py` | 语音入口、模式切换与收音播放相关改动 |
| `scripts/vendor_camera_control.py` | 旧厂商进程检查、明确参数下禁用／测试／拍照计时 |
| `tests/test_vision_hardware.py` | 灯光真实换行、头灯单路及错误文案回归，使用硬件替身 |
| `tests/test_vision_commands.py`、`tests/test_vision_sequence.py` | 视觉入口、命令、连续动作等回归 |
| `tests/test_vision_api.py` | API鉴权、校准前置、参数与拍照路由测试 |
| `docs/TEST_REPORT.md` | 最新专项实测位于顶部；不能只读历史“全绿”小节 |
| `.workbuddy/memory/2026-11-04.md` | 本次故障处理和方案记录 |

### 6.1 已存在的网页接口

下列路由均属于Pi的8765端口，不是云端同名课堂接口。

| 方法／路径 | 鉴权 | 功能／注意事项 |
|---|---|---|
| GET `/` | 无 | 控制页面，no-store |
| GET `/health` | 无 | 网页服务健康，不代表相机、云台或语音全部正常 |
| GET `/api/status` | Bearer | 内存角度、校准标志、灯状态、最近照片、分析关闭标志 |
| POST `/api/center` | Bearer | 真实云台回中；成功后置网页校准标志 |
| POST `/api/move` | Bearer | `{direction: left/right/up/down, angle: 1..180整数}`；首次须回中 |
| POST `/api/lights` | Bearer | `{on: true/false}`；控制头灯 |
| POST `/api/capture` | Bearer | 拍一张，返回name与照片URL |
| GET `/api/photos/{name}` | Bearer | 照片目录边界校验、鉴权下载、no-store |

无自动扫描、目标检测、编号、持续视频、任务持久化或历史时间线接口。没有网页图像分析接口，也不接受任意串口payload。主 `docs/API.md` 尚未完整登记这组独立视觉路由，以上以实际代码为依据。

### 6.2 云台与灯光协议注意事项

- 厂商调用：`gimbal_ctrl(x, y, 50, 0)`，必须是四个位置参数。
- 已知方向：X正向右、负向左；Y正向上。
- 当前软件边界：X为[-180,180]，Y为[-30,90]；不等于全部机械范围已验收。
- 串口设exclusive，覆盖厂商异步send_command为同步写入，再flush，防止关闭串口前数据还在队列。
- 灯光：`{"T":132,"IO4":0,"IO5":255}` 为头灯开，IO5=0为关；IO4为底灯。
- **必须发送真实LF换行符 `\n`，不能发送字面量反斜杠+n。**此前灯不响应就是这个错误。
- 当前x/y是进程内累计指令值，不是编码器反馈；“写入成功”不能证明“已到位”。

## 7. 已修复问题、证据与备份

### 7.1 历史网页与拍照故障

- `Cannot read properties of undefined (reading 'x')`：refresh没有返回值导致重复render(undefined)，已补返回值及防御。
- 照片鉴权：不能直接用不带Bearer的img地址，已改fetch鉴权后生成Blob URL。
- 厂商旧相机程序独占摄像头导致拍照失败：用户明确授权禁用后，注释两条旧app.py开机项，并停止旧占用进程。
- 禁用对象为 `/home/chs/ugv_rpi/app.py`、`/home/chs/pt_rpi/app.py`；不删除厂商目录、不停止整个cron，Jupyter开机项保留。
- crontab备份：`/opt/english-class/.backups/disable-vendor-camera-20261104-103814/crontab.before`。

### 7.2 2026-11-04灯光修复

- 修改 `pi/vision.py`：正确LF；`lights_ctrl(0,value)`仅控制头灯；新增“照明灯控制失败”专属文案。
- 代码备份：`/opt/english-class/pi/vision.py.bak-20261104-104700`。
- 诊断脚本备份：`/opt/english-class/scripts/vendor_camera_control.py.bak-20261104-104851`。
- 当次部署后本地／设备SHA256一致：
  - `pi/vision.py`：`9ae7e4e4cbb243c915a8acb12d40e024a7db49aaf3bf438b0200b9cf76c6d177`
  - `scripts/vendor_camera_control.py`：`d9cb87ae3569f8ca3e8a6ebc969813ffbe067cdee7bbd711ca36eb499e844505`
- 灯光关指令0.732秒、开指令0.726秒，接口均返回成功。**只验证发送路径，物理亮灯尚待watson确认。**当次测试最终留开，不代表现在仍保持打开。
- 当次未重启网页服务，服务active/running、NRestarts=0；云台软件状态X=-42/Y=13未被本轮操作改变。这是历史快照，不可用于新对话直接操作。

### 7.3 拍照与性能实测

| 项目 | 2026-11-04单次结果 |
|---|---|
| 拍照API | 1.970秒 |
| JPEG | `capture_20261104_104920_287d562e.jpg`，246453字节 |
| Pi本机下载 | 0.009秒，完整JPEG |
| Mac经Tailscale下载 | 0.302秒，响应头0.037秒、正文0.264秒 |
| 下载权限 | 带凭证200，未授权401 |
| 额外相机分段测量 | 导入0.461秒、配置0.071秒、启动0.014秒、曝光稳定1.000秒、编码0.039秒、关闭0.072秒；总1.656秒 |

本轮真实拍照2次，没有模型调用，没有转动；保持1920×1080、1秒曝光等待，未实现速度优化。过去曾出现大图下载约11秒，因此本次0.302秒不能代表所有设备和网络。

### 7.4 测试状态

- 灯光回归先复现3项失败，修复后视觉专项：**66通过、另3个子用例通过、1条第三方弃用警告**。
- 此轮未重跑全项目统一门禁，不能声称全项目全绿；历史课堂mock失败／测试收集问题不能被旧版全绿报告覆盖。
- 所有自动检测、去重、闭环居中和2秒停留都尚无实现或验收证据。

## 8. 接手时必须关注的未解决问题

| 优先级 | 问题 | 后续处理 |
|---|---|---|
| P0 | 网页与语音分别持有Vision实例，状态可能分裂 | 先统一设备所有权和任务队列 |
| P0 | flock只锁单次硬件动作，非完整任务；多客户端计算角度不原子 | 实现服务端串行调度与接管，不只靠前端busy |
| P0 | 无物理角度反馈、重启内存归零 | 图像闭环确认；重启后重新参考，不自动续跑 |
| P1 | 无FOV与机械标定、无本地检测和跨图去重 | 先标定和单目标，再多目标 |
| P1 | USB声卡此前缺失，english-edge因Audio设备不存在而重启 | 重新只读检查录音卡与日志，不声称语音已恢复 |
| P1 | 灯光物理效果未确认 | 请watson现场确认，不能用HTTP200代替 |
| P1 | 部分API响应无x/y等字段，前端render缺省值会误重置位置／校准显示 | 补前端回归，合并已有状态或统一完整响应 |
| P1 | 相机每次冷启动，缺少连续观察 | 在统一所有者下引入任务相机会话 |
| P2 | 网页busy持续到图片加载完成、Blob URL回收待完善 | 区分拍摄／传输进度并回收资源 |
| P2 | `pi.vision_api --env`导入 `.run.load_env`，而pi/run.py不存在 | 现部署使用systemd EnvironmentFile不走此支路，后续补测试修复 |
| P2 | README写回环反代／pi.env，实际是Tailscale绑定／.env | 部署时以设备实测为准，避免照抄旧模板 |
| P2 | 新视觉代码尚未提交 | 逐文件校验并明确代码回流方案 |

## 9. 分阶段推进与验收清单

### 阶段A：单气球闭环

先处理设备统一所有权和标定，再实现单气球检测→居中→连续保持2秒→照片复核。同步提供最小状态页面和停止入口。

验收：左右上下偏移能纠正；中心误差达标；气球离开或画面中断会重置计时；停止后没有排队动作继续执行；保存失败不会记完成。

### 阶段B：多气球扫描与编号

加入有重叠的区域扫描、跨图关联、编号冻结、逐个访问与丢失处理。

验收：受控3—5只气球数量正确，重复视角不新增编号，红色杂物不误算，目标丢失不会无限寻找，不确定身份有明确状态；每个完成编号都有自己的有效照片。

### 阶段C：产品化记录与语音任务

接入语音任务、暂停继续／停止、数据库和完整时间线、历史查看、断线恢复。

验收：刷新不丢任务记录，多客户端不抢控制，重启标记中断且不自动运动，课堂和普通聊天入口不被破坏，无未经授权的付费调用。

上述阶段是推荐顺序，尚不代表用户已批准开发或部署；下一对话先确认从哪一步开始。

## 10. 接手操作手册

### 10.1 先读资料

按顺序读取：本文 → `AGENTS.md` → `README.md` → `docs/DESIGN.md` → `docs/API.md` → `docs/TEST_REPORT.md`顶部补充 → `pi/vision.py` → `pi/vision_api.py` → 控制网页 → 相关测试。

`DEPLOYMENT.md`是通用整套部署说明，包含历史示例，不是当前设备配置快照；不要按它重新安装整套服务。

### 10.2 允许优先执行的只读检查（需在用户要求检查设备时使用）

```bash
# 明确目标设备，不使用ssh pi别名
ssh -o ConnectTimeout=15 chs@100.73.202.93 'date -Is; hostname; systemctl show english-vision-web -p ActiveState -p SubState -p NRestarts; systemctl is-active english-edge'

# 查看真实服务单元与沙箱，不输出环境文件全文
ssh chs@100.73.202.93 'systemctl cat english-vision-web; systemctl cat english-edge'

# 网页健康，不表示硬件已通过验收
curl --max-time 10 http://100.73.202.93:8765/health

# 只读核对部署代码
ssh chs@100.73.202.93 'sha256sum /opt/english-class/pi/vision.py /opt/english-class/pi/vision_api.py /opt/english-class/web/vision-control/index.html'

# 有界查看日志；不要直接公开原始日志中的隐私信息
ssh chs@100.73.202.93 'sudo -n journalctl -u english-vision-web --since "30 minutes ago" --no-pager -n 60'

# 检查录音设备和硬件占用，不录音、不拍照
ssh chs@100.73.202.93 'arecord -l; sudo -n fuser /dev/video0 /dev/ttyAMA0'
```

fuser无占用时可能返回1，不应只看退出码就判断设备故障。`systemctl cat`若以后出现内联秘密值，也必须脱敏，不向聊天或交接文件复制。

现有维护脚本默认只读检查（读取状态、crontab与占用）：

```bash
ssh chs@100.73.202.93 '/usr/bin/python3 /opt/english-class/scripts/vendor_camera_control.py'
```

**有副作用的参数，不要自动执行：**`--disable`改crontab并停止精确匹配的旧进程；`--capture-test`真实拍照1次；`--light-test`关后开并留开；`--profile-camera`额外真实拍照1次。默认检查不会执行这些动作。

### 10.3 测试与部署纪律

- 行为修改前先写失败回归；硬件替身必须在测试目录，正式运行不得悄悄换成mock。
- 专项测试示例（在项目根目录执行）：

```bash
/Users/watson/.workbuddy/binaries/python/envs/default/bin/python -m pytest \
  tests/test_vision_hardware.py tests/test_vision_commands.py \
  tests/test_vision_sequence.py tests/test_vision_api.py -q
```

- 统一测试入口为 `bash scripts/test_all.sh`，要求Python 3.11+、测试依赖、Node.js及ffmpeg。出现临时目录权限冲突时，选新建的项目内basetemp并记录原因；不要清理个人目录。
- 部署须用户明确要求；每个远程修改文件先做时间戳备份、验证备份，再只同步必要文件，逐文件SHA256核对。
- 不用整目录覆盖部署，不覆盖 `.env`、数据库、照片、其他业务或厂商目录；不要广泛chmod/chown来掩盖权限问题。
- 部署后区分单元测试、接口成功、真实物理效果和现场语音验收，不能混为“全部通过”。
- `pi/vision.py`的硬件函数由每次新子进程加载，因此上次灯光硬件分支修复无需重启服务；但已运行进程内的类方法、解析器、API和语音代码变更通常需要重载／重启，不能一概免重启。
- 重启网页服务会丢失内存角度／校准，先保存状态并说明影响，不能擅自回中。完整任务系统尚无恢复机制。
- 不停止既有aibot或英语生产服务，不为视觉功能顺手重构其他业务；花钱、删除、不可逆变更、公开发布或重大影响操作都先确认。

## 11. 可直接粘贴到新对话的接手指令

> 请先读取本地文件：
> `/Users/watson/Downloads/miniprogram/english-class-assistant/docs/VISIBOT_HANDOVER_2026-11-04.md`
>
> 我是watson，继续这个树莓派摄像头双轴云台项目。目标是纯摄像头的红气球自主巡检：语音启动后扫描可见区域、去重编号，逐个图像闭环居中，连续稳定2秒并拍照，网页可视化保存过程和结果。不包含发射或击破。
>
> 现有手动网页为 http://100.73.202.93:8765/，正确SSH为 chs@100.73.202.93。本地代码有未提交和未跟踪文件，不要重新克隆后覆盖。不要用ssh pi别名。
>
> 先读交接资料及AGENTS.md，核对代码，简要复述已实现与未实现的边界。接着给出“单气球闭环”第一阶段的具体实施计划、改动文件、测试和验收方式，等我确认再开发和部署。
>
> 不自动操作云台、不回中、不拍照、不改灯、不重启服务、不部署或推送。图像付费分析保持关闭，未经预算确认不调用付费API。不要因已有接口返回成功就宣称物理效果已验收。不要扩展到英语课堂或其他业务。

## 12. 本交接的证据范围

本文整合当前对话、项目代码、部署文件、本地git状态和此前真实设备测试。编写交接时未重新连接设备、未重新执行硬件测试或模型调用；“服务运行”“角度”“灯状态”“下载速度”等均明确属于此前测量，接手后须按需重新核对。

主要依据：`README.md`、`DEPLOYMENT.md`、`docs/DESIGN.md`、`docs/API.md`、`docs/TEST_REPORT.md`、`pi/vision.py`、`pi/vision_api.py`、`web/vision-control/index.html`、`deploy/english-vision-web.service`、`deploy/english-edge-vision.conf`、`scripts/vendor_camera_control.py`、项目工作记录。
