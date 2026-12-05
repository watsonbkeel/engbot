## 2026-12-01 独立视觉小程序本机记忆连接（本地更新）

重新导入 `visibot-miniprogram/` 并编译；首次输入用户编号、设备编号和家长连接密码，现有授权设备列表核验成功后由小程序本机保存密码并自动连接。此方式不需要微信登录或服务端 AppSecret；密码属于家长凭证，具有该账号既有家长权限，不适合共用手机。设备页可清除本机记录。此更新只改小程序，不需部署服务端；现有微信会话仍兼容。尚未发布，实际微信真机、域名和设备连接须分别验收。

## 2026-11-23 语音条件交接与微信自动连接（软件集成中）

新增严格旧任务ID/代次的交接收据、当前轮次开始时间，以及小程序独立前台双续约。普通目标不抢占；明确取消后仍须等待旧动作及关灯收尾，再做原位置/画面安全检查。微信首次验证已有连接密码后绑定真实微信身份，后续静默续登；撤销原凭证或设备授权即失效。

[完整接口、安全边界、客户端与部署合同](docs/VISIBOT_VOICE_HANDOFF.md)。全量测试、部署与实体验收以本轮交付记录为准，本文不表示已上线。

## 2026-11-22 六点逐张识别、汇总后居中

后续侧边人体模块：用户明确“先部署到Pi”后，仅合并Pi `pi/vision_client.py` 的目标解析并重启 `visibot-voice`，保留视觉owner PID3298及当前预览/位置/范围。备份 `/opt/english-class/backups/visibot-person-body-pi-20261122-152645`；没有配置/API字段/音频变更。网关 `english_class/vision_cloud.py` 的新增识别提示仅本地开发，未部署；线上已有person能力可用于本次验收。旧人脸任务不转换，验收请新建普通找人任务或显式编辑人体类别。[报告、回退及现场边界](output/visibot-person-body-20261122/STATUS.md)。

随后语音重复提示修复仅更新Pi `pi/visibot_voice.py`，只重启`visibot-voice`，保持视觉服务PID、相机预览、当前位置/范围确认及本地音频包。依据线上语音文件基线备份、空闲检查及逐项保护，失败自动回退；不因验证自动发任务或移动云台。完整验证/备份见[语音交付](output/visibot-voice-repeat-20261122/STATUS.md)。

用户已明确授权生产部署及重启。最新 `scan_then_align` 调度与最小文件范围见[合同](docs/VISIBOT_SCAN_THEN_ALIGN.md)，本轮包、摘要、备份、回退和结果见[交付](output/visibot-stream-scan-20261122/STATUS.md)。仅Pi视觉/语音和公网API服务重启，不动aibot/退役课堂服务。先验证无任务/动作、线上基线和依赖，再备份配置/数据/媒体及核对音频摘要；公网共享输入类从实际旧文件精确替换，禁止整个工作区覆盖。回退只恢复本次代码，不回滚用户业务数据；新加文件按备份缺失记录删除。

视觉服务重启关闭相机，当前软件姿态及现场确认失效；保存的默认中位/范围不改。部署不自动回中或拍照亮灯。现场须确认物理位置，恢复保存中位/范围，打开预览后重新开始任务；仅resume不会升级旧任务。以下“未部署/另获授权”为历史阶段要求。

## 2026-11-21 Visibot v1.2 增量部署准备（历史记录）

本轮仅完成开发、音频素材和软件测试，不重启生产、不自动操作云台。部署须另外获授权，按 [v1.2增量交接与回退](docs/VISIBOT_V12.md) 精确备份并更新文件/配置，保持USB耳麦与Melo/Piper和原中位/媒体/课堂数据。先公共语音路由，再安装完整本地音频包并更新Pi专用配置；保留现有Pulse namespace映射。不要使用会重启退役 english-edge/english_voice 或安装旧本地视觉模型的历史自动安装器。蓝牙到货后单独现场验收。

## 2026-11-08最新：独立视觉语音与查找回正

