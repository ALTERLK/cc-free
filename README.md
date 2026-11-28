# cc-free

一个仿 Claude 桌面应用的图形界面，背后跑的是**原版 Claude Code 引擎**（2.1.328），模型换成你自己的 OpenAI 兼容服务商（deepseek、GLM、Qwen 等）。

```
浏览器窗口 (Edge 应用模式)  ──►  GUI 后端 (Python)  ──►  Claude Code 引擎  ──►  本地网关 127.0.0.1:4010  ──►  你的服务商
       gui\web                    gui\backend            app\ (npm 安装)          gateway\gateway.py       (OpenAI 格式)
```

- **引擎**：智能体循环、工具、子代理、自动压缩、`@` 文件、斜杠命令、skills、MCP、检查点回退，都由引擎自己完成。cc-free 通过 stream-json 和控制请求驱动它，不重写这些逻辑。
- **网关**：把引擎发出的 Anthropic Messages 请求翻译成 OpenAI `chat/completions`，按模型名路由到不同服务商，带新图片的请求自动转给看图模型。网关不依赖任何第三方包。
- **隔离**：不读也不写 `~\.claude`、VS Code 扩展和你平时的 Edge 配置。引擎的配置和历史放在 `%USERPROFILE%\.cc-free`。启动脚本发现目标地址是 Anthropic 的服务器时会拒绝启动。

> 引擎是 Anthropic 的程序，不包含在本仓库里（`app\` 已被忽略），需要自己按下面的步骤安装。

## 需要什么

| 软件 | 用途 |
|---|---|
| Windows 10/11 + Microsoft Edge | 界面窗口（Edge 应用模式，cc-free 用自己的独立配置目录） |
| Python 3.10+ | 后端和网关，只用标准库。电脑操控（可选）另外需要 Pillow 和 tkinter，Anaconda 自带 |
| Node.js + npm | 只在安装引擎时用一次 |
| Git for Windows | Claude Code 在 Windows 上通过 Git Bash 执行命令 |
| 一个 OpenAI 兼容服务商的 API key | 例如 4SAPI、AnonRouter |

## 安装

### 1. 安装引擎

在仓库根目录执行。版本固定为 2.1.328：cc-free 用到的协议细节（见 `gui\PROTOCOL.md`）是按这个版本实测的。

```powershell
npm install --prefix app --cache npm-cache @anthropic-ai/claude-code@2.1.328
```

装好后应该有 `app\node_modules\.bin\claude.cmd`。第一次启动 cc-free 时它会被自动搬到 `engines\2.1.328\`，以后的版本都装在 `engines\` 下（见下面的“升级引擎”）。

### 2. 填写 `endpoint.env`

```powershell
Copy-Item endpoint.env.example endpoint.env
notepad endpoint.env
```

GUI 用法下，引擎只连本地网关，这样填：

```ini
# 引擎 → 本地网关
BASE_URL=http://127.0.0.1:4010
AUTH_TOKEN=<自己生成一串随机字符，只用于本机网关认证>
MODEL=normal
ALLOWED_HOSTS=127.0.0.1

