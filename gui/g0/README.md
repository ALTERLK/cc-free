# 协议探针

这里的脚本用真实的 Claude Code 引擎和网关，配上一个按脚本回答的假模型，检查引擎的 stream-json 接口是否仍和 [PROTOCOL.md](../PROTOCOL.md) 里记录的一样。它们离线运行，不需要 key，也不产生费用。

升级引擎时，`gui/tools/engine_check.py` 会自动运行 `ccgui/enginecheck.py` 里 `PROBES` 列出的探针，再和当前版本的结果比较。排查某一项时可以单独运行：

```powershell
python -I -X utf8 gui\g0\g0_probe.py interrupt
```

结果写入 `results\`，这个文件夹不进 git。

| 脚本 | 检查内容 |
|---|---|
| `g0_probe.py` | 启动、中断、权限模式、续接、转录格式、并行工具调用 |
| `g4_probe.py` | 文件检查点和回退 |
| `g5_probe*.py` | 权限建议、允许和拒绝规则、排队消息、后台子代理 |
| `g6_probe*.py` | 对话分支：续接点、分叉、文件回退 |
| `g7_probe.py`、`g7_image_probe.py` | 思考强度、图片消息 |
| `g8_probe*.py` | MCP 连接器的增加、删除和令牌传递 |
| `g9_probe.py` | 本机 MCP 服务器，使用假桌面 |
| `g10_probe*.py` | 斜杠命令、`@` 文件、上下文用量、自动压缩 |
| `h0_probe.py`、`h5_probe.py` | 钩子回调、进程内工具、技能和插件 |
| `sysprompt_probe.py` | 模型档案自带的系统提示 |
| `help_dump.py`、`catalog.py`、`timeline.py` | 保存 `--help`，列出原始记录里的事件种类和时间线 |

`judge_eval.py` 和 `task_eval.py` 是评测脚本，分别衡量自动模式的判断和日常编程任务的完成情况。加 `--offline` 只检查脚本本身。加 `--i-approve-paid-run` 会调用真实模型并产生费用。