本节覆盖下文旧英语语音/单人脸流程说明。树莓派只运行 `visibot-voice.service`：仅“防空营长”及其视觉会话可授权指令。原 `english-edge.service` 停止、禁自启并归档移除，`pi/english_voice.py` 从生产源码移除；无课堂/聊天/turn/tick路由。历史课堂协议回归夹具仅留在tests，不部署。原课堂数据库和凭证保留，原aibot不操作。播报只复用已有云端 `/voice/speech` 合成，不发课堂回合。

新单目标使用 `framing_version=2, execution_mode=find_and_return`：目标描述或已上传物品参考图 → 六个中位相对位置（Y=+10°，X=-60/-40/-20/0/+20/+40°，仍限于现场确认范围）采样 → 线上最多2路并行分析 → 选高可信最居中目标 → 一次照片估算角度并在安全范围内调整 → 灯亮2秒关闭 → 回到本轮开始时已保存默认中位 → 完成。未找到则发 `search_failed`、提示“无法找到设定对象，任务结束”，回正后结束。线上失败和中可信结果分别标记，不伪称未找到或完成。没有实测FOV时仍显式采用名义投影，不保存为标定，不做最终实景复核/附加照片。

“你能否找到一个很帅的男人”快速映射匿名人脸；“帮我找到房间的花在哪里”保留物品描述交六张识图，不另做语言模型意图请求，不为未说数量追问，默认一个。“停止任务”等明确控制优先；否定查找不启动。头像不确认人物身份，参考图只用于物品。非唤醒状态环境语音不执行。新单目标网页/独立小程序/原视觉页均发送新模式，多目标与旧任务保持原合同，不擅自迁移历史。

空闲PC可转为观看，由语音申请控制权；运行/暂停/中断任务不被隐式停止。后台续控制权与任务双租约，失去控制权不抢回。回正仍受同代次、标定、范围与租约校验；停止、断线暂停、位置不确定或运动失败不追加回正。`returned_home`只表示运动指令完成，无编码器，真实朝向须现场验收。

交付、核验与回退见[本轮记录](output/visibot-find-return-20261108/STATUS.md)。

# 完整部署指南

## 2026-11-08语音入口补丁

同一设备控制权与双租约续期修复、增量包和回退见[本轮交付](output/visibot-voice-face-20261108/STATUS.md)。只涉及Pi视觉/英语语音两个项目服务；原aibot/公共/云网关和用户数据保留。

## 2026-11-08：六点估算收尾

单个人脸最新流程、兼容字段、测试包与回退见[本轮交付](output/visibot-estimated-finish-20261108/STATUS.md)。六点估算后直接调整、开灯2秒关闭，不再等待实景细调；中位/范围/数据和启动安全保护保留。

## 2026-11-08追加：人脸3%容差

最新单个人脸v2阈值、测试工程、增量部署核验与回退见[本轮交付](output/visibot-three-percent-20261108/STATUS.md)。仅视觉和公共服务需要重启，现场恢复位置后由用户重新开始；不自动试灯或转动云台。

## 2026-11-08追加：Visibot人脸定位验收

单个人脸v2定位成功与附加照片质量分开。增量包和安全回退见[本轮交付](output/visibot-face-acceptance-20261108/STATUS.md)；只重启视觉/公共服务，保护已有中位、范围、凭证和所有数据，硬件验收在现场进行。

本指南帮助其他用户从零开始部署整套英语口语陪练系统（云端服务器 + 树莓派边缘设备 + 微信小程序）。

Visibot连续视觉任务的增量部署、显式设备授权与回退见 [docs/VISIBOT_DEPLOYMENT.md](docs/VISIBOT_DEPLOYMENT.md)。未标定自动运动被服务端阻止；物理动作留到现场。不要按本整套安装指南覆盖已运行的课堂或视觉服务。

## 系统架构

```
┌──────────────┐         HTTPS          ┌─────────────────┐
│  微信小程序   │◀─────────────────────▶│   云端服务器     │
│  家长设置端   │    english.bkeel.com   │   Public API    │
└──────────────┘                        │   Brain API     │
                                        └─────────────────┘
                                                ▲
                                                │ HTTPS
                                                │ /students/s001
                                                │
                                        ┌─────────────────┐
                                        │   树莓派 4B      │
                                        │   Edge 录音播放  │
                                        │   本地唤醒识别   │
                                        └─────────────────┘
```

