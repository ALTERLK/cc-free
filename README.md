# cc-free

cc-free 是 Claude Code 的图形界面，在 Windows 和 macOS 上以单独的窗口运行，模型由你自己选的 OpenAI 兼容服务提供。它的配置和对话记录单独存放，不影响日常使用的 `~/.claude`。

![运行命令前的确认卡片](https://raw.githubusercontent.com/ALTERLK/cc-free/main/docs/manual/img/04-ask-2.png)

除了对话和命令确认，窗口里还可以搜索历史、切换对话的不同版本、撤销命令对文件的改动、连接 GitHub。电脑操控是可选功能，按对话打开，打开后模型可以看屏幕、操作你授权过的应用。

引擎仍是 Anthropic 发布的 Claude Code，需要自己用 npm 安装，本仓库不包含它。Windows 版固定使用 2.1.328，macOS 版在 2.1.332 上测试。模型调用的费用由你选的服务商收取。

## 安装

从 [Releases](https://github.com/ALTERLK/cc-free/releases/latest) 下载对应系统的压缩包，再按说明安装引擎、填写服务商的地址和 key。

| | Windows 10/11 | macOS 12+ |
|---|---|---|
| 安装说明 | [docs/windows.md](https://github.com/ALTERLK/cc-free/blob/main/docs/windows.md) | [docs/macos.md](https://github.com/ALTERLK/cc-free/blob/main/docs/macos.md) |
| 需要安装 | Python 3.10+、Node.js、Git for Windows、Edge | Python 3.10+、Node.js、git、Chrome |
| 启动 | 双击 `start-gui.bat` | 双击 `cc-free.app`（先运行一次 `./make-mac-app.sh --install`），或双击 `start-gui.command` |
| 只用终端 | `gateway\start-gateway.bat` 和 `cc-free.bat` | `gateway/start-gateway.sh` 和 `./cc-free.sh` |
| 停止电脑操控 | Ctrl+Alt+Q，或把鼠标推到屏幕左上角 | ⌃⌥Q，或菜单栏里的“停止电脑操控” |

两个压缩包来自同一份代码，去掉了另一个系统的启动脚本和说明，也不含用户手册。

主要功能的截图和操作录像在[用户手册](https://github.com/ALTERLK/cc-free/blob/main/docs/manual/README.md)里。手册在 macOS 上录制，Windows 版的界面和操作相同，快捷键换成 Ctrl。

## 工作方式

```
浏览器窗口 (Edge / Chrome 应用模式)  ──►  GUI 后端 (Python)  ──►  Claude Code 引擎  ──►  本地网关 127.0.0.1:4010  ──►  你的服务商
       gui/web                          gui/backend            engines/ (npm 安装)      gateway/gateway.py       (OpenAI 格式)
```

工具调用、子代理、自动压缩、斜杠命令和 MCP 都由引擎完成，cc-free 通过 stream-json 驱动它。网关把引擎发出的 Anthropic Messages 请求转换成 OpenAI 的 `chat/completions`，按模型名发给对应的服务商。服务商提供 Anthropic 格式的接口时不转换格式，直接转发，例如 DeepSeek 官方。设置了看图模型时，带新图片的请求转给它。后端和网关不需要安装第三方包。

## 配置模型

`profiles.json` 定义服务商（`providers`）、模型（`profiles`）、默认模型（`default`）、看图模型（`vision`）和默认思考强度。仓库里只有一个示例模型 `normal`，它使用 `endpoint.env` 里填写的服务商，请求的模型名是 `deepseek-v4.1-flash`。你的服务商没有这个模型时，在“设置 → 模型”里换成它提供的模型名。看图模型默认没有设置，要发图片或使用电脑操控，先添加一个。

其他服务商和模型在“设置 → 模型”里添加，也可以从服务商拉取模型列表、测试连接。它们的 key 保存在 `~/.cc-free/keys/<服务商>.key`（Windows 是 `%USERPROFILE%\.cc-free\keys\<服务商>.key`），不写进 `profiles.json`。网关会自动读取改动，不用重启。

## 升级引擎

引擎不会自动更新。cc-free 每天向 npm 查询一次新版本，可以在设置里关掉。升级时，新版本装在当前版本旁边，先用假模型离线检查，大约需要 15 到 40 分钟，不产生 API 费用。

检查通过后自动切换。之后 3 次启动算试用，连续 2 次启动失败会自动退回上一个版本。检查没有通过时不会切换，报告里写明受影响的功能，可以选择：

- 只重跑没通过的项；
- 用新版本开一个对话试用，其他对话不受影响；
- 只有局部功能没通过时，切换并暂停这些功能；
- 跳过这个版本。

可以在“设置 → 引擎”里操作，也可以用终端。macOS 把 `upgrade-engine.bat` 换成 `./upgrade-engine.sh`，参数相同。

```powershell
.\upgrade-engine.bat               # 查看当前版本和最新版本
.\upgrade-engine.bat --to latest   # 安装并检查最新版本
.\upgrade-engine.bat --rollback    # 回到上一个版本
```

其他参数有 `--check`、`--recheck`（只重跑没通过的项）、`--switch` 和 `--skip`。

## 隐私

- 模型请求只发给 `endpoint.env` 和 `profiles.json` 里配置的服务商。地址指向 Anthropic 的服务器时，启动脚本和网关都会拒绝。
- 引擎访问外网要经过网关里的出网守门（网关端口加 1，默认 4011）。它拒绝 Anthropic 的域名、遥测和插件目录下载，其他网站原样放行，不解密，也不记录内容。守门没有运行时，引擎不会启动。
- 可以在 `gateway\egress.json` 里增加名单，格式是 `{"block": [...], "allow": [...]}`。Anthropic 的域名不能放行。
- 每次升级检查都会实测新版本有没有连接 Anthropic，或绕过守门直连外网。

更新 cc-free 之后要重启一次网关（设置 → 本地网关 → 重启网关）。

## 数据位置

| 位置 | 内容 |
|---|---|
| `engines` | 当前和上一个版本的引擎，以及检查报告 |
| `~/.cc-free`（Windows 是 `%USERPROFILE%\.cc-free`） | 引擎配置、对话记录、文件备份、权限规则和服务商的 key |
| `gui/state` | 后端端口和日志，不含 key |
| `gui/edge-profile`（macOS 是 `gui/browser-profile`） | cc-free 窗口专用的浏览器配置 |
| `gateway/gateway.log` | 每个请求一行，不含内容和 key |

对话记录是明文，能读取你用户目录的程序都能读到。清理规则见[架构说明](docs/architecture.md#写哪些文件)。

## 开发

单元测试使用假引擎和假服务商。端到端测试使用真实的引擎和假模型，要先装好引擎。两者都离线运行，不产生费用。macOS 上把 `python` 换成 `python3`。

```powershell
python -I -X utf8 gui/backend/tests/run_tests.py
python -I -X utf8 gui/backend/tests/e2e_offline.py
```

有些测试只在对应的系统上运行，所以两个系统跳过的数量不同。改了两个系统共用的代码，要在 Windows 和 macOS 上各跑一遍。

各部分的分工、设计选择和平台差异见[架构说明](docs/architecture.md)。引擎接口的实测记录在 [gui/PROTOCOL.md](gui/PROTOCOL.md)，对应的检查脚本在 [gui/g0](gui/g0/README.md)。

## 和 Claude Code 的区别

- 模型不是 Claude，工具调用是否稳定、能否完成长任务，取决于你选的模型。
- 引擎的系统提示是为 Claude 写的，其他模型不一定都能照做。
- 依赖 Anthropic 服务器的功能不可用或表现不同，比如服务器端的网页搜索。

cc-free 是个人项目，和 Anthropic 没有关系。代码使用 [MIT 许可证](LICENSE)。引擎遵循 Anthropic 自己的条款，测试数据里录下的引擎输出也不在 MIT 许可的范围内。