# 网关 → 默认服务商（profiles.json 里 upstream 为 "default" 的模型走这里）
OPENAI_BASE_URL=https://你的服务商/v1
OPENAI_API_KEY=<你的 key>
OPENAI_MODEL=
```

生成随机令牌：

```powershell
-join ((48..57)+(97..122) | Get-Random -Count 40 | ForEach-Object {[char]$_})
```

`endpoint.env` 是明文，已经写进 `.gitignore`。别把它放进会云同步的文件夹，也不要提交。

### 3. 模型（`profiles.json`）

`profiles.json` 定义有哪些服务商（`providers`）和模型（`profiles`），以及默认模型（`default`）、看图模型（`vision`）和默认思考强度。仓库里自带三个例子：

| id | 模型 | 服务商 |
|---|---|---|
| `normal` | deepseek-v4.1-flash | default（`endpoint.env` 里的那个） |
| `glm` | z-ai/glm-5.3-flash-uncensored | AnonRouter |
| `qwen-vl` | qwen/qwen3-vl-235b（看图） | AnonRouter |

除 `default` 以外的服务商，key 不写进任何文件：启动后在 **设置 → 模型** 里填，保存到 `%USERPROFILE%\.cc-free\keys\<服务商>.key`。网关会自动重新读取，不用重启。在设置页里也可以添加服务商、从服务商拉取模型列表、测试连接。

## 启动

双击 `start-gui.bat`，或者：

```powershell
.\start-gui.bat
```

它的步骤：
1. 找到 `pythonw.exe`：优先用 `CC_FREE_PYTHONW` 指定的，然后找 PATH，最后找 `D:\ProgramData\anaconda3`。
2. 启动 `gui\launcher.py`，再由它启动后端。网关没在运行时，后端会自动启动网关。
3. 打开一个独立的 Edge 应用窗口。

没有控制台窗口，出错时会弹提示框。关掉最后一个窗口时，后端、引擎和它自己启动的网关都会一起退出。

Python 不在 PATH 里时，先指定 `CC_FREE_PYTHONW`：

```powershell
$env:CC_FREE_PYTHONW = "C:\Path\To\pythonw.exe"; .\start-gui.bat
```

### 只用终端（不开界面）

1. 先单独启动网关，这个窗口要一直开着：

   ```powershell
   .\gateway\start-gateway.bat
   ```

2. 再开一个终端：

   ```powershell
   .\cc-free.bat
   ```

   会在 `work\` 目录里开一个交互式 Claude Code。一次性任务用：

   ```powershell
   .\cc-free.bat -p "你的任务"
   ```

## 升级引擎

引擎的自动更新是关着的，版本只在你手动升级时变。新版本会先装在当前版本旁边，用假模型免费检查一遍（真引擎 + 假模型，离线，不花 API 费用，大约 15–40 分钟），检查完由你决定是否切换。上一个版本会留着，随时可以一键回去。

- **界面**：设置 → 引擎 → 检查更新 → 升级到 x.y.z… → 看检查结果 → 切换。
- **终端**：

  ```powershell
  .\upgrade-engine.bat
  ```

  只看状态：当前版本、已装的版本、npm 上的最新版本。

  ```powershell
  .\upgrade-engine.bat --to latest
  ```

  下载安装最新版本并检查，检查完问你要不要切换。

  ```powershell
  .\upgrade-engine.bat --rollback
  ```

  回到上一个版本。

检查结果有三种：**通过**；**通过，有不同**（某些探针的结果和现在的版本不一样，建议先看报告）；**没通过**（cc-free 依赖的参数或行为变了，不能切换）。没通过时，报告在 `engines\checks\<版本>\` 里，需要相应修改 cc-free 才能用上新版本。

## 数据放在哪里

| 位置 | 内容 |
|---|---|
| `engines\` | 各版本的引擎（当前版本和上一个版本）、`active.json`、每个版本的兼容检查报告 |
| `%USERPROFILE%\.cc-free` | 引擎配置、对话记录、文件备份、权限规则，`keys\` 里存服务商 key |
| `gui\state` | 后端端口、日志（`launcher.log`、`backend.log`，不含 key） |
| `gui\edge-profile` | cc-free 窗口专用的 Edge 配置（主题、草稿、窗口位置）。启动和退出时会清理用不到的组件 |
| `%TEMP%\cc-free` | 引擎的临时文件，会自动清理 |
| `gateway\gateway.log` | 每个请求记一行（不含内容、不含 key） |

## 测试

这些测试都是离线的：用假模型和假服务商，不花 API 费用。

```powershell
python -I -X utf8 gui\backend\tests\run_tests.py
```

```powershell
python -I -X utf8 gui\backend\tests\e2e_offline.py
```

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