- **云端服务器**：运行 Public API（公共接口）和 Brain API（学生专属课堂）
- **树莓派**：音频采集、本地唤醒、远程语音识别与合成
- **微信小程序**：家长配置、查看学习记录

---

## 前置要求

### 硬件

- **云端服务器**：
  - **推荐：2核 8GB 内存**（阿里云/腾讯云/AWS 等）
  - 系统：Ubuntu 20.04+ / Debian 11+
  - 带宽：≥ 1Mbps（语音传输需求）
  - 存储：≥ 20GB
  - **资源评估（2核8G）**：
    - 系统 + 基础服务：~2GB
    - Python + FastAPI：~0.4GB
    - Vosk ASR（英文）：~0.3GB
    - Piper TTS（本地）：~0.5GB
    - SQLite 数据库：~0.05GB
    - 预留缓冲：~0.5GB
    - **总计：~3.75GB**
    - **剩余：~4.25GB**，**支持 1-3 个学生并发使用**

### 云端服务器
- **系统**：Ubuntu 22.04+ 或 Debian 13+
- **配置**：2 核 4GB 内存，20GB 硬盘
- **网络**：公网 IP，开放 80/443 端口
- **域名**：已配置 HTTPS 证书（Let's Encrypt 或 Cloudflare Origin CA）

### 树莓派
- **硬件**：树莓派 4B（4GB 内存推荐）
- **系统**：Raspberry Pi OS（64-bit，基于 Debian）
- **音频**：USB 声卡 + 麦克风 + 耳机
- **网络**：能连接互联网（WiFi 或以太网）

### 开发环境
- **Python**：3.11+
- **Node.js**：18+ （小程序构建）
- **微信开发者工具**：小程序上传

---

## 第一步：克隆代码

```bash
git clone https://github.com/watsonbkeel/engbot.git
cd engbot
```

---

## 第二步：云端服务器部署

### 2.1 安装依赖

```bash
# 更新系统
sudo apt update && sudo apt upgrade -y

# 安装 Python 和必要工具
sudo apt install -y python3.11 python3.11-venv python3-pip \
    nginx certbot python3-certbot-nginx \
    sqlite3 ffmpeg

# 创建部署目录
sudo mkdir -p /opt/english-class
sudo chown $USER:$USER /opt/english-class
```

### 2.2 部署代码

```bash
# 复制代码到部署目录
cd /path/to/engbot
sudo cp -r english_class pi prompts tests scripts data requirements.txt pyproject.toml /opt/english-class/

# 创建虚拟环境并安装依赖
cd /opt/english-class
python3 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -r requirements.txt
```

### 2.3 下载语音模型

```bash
# 创建模型目录
mkdir -p /opt/english-class/models

# 下载 Vosk 英文模型
cd /opt/english-class/models
wget https://alphacephei.com/vosk/models/vosk-model-small-en-us-0.15.zip
unzip vosk-model-small-en-us-0.15.zip
rm vosk-model-small-en-us-0.15.zip

# 下载 Vosk 中文模型
wget https://alphacephei.com/vosk/models/vosk-model-small-cn-0.22.zip
unzip vosk-model-small-cn-0.22.zip
rm vosk-model-small-cn-0.22.zip
```

### 2.4 配置服务

```bash
# 创建配置目录
sudo mkdir -p /etc/english-class/students
sudo mkdir -p /var/lib/english-class
sudo mkdir -p /var/lib/english-class-brain/s001

# 复制配置模板
cd /path/to/engbot
sudo cp .env.example /etc/english-class/public.env
sudo cp .env.example /etc/english-class/students/s001.env

# 编辑配置文件，填写真实值
sudo nano /etc/english-class/public.env
sudo nano /etc/english-class/students/s001.env
```

