# cc-free

**在一个单独的窗口里使用 Claude Code，自己选择模型服务。**

cc-free 给 Windows 和 macOS 提供独立的图形界面。它通过本地网关连接你配置的 OpenAI 兼容接口，支持按模型名选择服务商。日常使用的 `~/.claude` 配置与这个窗口分开保存。

[下载对应系统的安装包](https://github.com/ALTERLK/cc-free/releases/latest) · [Windows 使用说明](docs/windows.md) · [macOS 使用说明](docs/macos.md)

这是独立开发的界面。需要另行安装 Claude Code 引擎，并准备自己的模型服务。Windows 版固定使用 2.1.328，macOS 版实测使用 2.1.332。模型调用的费用由你选择的服务商决定。

```
浏览器窗口 (Edge / Chrome 应用模式)  ──►  GUI 后端 (Python)  ──►  Claude Code 引擎  ──►  本地网关 127.0.0.1:4010  ──►  你的服务商
       gui/web                          gui/backend            engines/ (npm 安装)      gateway/gateway.py       (OpenAI 格式)
```

- **引擎**：智能体循环、工具、子代理、自动压缩、`@` 文件、斜杠命令、skills、MCP、检查点回退，都由引擎自己完成。cc-free 通过 stream-json 和控制请求驱动它，不重写这些逻辑。
- **网关**：把引擎发出的 Anthropic Messages 请求翻译成 OpenAI `chat/completions`，按模型名路由到不同服务商，带新图片的请求自动转给看图模型。网关不依赖任何第三方包。
- **隔离**：不读也不写 `~/.claude`、VS Code 扩展和你平时的浏览器配置。引擎的配置和历史放在 `~/.cc-free`（Windows 是 `%USERPROFILE%\.cc-free`）。启动脚本发现目标地址是 Anthropic 的服务器时会拒绝启动。

> 引擎是 Anthropic 的程序，不包含在本仓库里（`engines/` 已被忽略），需要自己按使用说明里的步骤安装。

## 选你的系统，下载你的那部分

cc-free 有 Windows 和 macOS 两个版本，**共用同一份代码**：界面、后端、网关、权限策略都一样，只有启动脚本、窗口和电脑操控按系统各写一份。所以下载时只需要拿你那个系统的包：

| | Windows 10/11 | macOS 12+ |
|---|---|---|
| **下载** | [cc-free-windows.zip](https://github.com/ALTERLK/cc-free/releases/latest) | [cc-free-macos.zip](https://github.com/ALTERLK/cc-free/releases/latest) |
| **使用说明** | [docs/windows.md](https://github.com/ALTERLK/cc-free/blob/main/docs/windows.md) | [docs/macos.md](https://github.com/ALTERLK/cc-free/blob/main/docs/macos.md) |
| 怎么启动 | 双击 `start-gui.bat` | 双击 `cc-free.app`（先运行一次 `./make-mac-app.sh --install` 生成），或双击 `start-gui.command` |
| 界面窗口 | Edge 应用模式，配置在 `gui\edge-profile` | Chrome 应用模式（没有就用 Edge / Chromium，都没有就用默认浏览器），配置在 `gui/browser-profile` |
| 只用终端 | `gateway\start-gateway.bat` + `cc-free.bat` | `gateway/start-gateway.sh` + `./cc-free.sh` |
| 升级引擎 | `upgrade-engine.bat` | `./upgrade-engine.sh` |
| 需要装 | Python 3.10+、Node.js、Git for Windows、Edge | Python 3.10+、Node.js、git、Chrome（`brew install python node git`） |
| 配置和历史 | `%USERPROFILE%\.cc-free` | `~/.cc-free` |
| 电脑操控 | 有（Pillow + tkinter） | 有（本机编译的小助手「cc-free 电脑操控」，要开 2 项系统权限） |
| 急停 | Ctrl+Alt+Q，或鼠标推到屏幕左上角 | ⌃⌥Q，或菜单栏里的「停止电脑操控」 |

两个包的内容是同一份仓库，只去掉了另一个系统的启动脚本、说明和用户手册里的截图视频（Python 代码两边共用，没有拆）。想要完整仓库就 `git clone`，两个系统的文件都在里面。包里**没有引擎**（Anthropic 的程序，不能随仓库分发），按使用说明里的步骤自己装。

界面上的快捷键、应用名和路径会按系统显示：Mac 上显示 ⌘、`~/…`，Windows 上显示 Ctrl、`C:\…`。

**用户手册**：每个功能的截图和操作录像在 [docs/manual](https://github.com/ALTERLK/cc-free/blob/main/docs/manual/README.md)（在 macOS 上录的，Windows 版的界面和操作一样，快捷键换成 Ctrl）。

## 配置模型（`profiles.json`，两个系统相同）

`profiles.json` 定义有哪些服务商（`providers`）和模型（`profiles`），以及默认模型（`default`）、看图模型（`vision`）和默认思考强度。仓库里自带三个例子：

| id | 模型 | 服务商 |
|---|---|---|
| `normal` | deepseek-v4.1-flash | default（`endpoint.env` 里的那个） |
| `glm` | z-ai/glm-5.3-flash-uncensored | AnonRouter |
| `qwen-vl` | qwen/qwen3-vl-235b（看图） | AnonRouter |

除 `default` 以外的服务商，key 不写进任何文件：启动后在 **设置 → 模型** 里填，保存到 `~/.cc-free/keys/<服务商>.key`（Windows 是 `%USERPROFILE%\.cc-free\keys\<服务商>.key`）。网关会自动重新读取，不用重启。在设置页里也可以添加服务商、从服务商拉取模型列表、测试连接。

## 升级引擎（两个系统相同）

引擎的自动更新是关着的，版本只在你升级时变。cc-free 每天问一次 npm 有没有新版本（只连 npm，可以在设置里关掉），有的话设置按钮上出一个小点。

升级时，新版本先装在当前版本旁边，用假模型免费检查一遍（真引擎 + 假模型，离线，不花 API 费用，大约 15–40 分钟）：

- 结论是**通过**：自动切换。之后 3 次启动算试用，连续 2 次启动失败会自动退回上一个版本。
- **需要看**（cc-free 用到的东西变了）、**局部没通过**（某个功能有问题）、**没通过**（核心功能有问题）：停下来给你看报告。报告里写明哪些功能受影响，并给出接下来可以做的事：
  - 只重跑没通过的项（排除偶发）；
  - 不切换，先用新版本开一个对话试用（其它对话不受影响）；
  - 局部没通过时，切换并先暂停受影响的功能；
  - 把"修复说明"（`engines\checks\<版本>\fix-brief.md`）交给 Claude，让 cc-free 适配新版本；
  - 跳过这个版本，等下一个。

上一个版本会留着，随时可以一键回去。

- **界面**：设置 → 引擎 → 升级到 x.y.z…
- **终端**（Windows 用 `upgrade-engine.bat`，macOS 把它换成 `./upgrade-engine.sh`，参数一样）：

  ```powershell
  .\upgrade-engine.bat
  ```

  只看状态：当前版本、已装的版本、npm 上的最新版本。

  ```powershell
  .\upgrade-engine.bat --to latest
  ```

  下载安装最新版本并检查，通过就切换；其余情况会问你。

  ```powershell
  .\upgrade-engine.bat --rollback
  ```

  回到上一个版本。另外还有 `--check`、`--recheck`（只重跑没通过的项）、`--switch`、`--skip`。

## 隐私：不连 Anthropic

- 模型请求只发给你在 `endpoint.env` / `profiles.json` 里配置的服务商，网关拒绝 Anthropic 的地址。
- 引擎的外网连接都要经过网关里的**出网守门**（网关端口 +1，默认 4011）：连 Anthropic（`anthropic.com`、`claude.ai`、`claude.com`）以及遥测、插件目录下载的一律挡下，其它网站（网页抓取、GitHub 连接器等）原样放行，不解密、不记内容。名单可以在 `gateway\egress.json` 里加（`{"block": [...], "allow": [...]}`），Anthropic 的域名不能放行。
- 守门没开，引擎就不启动。**更新 cc-free 后请重启一次网关**（设置 → 本地网关 → 重启网关），否则旧网关没有守门，新对话会启动失败。
- 设置 → 隐私 显示守门状态和拦下的次数。每次升级检查都会实测新版本：试图连 Anthropic 或遥测、或绕过守门直连外网，都判没通过。

## 数据放在哪里

| 位置（Windows / macOS 相同的写一个） | 内容 |
|---|---|
| `engines\` | 各版本的引擎（当前版本和上一个版本）、`active.json`、每个版本的兼容检查报告 |
| `%USERPROFILE%\.cc-free`（macOS：`~/.cc-free`） | 引擎配置、对话记录、文件备份、权限规则，`keys\` 里存服务商 key |
| `gui\state` | 后端端口、日志（`launcher.log`、`backend.log`，不含 key） |
| `gui\edge-profile`（macOS：`gui/browser-profile`） | cc-free 窗口专用的浏览器配置（主题、草稿、窗口位置）。启动和退出时会清理用不到的组件 |
| `%TEMP%\cc-free` | 引擎的临时文件，会自动清理 |
| `gateway\gateway.log` | 每个请求记一行（不含内容、不含 key） |

## 测试

这些测试都是离线的：用假模型和假服务商，不花 API 费用。Windows：

```powershell
python -I -X utf8 gui\backend\tests\run_tests.py
```

```powershell
python -I -X utf8 gui\backend\tests\e2e_offline.py
```

macOS 把 `python` 换成 `python3`，路径用 `/`：

```bash
python3 -I -X utf8 gui/backend/tests/run_tests.py
```

```bash
python3 -I -X utf8 gui/backend/tests/e2e_offline.py
```

有些测试只在对应的系统上跑（比如 `test_computer_mac.py` 里要真机的部分，在 Windows 上会跳过），所以跳过的数量两边不同，属于正常。

## 给要改代码的人：两个版本怎么一起维护

**原则**：平台相关的地方都写成「Windows 一支保持原样 + POSIX 一支」，不是另起一个版本。改跨平台的代码之后，**Windows 和 macOS 都要各跑一遍上面的两个测试**，因为每次只能在手边那个系统上验证，另一个系统的回归要靠测试发现。

**哪些文件是各系统自己的**

| | Windows | macOS |
|---|---|---|
| 启动脚本 | `start-gui.bat`、`cc-free.bat`、`cc-free.ps1`、`upgrade-engine.bat`、`gateway\start-gateway.bat` | `start-gui.command`、`cc-free.sh`、`cc-free.py`、`upgrade-engine.sh`、`gateway/start-gateway.sh`、`make-mac-app.sh` |
| 电脑操控 | `gui/computer/desktop.py`（Pillow + tkinter） | `gui/computer/macdesk.py` + `gui/computer/mac/main.swift`（本机编译的小助手） |
| 图标 | `gui/web/icon.ico` | `gui/web/icon.icns`（`swift gui/tools/make_mac_icon.swift` 生成） |
| 专有测试 | （Windows 那批权限策略测试固定用 Windows 风格，在任何系统上都能跑） | `test_policy_posix.py`、`test_computer_mac.py` |

其余都是共用的：`gui/backend/ccgui/`、`gui/web/`、`gateway/*.py`、`gui/launcher.py`（里面按系统分支）。

**适配时要注意的地方**

- **路径**：`ccgui/policy.py`（权限策略）有两种风格，按 cc-free 根目录的写法自动选：带盘符的是 Windows，否则是 POSIX。模块内部路径一直是 Windows 形状，要读文件或交给别的模块之前才转换。新写的代码别直接拼 `\` 或 `/`，用 `os.path`。
- **进程**：`ccgui/procs.py`。Windows 用 `taskkill /T /F` 结束整个进程树；POSIX 上子进程自成一个进程组，关闭时先 SIGTERM，2 秒后还在再 SIGKILL，并且只对自己起的进程组发信号。
- **窗口什么时候算关了**：Windows 看浏览器配置文件夹里的锁文件；macOS 上 Chrome 关掉最后一个窗口后不会退出，所以改成看页面心跳（`gui/state/pages.json`），最后一个页面走了才停后端。
- **引擎的启动命令**：`config.engine_prefix()`，Windows 是 `cmd.exe /c cc-free.bat`，其它系统是 `python -I -X utf8 cc-free.py`。
- **界面文字**：`gui/web/js/util.js` 里的 `CF.os()` 会把 Ctrl 换成 ⌘、Windows 路径换成 `/`、Windows 才有的应用名换成 Mac 的。新加的界面文字如果提到快捷键或路径，要经过它。
- **经验包**（发给模型的提示）：Windows 那几条（Git Bash、`python -X utf8`、CRLF）只发给 Windows；macOS 发 zsh、BSD 版 sed / grep、没有 `timeout`、`python3`、Homebrew 这些坑。
- **权限和输入法**：macOS 电脑操控的几个坑（权限一次只请求一项、屏幕录制要重启小助手才生效、拼音输入法吞按键、新建文本框头一串字会被丢）都有记录，改电脑操控之前先读 `gui/DESIGN.md` 第 9y 节。**不要随手改 `gui/computer/mac/main.swift` 或 `Info.plist`**：重新编译会让用户重新授权。

**怎么加一个只属于某个系统的东西**：先看 `gui/DESIGN.md` 第 9x 节（macOS 适配）的做法，照着「平台分支 + 对应测试」写；不确定会不会影响另一个系统，就先在手边的系统上跑完整测试，再请另一个系统的人跑一遍。

## 文档

- `gui\DESIGN.md`：设计说明（每个功能怎么做、为什么这样做）
- `gui\ROADMAP.md`：各阶段计划（G0–G10，已全部完成）
- `gui\PROTOCOL.md`：引擎协议的实测记录（探针脚本在 `gui\g0`）

## 和真正的 Claude Code 的区别

harness 是同一个，模型不同：
- 模型不是 Claude，工具调用的稳定性和长任务能力取决于你选的模型。
- 引擎的系统提示是为 Claude 写的，别的模型执行起来偶尔不顺。
- 依赖 Anthropic 服务器的功能（比如服务器端网页搜索、Claude 专有的思考方式）不可用，或者表现不同。
- 界面是 cc-free 自己实现的。
