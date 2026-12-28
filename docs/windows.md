# cc-free · Windows 使用说明

这份说明只讲 Windows 10/11。macOS 用户看 [macos.md](https://github.com/ALTERLK/cc-free/blob/main/docs/macos.md)。其它（模型配置、升级引擎、隐私、数据位置）两个系统相同，写在 [README](../README.md)。

## 需要什么

| 软件 | 用途 |
|---|---|
| Windows 10/11 + Microsoft Edge | 界面窗口（Edge 应用模式，cc-free 用自己的独立配置目录） |
| Python 3.10+ | 后端和网关，只用标准库。电脑操控（可选）另外需要 Pillow 和 tkinter，Anaconda 自带 |
| Node.js + npm | 只在安装引擎时用一次 |
| Git for Windows | Claude Code 在 Windows 上通过 Git Bash 执行命令 |
| 一个 OpenAI 兼容服务商的 API key | 填在 `endpoint.env` 里 |

## 1. 安装引擎

在 cc-free 文件夹里执行。版本固定为 2.1.328：cc-free 用到的协议细节（见 `gui\PROTOCOL.md`）是按这个版本实测的。

```powershell
npm install --prefix app --cache npm-cache @anthropic-ai/claude-code@2.1.328
```

装好后应该有 `app\node_modules\.bin\claude.cmd`。第一次启动 cc-free 时它会被自动搬到 `engines\2.1.328\`，以后的版本都装在 `engines\` 下（见下面的“升级引擎”）。

## 2. 填写 `endpoint.env`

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
```

生成随机令牌：

```powershell
-join ((48..57)+(97..122) | Get-Random -Count 40 | ForEach-Object {[char]$_})
```

`endpoint.env` 是明文，已经写进 `.gitignore`。别把它放进会云同步的文件夹，也不要提交。

## 3. 模型

示例模型 `normal` 请求的模型名是 `deepseek-v4.1-flash`。你的服务商没有这个模型时，第一条消息会失败，要先在 **设置 → 模型** 里换成它提供的模型名。

有哪些服务商和模型由 `profiles.json` 定义，除默认服务商外的 key 在 **设置 → 模型** 里填，见 README 的 [配置模型](../README.md#配置模型)。

## 4. 启动

双击 `start-gui.bat`，或者：

```powershell
.\start-gui.bat
```

它的步骤：
1. 找到 `pythonw.exe`：优先用 `CC_FREE_PYTHONW` 指定的，否则在 PATH 里找。
2. 启动 `gui\launcher.py`，再由它启动后端。网关没在运行时，后端会自动启动网关。
3. 打开一个独立的 Edge 应用窗口。

没有控制台窗口，出错时会弹提示框。关掉最后一个窗口时，后端、引擎和它自己启动的网关都会一起退出。

Python 不在 PATH 里时，先指定 `CC_FREE_PYTHONW`：

```powershell
$env:CC_FREE_PYTHONW = "C:\Path\To\pythonw.exe"; .\start-gui.bat
```

#### 只用终端（不开界面）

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

## 电脑操控（可选）

让助手看屏幕、用鼠标和键盘操作别的应用。需要 Pillow 和 tkinter（Anaconda 自带）。在输入框的「+」里按对话打开，每次打开都会先问你。

- 点击和打字只进你在卡片上授权过的应用；终端、注册表编辑器、任务管理器和 cc-free 自己的窗口永远不能授权；标准的密码框里不会打字。
- 屏幕顶部有红条时就在操控中。按 Ctrl+Alt+Q，或把鼠标推到屏幕左上角，会立刻停下。
- 示例模型不能看图，要先在 设置 → 模型 里添加看图模型，否则它看不到屏幕。截图会发给看图模型的服务商，操控期间别在屏幕上留敏感内容。

## 升级引擎、隐私、数据位置、测试

和 macOS 相同，见 [README](../README.md)。Windows 上的终端命令是 `upgrade-engine.bat`，测试命令是：

```powershell
python -I -X utf8 gui\backend\tests\run_tests.py
```

```powershell
python -I -X utf8 gui\backend\tests\e2e_offline.py
```

Windows 上的数据在 `%USERPROFILE%\.cc-free`（引擎配置、对话记录、key），`gui\edge-profile`（cc-free 窗口专用的 Edge 配置），`gui\state`（端口和日志）。