**必须修改的配置项**：
```ini
# /etc/english-class/public.env
LLM_API_KEY=你的大模型API密钥（必填，推荐 DeepSeek）
LLM_BASE_URL=https://api.deepseek.com/v1
LLM_MODEL=deepseek-chat

# ASR：使用本地 Vosk（免费，无需配置）
# 或使用腾讯云（需要申请）
# ASR_BACKEND=tencent
# ASR_API_KEY=你的腾讯云密钥
# ASR_API_SECRET=你的腾讯云密钥

# TTS：推荐本地部署（见下方），或使用腾讯云
# TTS_BACKEND=piper  # 本地部署（推荐）
# TTS_BACKEND=tencent  # 腾讯云（备选）
# TTS_API_KEY=你的腾讯云密钥
# TTS_API_SECRET=你的腾讯云密钥

# /etc/english-class/students/s001.env
PUBLIC_URL=https://你的域名.com
BRAIN_TOKEN=随机生成的64位字符串
EDGE_TOKEN=随机生成的64位字符串
```

生成随机 Token：
```bash
python3 -c "import secrets; print(secrets.token_urlsafe(48))"
```

### 2.5 部署本地 TTS 服务（推荐）

**方案一：Piper TTS（推荐）**

Piper 是一个高质量、低资源占用的本地 TTS 引擎，音质接近商业水平。

**安装 Piper：**
```bash
# 安装 Piper
cd /opt/english-class
.venv/bin/pip install piper-tts

# 下载中文和英文模型（共约 150MB）
mkdir -p models/piper
cd models/piper

# 中文模型（推荐：zh_CN-huayan-medium）
wget https://huggingface.co/rhasspy/piper-voices/resolve/main/zh/zh_CN/huayan/medium/zh_CN-huayan-medium.onnx
wget https://huggingface.co/rhasspy/piper-voices/resolve/main/zh/zh_CN/huayan/medium/zh_CN-huayan-medium.onnx.json

# 英文模型（推荐：en_US-lessac-high）
wget https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/lessac/high/en_US-lessac-high.onnx
wget https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/lessac/high/en_US-lessac-high.onnx.json
```

**创建 Piper TTS 服务：**
```bash
sudo nano /etc/systemd/system/english-tts.service
```
```ini
[Unit]
Description=English Class Piper TTS Service
After=network.target

[Service]
Type=simple
User=english-public
Group=english-public
WorkingDirectory=/opt/english-class
ExecStart=/opt/english-class/.venv/bin/python -m piper_tts.server \
    --host 127.0.0.1 \
    --port 8100 \
    --model-dir /opt/english-class/models/piper
Restart=on-failure
RestartSec=10

[Install]
WantedBy=multi-user.target
```

**启动服务：**
```bash
sudo systemctl daemon-reload
sudo systemctl enable --now english-tts
sudo systemctl status english-tts
```

**配置 public.env 使用本地 TTS：**
```ini
TTS_BACKEND=piper
TTS_API_URL=http://127.0.0.1:8100
```

**资源评估：**
- 内存占用：~500MB（运行时）
- 模型文件：~150MB
- CPU 占用：低（单次合成 < 1秒）
- **2核8G 服务器完全够用，支持 1-3 个学生并发**

---

**方案二：腾讯云 TTS（备选）**

如果服务器资源紧张或需要更多音色，可以使用腾讯云 TTS API：

1. 申请腾讯云账号：https://cloud.tencent.com/
2. 开通"语音合成"服务（每月 100 万字符免费额度）
3. 获取 API 密钥：https://console.cloud.tencent.com/cam/capi

**配置 public.env：**
```ini
TTS_BACKEND=tencent
TTS_API_KEY=你的腾讯云 SecretId
TTS_API_SECRET=你的腾讯云 SecretKey
```

---

### 2.6 初始化数据库

```bash
cd /opt/english-class
.venv/bin/python -c "from english_class.store import Store; \
    Store('/var/lib/english-class/class.sqlite3', \
    secret_key_file='/var/lib/english-class/.key', \
    timezone='Asia/Shanghai').migrate()"

# 创建学生账号并生成凭证
.venv/bin/python scripts/provision.py s001 \
    --port 9101 \
    --output /tmp/s001-credentials \
    --public-url https://你的域名.com
```

