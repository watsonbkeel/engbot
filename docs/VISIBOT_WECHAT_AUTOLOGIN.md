# 微信身份与首次连接（2026-11-23）

独立 Visibot 小程序和原小程序的视觉页均使用微信原生 `wx.login`。
2026-11-24本轮交付选择独立Visibot，AppID由用户提供为`wx60bd0dd3be4da726`；对应公网Secret尚待配置。原课堂工程保留自己的`wx063c5b7342f94300`，当前单组微信服务配置不能同时交换两个不同AppID的code，不能把两套客户端代码通过测试理解为两个AppID都已上线。
首次输入服务地址、设备编号和已有的连接密码，服务器通过微信
`jscode2session` 获取 OpenID，核对密码对应的原家长凭证及设备 grant，
自动确定所属 `student_id`。不用手填用户 ID 或学生编号。
连接密码不是微信密码，也不是供应商 API Key。

## 服务端合同

- `POST /api/mp/session` 首次正文
  `{code,device_id,parent_credential}`；已有维护客户端的
  `{code,device_id,parent_credential,student_id}` 继续兼容，但填写的
  `student_id` 必须与服务端凭证一致。`parent_credential` 是既有连接
  密码在 API 中的字段名，不新建密码系统。
- 后续正文只有 `{code}`。身份仍绑定且原凭证与设备 grant 有效时返回
  `{binding_required:false,token,student_id,device_id,expires_at}`，会话
  24 小时；不回传 OpenID、微信 session_key、密码或服务端密钥。
  响应 `Cache-Control: private, no-store`。
- 首次没有绑定，或旧绑定缺少凭证撤销锚点时返回
  `{binding_required:true,login_ticket,expires_in:300}`，没有设备 token。
  本微信身份须明确再验证一次密码或一次性绑定码。
- 原一次性绑定码/票据交换保留。签发码记录原发行家长凭证的 SHA256；
  兑换时重新核对原凭证和设备 grant。撤销原凭证后，未用码不能建立绑定。
- `DELETE /api/mp/session?student_id=...` 携本人有效视觉会话，撤销该
  微信身份的所有会话、票据及绑定，照片和其他身份保持。
- `MiniSessions` 仅保存 OpenID 身份摘要/加密 OpenID、凭证摘要和设备
  grant 引用。每次 HTTP/WS/媒体使用均重新核对同一原家长凭证记录。
  删除原凭证记录或撤销设备 grant 后，旧会话失效，静默登录不恢复权限。
  旧会话表、绑定码及订阅表按加列原位迁移，不复制任务或媒体数据库。
- 微信返回失败码、缺配置、网络错误或无效 session 不发占位 token。
  微信身份本身不授予设备权限，request `student_id` 不作为身份。

## 客户端与恢复

独立包保存 `visibotConnection`；原小程序视觉页另存
`visibotVisionConnectionV1`。仅保存服务地址、服务端确定的学生编号、
设备编号、受限 token 和到期时间。连接密码在一次请求后清空，不写
本地存储。已有手机上的原家长连接仅迁移一次，必须先完成真实微信
交换；微信登录不可用时不会退回原密码授权。

会话未过期时复用；到期前 60 秒、服务端 HTTP401 或 WS4401 后静默
刷新，同一时间多次读取共用一次登录。恢复只读取状态和观看；不领取
控制权、不打开相机、不回中、不自动恢复任务。GET401 最多刷新后重读
一次；失败的 POST/DELETE 不重发，页面要求先核对状态再明确操作。

页面离开、应用后台、解除绑定或换连接撤销待完成的登录。无密码的
静默续登若返回另一设备/账号，拒绝更新当前连接，须重新确认。原小
程序课堂配置仍使用 `englishClassConnectionV1` 的本人课堂凭证；视觉
token 永不替代课堂 API、进度、LLM、scene 或 `/internal/` 权限。
课堂 brain/Pi 端未新增登录或消费 session 字段。

## 配置、上线与验收

公网配置已有 `VISIBOT_WECHAT_APP_ID/VISIBOT_WECHAT_APP_SECRET`，须与
实际发布的小程序 AppID 一致。Secret 只在受保护服务端环境；配置
request、socket、download 合法 HTTPS/WSS 域名。两套小程序真实 AppID
及微信配置不得通过源码凭证替代。

部署须同包更新 `english_class/store.py`、`public_api.py`、
`vision_mp.py`、`vision_relay.py`，保留原 credentials、设备授权、
`visibot-mp.sqlite3` 与原媒体密钥。备份原库后允许原位加列；旧绑定
因为无法追溯发行凭证，需要一次重新验证，不读取旧明文密码猜测。
Pi/brain 和硬件流程不因此扩权；回退前端不得恢复无锚点会话接受。

自动测试覆盖真实客户端函数和受限 API 的协议，但微信请求替身只在
`tests/`；本地编译不证明微信真机登录成功。正式验收需同一真机首次
验证→重开不输入密码→过期续登→服务端撤销→拒绝旧 token→明确重新
绑定，并分别核对 iOS/Android、域名/AppID 与 WebSocket。没有因此
运行真实运动、拍照或灯光。
