# cc-free · macOS 使用说明

这份说明只讲 macOS 12 以上。Windows 用户看 [windows.md](https://github.com/ALTERLK/cc-free/blob/main/docs/windows.md)。其它（模型配置、升级引擎、隐私、数据位置）两个系统相同，写在 [README](../README.md)。

需要 macOS 12 以上，以及 Python 3.10+、Node.js + npm、git，界面窗口用 Chrome（没有就用 Edge / Chromium）。系统自带的 `/usr/bin/python3` 是 3.9，太旧，用 Homebrew 的：

```bash
brew install python node git
```

## 1. 安装引擎（约 400 MB）

在 cc-free 文件夹里执行。Windows 那边固定的是 2.1.328；Mac 上实测用的是 2.1.332，设置 → 引擎 里能看到当前版本，也能升级。

```bash
npm install --prefix engines/2.1.332 --cache npm-cache @anthropic-ai/claude-code@2.1.332
```

```bash
echo '{"active": "2.1.332"}' > engines/active.json
```

## 2. 填写 `endpoint.env` 和 key

先复制模板并打开：

```bash
cp endpoint.env.example endpoint.env
open -e endpoint.env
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

本机网关的令牌可以这样生成：

```bash
openssl rand -hex 20
```

放好之后收紧权限。`keys` 文件夹是其它服务商的 key 放的地方（也可以启动后在 设置 → 模型 里填，会自动存到这里）：

```bash
mkdir -p ~/.cc-free/keys && chmod 700 ~/.cc-free/keys
chmod 600 endpoint.env
```

key 和令牌别发给任何人，也别贴进对话。

## 3. 启动

先运行一次，生成带 cc-free 图标的应用：

```bash
./make-mac-app.sh --install
```

它会生成 `~/Applications/cc-free.app`，启动台和聚焦搜索都能找到，可以拖到程序坞。以后点一下图标，就会打开一个 cc-free 窗口。关掉最后一个窗口，后台服务会自己退出。

也可以不生成应用，直接双击仓库里的 `start-gui.command`（终端窗口可以马上关掉）。

- 如果挪动了 cc-free 文件夹，在新位置再运行一次 `./make-mac-app.sh --install`。
- Python 不在 PATH 里，或者想指定某一个：`CC_FREE_PYTHON=/path/to/python3 ./start-gui.command`。
- 点了图标但窗口没出来：启动器会自己再试一次，还不行的话看 `gui/state/launcher.log`。

## 只用终端（不开界面）

```bash
gateway/start-gateway.sh
```

网关要一直开着。再开一个终端：

```bash
./cc-free.sh
```

一次性任务：`./cc-free.sh -p "你的任务"`。

## 电脑操控（macOS）

示例模型不能看图，要先在 设置 → 模型 里添加看图模型，否则它看不到屏幕。在输入框的「+」里按对话打开，每次打开都会先问你。第一次用，macOS 会请求两项权限，都是给 cc-free 自己的小助手「cc-free 电脑操控」的，不是给终端或 Python：

1. **辅助功能**：先请求这一项，开好之后才请求下一项。
2. **屏幕与系统录音**（屏幕录制）：打开这一项时 macOS 会把小助手关掉，cc-free 会自动把它重新打开。

小助手是第一次用时在你的 Mac 上用 `swiftc` 编译的（要装 Xcode 命令行工具：`xcode-select --install`），不下载任何东西。源码改了才会重新编译；**重新编译后 macOS 会要求重新授权**。授权的开关在 系统设置 → 隐私与安全性。

## 模型

示例模型 `normal` 请求的模型名是 `deepseek-v4.1-flash`。你的服务商没有这个模型时，第一条消息会失败，要先在 **设置 → 模型** 里换成它提供的模型名。

有哪些服务商和模型由 `profiles.json` 定义，除默认服务商外的 key 在 **设置 → 模型** 里填，见 README 的 [配置模型](../README.md#配置模型)。

## 升级引擎、隐私、数据位置、测试

和 Windows 相同，见 [README](../README.md)。macOS 上的终端命令是 `./upgrade-engine.sh`，测试命令是：

```bash
python3 -I -X utf8 gui/backend/tests/run_tests.py
```

```bash
python3 -I -X utf8 gui/backend/tests/e2e_offline.py
```

macOS 上的数据在 `~/.cc-free`（引擎配置、对话记录、key），`gui/browser-profile`（cc-free 窗口专用的浏览器配置），`gui/state`（端口和日志）。

主要功能的截图和操作录像在 [用户手册](https://github.com/ALTERLK/cc-free/blob/main/docs/manual/README.md)。