### 2.6 创建 systemd 服务

**Public API 服务**：
```bash
sudo nano /etc/systemd/system/english-public.service
```
```ini
[Unit]
Description=English Class Public API
After=network.target

[Service]
Type=simple
User=english-public
Group=english-public
WorkingDirectory=/opt/english-class
EnvironmentFile=/etc/english-class/public.env
ExecStart=/opt/english-class/.venv/bin/python -m english_class.run public
Restart=on-failure
RestartSec=10
StateDirectory=english-class

[Install]
WantedBy=multi-user.target
```

**Brain API 服务**（实例化服务，支持多学生）：
```bash
sudo nano /etc/systemd/system/english-brain@.service
```
```ini
[Unit]
Description=English Class Student Brain %i
After=network.target english-public.service

[Service]
Type=simple
User=english-%i
Group=english-%i
WorkingDirectory=/opt/english-class/students/%i
EnvironmentFile=/etc/english-class/students/%i.env
ExecStart=/opt/english-class/.venv/bin/python -m english_class.run brain
Restart=on-failure
RestartSec=10
StateDirectory=english-class-brain/%i

[Install]
WantedBy=multi-user.target
```

**创建服务用户**：
```bash
sudo useradd -r -s /bin/false english-public
sudo useradd -r -s /bin/false english-s001
sudo chown -R english-public:english-public /var/lib/english-class
sudo chown -R english-s001:english-s001 /var/lib/english-class-brain/s001
```

**启动服务**：
```bash
sudo systemctl daemon-reload
sudo systemctl enable english-public english-brain@s001
sudo systemctl start english-public english-brain@s001

# 检查状态
sudo systemctl status english-public english-brain@s001
```

### 2.7 配置 Nginx

```bash
sudo nano /etc/nginx/sites-available/english-class
```
```nginx
upstream english_public {
    server 127.0.0.1:9100;
}

upstream english_brain_s001 {
    server 127.0.0.1:9101;
}

server {
    listen 80;
    server_name 你的域名.com;
    return 301 https://$server_name$request_uri;
}

server {
    listen 443 ssl http2;
    server_name 你的域名.com;

    ssl_certificate /etc/letsencrypt/live/你的域名.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/你的域名.com/privkey.pem;

    location / {
        proxy_pass http://english_public;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }

    location /students/s001/ {
        rewrite ^/students/s001/(.*) /$1 break;
        proxy_pass http://english_brain_s001;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }

    client_max_body_size 10M;
}
```

```bash
sudo ln -s /etc/nginx/sites-available/english-class /etc/nginx/sites-enabled/
sudo nginx -t
sudo systemctl reload nginx
```

### 2.8 申请 HTTPS 证书

```bash
sudo certbot --nginx -d 你的域名.com
```

### 2.9 验证部署

```bash
curl https://你的域名.com/api/status
curl https://你的域名.com/students/s001/health
```

---

## 第三步：树莓派边缘设备部署

### 3.1 准备树莓派

```bash
# SSH 登录树莓派
ssh pi@树莓派IP

# 更新系统
sudo apt update && sudo apt upgrade -y

# 安装依赖
sudo apt install -y python3.11 python3.11-venv python3-pip \
    alsa-utils espeak-ng portaudio19-dev
```

### 3.2 部署代码

```bash
# 创建部署目录
sudo mkdir -p /opt/english-class
sudo chown $USER:$USER /opt/english-class

# 从云端复制代码（或用 git clone）
scp -r user@云端IP:/opt/english-class/pi /opt/english-class/
scp -r user@云端IP:/opt/english-class/prompts /opt/english-class/

# 安装依赖
cd /opt/english-class
python3 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install httpx python-dotenv vosk soundfile numpy
```

### 3.3 下载唤醒模型

```bash
mkdir -p /opt/english-class-edge/models
cd /opt/english-class-edge/models
wget https://alphacephei.com/vosk/models/vosk-model-small-cn-0.22.zip
unzip vosk-model-small-cn-0.22.zip
rm vosk-model-small-cn-0.22.zip
```

