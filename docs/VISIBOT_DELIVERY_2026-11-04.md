# Visibot 开发、测试与部署交付（2026-11-04）

软件已完成并增量部署到用户现有 **token→Pi** 链路，可开始现场标定与验收。没有在jason部署；没有执行真实运动、拍照、灯光或物理标定。当前相机关闭、执行未就绪，服务端禁止未标定自动运动。

## 入口与交付文件

- 正式控制台：https://english.bkeel.com/vision/ 。输入 `s001`、设备 `camera`、原课堂家长凭证。
- Tailscale备用控制台：http://100.73.202.93:8765/ ，使用原设备凭证，不能拿它替代家长凭证。
- 用户原管理方式：连接 `root@100.117.92.13`（token）后执行 `ssh pi`。已核验其frp转发与Pi `100.73.202.93` 为同一设备。Mac本机的同名别名不是token上的配置。
- [小程序最终ZIP](../output/visibot-20261104/visibot-miniprogram-final.zip)：解压后导入 `miniprogram/`，核对本人AppID；request/downloadFile合法域名均为 `https://english.bkeel.com`。仅预填域名和s001，家长token为空。旧的无final包是中间构建，使用final版。
- [部署文件包](../output/visibot-20261104/visibot-deployment.tar.gz)、[部署／回退说明](VISIBOT_DEPLOYMENT.md)、[逐步现场测试清单](VISIBOT_FIELD_TEST.md)。
- [Python／Node完整日志](../output/visibot-20261104/tests.txt)、[Pi核验JSON](../output/visibot-20261104/pi-deployment-checks.json)、[token核验JSON](../output/visibot-20261104/token-deployment-checks.json)、[HTTPS核验](../output/visibot-20261104/https-checks.json)。

## 软件实现、部署和验收分开记录

| 功能 | 软件实现与本地证据 | 部署 | 现场／生产验收 |
|---|---|---|---|
| 统一调度、权限、任务与事件持久化 | 单所有者、代次隔离、过期／幂等、停止接管、重启中断；接口与故障回归通过 | Pi与Public | 多端实际硬件竞争待验收 |
| 连续相机 | 独立持久Picamera2 worker，同会话低清预览／高清照片、真实帧时间新鲜度；显式开启 | Pi | 本轮未打开相机，待验收 |
| 检测 | 红色形状适配；MobileNetSSD瓶类；Haar人脸区域；真实OpenCV合成图测试 | Pi真实模型加载与空图推理通过 | 四类实物准确率分别待验收 |
| 闭环居中与连续稳定2秒 | FOV／方向反馈、小步上限、回差补偿、身份／新鲜度／间隙／中心／晃动门限 | Pi | 四方向收敛、真实机械参数待标定 |
| 照片复核 | 同目标、各轴中心≤3%、清晰度、文件落盘、代次一致后才记完成；停止中拍照不留孤儿 | Pi | 本轮未拍照，需现场留证 |
| 多目标扫描编号 | 重叠蛇形扫描，方位+外观+局部背景+同帧互斥，冻结T001…；歧义持续等待确认 | Pi | 3—5相似目标数量／去重／重访待验收 |
| 参考图 | JPEG/PNG真实解码、选主体、私有保存／读取／删除；ORB+RANSAC几何匹配多实例，无颜色fallback | Pi及Public；网页可预览已保存图 | 实物角度／光照变化、负样本待验收 |
| 网页 | 创建／开始／暂停继续／停止接管、预览与进度、候选确认、档案／历史／照片、标定 | 公网及Pi备用页 | Chromium软件流程通过；生产家长凭证完整交互未测 |
| 小程序 | 同一任务、参考上传／主体框、候选／缩略图／照片／历史、标定和全部控制入口 | final导入包已构建 | 微信开发者工具、合法域名、手机端未测 |
| 语音 | 明确类别／数量、启动当前参考任务、统一停止、后台续约与关键进度队列；不绕过owner | Pi英语语音服务 | 真人唤醒／ASR／扬声器／延迟未测 |

当前可交付的软件范围没有继续留空的阶段2—4占位模块。任务的queued、running、awaiting_confirmation与completed均区分；保存目标只算queued，照片复核并持久化后才算目标完成。单目标最多90秒／40次调整／3次复核拍照；任务执行15分钟、扫描≤200点、候选≤64，失败明确记录。

## 测试结论

最终统一命令：

```sh
PYTHON=/tmp/vision-home-tests/bin/python bash scripts/test_all.sh
```

**627个Python用例、7个子用例通过；Node120通过，0失败、0跳过。** 编译、实际小程序JS语法和shell语法随统一脚本完成；`git diff --check`通过。Python3.13.12、pytest9.0.2、OpenCV4.14.0、Node24.13.0、ffmpeg/ffprobe8.1.2。唯一警告是第三方Starlette/anyio弃用提示。

行为修复先复现失败再修改：原语音退出未停任务、参考任务口令误启类别／暂停任务处理、已保存参考图缺预览、歧义候选自行转确认、cv5缺Caffe接口仍报告模型可用、env增量替换丢owner，以及帧时间须保留传感器实际采集年龄，均有回归。原全量12项失败也已处理，包括合法WAV返回与CLI测试解释器、JSON序列化及旧阶段1假准备状态预期。

