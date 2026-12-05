# 防空营长：AI开发交接入口

更新：2026-12-03。接手时优先阅读以下文档；当前文件只是导航，不复制维护第二套待办。

- [主交接：版本、问题编号、代码入口、验收标准](/Users/watson/Downloads/miniprogram/airforce-bot/docs/AI_HANDOFF.md)
- [GitHub主交接](https://github.com/watsonbkeel/airforce-bot/blob/main/docs/AI_HANDOFF.md)
- [本机运维、目录映射、部署/回退与原始证据](/Users/watson/Downloads/airforce-bot-review/防空营长-AI交接-本机运维与证据-2026-12-03.md)

当前优先闭环：MCP01总音量100%但播放声道回退40%；开机有限位置重试后的整机首指令验收；本机记住连接实现尚未同步到GitHub防空营长小程序；有效口令误丢/音频积压观测、worker异常指标、状态及连接池并发，以及源码与生产对齐。

本工程的防空营长小程序目录是`visibot-miniprogram/`，独立发行版才叫`miniprogram/`。本工程工作区有其他已有修改，不可整树覆盖生产或批量上传GitHub。历史测试和部署不代表新改动已经验收；以主交接的分层验收表逐项更新。