### 3.4 配置音频设备

```bash
# 列出音频设备
aplay -l
arecord -l

# 测试播放
aplay -D plughw:CARD=Audio,DEV=0 /usr/share/sounds/alsa/Front_Center.wav

# 测试录音
arecord -D plughw:CARD=Audio,DEV=0 -d 3 -f S16_LE -r 16000 -c 1 test.wav
aplay test.wav
```

### 3.5 配置服务

```bash
# 从云端获取凭证（在 2.5 步生成的）
# 或手动创建 .env
sudo nano /opt/english-class/.env
```
```ini
BRAIN_URL=https://你的域名.com/students/s001
EDGE_TOKEN=从云端生成的EDGE_TOKEN
CAPTURE_DEVICE=plughw:CARD=Audio,DEV=0
PLAYBACK_DEVICE=plughw:CARD=Audio,DEV=0
VOSK_ZH_PATH=/opt/english-class-edge/models/vosk-model-small-cn-0.22
VAD_THRESHOLD=450
MIC_GAIN=1.0
ALLOW_INSECURE_HTTP=0
```

### 3.6 创建 systemd 服务

```bash
sudo nano /etc/systemd/system/english-edge.service
```
```ini
[Unit]
Description=English Class Edge Device
After=network.target

[Service]
Type=simple
User=chs
Group=chs
WorkingDirectory=/opt/english-class
EnvironmentFile=/opt/english-class/.env
ExecStart=/opt/english-class/.venv/bin/python -m pi.english_voice --env /opt/english-class/.env
Restart=on-failure
RestartSec=10
StateDirectory=english-class-edge

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable english-edge
sudo systemctl start english-edge

# 检查状态
sudo systemctl status english-edge
journalctl -u english-edge -f
```

### 3.7 验证连接

说：**"小陈同学，学英语"**，检查是否有语音回应。

---

## 第四步：微信小程序部署

### 4.1 构建小程序

```bash
cd /path/to/engbot
python3 scripts/build_miniprogram.py \
    --output /tmp/english-miniprogram \
    --connection miniprogram/utils/english-env.local.js
```

编辑连接配置：
```bash
nano /tmp/english-miniprogram/utils/english-env.local.js
```
```javascript
export const apiUrl = 'https://你的域名.com'
export const studentId = 's001'
export const parentToken = '从云端生成的家长Token'
export const allowHttpForLan = false
```

### 4.2 上传小程序

1. 打开**微信开发者工具**
2. 导入项目：选择 `/tmp/english-miniprogram` 目录
3. 填写 AppID（在微信公众平台申请）
4. 配置**服务器域名白名单**：
   - `request 合法域名`：`https://你的域名.com`
   - `downloadFile 合法域名`：`https://你的域名.com`
5. 点击**上传**，填写版本号和备注
6. 登录**微信公众平台** → 版本管理 → 提交审核

---

## 常见问题

### Q1：云端服务启动失败
```bash
# 检查日志
sudo journalctl -u english-public -n 50
sudo journalctl -u english-brain@s001 -n 50

# 常见原因：
# - 端口被占用：lsof -i:9100
# - 配置文件错误：检查 /etc/english-class/*.env
# - 数据库权限：sudo chown english-public /var/lib/english-class/class.sqlite3
```

### Q2：树莓派无声音
```bash
# 检查设备
aplay -l
amixer

# 检查服务日志
journalctl -u english-edge -f

# 常见原因：
# - 音频设备配置错误：重新运行 aplay -l 确认设备号
# - 音量为 0：amixer set Master 80%
# - USB 声卡未插好：重新插拔
```

### Q3：小程序"大脑未连接"
```bash
# 检查云端 Brain 服务
curl https://你的域名.com/students/s001/health

# 常见原因：
# - Brain 服务未启动
# - Nginx 配置错误
# - 凭证不匹配：检查小程序 parentToken 和云端 /tmp/s001-credentials/README.txt
```