Chromium真实浏览器：本地测试服务禁止硬件，创建→停止→刷新恢复、390×844无横向溢出、参考图真实解码上传→刷新→鉴权预览通过；console错误0。生产HTTPS控制台能加载且console错误0。截图见 `output/playwright/visibot-mobile.png`、`visibot-reference.png`、`visibot-live.png`。测试服务是tests目录中的测试设施；未部署其替身，不能用这些结果证明实物或微信通过。

根源码另修复 `brain_api.py` 合法完整WAV及合成失败503。本次未覆盖生产学生目录的脑端源码：其已有正确的io.speak实现；仅必要调整s001 Public loopback地址。部署包按精确允许列表构建，不包含整个未提交工作区。

## 部署与服务核验

最终逐文件核对：Pi11文件、Public7文件均与包内SHA256一致；原env凭证字段与原始备份相同。默认中位仍-50/0、摘要一致，Pi `.env` chs:chs/0600，未清旧照片、课堂数据库或学生数据。

2026-11-04 14:43（UTC+8）实际状态：

| 服务 | PID | 状态 | 当前NRestarts |
|---|---:|---|---:|
| Pi english-vision-web | 67198 | active/running | 0 |
| Pi english-edge | 66234 | active/running，就绪日志已核对 | 0 |
| token english-public | 2462046 | active/running | 0 |
| token english-brain@s001 | 2436484 | active/running | 0 |
| token nginx | 1172 | active/running，必要reload | 0 |

后续14:46稳定性复核各服务PID与自动重启数均未变化；最终帧时间修复只替换尚未启动的worker源文件，无需再重启服务。两端核验确认camera_active=false、camera_fresh=false、calibrated=false、execution_ready=false；Pi camera worker数0。真实模型仅对合成全黑图推理，瓶类约0.46秒／帧，真实连续帧性能仍须现场测量。

外部Mac正常TLS验证：`/health`200、`/vision/`200、无凭证视觉列表401、`/internal/tts`404、`/students/s001/health`200。token用实际brain凭证访问视觉列表403，Public实际固定上游→Pi鉴权status200。没有现成家长连接凭证明文可供本轮自动化，因此 **生产parent凭证→Public→Pi完整成功交互NOT RUN**；未创建、替换或绕过家长凭证来冒充验收。本地权限矩阵与转发测试已覆盖此合同。

部署中曾发生Pi `.env` owner错误，英语语音服务读取失败并自动重启16次，随后恢复owner和服务、修复安装器并加回归。上表是后续显式restart后的快照；故障历史未清除。详情与回退见部署说明。

## 待现场标定／验收

1. 原家长凭证公网连接，微信开发者工具导入与手机真实使用。
2. 真实相机开启／帧率／新鲜度，以及方向、FOV、回差、最小步长、安全范围的物理测量；每次服务启动重新确认。
3. 四方向闭环、连续稳定2秒、真实高清照片复核与失败路径。
4. 分别验证红气球、瓶类、人脸区域、参考图；3—5相似目标去重编号、重访与照片对应。
5. 真人语音的任务启动／进度播报／停止，多端竞争、全部控制端失联30秒、遮挡和重启中断。

## 未实现／不支持的能力，逐项列明

- 任意中文描述对应任意物品的通用语义检测。当前文本／语音类别为红气球、瓶类、人脸区域，其他有纹理物品通过参考图匹配；含糊指令先澄清。
- 确认瓶子里装的是水；本地模型识别瓶类。
- 无纹理物品、任意光照和大幅三维转角下的通用参考图匹配；首版依赖可见纹理及几何对应。
- 确认现实人物身份，或把外观相似当成同一实体。
- 任意动态场景绝对去重、遮挡盲区全覆盖、测距、三维房间定位或自主行走；任务“全部”仅指设置范围可见目标。
- 自动物理标定／读取无编码器云台的真实角度；本轮实现现场输入和未标定保护，测量由人完成。

以上边界不能靠已保存目标、置信分数、服务healthy或一次气球通过来宣称实现。现场出现误检／漏检或机械误差，应保留任务ID、事件与照片按清单记录。

## 回退与摘要

两端原始私有备份：`/opt/english-class/backups/visibot-20261104-r2`。停止任务后先token再Pi按 [回退步骤](VISIBOT_DEPLOYMENT.md#6-原始备份与回退) 恢复精确代码／配置；保留任务、照片、中位和课堂数据库。这是本次版本回退，不是全系统恢复。

| 文件 | SHA256 |
|---|---|
| visibot-deployment.tar.gz | `c4d08061115b59f155a672ae1b3d78b43ec94917a0c91825a14bde9e68c7d8c0` |
| visibot-miniprogram-final.zip | `6cba2548f0ed63f176b2ceb5b5b8b26372746eb9d64444ab9895e5e3aca9ccd0` |

全部交付资料与校验清单在 `output/visibot-20261104/`。未提交或推送Git，没有付费调用。