### Q4：语音识别失败（503）
```bash
# 检查 Vosk 模型
ls -lh /opt/english-class/models/

# 检查日志
sudo journalctl -u english-public -n 50 | grep -i asr

# 常见原因：
# - Vosk 模型未下载
# - ASR_BACKEND 配置错误
# - ASR_FALLBACK 未启用
```

---

## 安全建议

1. **定期更新系统**：
   ```bash
   sudo apt update && sudo apt upgrade -y
   ```

2. **限制 SSH 访问**：
   - 禁用密码登录，只用密钥
   - 修改默认 SSH 端口
   - 配置防火墙（ufw）

3. **备份数据库**：
   ```bash
   sudo sqlite3 /var/lib/english-class/class.sqlite3 ".backup /备份路径/class-$(date +%Y%m%d).sqlite3"
   ```

4. **监控服务**：
   ```bash
   # 定时检查服务状态
   */5 * * * * systemctl is-active english-public || systemctl restart english-public
   ```

---

## 下一步

- [API 文档](docs/API.md)
- [代码结构](docs/CODE_MAP.md)
- [升级说明](docs/UPGRADE.md)
- [测试报告](docs/TEST_REPORT.md)

---

## 技术支持

- GitHub Issues：https://github.com/watsonbkeel/engbot/issues
- 邮箱：watson@bkeel.com
## 2026-11-22 Visibot语音现场补丁

按已授权的增量修复，仅Pi `pi/visibot_voice.py`、`pi/vision_client.py`和公网 `english_class/visibot_speech.py`、`english_class/vision_relay.py`。先确认无活动任务/在途动作、核对实际源文件SHA并备份、完成全量门禁，才切换这四文件。Pi只重启`visibot-voice`，公网只重启`english-public`，不重启`english-vision-web`或操作相机/云台/灯光；保留当前预览、原中位/范围、USB路由、tide1.25完整本地包与所有业务数据。无新增依赖/配置/数据库迁移。具体备份、文件摘要、回退和只读核验见 `output/visibot-v12-scan-feedback-20261122/STATUS.md`。

## 2026-11-22 手机与语音入口增量修复

软件门禁通过后，仅Pi更新 `pi/visibot_voice.py`、`pi/vision_stream_scan.py`、`pi/vision_runtime.py`及网页；公网仅替换动态读取的网页文件，无需重启公网服务。以实际线上文件为基线，校验依赖摘要、空闲状态，备份源码/数据库/配置后切换，仅重启Pi视觉和语音服务。保留旁路人体意图修复，不部署本地尚未上线的视觉模型提示词。

不改变USB音频、tide1.25本地包、保存中位、安全范围、业务记录和媒体。重启视觉服务会关闭预览、清除本次姿态确认；部署不自动开相机或移动云台，现场重新确认物理位置和范围再开始。两套小程序源码同步但不自动发布微信；已有“找到手机/face”任务需现场修改类别或新建，不自动改写。备份及现场步骤见 `output/visibot-phone-incident-20261122/STATUS.md`。独立语音能力未包含在本补丁中。

## 2026-11-22 相机准备提示补丁

Pi仅visibot_voice.py、vision_client.py、visibot_prompts.py及网页；新增camera_off/frame_unavailable两条tide1.25本地录音，原39个WAV字节保留，完整包共41条。原包留存，新包连同源码在停止语音进程期间切换；仅重启visibot-voice，不重启视觉owner。公网仅替换动态网页，不重启。校验源/依赖摘要、空闲状态、原配置/音频/业务/媒体及视觉运行状态不变；失败恢复源码和音频指针。证据与备份见output/visibot-camera-guidance-20261122/STATUS.md。


## 2026-12-02 开机位置自检

已配置且启用位置反馈自检的 PT 云台，重启后自动读取实际舵机角度并校验已保存范围，通过后可直接语音使用；不自动运动或恢复旧任务。新增 `startup_check` 状态字段、故障语音及两端显示，配置与验收边界见[开机自检](docs/VISIBOT_STARTUP.md)。


本地唤醒改为持续收音与分段解码，并限制积压、保护在途指令免受单字杂音取消。实现与验收边界见[唤醒延迟修复](docs/VISIBOT_WAKE_LATENCY.md)。
