# cc-free 引擎协议手册（Claude Code 2.1.328 · stream-json 无头接口）

状态：G0 完成（2026-11-19）；G4 补了文件检查点与回退（第 15 节，2026-11-20）；G5 补了权限规则、拒绝规则、排队消息（第 16 节，2026-11-20）。对象是 `E:\cc-free\app` 里锁定的 **Claude Code 2.1.328**。官方没有公开这套接口的完整文档，下面每一条都来自**离线实测**：真引擎 + 真网关 + 脚本化假上游（`gui\testkit`），**没有 API key、没有费用、全程回环地址**。

- 原始记录：`gui\g0\results\*.json`（结论）、`*.raw.jsonl`（逐行原始收发）、`help.txt`（`--help` 全文）。
- 标记：✅ 已实测　⚠️ 有前提或部分验证　❓ 未验证（要依赖它之前先测）。
- **升级 Claude Code 之前先跑回归**（见末尾第 14 节，约 4 分钟，免费），对比 `results\` 的变化再决定是否升级。

## 0. 一页速览

| 想做的事 | 怎么做 | 状态 |
|---|---|---|
| 常驻会话、多轮 | 一个进程，stdin 连续写用户消息 | ✅ |
| 打字机、工具卡、diff | 读 `stream_event` / `assistant` / `user.tool_use_result` | ✅ |
| 权限卡片 | `control_request/can_use_tool` → 回 `control_response` | ✅ |
| 停止 | `control_request{interrupt}`，十几毫秒内结束，子进程被杀 | ✅ |
| 切权限模式（运行中） | `set_permission_mode{mode}` | ✅（bypass 需启动参数） |
| 换模型 | `set_model` 运行中可用；**换档案走 `--resume` 重启** | ✅ |
| 续聊 / 分叉 / 预设 id | `--resume` / `--fork-session` / `--session-id` | ✅ |
| 无痕 | `--no-session-persistence`（不落盘，也无法续接） | ✅ |
| 历史回放 | 引擎**不**回放，读 JSONL 转录文件自己渲染 | ✅ |
| 聊天专用档案（无工具） | `--tools=`（注意等号，见 §2） | ✅ |
| 档案自带系统提示 | `--system-prompt-file` + **必须** `--system-prompt-snapshot off` | ✅ |
| 上下文窗口阈值 | `--autocompact auto` 或 `≥100000` 的 token 数 | ✅ |
| 上下文进度条 | `get_context_usage` | ✅ |
| 总是允许（本会话） | allow + `updatedPermissions:[{type:"addRules",…,destination:"session"}]`，不写任何文件（§16） | ✅ |
| 规则 / 密钥文件保护（跨重启） | `--settings <文件>` 里的 `permissions.allow / deny`（§16） | ✅ |
| 排队消息：撤回 / 立即发送 / 停止并取消 | `cancel_async_message` / `interrupt{send_now}` / `interrupt{cancel_queued}`（§16） | ✅ |
| 文件回到某条消息之前 | 运行中 `rewind_files`（可先 `dry_run`）；空闲时 `--resume … --rewind-files <uuid>`；都要先开检查点（§15） | ✅ |
| 费用显示 | **不要显示** `total_cost_usd`（价格表里没有这个模型，值是假的） | ✅ |

## 1. 启动命令

```
cc-free.bat -p --input-format stream-json --output-format stream-json --verbose ^
  --include-partial-messages --replay-user-messages ^
  --permission-mode manual --permission-prompts host --permission-prompt-tool stdio ^
  [档案专属参数…]
```

- `--permission-mode` 可选值：`acceptEdits / auto / bypassPermissions / manual / dontAsk / plan`；`manual` 就是 `default`（init 里报告的是 `default`）。
- `--permission-prompts host`：权限询问交给宿主（我们）；`none` 则一切需要询问的都被自动拒绝。
- `--replay-user-messages`：把我们发的用户消息回显到 stdout（`isReplay:true`），用来确认引擎已收到。
- 启动器 `cc-free.bat` → `cc-free.ps1`：清掉继承的 `ANTHROPIC_*`/`CLAUDE*`，读 `endpoint.env`，校验端点（非 https 只允许回环；Anthropic 域名一律拒绝），设 `CLAUDE_CONFIG_DIR`（默认 `%USERPROFILE%\.cc-free`）。
- 测试用覆盖（都必须指向 `E:\cc-free` 之内，否则拒绝启动）：`CC_FREE_ENV`（假配置文件）、`CC_FREE_HOME`（独立配置/历史目录）、`CC_FREE_CWD`（工作目录）。
- GUI 专用开关：`CC_FREE_FILE_CHECKPOINTS=1` → `cc-free.ps1` 在清掉 `CLAUDE*` 之后换成引擎的 `CLAUDE_CODE_ENABLE_SDK_FILE_CHECKPOINTING=true`（文件检查点，§15）；命令行里直接用 `cc-free.bat` 时没有它，行为不变。
- 通过 `cmd.exe /c cc-free.bat …` 启动，子进程加 `CREATE_NO_WINDOW`；启动到 `initialize` 应答约 **3 秒**。

## 2. 进程与管道

- stdin / stdout 都是**每行一个 JSON**，UTF-8。中文、emoji、CJK 文件名往返逐字节一致 ✅。
- stderr 是文本：第一行 `cc-free: endpoint host = … | model = … | config = …`；每个进程一次 `[claude-code:unrecognized_model] {…}`（模型名不在引擎价格表里，无害）；命令行参数错误也在这里（`error: option … argument missing`），随后进程退出。
- ⚠️ **空字符串参数过不了 `bat → powershell → claude.cmd`**：`--tools ""` 会报 `option '--tools <tools...>' argument missing`。用 **`--tools=`**（带等号）代替 ✅。以后所有"值可能为空"的参数都要这样处理。
- 进程树：被中断的工具所起的子进程在 0.5 秒内被杀、无孤儿 ✅。关闭会话时由后端 `taskkill /T /F` 兜底（关闭 stdin 后引擎是否自己退出 ❓，G1 单测里验证）。

## 3. 一轮对话的事件顺序

```
→ stdin  user 消息
← system/status{status:"requesting"}  +  system/init          （两者顺序不固定；init 每轮发一次，不是进程启动时发）
← user{isReplay:true}                                         （回显）
← stream_event: message_start → content_block_start → content_block_delta × N → content_block_stop → message_delta → message_stop
← assistant{message.content:[一个块]}                          （每个内容块各一条）
← control_request/can_use_tool                                 （需要询问时；回复之前引擎暂停）
→ stdin  control_response{allow/deny}
← control_response                                             （引擎回显我们的应答，忽略）
← user{tool_result, tool_use_result, tool_result_meta}         （工具结果）
   …（下一个 API 消息，重复）…
← result{subtype, terminal_reason, …}                          （本轮结束）
```

- **忙的时候再发的消息会排队**，当前轮 `result` 之后依次处理，每条各自一轮（各自的 init/status/user/assistant/result）✅。
- 进程在两轮之间常驻、上下文连续 ✅。
- 工具参数经网关后是**一整块** `input_json_delta`（网关不逐字流参数），文本是逐段 `text_delta` ✅。
- `thinking` 内容块：假上游不产生，真实模型的 reasoning 经网关怎么呈现 ❓（G1 的真引擎验收时看）。
- 子代理（Task/Agent 工具）事件 ❓：`parent_tool_use_id` 非空表示来自子代理，没有专门探针。

## 4. 宿主 → 引擎（stdin）

### 4.1 用户消息

```json
{"type":"user","message":{"role":"user","content":[{"type":"text","text":"…"}]}}
```

### 4.2 控制请求

```json
{"type":"control_request","request_id":"<我们生成>","request":{"subtype":"…", …}}
```

应答：`{"type":"control_response","response":{"subtype":"success","request_id":"…","response":{…}}}`；失败：`{"subtype":"error","request_id":"…","error":"…","error_code":"…"}`。**引擎也会把我们发给它的 `control_response` 回显到 stdout，只按自己发出的 request_id 匹配。**

| subtype | 参数 | 返回 | 状态 |
|---|---|---|---|
| `initialize` | — | `commands`（44 条斜杠命令）、`models`、`current_permission_mode`、`session_state`、`account`、`agents`、`output_style`、`claude_code_version`、`pid`、`capabilities` | ✅ 在第一条用户消息之前发 |
| `interrupt` | — | `{still_queued: []}`（始终为空，含义未核对 ❓） | ✅ |
| `set_permission_mode` | `mode` | `{mode}`（`manual` 会被归一成 `default`） | ✅ |
| `set_model` | `model`（字符串，或 `null` 恢复默认） | `{model}` | ✅ |
| `get_context_usage` | — | `categories[]`（system_prompt / system_tools / 消息…各自的 token 数）等，约 28 KB | ✅ |
| `get_usage` | — | `session{…}`（费用字段是假的） | ✅ |
| `get_settings` | — | `effective / sources / applied{model,effort,…}` | ✅ |
| `mcp_status` | — | `{mcpServers: []}` | ✅ |
| `set_max_thinking_tokens` | 参数名未核对 | success | ⚠️ |
| `reload_plugins` / `cancel_async_message` / `seed_read_state` | — | success | ⚠️ 用不到 |
| `apply_flag_settings` / `stop_task` / `mcp_reconnect` / `mcp_toggle` / `mcp_set_servers` | 需要 `settings` / `task_id` / `serverName` / `servers` | 缺参数时报明确的 error | ⚠️ 用不到 |
| `rewind_files` | — | error `File rewinding is not enabled.`（默认关闭；回滚改动留给 G5 评估） | ❌ |
| `get_session_state`、未知 subtype | — | error，`error_code: unsupported_request` | ❌ |

`system/init.capabilities` 里还有 `interrupt_cancel_queued_v1`、`interrupt_send_now_v1`、`interrupt_requeue_taken_v1`、`msg_lifecycle_v1` 等，暗示有"取消排队消息 / 立即发送"的变体，参数格式 ❓ 没探索（G2 评估"排队消息可撤回"时再测）。

## 5. 引擎 → 宿主（stdout）事件目录

| type / subtype | 关键字段 | 说明 |
|---|---|---|
| `system/init` | `session_id, cwd, model, permissionMode, tools[], mcp_servers, slash_commands, skills, agents, claude_code_version, capabilities, output_style` | 每个用户轮次开头发一次；`model` 是本轮实际使用的模型名 |
| `system/status` | `status`（`"requesting"` 或 null）, `permissionMode` | 可用来校准"模式胶囊" |
| `user`（`isReplay:true`） | `message.content[{type:text}]` | 我们消息的回显 |
| `user`（工具结果） | `message.content[{type:tool_result, tool_use_id, content, is_error}]`、`tool_use_result{…}`、`tool_result_meta`、`parent_tool_use_id` | `tool_use_result` 是**结构化**数据：Write 有 `filePath/content/originalFile/structuredPatch`；Edit 有 `oldString/newString/structuredPatch/replaceAll`；Bash 有 `stdout/stderr/interrupted/noOutputExpected`；Read 有 `file` → 直接用来画 diff 和终端块 |
| `user`（`[Request interrupted by user…]`） | 文本 | **引擎合成的中断提示，不是用户输入**：渲染成"已中断"分隔线，别画成用户气泡 |
| `assistant` | `message{id, model, content[一个块: text / tool_use], stop_reason, usage}`、`uuid`、`parent_tool_use_id`、`aborted?` | 每个内容块一条；同一个 API 消息的各块共享 `message.id` |
| `stream_event` | `event{type, …}`、`api_message_id`、`parent_tool_use_id` | `message_start / content_block_start / content_block_delta（text_delta, input_json_delta）/ content_block_stop / message_delta / message_stop`；`message_stop` 带 `abandoned_blocks` |
| `control_request/can_use_tool` | 见 §6 | 权限询问 |
| `control_cancel_request` | `request_id` | 之前那条询问作废（中断时出现）→ 关掉卡片 |
| `control_response` | `response{subtype, request_id, …}` | 对我们控制请求的应答，**以及我们应答的回显** |
| `system/permission_denied` | `tool_name, tool_use_id, decision_reason_type("mode"…), message` | 没问我们就拒绝了（例如 dontAsk 模式） |
| `system/task_started` / `system/task_notification` | `task_id, run_id, tool_use_id, task_type("local_bash"), is_backgrounded` / `status, summary` | 后台任务生命周期 |
| `result` | `subtype`（`success` / `error_during_execution`）、`is_error`、`terminal_reason`（`completed / aborted_tools / aborted_streaming`）、`stop_reason`、`num_turns`、`result`（文本）、`permission_denials[]`、`usage`、`modelUsage{模型:{inputTokens, outputTokens, contextWindow, …}}`、`duration_ms`、`ttft_ms`、`queued_turn_count`、`session_id` | 一轮结束。**`total_cost_usd` 不显示**；`modelUsage.*.contextWindow` 是引擎的假设值（测试里是 1,000,000），不是真实模型窗口 |

## 6. 权限询问 `can_use_tool`

```json
{"type":"control_request","request_id":"<引擎生成>","request":{
  "subtype":"can_use_tool","tool_name":"Bash","display_name":"Bash",
  "input":{"command":"…","description":"…"},"description":"…","tool_use_id":"call_…",
  "permission_suggestions":[…],"decision_reason":"This command requires approval","decision_reason_type":"other",
  "blocked_path":"…","requires_user_interaction":true}}
```

应答（`request_id` 用请求里的那个）：

| 想要的效果 | `response.response` | 备注 |
|---|---|---|
| 允许 | `{"behavior":"allow","updatedInput":<input，可修改>}` | ✅ |
| 拒绝，模型继续 | `{"behavior":"deny","message":"…"}` | ✅ 工具结果是带 `is_error` 的错误，模型看到后继续 |
| 拒绝并终止本轮 | `{"behavior":"deny","message":"…","interrupt":true}` | ✅ `result` 为 `error_during_execution / aborted_tools`，`permission_denials` 记 1 次 |

**什么时候会问**（默认模式）✅：Write / Edit 会问；Read / Glob / Grep 不问；Bash 会改东西的命令（`mkdir`、`>` 重定向、`rm`、`curl`）会问，只读命令（`git status`、`python --version`）不问；`acceptEdits` 下改文件不问；`dontAsk` 下需要问的一律自动拒绝并发 `system/permission_denied`。Bash 在 `acceptEdits` 下的行为 ❓。

**并行工具调用**：模型一次给两个 `tool_use`，两条 `assistant` 事件先后到达，但询问是**逐个**发的——第一条没应答之前不会出第二条 ✅。后端仍按"可能有多条挂起"来写。

**交互式工具**（`requires_user_interaction: true`，不是普通权限）：
- `AskUserQuestion`：`input.questions[{question, header, options[{label,description}], multiSelect}]`。应答 allow，`updatedInput = {…原 input, "answers": {"<问题文本>": "<所选 label>"}}` ✅，工具结果是 `Your questions have been answered: "Q"="A". …`。多选答案的写法 ❓。
- `ExitPlanMode`：`input` 可能带 `plan`。应答 allow → 工具结果 `User has approved exiting plan mode.`，**引擎自己退出计划模式**（下一轮 `permissionMode` 回到 `default`）✅；拒绝（deny + message）表示不接受计划 ⚠️ 没单独测。

**不要用的东西**：
- 照抄 `permission_suggestions` 里 destination 为 `localSettings` 的 `addRules` 会往项目目录写 `.claude\settings.local.json` → 不用这个目标；"总是允许"把同样的规则改成 destination `session`（G5 实测可用，见 §16）。
- 回答 Write 时在 `updatedPermissions` 里带 `{type:"setMode",…}` 没有效果（第二次写文件仍然问）✅ → "本会话允许编辑"走 `set_permission_mode`；但回答 `ExitPlanMode` 时带 `setMode` **有效**（§16）。

## 7. 中断 `interrupt`

`{"subtype":"interrupt"}` ✅：立刻回 `control_response{still_queued: []}`，十几毫秒内 `result` 收尾。

| 中断时引擎在… | 之后的事件 | `terminal_reason` |
|---|---|---|
| 跑工具 / 等权限 | 被中断的 tool_use 得到一条 `is_error` 的 tool_result（`The user doesn't want to proceed…`）+ 文本 `[Request interrupted by user for tool use]`；Bash 的子进程被杀 | `aborted_tools` |
| 等权限 | 先发 `control_cancel_request` 取消那条询问；文件没有被创建 | `aborted_tools`，`permission_denials` 记 1 |
| 流式输出中 | 上游 HTTP 请求被中止；已输出的文本保留；文本 `[Request interrupted by user]` | `aborted_streaming` |
| 空闲 | 只有 `control_response` | — |

中断之后**进程不退出、会话 id 不变**，下一条消息照常工作 ✅。

## 8. 权限模式 `set_permission_mode`

| mode | 运行中可切 | 行为 |
|---|---|---|
| `default`（别名 `manual`） | ✅ | 写文件和会改东西的 Bash 要问 |
| `acceptEdits` | ✅ | 改文件不问 |
| `plan` | ✅ | 写文件**仍然会问**（引擎不硬拦，靠提示词约束模型）；批准 `ExitPlanMode` 后引擎自己回到 `default`。⚠️ 默认还会借用 `auto` 的服务器端检查判定非只读命令，经网关一律被拒——必须带 `useAutoModeDuringPlan:false`（§17） |
| `dontAsk` | ✅ | 要问的一律自动拒绝 |
| `auto` | ⚠️ 接受，但工具调用全被拒 | 安全检查跑在 Anthropic 的服务器上（引擎原文 "The check runs on the server"），经网关不存在 → "Auto mode is unavailable…"；GUI 的"自动"由后端实现，**不用它** |
| `bypassPermissions` | ⚠️ 只有进程启动时带了 `--allow-dangerously-skip-permissions`（或 `--dangerously-skip-permissions`）才能切；否则报 `bypass_not_launched` | 完全不问，也就**没有任何护栏** ✅ |

设计结论：我们要的"自由"不用 bypass 实现，而是**后端自己应答每一条 `can_use_tool`**（自动允许 + 一份"不可逆破坏"硬拒绝名单，见 DESIGN §7）；bypass 只作为设置里默认关闭的高级选项（需要重启会话）。

## 9. 模型与档案

- `set_model{model}` ✅：下一次请求立即用新名字（引擎、网关、上游请求都跟着变）；`null` 恢复默认模型（显示名带 `[1m]` 后缀，发给 API 时会去掉）。
- `initialize.models[]` 是引擎自带的别名表：`default / opus / fable / sonnet / haiku`。**`fable` 解析成 `claude-fable-5-2`（Anthropic 的模型名，描述里还带价格）→ 我们的模型选择器不用引擎的列表，只用 `profiles.json`**；网关对不在档案表里的名字直接拒绝（fail closed），所以引擎即使选了别名也不会漏到别的服务商。
- 背景小模型（标题生成等）走 `ANTHROPIC_DEFAULT_HAIKU_MODEL`：启用档案后启动器要把 `MODEL / HAIKU / SONNET / OPUS` 都设成**档案 id**，否则这些后台调用会带着原始模型名撞上网关的 fail-closed。
- **换档案 = 重启进程 `--resume <session_id>` + 新档案的参数**（工具集、系统提示、窗口阈值都是启动参数，运行中改不了；`set_model` 只换模型名）。重启后历史照常，对话里插一条"已切换到 XX 档案"的分隔提示。

## 10. 会话：续接 / 分叉 / 预设 id / 无痕

| 标志 | 实测 |
|---|---|
| `--session-id <uuid>` | ✅ 会话文件就用这个 id（必须是合法 UUID） |
| `--resume <id>` | ✅ 沿用**同一个** session id、同一个文件继续追加；模型拿到完整历史；**stdout 不回放历史**（第一条用户消息前只有 `control_response`）→ GUI 读 JSONL 渲染历史 |
| `--resume <id> --fork-session` | ✅ 新 session id、新文件，原文件不动 |
| `--continue` | ✅ 续接当前工作目录下最近的会话 |
| `--no-session-persistence` | ✅ 不写转录文件（只有插件缓存小文件）；对这个 id 再 `--resume` 会得到 `error_during_execution`，stderr 写 `No conversation found with session ID: …`（进程不退出，但会话不可用） |

## 11. 转录文件（本地历史）

路径：`<配置目录>\projects\<工作目录把 : \ / 换成 - 的名字>\<session_id>.jsonl`，例如 `projects\E--cc-free-work\1262c92e-….jsonl`。每个会话约 **160 KB 起**（每个文件里都有 47 KB 的系统提示 + 工具定义快照）。

行类型 ✅：`user`、`assistant`（每个内容块一行，同一 `message.id`）、`attachment`（环境信息、`<system-reminder>` 的渲染）、`queue-operation`、`tools-used`、`last-prompt`、`cost-state`、`api-request` / `api-request-shape` / `api-request-blob`、`atis-latch`。

- 渲染历史只需要 `user`（含 `toolUseResult` 结构化结果）和 `assistant`；其余跳过。用户消息里 `message.content` 可能是 tool_result 数组（工具结果也记成 user 行）。
- 会话列表：用文件 mtime + 末尾的 `last-prompt{lastPrompt}`（≤200 字，自带省略号）做预览/标题；读文件尾部几 KB 即可，不必全读。
- `cost-state` 里的 `totalCostUSD` 同样是假的。
- **隐私**：转录是明文；里面的 `api-request-shape` 含完整系统提示（见 §12）。"一键清除"就是删这些文件。

## 12. 系统提示、工具集、上下文窗口（档案专属参数）

- 引擎默认系统提示约 **6.9 KB**，开头是 `You are a Claude agent, built on Anthropic's Claude Agent SDK.`，其中有一段写给 Claude 的"协助授权安全测试…拒绝破坏性技术…"式的措辞；它会原样发给你接入的任何模型。
- `--system-prompt <文本>` / `--system-prompt-file <路径>` ✅：**整段替换**，只剩那行身份头（实测总长 167 / 206 字符）；工具定义是单独发的，不受影响。
- `--append-system-prompt(-file)` ✅：追加在默认提示之后，默认提示（含上面那段）保留。
- ⚠️ **`--system-prompt-snapshot`（默认 `on`）会让 `--resume` 沿用第一次请求时记录的系统提示，忽略这次启动传入的新文本** ✅ 实测：A 档案建会话 → 用 B 的提示文件 `--resume`，上游看到的仍是 A；加 `--system-prompt-snapshot off` 才看到 B。→ **所有带档案专属系统提示的启动都必须带 `--system-prompt-snapshot off`**，否则换档案后提示不会变。
- 工具集 ✅：`--tools=`（无工具，聊天档案）；`--tools Read,Grep,Glob`（只读）；`--restricted` 去掉 Bash 等执行类工具、WebFetch，并把文件工具限制在工作目录内；`--disallowedTools` 未测。
- `--autocompact auto` 或 `≥100000` ✅（`50000` 会启动失败并给出明确报错）。引擎假设窗口是 1,000,000，真实模型窗口更小时必须按档案设置，否则不会及时压缩。
- 引擎还会在第一条用户消息里附带 `<system-reminder>`（环境信息、git 提交署名等）。默认的提交署名是 `Co-Authored-By: Claude Code …`，要去掉得改 `.cc-free\settings.json`，❓ 未实测，列入待办。

## 13. 对 G1 的设计结论

1. 会话 = 一个 `cc-free.bat` 子进程 + stdin 写入器 + stdout 读取线程；每个会话一个事件序号（SSE `id`）。
2. 权限：`can_use_tool` 挂起在后端，前端点按钮后回 allow / deny；`control_cancel_request` 撤卡片；"本会话允许编辑" = allow + `set_permission_mode acceptEdits`；不提供"总是允许"。
3. 停止 = `interrupt`；中断提示用户消息渲染成分隔线。
4. 换档案 = 关进程 + `--resume` 重启，必带 `--system-prompt-snapshot off`；聊天档案用 `--tools=`。
5. 历史 = 读 JSONL；列表用 mtime + `last-prompt`。
6. 费用不显示；上下文进度用档案声明的窗口，不用引擎的 `contextWindow`；档案的 `autocompact` 必须 `auto` 或 `≥100000`。
7. 只信自己发出的 `request_id` 的应答，忽略引擎回显。
8. 空字符串参数一律改成 `--flag=` 形式。

## 14. 回归（升级 Claude Code 前后各跑一次）

**2026-11-28 起这些不用手动跑了**：设置 → 引擎 → 升级（或 `upgrade-engine.bat --to latest`）会把新版本装在 `engines\<版本>` 旁边，再用 `gui\tools\engine_check.py` 自动跑下面全部免费探针 + `e2e_offline.py`，结果和现在的版本逐项对比，通过后由你决定切换（DESIGN 9p）。下面的命令仍可单独用来排查某一项；设 `CC_FREE_ENGINE=<版本>` 指定引擎版本，`CC_FREE_PROBE_RESULTS=<目录>` 指定结果目录。

**2.1.328 → 2.1.332（2026-11-28 实测）**：22 个参数都在，`--help` 没变，27 项全过，用时 13 分钟；结论"通过，有不同"，15 处不同全是字段增减，cc-free 一个都不读：
- `can_use_tool` 不再带 `server_policy_ask_only`（§5 本来就写了不依赖），各项询问照样来、决定照样生效。
- `initialize` / `system/init` 多了 `sandbox_enabled`，`system/init` 还多了 `served_by_anthropic`。
- 转录里 `api-request` 行多了 `echoWireToolInputs`、`thread`，`user` 行多了 `rowSource`、`sentAtMs`（`history.py` 只按已知字段读，多出来的忽略）。

**2.1.332 的出网实测（2026-11-29，DESIGN 9r）**：完整检查全程开着网关的出网守门（记录模式）+ 每 0.5 秒看一遍引擎进程的 TCP 连接。

- 第一次：引擎自己 0 次外连，0 次试图连 Anthropic 或遥测（守门 0 次拦截）。唯一经守门出去的是 3 次 `registry.npmmirror.com:443`，来自 `g5_probe` 让引擎执行的 `npm test`：npm 的更新提示按用户自己的 `.npmrc` 去镜像查 npm 新版本，不是引擎发的。网络一项据此改成：只有守门拦下的连接（引擎想连 Anthropic / 遥测）和引擎进程绕过守门的直连才算失败，命令经守门放行的连接只列出来；检查的环境里加 `npm_config_update_notifier=false`。
- 第二次：28 项全过，守门一条连接记录都没有，连接采样没看到引擎进程连任何非本机地址。
- 结论：在 `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1`、`DISABLE_TELEMETRY=1`、`DISABLE_AUTOUPDATER=1` 之下，2.1.332 在离线检查覆盖的这些用法里不主动联网，不需要再补开关（计划第 1 部分 ②）。引擎程序里写着的 `api.anthropic.com`、`claude.ai`、`mcp-proxy.anthropic.com`、datadog 采集地址、`storage.googleapis.com` 这次都没被碰到；以后哪个版本开始碰，守门会挡下，升级检查会判没通过。
- 覆盖不到的：检查用的是假模型，没让引擎用网页搜索、网页抓取这类联网工具（用到时它们的连接经守门放行，Anthropic 的地址照样挡）；用户的旧插件目录 `~\.cc-free\plugins\marketplaces\claude-plugins-official\.gcs-sha` 是 11-19 第一次启动时从 Google 云存储拉的，那之后没有再拉，现在也会被守门挡下。

```powershell
Set-Location E:\cc-free\gui\g0
python -I -X utf8 g0_probe.py            # 全部探针（约 4 分钟，免费、离线）
python -I -X utf8 g0_probe.py interrupt   # 只跑一项
python -I -X utf8 help_dump.py            # 保存 --help，和旧的 help.txt 对比标志有没有变
python -I -X utf8 catalog.py              # 事件种类清单
python -I -X utf8 g4_probe.py             # 文件检查点与回退（§15）
python -I -X utf8 g5_probe.py             # 权限建议、总是允许、--settings、排队消息（§16，Q1–Q4）
python -I -X utf8 g5_probe2.py            # 拒绝规则挡不住的递归搜索、批准计划时换模式（§16，Q5–Q6）
python -I -X utf8 g5_probe3.py            # 拒绝规则的边角：带空格的路径、endpoint.env*（§17，Q7）
python -I -X utf8 g5_probe4.py            # 任务清单工具、后台子代理、引擎自己开的一轮（§17，Q8）
python -I -X utf8 g6_probe.py             # 分支：续接点、明确检查点、分叉、文件回退（§18，Q0–Q12）
python -I -X utf8 g6_probe2.py            # 分支的边角：编辑第一条、不发消息的分叉、旧分支上的回退（§18，Q13–Q19）
python -I -X utf8 g6_probe3.py            # cc-free 给消息的 uuid 就是转录里的 uuid（§18，Q20–Q22）
```

探针一览：`init`、`interrupt`、`modes`、`model`、`resume`、`jsonl`、`nopersist`、`queue`、`controls`、`utf8`、`parallel`、`interactive`、`sysprompt`、`tools_off`、`flags`。结果写进 `results\<探针>.json`；任何一项的字段集合或判定值与本文不一致，就是接口变了。

探针之后再跑后端的两套回归（也是免费、离线），确认"后端 ⇄ 真引擎"这一层没坏：

```powershell
python -I -X utf8 E:\cc-free\gui\backend\tests\run_tests.py      # 385 项单元测试（假引擎），约 3 分钟
python -I -X utf8 E:\cc-free\gui\backend\tests\e2e_offline.py    # 15 项：真引擎 + 真启动器 + 真网关 + 假模型，约 3 分钟
```

`e2e_offline.py` 的 8f 在真引擎上走一遍 G6 的分支和文件恢复（§18，含 Q23 的两个坑）。8a（五个模式 × 七类动作）把 §8、§16、§17 里和权限有关的结论一次过一遍：引擎升级后这一项失败，先看断言信息里每一步的工具结果原文。

升级引擎后如果 `e2e_offline.py` 失败而 `run_tests.py` 通过，说明是引擎的真实输出变了（先看 `tests\fixtures\*.raw.jsonl` 与新的录制有什么不同，再改 `translate.py`）。

真实模型验收脚本 `acceptance_real.py`（2026-11-19 用真实 API 跑过一次，结果 PASS）：

```powershell
python -I -X utf8 E:\cc-free\gui\backend\tests\acceptance_real.py --selftest             # 免费：权限策略自测（60 条样本）
python -I -X utf8 E:\cc-free\gui\backend\tests\acceptance_real.py --dry-run              # 免费：假模型预演整条判定链路（约 10 秒）
python -I -X utf8 E:\cc-free\gui\backend\tests\acceptance_real.py --dry-run --dry-scenario slow --max-requests 0   # 免费：验证预算熔断
python -I -X utf8 E:\cc-free\gui\backend\tests\acceptance_real.py --i-approve-paid-run   # ⚠ 花真钱（约 5–15 次上游调用）；不带这个开关会拒绝运行
```

引擎升级后想确认"真实模型下整条链路还通"，只重跑最后一条（每次约 7 万输入 token，开跑前先确认）；前三条不花钱。

## 15. 文件检查点与回退（G4 探针，2026-11-20）

探针 `gui\g0\g4_probe.py`（真引擎 + 真网关 + 假模型，免费、离线），结果 `results\g4_checkpoint.json`。

- **开关** ✅：无头模式（`-p`）默认**不**做文件检查点，`rewind_files` 会答 "File rewinding is not enabled."（G0 见过）。引擎认环境变量 `CLAUDE_CODE_ENABLE_SDK_FILE_CHECKPOINTING=true`（官方 SDK 的 `enableFileCheckpointing` 就是设这个）。
- **cc-free 的接法**：`cc-free.ps1` 第一步会清掉所有继承的 `CLAUDE*` 变量，所以 GUI 传 `CC_FREE_FILE_CHECKPOINTS=1`，由 `cc-free.ps1` 换成上面的开关（只认值 `1`）。后端默认给每个引擎都设（`config.py` 的 `file_checkpoints`）；命令行里直接用 `cc-free.bat` 时不设，行为不变。
- **备份位置** ✅：`<配置目录>\file-history\<会话 id>\<路径哈希>@v<n>`（探针里是 `f80d7690e524e1c9@v1`，32 字节 = 改动前的原文）；真实 `~\.claude\file-history` 不受影响。转录里多两种行：`file-history-snapshot`、`file-history-delta`（探针一轮一次编辑，各 1 行）。G3 的删除会话本来就会删 `file-history\<id>`。
- **运行中回退** ✅：控制请求 `{"subtype":"rewind_files","user_message_id":"<用户消息 uuid>","dry_run":true}` → `{canRewind:true, filesChanged:[绝对路径…], insertions:1, deletions:1}`，文件不动；不带 `dry_run`（或 `false`）→ `{canRewind:true, skippedLinks:0}`，文件回到**这条消息之前**的样子（0.01 秒）。`user_message_id` 用引擎回显用户消息（`--replay-user-messages`）时带的 `uuid`。它只动文件，不动对话。
- **空闲对话回退** ✅：`cc-free.bat --resume <会话 id> --rewind-files <用户消息 uuid>`，**不能**带 `-p`、`--input-format` 等（否则报 `--rewind-files is a standalone operation and cannot be used with a prompt`）；恢复后打印 `Files rewound to state at message <uuid>`、退出码 0，约 2.6 秒。同样要设 `CC_FREE_FILE_CHECKPOINTS=1`。
- 只有经文件工具（Edit / Write 等）做的改动有备份；Bash 命令造成的改动（删文件、生成物）回不去。
- G6 用到的隐藏参数（`--help` 里没有）：`--resume-session-at <uuid>`、`--resume-drops-turn <uuid>`。G6 探针证实：`--resume-session-at` **只能截在引擎载入的那一条链上**，切不到旧分支；cc-free 切分支改用"明确检查点"，见 §18。

## 16. 权限规则、拒绝规则、排队消息（G5 探针，2026-11-20）

探针 `gui\g0\g5_probe.py`（Q1–Q4）、`g5_probe2.py`（Q5–Q6），真引擎 + 真网关 + 假模型，免费、离线；结果 `results\g5_permissions.json`（`"秘密"文件都是探针现造的一行假内容）。

**哪些会问、引擎建议什么**（默认模式，Q1）✅
- 不问：项目内 `cat` / `ls` / `cd sub && ls` / `sleep`、Read 项目内文件。要问：`python -m unittest`、`npm test`、`rm`、重定向、`git push`、`powershell -Command …`、项目外的 `cat` / Read / Write、WebFetch。复合命令按段判（`python -m unittest && echo done` 的 `decision_reason_type` 是 `subcommandResults`）。
- 建议（`permission_suggestions`）的样子：
  - Bash：`addRules` + 规则原文。普通命令给**通配**（`npm test *`、`git push *`、`echo hi *`），有的给**精确**（`python -m unittest`、`rm -f junk.txt`、`powershell -NoProfile -Command Get-ChildItem`、复合命令整条）。目标一律 `localSettings`（照抄会写项目文件，见 §6）。
  - 碰到路径的 Bash 另给 `addDirectories`（目标 `session`）和 `setMode acceptEdits`；读项目外文件给 `addRules Read(//e/<目录>/**)`（目标 `session`，盘符小写、前缀 `//`）。
  - Write：`setMode acceptEdits`；写项目外再加 `addDirectories`。WebFetch：`addRules WebFetch(domain:<主机>)`。
- 新字段：项目外读写的询问带 `server_policy_ask_only: true`（含义未查，不依赖）。

**"总是允许" = allow + `updatedPermissions`，目标 `session`**（Q2）✅
- `[{"type":"addRules","rules":[{"toolName":"Bash","ruleContent":"<原文>"}],"behavior":"allow","destination":"session"}]`：同样的命令马上不再问；精确规则不放行带别的参数的同名命令（`python -m unittest -v` 仍问）；通配 `npm test *` 放行 `npm test` 与 `npm test -- x`，但**复合命令逐段判**——`npm test; rm -f junk3.txt` 仍然问（引擎自己的匹配，不是我们的）。
- `addDirectories`（目标 `session`）：同目录其他文件不再问 ✅。
- 全程项目里没有出现 `.claude` 目录、配置目录没有出现 `settings*.json`：`session` 目标**不写任何文件** ✅。

**`--settings <文件>` 的 allow / deny**（Q3、Q5）✅
- `{"permissions":{"allow":["Bash(python -m unittest *)","Bash(python -m unittest)"],"deny":[…]}}`：allow 生效（带不带参数都不问）。
- deny 规则里 Windows 绝对路径的写法：**认** `E:/a/b.env`、`E:.env`、`//e/a/b.env`；**不认** `//E:/a/b.env`、`/E:/a/b.env`。大小写不敏感（`C.ENV` 挡住 `c.env`）；目录 `E:/a/keys/**` 挡住里面的文件；`**/x.env` 只管项目内。
- `Read(…)` 拒绝同时挡住：Read 工具、Grep / Glob 工具（结果里直接不出现）、Bash 里点名这个文件的 `cat`（项目内外都挡，含 `/e/…` 写法）、`cp 秘密文件 …`。`Edit(…)` 拒绝挡住 Write **新建**文件。全部是"直接拒绝、不问"。
- **挡不住**：Bash 里的**递归搜索** `grep -r …` / `rg …`——在项目内引擎当只读命令直接放行，会把被拒绝文件的内容打出来（Q5 实测泄漏）；项目外的 `grep -r` 会问，答允许同样泄漏。`cmd /c type x.env` 会问（不在只读名单）。
  → 结论：**项目文件夹（以及加进来的目录）里绝不能有密钥文件**；后端拒绝这样的工作目录、不提供这样的 addDirectories，项目外指向含密钥目录的命令由后端策略层拒绝。

**批准计划时换模式**（Q6）✅
- 回答 `ExitPlanMode` 只给 allow：引擎回到 `default`，同一轮里接着的 Write 仍然问。
- allow 带 `updatedPermissions:[{type:"setMode",mode:"acceptEdits",destination:"session"}]`：引擎直接进 `acceptEdits`，接着的 Write 不问 ✅（与 §6 里 Write 的情况不同）。
- 应答之前或之后发 `set_permission_mode acceptEdits` 效果相同 ✅。

**排队消息**（Q4）✅
- 忙的时候发的用户消息可带 `"uuid"`；引擎发 `{"type":"command_lifecycle","command_uuid":<uuid>,"state":"queued"}`，开始处理时 `state:"started"`（随后照常回显这条消息，`isReplay:true`，`uuid` 相同），结束 `completed`，被撤回 `cancelled`。**只有排队过的消息才有这些事件**；空闲时发的消息没有。
- 撤回：`{"subtype":"cancel_async_message","message_uuid":<uuid>}` → `{cancelled:true, message_uuid}`，模型从没看到这条 ✅。
- 立即发送：`{"subtype":"interrupt","send_now":true,"message_uuid":<uuid>}` → `{still_queued:[<uuid>], send_now:"stopped"}`；当前一轮立刻以 `error_during_execution` 结束，这条消息马上作为新一轮开始 ✅。
- 停止并取消排队：`{"subtype":"interrupt","cancel_queued":true}` → `{still_queued:[], cancelled:[<uuid>…]}`，被取消的消息不会到模型 ✅。
- `priority` 为 `next` / `later` / 不带：三者效果一样——排队消息都在**当前一轮结束后单独开一轮**，不会插进正在进行的工具循环（假模型记录的请求为证）✅。界面文案"当前这一轮结束后处理"与此一致。
- **启动中发的消息** ✅：引擎完成初始化之前收到的消息（哪怕是第一条）也会走 `command_lifecycle`（`queued` → `started`）。后端只把"发出时前面还有消息"的标成排队；界面只认自己标过的 uuid，其余 queue 事件忽略。

## 17. 拒绝规则的边角、任务清单、后台子代理、计划模式、临时目录（G5 探针与端到端，2026-11-20）

探针 `gui\g0\g5_probe3.py`（Q7）、`g5_probe4.py`（Q8a–c），真引擎 + 真网关 + 假模型，免费、离线；结果 `results\g5_permissions.json`（键 `q7`）、`results\g5_tasks.json`、`g5_q7.raw.jsonl`、`g5_q8b.raw.jsonl`、`g5_q8c.raw.jsonl`。计划模式和临时目录两条来自 `backend\tests\e2e_offline.py`（8a、8e、9）和直接读引擎本体。

**拒绝规则的边角**（Q7）✅
- `policy.deny_rules()` 原样写出的规则（正斜杠、`X` 与 `X/**`、外加 `endpoint.env*`）对**带空格的路径**（如 `…\Edge\User Data`）同样有效：Read 文件、读目录里的文件、Bash `cat "…带空格…"`、在目录里新建文件，全部直接拒绝、不问。
- `endpoint.env*` 挡住 `endpoint.env.bak`，也挡住新建 `endpoint.env.new`；旁边的普通文件照常询问（不误挡），文件本身没被动过。
- 拒绝的原文：Read / Write 是 `<tool_use_error>File is in a directory that is denied by your permission settings.</tool_use_error>`；Bash 是 `Permission to use Bash with command … has been denied.`（`cat` 点名被拒绝的文件时，引擎自己挡，不问）。引擎看不穿的命令（如 `python -c "print(open('…').read())"`）会来问，后端按 `secret` 在任何模式下自动拒绝（e2e 8a 第 7 步）。

**任务清单工具**（Q8a）✅
- 2.1.328 的 `TaskCreate / TaskUpdate / TaskList / TaskGet` 对它不认识的模型（较早的 Claude 型号之外的一切）默认关着：调用得到 `<tool_use_error>Error: No such tool available: TaskCreate</tool_use_error>`。引擎里的门槛：认识的模型、或环境变量 `CLAUDE_CODE_ENABLE_TODO_TOOLS`、或启动参数 `--tools` / `--allowedTools` 里点名其中任何一个（SDK 的 opt-in，`launchOptions.todoToolsOptIn`）。
- cc-free 的接法：工具开着的档案启动时带 `--allowedTools TaskCreate,TaskUpdate,TaskList,TaskGet`（`config.TASK_TOOLS`，可用 `task_tools` 关掉）。init 的工具表随之出现这四个；结果文字如 `Task #1 created successfully: …`、`Updated task #1 status`。它们不问权限。
- 它们是"延迟加载"的工具：发给模型的请求里只有名字（经 ToolSearch 取用），没有完整定义（`model_got_TaskCreate_schema: false`），几乎不占 token。

**后台子代理**（Q8b、Q8c，e2e 8e）✅
- 2.1.328 的 Agent 默认异步：tool_result 立刻回来，`toolUseResult {isAsync:true, status:"async_launched", agentId, description, outputFile, …}`，文字以 `Async agent launched successfully.` 开头。后端把它显示成"已在后台开始…"。
- 事件：`system/task_started {task_id, tool_use_id, is_backgrounded:true, task_type:"local_agent", description}`（在 tool_result 之前到）；子代理自己的事件（带 `parent_tool_use_id`）；`system/task_progress`、`system/task_updated`；做完时 `system/task_notification {task_id, tool_use_id, status:"completed"|…, summary:<结果全文>}`。
- 做完之后**引擎自己开一轮**把结果交给模型：`system/init` → `system/status` → 模型输出，**没有用户消息回显**。正在进行的一轮里收到的通知，等这一轮结束后单独开一轮（Q8c）。
- 判定（`translate.py`）：每一轮都以 `system/init` 开头；我们发的消息紧跟着有 `isReplay` 回显；init 之后先来的是模型输出 / 询问 / result（不带 parent）→ 这是引擎自己的一轮，先发 `auto_turn {after:[刚做完的后台任务描述]}`。后端把它算作一轮（状态在忙 / 空闲之间正确切换）；后台子代理里的工具调用不计入任何一轮的工具数。后台还有任务时，规则改动引起的重启要等，换档案直接拒绝（重启会把它们停掉）。引擎退出时后台任务一并算作结束。
- 转录：引擎这一轮的用户行带 `turnOrigin:"task_notification"`、`promptSource:"system"`，内容是 `<task-notification><task-id>…</task-id><tool-use-id>…</tool-use-id><status>…</status><summary>Agent "X" finished</summary><result>…</result><usage>…</usage></task-notification>`；异步启动的 tool_result 也在转录里。`history.py` 据此还原"后台开始 → 完成 → 模型接着回应"，没等到通知的（引擎中途退出）记成"停止"。

**计划模式与 `useAutoModeDuringPlan`**（e2e 8a，读引擎本体确认）✅
- 引擎的设置项 `useAutoModeDuringPlan`（说明原文 "Whether plan mode uses auto mode semantics when auto mode is available (default: true)"）缺省为开：进入计划模式时引擎把"自动模式"激活（`zHr()` → `lM(!0)`），之后的动作用自动模式的安全检查判定（`iBe()`：`mode==="plan" && Mu()`）。这个检查跑在 Anthropic 的服务器上，经网关不存在 → 非只读的 Bash 一律被拒：`Auto mode is unavailable: its safety check does not run for this session, so Bash was not run. Other actions that need the check will be denied too, and retrying won't help. …`；激活时还会丢掉一部分允许规则（`kne()`：`Ignoring dangerous permission … (bypasses classifier)`）。写文件仍然问。
- 设为 `false`（任一设置来源，`--settings` 即可；引擎里这一类叫 `plan_asks_a_person`）后：计划模式里只读命令照常跑，其余的来问人，与不用自动模式的 Claude Code 一致。cc-free 每次启动写的 `--settings` 都带它（`session._write_settings`）。
- 批准 `ExitPlanMode` 后按卡片上选的模式继续（§16 Q6）：选"自动"→ 引擎回到 `default`、后端代答；"接受编辑"→ `setMode acceptEdits`；"手动"→ `default`。e2e 8a′ 核对了三种选择下同一轮里接着的 Write。

**引擎的临时目录**（e2e 8e、9）✅
- 临时根 = 环境变量 `CLAUDE_CODE_TMPDIR`，没有就用系统临时目录（引擎里的 `Gf()`）。后台子代理的输出在 `<根>\claude\<哈希>\<会话 id>\tasks\<agentId>.output`；启动时还会在临时根下建 `fswatch-probe-*` 探测文件夹（测试里大约每次运行一个），用完本该删掉，在 Windows 上删不掉（文件还被监视器占着），越积越多。默认的 `%TEMP%\claude` 也是用户自己的 Claude 放临时文件的地方。
- cc-free 的接法：后端给每个引擎设 `CC_FREE_TMPDIR`（默认 `%TEMP%\cc-free`，启动前先建好；建不了就不设，引擎退回默认位置），`cc-free.ps1` 只在它指向一个**已存在的绝对路径**时设 `CLAUDE_CODE_TMPDIR`。命令行里直接用 `cc-free.bat` 时没有这个变量，行为不变。e2e 核对：后台子代理的输出落在测试自己的临时目录，这次运行的会话在 `%TEMP%\claude` 下没有任何文件夹。

**引擎崩溃时后端发什么**（e2e 8d）✅
- 引擎意外退出 → `notice {level:"warn", crash:true, text:"引擎意外退出（退出码 …），N 秒后自动重连（第 n 次，最多 2 次）。…"}` + `state starting`，按 1 秒、3 秒延迟用 `--resume` 重启，之后 `notice {level:"info", text:"已重新启动引擎，接着刚才的对话"}`；进行中的那一轮没完成时文案里会提示重发；排队中的消息发 `queue {state:"cancelled", lost:true}`，页面保留这条气泡、标成没送到，并给一个"放回输入框"按钮。
- 10 分钟内第 3 次 → `error {text, can_restart:true}` + `state closed`，服务器随后结束这条事件流；`POST /api/sessions/<id>/restart`（"重新连接"，重复点击返回 `already`）之后，页面从上次的序号重新订阅（`Last-Event-ID`）。

## 18. 分支：编辑、重试、切换版本、分叉、回退（G6 探针，2026-11-21）

探针 `gui\g0\g6_probe.py`（Q0–Q12）、`g6_probe2.py`（Q13–Q19）、`g6_probe3.py`（Q20–Q22），真引擎 + 真网关 + 假模型，免费、离线；结果 `results\g6_branches.json`、`results\g6_branches2.json`、`results\g6_branches3.json`。挑叶子和续接的逻辑另外直接读了引擎本体（转录处理器 `Van()` 的 `finish()`、续接入口 `TLe()` / `nwe()`、检查点写入 `iwn()`）。

**转录是一棵树** ✅
- 链上的行（`user` / `assistant` / `attachment` / `system`）都有 `uuid` 和 `parentUuid`，一个文件里可以有多条分支。引擎续接时只载入**一条链**：选一个叶子，沿 `parentUuid` 往上走到根。
- 一轮的样子：提问行 → 若干 attachment（只有整段对话的第一轮有 environment、model、deferred_tools_delta、agent_listing_delta、skill_listing、session_context、date、remote_session_change、prompt_snapshot）→ assistant（每个内容块一行）→ 工具结果的 user 行 → … → 最后一行。**下一轮提问行的 `parentUuid` = 上一轮写的最后一行**（第一轮之后是一行 `prompt_snapshot` attachment，之后的轮次就是最后一条 assistant）。第一条提问的 `parentUuid` 是 `null`。
- 不在链上的行：queue-operation（每次提问前两行）、file-history-snapshot、file-history-delta、atis-latch、api-request-shape / -blob、api-request、last-prompt、tools-used、cost-state、mode。
- 引擎回显的用户消息（`--replay-user-messages`）的 `uuid` = 转录里这一行的 `uuid`；assistant 事件的 `uuid` 也一样。带 uuid 的流事件：assistant、result、stream_event/*、system/init、system/status、user；control_request / control_response 不带。
- **发消息时自带的 `uuid` 就是转录里这一行的 `uuid`**（Q20–Q22）✅：空闲时发、续接后紧跟在 initialize 请求后面（还没等到应答）发都一样，内容是字符串还是块列表都一样，回显也是它；`rewind_files` 认这个 uuid。续接后紧跟着发的那条挂在检查点指定的叶子下面。→ 页面上每个气泡的 uuid（cc-free 发消息时生成）可以直接用来编辑、重试、回退。
- 只续接、不说话（Q0、Q19）：文件末尾只多一行 `mode` 和 / 或一行 `cost-state`（约 600 字节），没有链上的行，也没有 last-prompt。
- ⚠️ **链上会有"没写进文件的父行"**（真实转录，模型一次调用几个工具时）：每个工具结果挂在自己那条 tool_use 行下面，而下一行的 `parentUuid` 可能指向一条只在内存里合并过、从没写进文件的消息。cc-free 的阅读器（`history.py` 的 `Tree.up()`）遇到找不到的父行，就退回到文件里的前一行；一条路 = 这条链 + 链上各轮在文件里的全部行（按文件顺序），所以并行的工具调用和结果都能显示出来。

**引擎怎么挑叶子**（读 `finish()`）
- `last-prompt` 行就是检查点。引擎每轮结束自己写一行 `{type:"last-prompt", lastPrompt, leafUuid, sessionId}`。它自己的"明确指定"写法（`iwn()`）多一个 `explicit:true`；`leafUuid:null` + `explicit:true` 表示"清空到起点"；交互界面的回退还会写 `rewound:true`、`cutUuid`。
- 最后一个检查点是明确指定的、并且它后面**再没有链上的行** → 叶子 = 它的 `leafUuid`（`null` 时是空对话）。后面一旦写了新的链上行，这个"明确"就失效。
- 否则在多个叶子之间用启发规则；正常情况下就是**最后写入的那一行**所在的分支。中途崩溃等少见情况（最后写入的行不接在最后一个检查点后面）规则很绕，cc-free 不去模仿，改为在续接前补写一个明确检查点（见文末结论 4）。

**`--resume-session-at <uuid>`**（Q1–Q3、Q9）
- 只在**引擎已经载入的那条链**里找这个 uuid：找到就截到这一条，新提问接在它下面（Q1：模型看到 [第一问、环境、第一答、改过的第二问]，新提问的 `parentUuid` = 截断点，和原来的第二问一样）；文件只追加，旧分支原样留着。
- 不在当前链上的 uuid（旧分支上的行、根本不存在的 uuid）一律拒绝：stderr `No message found with message.uuid of: <uuid>`，stdout 一条 `result {subtype:"error_during_execution", is_error:true, num_turns:0}`，退出码 1，初始化没有应答，文件不动。→ **它切不到旧分支**。
- 截过之后普通 `--resume`（Q2）：接着最新写的那条分支走。
- 截在一条**提问行**上（旧一次运行）：新提问挂在它下面，引擎把这两条用户行合成一条消息发给模型。cc-free 不这么用。

**明确检查点 + 普通 `--resume` = 切到任何分支、任何位置** ✅（Q3b、Q12、Q19）
- 在没有引擎开着这个会话时，往转录末尾追加一行 `{"type":"last-prompt","lastPrompt":"<这条路上最后一问>","leafUuid":"<目标>","explicit":true,"sessionId":"<会话 id>"}`，再普通 `--resume`：模型看到的就是到目标为止的那条链（Q3b：整条旧分支，含第二轮的工具调用），新提问的 `parentUuid` = 目标。
- 目标可以在一轮中间（Q12：指向第一轮末尾那行 attachment，模型只看到第一轮，新提问就挂在那行下面）。
- 中间隔了一次"只续接、不说话"也照样有效（Q19：那次续接只写了 mode / cost-state）。
- **编辑第一条消息**（Q13、Q13b）：写 `{"type":"last-prompt","leafUuid":null,"explicit":true,"sessionId":…}` 再续接 → 引擎正常启动，模型只看到新的第一问（引擎会像新对话一样重新附上环境信息），新提问的 `parentUuid` 是 `null`；之后普通续接沿着这个新根走。只续接不说话之后也仍然是空的。

**`--resume-drops-turn <uuid>`**（Q4）
- 配 `--resume-session-at X`，声明"X 后面要丢掉的正好是这一轮"。核对通过时效果和只用 `--resume-session-at` 一样，被丢掉的那一轮仍在文件里；核对不过就拒绝：`Resume rejected by --resume-drops-turn: resuming at … would discard entries not attributable to turn …: range does not start with the declared turn prompt; first discarded entry 0 [type=user, uuid=…]`，退出码 1，文件不动。cc-free 用检查点，不需要它。

**分叉 `--fork-session`**（Q5、Q5b、Q16、Q17）
- `--resume <id> [--resume-session-at <uuid>] --fork-session [--session-id <新 id>]` + 一条消息：新会话、新文件，原文件大小和内容都不变；带 `--session-id` 时就用这个 id。不带 `--resume-session-at` 就是整条当前链（Q17）。
- 新文件把链复制过去，**uuid 不变**（Q5：32 行沿用、2 行新的），连 mode、atis-latch、tools-used、file-history-snapshot 也复制了 → 同一个 uuid 会出现在不同文件里，uuid 只在一个文件里唯一。
- ⚠️ **不发消息就不写文件**（Q16）：开着的时候、关掉之后都没有新文件，之后 `--resume <新 id>` 得到 `No conversation found with session ID: …`、退出码 1。→ 分叉出来的对话在第一条消息之前只活在那个引擎里；在那之前要重启引擎，就得再用同样的分叉参数启动。
- 交互界面给分叉起名 "<标题> (fork)"；print 模式不写标题。

**文件回退**（Q7、Q14，接 §15）
- 运行中 `rewind_files` 干跑 → `{canRewind:true, filesChanged:["…\\calc.py"], insertions:1, deletions:1}`；真做 → `{canRewind:true, skippedLinks:0}`。空闲 `--resume <id> --rewind-files <uuid>` → 退出码 0、`Files rewound to state at message <uuid>`。都只动文件、不动对话。
- ⚠️ **只认当前链上的提问**（Q14）：旧分支上的提问，运行中得到 `{canRewind:false, error:"No file checkpoint found for this message."}`，空闲时 `Error: --rewind-files requires a user message UUID, but … is not a user message in this session`（退出码 1，文件不动）。→ 要回退文件，必须在切分支**之前**做；而且"某个分支最后的文件状态"引擎没有存（检查点存的是每条提问**之前**的样子），所以切换版本时没法把文件恢复成另一个版本的样子。
- stderr 里 `[claude-code:unrecognized_model] …mock-a…`、`Claude Code doesn't recognize the model "mock-a"…` 是假模型名字带来的提示，不影响结果。

**换过分支之后的文件备份**（Q23，`e2e_offline.py` 的 8f 发现，2026-11-21；又直接读了引擎的回退代码）
- 一个文件第一次被改时，引擎先备份成 `<路径哈希>@v1`，这条记录写成一行 `file-history-delta`（`snapshotMessageId` = 这一轮的提问），挂在本轮某一行下面；之后每条提问开头的 `file-history-snapshot` 记下当时的版本（`@v2`、`@v3`…）。续接时引擎只把**载入的那条链**上的快照和 delta 拼起来，版本号接着这条链上见过的最大号往下编。
- ⚠️ **版本号会撞名**：切到另一条分支（比如在第一条提问之前重试）以后，那条链上还没有这个文件的记录，引擎又从 `@v1` 开始编，**直接覆盖**原分支的 `@v1`（实测：原来存的 `v0` 变成了 `v1`）。再切回原分支、"连文件一起恢复"，引擎就会恢复成错的内容——或者像实测那样什么都不改却报成功。
- ⚠️ **"比备份旧、大小一样 = 没改过"**：真正回退时（干跑不这样），文件的修改时间早于备份、并且大小和权限位都一样，引擎就认定两者相同、跳过这个文件（`m0n()`）。所以往 `file-history` 里放回备份时，必须连**原来的修改时间**一起放回，否则同样长度的改动（`v0` → `v1`）回退不了。
- → cc-free 的对策见结论 5。



**对 G6 的设计结论**
1. **切换版本 / 编辑 / 重试 / 回到这里**：会话必须空闲（没有进行中的一轮、没有待答的询问和排队消息、没有后台任务）→ 关掉它的引擎 → 往转录末尾写一行明确检查点 → 普通 `--resume` 重启 →（编辑 / 重试）发出新的提问。
   - 编辑 = 检查点指向原提问的 `parentUuid` + 发改过的文字（原提问里的图片等非文字内容照旧带上）。
   - 重试 = 检查点指向原提问的 `parentUuid` + 原样重发转录里这条提问的内容。
   - 回到这里 = 检查点指向这条提问的 `parentUuid`，原文放回输入框，不发。
   - 第一条提问的 `parentUuid` 是 `null`：检查点写 `leafUuid:null`。
   - 要连文件一起回退：先在**切分支之前**回退文件（运行中用 `rewind_files`，先干跑拿清单；空闲用 `--rewind-files`），再写检查点。
2. **分叉** = `--resume <id> --resume-session-at <这一轮在当前路径上的最后一行> --fork-session --session-id <新 id>`（分叉点是当前叶子时省掉 `--resume-session-at`）；第一条消息发出之前，重启也用这组参数，之后才是 `--resume <新 id>`。分叉来源记在 `~\.cc-free\gui\branches.json`。
3. **历史阅读器按树读**：当前叶子 = 最后一个检查点是明确指定、且后面没有链上行时的 `leafUuid`，否则 = 最后写入的那一行；只显示根到它的那条路。同一个"锚"（往上最近的一条 user / assistant 行，没有就是根）下的几条提问是一组版本：文字不同的是编辑版本（箭头在你的气泡上），文字相同的是重试版本（箭头在回答上）。切到某个版本 = 切到这个版本之下最后写入的那一行。
4. **续接前对齐**：文件里有分支、而最后一个检查点又不正好是我们算出的当前叶子时，续接前先补写一个明确检查点（只在没有引擎开着这个会话时），保证引擎载入的就是页面上显示的那条路。
5. **文件备份保险箱**（`ccgui\filevault.py`，对付 Q23）：每轮结束、每次换分支之前，把 `file-history\<id>` 里新出现或变了的备份复制到 `<配置目录>\gui\file-vault\<id>\`，记下是哪一轮（这条链上最后一条提问）写的、原来的修改时间。引擎每次要载入一条分支之前（续接、`--rewind-files`），把这条分支自己各轮写的版本连同原修改时间放回 `file-history`。引擎本身不改；别的分支独有的备份不动。删除对话时一起删。
6. **页面上的事件流**：换分支时后端发一个 `rebase` 事件，并把这之前的事件都丢掉；页面收到后取 `GET /api/sessions/<id>/view`（到新起点为止的转录 + 它对应的事件序号），清屏重画，再接着放这个序号之后的事件。续接、分叉的会话，页面第一次打开时也先取这个视图。

## 19. 思考强度、思考块、回答里的模型名（G7 探针，2026-11-23）

探针 `gui\g0\g7_probe.py`（Q24–Q28），真引擎 2.1.328 + 一个记录请求的假 Anthropic 服务器，免费、离线；结果 `results\g7_effort.json`。

**Q24 强度参数总会发出去** ✅
- 启动带 `--effort high`：每个主循环请求都带 `output_config: {effort: "high"}`，同时带 `thinking: {type: "adaptive"}`、`max_tokens: 32000`。
- 计划里说要用 `ANTHROPIC_CUSTOM_MODEL_OPTION` + `..._SUPPORTED_CAPABILITIES` 声明"这个模型支持强度"，**实测不需要**：不声明、只声明 effort、声明全部，三种情况请求里都一样带强度。stderr 会有一行 `[claude-code:unrecognized_model]`，无害。→ `cc-free.ps1` 不加这两个变量（加过又撤了）。
- `initialize` 的应答里有 `models[].supportsEffort` / `supportedEffortLevels`（low / medium / high / xhigh / max），cc-free 不依赖它：哪个模型接不接强度，由 `profiles.json` 的 `effort` 决定，网关负责翻译。

**Q25 运行中换档：`apply_flag_settings`** ✅
- 控制请求 `{subtype: "apply_flag_settings", settings: {effortLevel: "max"}}` → 应答 success，下一个请求就是 `effort: "max"`，引擎不重启。low、xhigh 同样有效。
- `effortLevel: null` 或不认识的值：应答也是 success，但强度不变（还是启动时的）。→ 后端只发五个合法值。

**Q26 引擎接受任何签名的思考块** ✅
- 上游流里出现 `thinking` 块（签名是随便写的 `cc-free-made-up`）：引擎照常显示（stream_event、assistant 消息里都有），写进转录，下一次请求原样发回（带同一个签名）。→ 网关把上游的 `reasoning_content` / `reasoning` 转成签名为 `cc-free-gateway` 的思考块；发回上游前去掉（OpenAI 格式没有这个东西）。

**Q27 回答里的模型名会保留** ✅
- 上游回答里 `model` 写的是别的名字（`glm-vision`）：stream-json 的 assistant 消息、转录里的 `message.model` 都保留它；但 `result.modelUsage` 仍记在引擎自己的模型名下。→ 网关把"由看图模型代答"的那一轮的 `model` 改成看图模型的档案 id，后端据此发 `via` 事件，页面标"由 X 看图"。

**Q28 `initialize` 应答的键**：见结果文件；与强度有关的只有上面说的 `models[]`。

**Q29 带图片的用户消息，后面还跟着一条 system 消息**（探针 `g0\g7_image_probe.py`，2026-11-23）
- 用户消息带 image 块时，引擎发给上游的 `messages` 是 `[user: text(提醒), image, text(问题), text…]`，后面再跟一条 **`role: "system"`**（环境说明、技能列表），也就是"对话中途的 system 消息"。
- 转录里这一行只有 `[image, text]`。
- → 判断"新图片"不能只看最后一条消息。网关改为：模型最后一次回答（assistant）之后的所有消息都算新的。

## 20. MCP 连接器：headersHelper、运行中增删、权限询问（G8 探针，2026-11-23）

探针 `gui\g0\g8_probe.py`（Q30–Q35）和 `g8_probe2.py`（Q36），真引擎 2.1.328 + 假模型 + 假 GitHub MCP 服务器（`testkit\fake_mcp.py`，记录每个请求的路径、方法和请求头），免费、离线；结果 `results\g8_mcp.json`、`results\g8_mcp2.json`。

**Q30 `headersHelper` 能用** ✅
- `--mcp-config <文件> --strict-mcp-config`，HTTP 服务器带 `headersHelper`：在没人"信任"过的工作目录里也会运行。
- 它在会话的工作目录里运行，环境里多 `CLAUDE_CODE_MCP_SERVER_NAME`、`CLAUDE_CODE_MCP_SERVER_URL`；把标准输出当成一个 JSON 对象，里面每一项都加到请求头上。
- 每个请求都带：`server/discover`、`initialize`、`notifications/initialized`、`tools/list`、`tools/call`。
- → cc-free 的 `gui\backend\token_header.py` 从 `keys\github.token` 读令牌，打印 `Authorization` 和 `X-MCP-Toolsets`。令牌不进配置、命令行、环境变量。

**Q31 工具名和"延后加载"**
- `system:init` 的 `mcp_servers: [{name, status: "connected", source: "dynamic"}]`；工具名是 `mcp__<服务器>__<工具>`。
- MCP 工具是延后加载的：发给模型的工具列表里只有 `ToolSearch`，模型要先搜。但直接按名字调用也能成功。

**Q32 权限询问**
- `can_use_tool` 里有 `tool_name`、`mcp_server: {name, source}`、`display_name`（"Search Issues"）、`input`、`permission_suggestions`（`addRules` + `toolName`，目标 localSettings）、`server_policy_ask_only: true`。
- 结果是 `[{type: "text", text}]`。拒绝之后，服务器根本没收到调用。
- → `policy.py`：连接器在只读模式，或工具名以 get_ / list_ / search_ 开头、以 _read / _list 等结尾，算只读（安全）；其余都算写操作，`Verdict.confirm = True`，任何模式下都问。

**Q33 控制请求**
- `mcp_status` → `{mcpServers: [{name, status, serverInfo, config, transport, scope, source, tools: [{name, annotations: {readOnly}}]}]}`。
- `mcp_set_servers {servers: {名字: 配置}}` → `{added, removed, errors}`；引擎不重启。`errors` 里有连不上的原因（例如 `ECONNREFUSED`）。
- 还有 `mcp_toggle {serverName, enabled}`、`mcp_reconnect {serverName}`、`set_mcp_permission_mode_override`。

**Q34 取令牌脚本失败**：退出码非 0 或打印的不是 JSON → 服务器状态停在 "pending"，没有错误文字。引擎照常启动。

**Q35 令牌泄漏扫描**：令牌不在引擎配置目录的任何文件里，也不在 stream-json 输出和 stderr 里。

**Q36 关掉连接器：只有 `mcp_set_servers` 自己加的服务器才删得掉** ⚠️（G8 浏览器核对时发现，`g8_probe2.py` 复现）
- 用 `--mcp-config` 在启动时给的服务器，`mcp_set_servers({})` 的应答是 `removed: []`。之后直接调用它的工具，**照样成功**。
- `mcp_set_servers` 自己加的服务器，再传 `{}` 就会被删掉：之后调用得到 `No such tool available`，不会询问。
- `mcp_toggle(enabled=false)` 也能关（状态 "disabled"，调用失败），但它会把状态写进引擎配置目录 `.claude.json` 里这个项目的 `disabledMcpServers`，下次启动还生效。不用它。
- 把服务器改到一个连不上的地址：状态 "failed"，`errors` 里有原因，调用失败。
- → cc-free 启动引擎时只带 `--strict-mcp-config`，**不带** `--mcp-config`。连接器在 `initialize` 之后马上用 `mcp_set_servers` 加上：写在 stdin 上，排在任何用户消息之前。之后开、关、改选项，都传这个对话的完整集合。

## 21. 引擎发给上游的系统提示；GLM 在 cc-free 里拒答（2026-11-24）

现象：GLM-5.3 Flash Uncensored 直接调 API 不拒答，在 cc-free 里拒答。原因不在监控，也不在服务商，而在引擎自己的系统提示。探针 `g0\sysprompt_probe.py`（真引擎 + 假上游，免费），结果在 `g0\results\sysprompt.json`。

- Q37：GUI 用的 SDK 方式启动时，系统提示约 6.9k 字。开头依次是 `x-anthropic-billing-header: cc_version=…; cc_entrypoint=sdk-cli;`（给 Anthropic 服务器的计费行）和 "You are a Claude agent, built on Anthropic's Claude Agent SDK."。接着是一段拒答规则 "IMPORTANT: Assist with authorized security testing … Refuse requests for destructive techniques …"，然后是 Harness、记忆、环境等段落。环境信息（工作目录、平台、可用工具、子代理）不在系统提示里，而在第二条用户消息里。
- Q38：`--system-prompt-file` 会替换整段默认提示，但引擎仍在最前面加上计费行和那句 Claude 身份（这些身份句在引擎里是硬编码的三选一）。替换后记忆、Harness 等段落也会一起丢掉。所以不用它，改在网关里处理。
- 网关 `tidy_system`：
  - 所有档案：去掉计费行。
  - `uncensored` 档案：把 Claude 身份句换成 "You are <档案名>, a model running in cc-free … You are not Claude"，删掉拒答段落，末尾附上 `prompts\uncensored.md`（在 profiles.json 旁边，可以随意改，改完自动重读，文件留空就不附）。
  - 因为看图被转给 GLM 的请求按 GLM 档案处理，也会照样改写。
  - 网关日志里，这类请求会带 `prompt=uncensored` 标记。
  - 测试：`testkit\test_gateway_prompt.py`（7 项）。

## 22. 本机 stdio MCP 服务器与截图（G9 探针，2026-11-24）

探针 `g0\g9_probe.py`（真引擎 + 假上游 + `testkit\fake_stdio_mcp.py`，免费），结果在 `g0\results\g9_probe.json`。

- Q39：运行中用 `mcp_set_servers` 给 `{"type":"stdio","command":…,"args":[…]}` 就能加上本机服务器，引擎马上启动它，工作目录是对话的工作目录。引擎先发一条 `server/discover`（我们回"方法不存在"即可），再发 `initialize`、`notifications/initialized`、`tools/list`。
- Q40：再用 `mcp_set_servers({})` 删掉，引擎关掉服务器的标准输入，进程随即结束；之后模型再调它的工具得到 "No such tool"。引擎退出时服务器也一起结束。所以红条和急停热键只在对话里打开电脑操控期间存在。
- Q41：工具结果里的图片，引擎不缩放（1600×900 原样发出），所以由服务器自己缩到 1280 宽以内。网关把它挪进紧跟的用户消息，并把这一次请求转给看图档案；下一轮没有新图就回到普通模型（和 G7 的看图路由一致）。
- Q42：服务器 `initialize` 回的 `instructions` 不进第一段系统提示，而是放在引擎附在末尾的上下文消息里，标题 "# MCP Server Instructions"。模型能看到，电脑操控的规则（先 request_access、不输入密码等）就写在这里。
- Q43：工具标了 `readOnlyHint` 引擎也照样发权限询问，是否允许完全由 cc-free 的 `policy.py` 决定。

## 23. 斜杠命令、@ 文件、上下文用量、压缩、重命名（G10 探针，2026-11-25）

探针 `g0\g10_probe.py`、`g0\g10_probe2.py`（真引擎 + 假上游，免费），结果在 `g0\results\g10_probe.json`、`g10_probe2.json`。

- Q44：`initialize.commands` 有 44 条，每条 `{name, description, argumentHint, builtin}`；`system/init.slash_commands` 是同样的名字（不带说明），`skills` 是其中 16 个技能。
- Q45：用户消息以 `/` 开头就按命令处理，结果在 `result.result` 里：
  - 不调用模型（`num_turns: 0`，上游 0 次请求）：`/context`（Markdown 表格）、`/cost`（费用是假的，不显示）、`/model`（只报当前名字）、`/rename <名字>`、`/compact`（会调一次模型做摘要）、`/clear`。
  - `/help` 回 "isn't available in this environment"。
  - 调用模型：`/init`、技能类（`/review` 实际跑了 code-review 技能，开了一个子代理）。转录里记 `<command-name>` / `<local-command-stdout>`。
  - 不存在的命令照常发给模型，引擎附一段提示说明"没有这个命令"。
  - `/clear` 发出 `conversation_reset{new_conversation_id}`，之后的 `system/init` 换成**新的 session id**、新的转录文件。GUI 不能把它直接交给引擎，要自己处理成"新对话"。
- Q46：`@文件`（相对路径、绝对路径、`@"带空格的路径"`）由引擎在发给模型之前自己读，附成一段 Read 结果；**没有权限询问，也没有 tool_use 事件**。`@目录/` 附一段 `ls` 结果。不存在的文件就原样留在文字里。
- Q50：`--settings` 的 `permissions.deny` 对 `@` 同样有效：被拒绝的文件用绝对路径、正斜杠、带引号、`../` 相对路径提到，内容都没有到模型，也没出现在引擎目录的任何文件里。不在拒绝列表里的、工作目录外面的文件会被直接读进去（是你自己写的 `@`，等于你同意）。
- Q47：`get_context_usage` 返回 `totalTokens / maxTokens / percentage / autoCompactThreshold / isAutoCompactEnabled / model`、`categories[{id,name,tokens,kind}]`（system_prompt、system_tools、system_tools_deferred、skills、messages…、autocompact_buffer、free_space）、`messageBreakdown`、`memoryFiles`、`mcpTools` 等。**经网关的模型引擎不认识，`maxTokens` 一律当 1,000,000（`autocompactSource: "unknown-model"`），自动压缩阈值 967,000**，所以分母和阈值要按档案的 `context_window` 自己定。
- Q48：`/compact`：`system/status{status:"compacting"}` → 一次不带工具的摘要请求（"CRITICAL: Respond with TEXT ONLY…"）→ `system/status{status:null, compact_result:"success"}` → `system/compact_boundary{compact_metadata{trigger:"manual", pre_tokens, post_tokens, duration_ms, preserved_segment}}` → 合成的用户消息"This session is being continued…"（含摘要）→ `<local-command-stdout>Compacted </local-command-stdout>`。下一轮发给模型的就是摘要 + 最近读过的文件。
- Q49：`/rename X` 发出 `system/session_title_changed{title}`，转录里追加 `{"type":"custom-title","customTitle":"X","sessionId":…}`（`history.py` 已经认这一行）。
- Q47b（`g0\g10_probe4.py`）：`--autocompact <n>` 就是引擎假设的上下文窗口：给 128000，`maxTokens` 变成 128,000，`autocompactSource: "settings"`，自动压缩阈值 = n − 33,000（95,000）；给 `auto` 跟不给一样（1,000,000）。所以档案填了 `context_window` 就按它带上 `--autocompact`（最低 100,000）。
- Q51（`g0\g10_probe5.py`，2026-11-27）：本地命令（`/context`、`/rename X`、`/cost`）的输出**还会作为一条 `assistant` 消息发出**，`message.model` 是 `"<synthetic>"`，前面没有回显、没有 `requesting` 状态；之后的 `result.result` 是同一段文字。G10 前端最早把它当成了普通回答，还误标成"自动开始的一轮"。现在 `translate.py`：这一轮还没看到回显（`turn_open == "init"`）时来的 `<synthetic>` assistant → 一条 `command_output`，这一轮算我们发起的；`result` 不再重复。不存在的命令（`/nosuchcommand`）照常发给模型、有回显。
- Q52（`e2e_offline.py` 8j + `g0\g10_probe6.py`，2026-11-27）：**项目里的 `endpoint.env` 用 `@endpoint.env` 提到时会被引擎读进去、发给模型**：`@` 不经过 cc-free 的权限回调，原来的 deny 规则只写了 cc-free 自己那几个密钥文件的绝对路径。按文件名的规则 `Read(**/endpoint.env)`、`Read(**/.env.*)`、`Read(**/*.pem)` 等对 `@` 有效（相对路径、`./`、带引号的绝对路径三种写法都挡住；对照的 `notes.txt` 照常发出）。`policy.deny_rules` 现在带上 `KEY_FILE_NAMES` 这一组（和 `@` 列表、拖进来的附件用的同一类名字）。

- Q53（`g0\g10_probe7.py`–`g10_probe9.py`，2026-11-27，免费）：**改自动压缩窗口**。引擎有本地命令 `/autocompact [auto|<tokens>]`（≥100k，可写 200 表示 20 万）：对正在运行的引擎立刻生效（`get_context_usage` 的窗口和阈值都变，下一轮超过新阈值就自动压缩——15 万时实测触发了 compacting），不发模型请求，另一个同时运行的引擎不受影响；**但它把值写进引擎配置目录的 `settings.json`（`modelSettings.<model>.autoCompactWindow`）**，之后不带 `--autocompact` 启动的引擎都会用它（带 `--autocompact auto` 或 N 的不受影响）。`apply_flag_settings {modelSettings:{…:{autoCompactWindow:N}}}` 返回成功但**不生效**（显示和实际压缩都不变）。所以 cc-free 改阈值 = 带新 `--autocompact` 重启并 `--resume`，并且每次启动都显式带 `--autocompact`。`get_context_usage` 的列表项：`memoryFiles[{path,type,tokens}]`、`mcpTools[{name,serverName,tokens,isLoaded}]`、`agents[{agentType,source,tokens}]`、`skills{totalSkills,includedSkills,tokens,skillFrontmatter[…]}`、`deferredBuiltinTools[{name,tokens,isLoaded}]`。

## 24. 记忆（2026-11-29）

- `system/init` 带 `memory_paths: {"auto": "<配置目录>\projects\<项目>\memory\"}`；项目名按 git 根目录算（`E:\cc-free` 下任何子目录 → `E--cc-free`）。记忆文件是带 front matter（`name`、`description`、`metadata.type`）的 `.md`，`MEMORY.md` 是索引，每个新对话都会读。
- deepseek 在引擎里：明说"记住"会写记忆（先 Glob / ls 看目录，再 Write 文件和 `MEMORY.md`）；随口提到的事不记；回忆时会再读一遍记忆文件（多几次请求）。
- 引擎的自动整理（`autoDreamEnabled`）要服务端开关 `tengu_onyx_plover`，`CLAUDE_CODE_POST_TURN_MEMORY` 是托管环境内部功能：cc-free 都不用，自己做（DESIGN 9q）。
- 网关管理接口 `POST /_cc/complete`：`{profile, system, user, max_tokens?, json?, purpose?}` → `{ok, text, usage:{in,out}}` 或 `{ok:false, status, error}`（未知档案 404、没 key 401、空或太长 400）。HTTP 状态总是 200，错误看 `ok`。

## 25. 延迟加载的工具、hook 回调、进程内工具、追加系统提示（h0 探针，2026-11-29）

探针 `gui\g0\h0_probe.py`，真引擎 2.1.332 + 真网关（`--dump <文件>` 记下引擎发出的原始请求）+ 假模型，免费、离线；结果 `results\h0_probe.json`（`checks` 一栏 11 项全过）、`h0_*.dump.jsonl`、`h0_*.raw.jsonl`。已加进 `enginecheck.PROBES`（局部级），以后每次升级都查。

**延迟加载的工具**
- 默认（不设 `ENABLE_TOOL_SEARCH`，或设 `true`）：首个请求的 `tools` 里只有 14 个常用工具带完整定义（Agent、AskUserQuestion、Bash、Edit、Glob、Grep、ListAgents、Read、ReportFindings、ScheduleWakeup、Skill、ToolSearch、Workflow、Write），外加一个 `DeferredToolPlaceholder`（`defer_loading: true`，说明是"never call this tool"）。其余（Cron*、EnterPlanMode/ExitPlanMode、Worktree、Monitor、NotebookEdit、SendMessage、Task*、WebFetch、WebSearch、所有 MCP 工具）只在一条 role "system" 消息里列名字。工具定义约 4.1 万字符。
- 模型调用 `ToolSearch {"query":"select:TaskCreate,mcp__fake__echo"}` → 结果是 `[{"type":"tool_reference","tool_name":"TaskCreate"}, …]`；**之后的每个请求里，这些工具出现在 `tools` 里，带完整定义和 `defer_loading: true`**。网关不认 `defer_loading`，原样当普通工具转发，所以模型拿到了完整参数（之前"模型永远拿不到定义"的判断不对，PROTOCOL 17 的 `model_got_TaskCreate_schema: false` 只是 ToolSearch 之前的状态）。
- 经网关的两处毛病：`tool_reference` 结果被转成原样 JSON 文字给模型；`DeferredToolPlaceholder` 也被当成普通工具发给了模型。
- 不经 ToolSearch 直接按名字调用延迟工具也能成功（TaskCreate、MCP 工具都成功），只是模型没见过参数说明。
- `ENABLE_TOOL_SEARCH=false`：没有 ToolSearch，33 个工具全部带完整定义（约 8.6 万字符，每个请求多约 1.1 万 token），调用 ToolSearch 得到 `No such tool available`。
- 引擎请求里还带着 `thinking: {type: "adaptive", display: "updates"}`、`output_config: {effort: "high"}`、`context_management: {edits: [{type: "clear_thinking_20251015", keep: "all"}]}`；网关目前只按档案的 `effort` 档位转 `reasoning_effort`，其余不转。

**hook 回调**（`initialize.hooks: {事件: [{matcher?, hookCallbackIds: [...]}]}`）
- 引擎对每次命中发 `control_request {subtype: "hook_callback", callback_id, input, tool_use_id}`，后端回 `control_response success`，`response` 就是 Claude Code hook 的 JSON 输出。
- 各事件的 `input` 字段：
  - UserPromptSubmit：`prompt, prompt_id, session_id, cwd, permission_mode, transcript_path`；
  - PreToolUse：另有 `tool_name, tool_input, tool_use_id, effort`；PostToolUse 再加 `tool_response, duration_ms`；
  - Stop：`last_assistant_message, stop_hook_active, background_tasks, session_crons, effort`；
  - PreCompact：`trigger`（manual / auto）、`custom_instructions`；
  - SessionStart：`source`（这次见到的是 `compact`）、`model`。stream-json 模式下启动时**没有** SessionStart 回调（回调是 initialize 才注册的，晚于启动）。
- `hookSpecificOutput.additionalContext`：
  - UserPromptSubmit 的写进这一轮的用户消息末尾（`UserPromptSubmit hook additional context: …`），之后的请求里它变成一条 role "system" 消息，一直留在对话里；
  - PreToolUse / PostToolUse 的跟在工具结果后面（`PreToolUse:Bash hook additional context: …`）；
  - SessionStart(compact) 的出现在压缩后下一轮的请求里。
- Stop 回 `{"decision": "block", "reason": …}` → 引擎不结束，把理由作为用户消息交给模型（文字是 `Stop:Callback hook blocking error from command: "callback": <理由>`），模型再答一次；第二次 Stop 的 `stop_hook_active: true`，回 `{}` 就正常结束。
- `/compact` 依次触发 PreCompact → `compact_boundary` → SessionStart(compact)。

**追加系统提示**：`initialize.appendSystemPrompt` 的文字出现在每个请求的系统提示里，压缩后也在。适合放每轮都要看的固定内容（种子经验包），能吃到提示缓存。

**进程内工具**（`initialize.sdkMcpServers: ["cchelp"]` + `--mcp-config {"mcpServers": {"cchelp": {"type": "sdk", "name": "cchelp"}}}`）
- 引擎把 MCP 的 JSON-RPC 消息包在 `control_request {subtype: "mcp_message", server_name, message}` 里发给后端：`initialize` → `notifications/initialized` → `tools/list` → `tools/call`。后端回 `control_response success`，`response: {mcp_response: <JSON-RPC 回复>}`（通知回 `{"jsonrpc":"2.0","result":{}}`）。
- `mcp_status` 里显示 `connected`；它的工具同样是延迟加载的；调用前照常来 `can_use_tool` 问一次（后端可以对自己的工具直接放行）；工具结果就是后端给的文字。

**4SAPI 上的 deepseek-v4.1-flash 实测（h0_real，付费，2026-11-29）**：经私有网关的 `/_cc/probe`（`gateway.py --probe`，网关自己读 key），9 次小请求，合计输入 1255 / 输出 294 token；结果 `results\h0_real.json`。
- **默认开思考**：不带任何参数，回答里就有 `reasoning_content`，`reasoning_tokens` 32。所以默认档案 `normal` 一直在思考，网关把它转成思考块显示。
- `reasoning_effort` 生效：low 22、high 38 个思考 token（不带时约等于 high）。
- `thinking: {type: "disabled"}` 生效：没有 `reasoning_content`，思考 token 0，输入也少了 26 token（开思考时服务商在前面加了说明）。
- 带工具的下一步**不回传思考不报 400**（4SAPI 不强制，和 DeepSeek 官方文档说的不同）。回传 `reasoning_content` 时：模型这一步没有再思考（0 个思考 token，不回传时 6 个），而且**命中了提示缓存**（256 个缓存 token；不回传时 0 个，因为前缀和上一次不一样了）。样本很小，但方向一致：回传更省、更连贯。
- **4SAPI 也接受 Anthropic 格式的 `/messages`**（`Authorization: Bearer` 和 `x-api-key` 都行），但它是在自己那边转成 OpenAI 格式（`billing_usage.source: "oai_chat"`）：回答里只有文字块，**思考被丢掉了**（虽然计了 32–45 个思考 token），也没有签名。所以对 4SAPI 走"原生协议"没有好处；原生协议只对 DeepSeek 官方的 Anthropic 接口有意义。

## 26. 技能、插件、--disallowedTools（h5 探针，2026-11-29）

探针 `gui\g0\h5_probe.py`，真引擎 2.1.332 + 真网关 + 假模型，免费、离线、不下载任何东西；结果 `results\h5_probe.json`（A–F 各一栏，单跑几项时保留其它项上次的结果）。已加进 `enginecheck.PROBES`（局部级）。

- **A 用户技能**：`<配置目录>\skills\<名字>\SKILL.md` 会出现在 init 的 `skills` 里，Skill 工具能加载（结果是 `Launching skill: probe-skill`），正文送到了模型。引擎还自带一批技能（deep-research、dataviz、update-config、verify、debug、code-review、simplify、batch、doctor、loop、claude-api、run…）和三个内置插件（cc-plugin-agents-md、cc-plugin-privacy、cc-plugin-plugin-authoring）。
- **B `--plugin-dir <文件夹>`**（开着 `--strict-mcp-config`，cc-free 一直这样）：
  - init 的 `plugins` 里有它（来源 `probeplug@inline`）；技能名 `probeplug:plug-skill`，命令 `/probeplug:plugcmd`，都能用。
  - 插件的 command hook（UserPromptSubmit `type: command`）**直接运行了，没有任何询问**。
  - 插件的 `.mcp.json` 服务器**不启动**（`mcp_servers: []`）。
- **C `--disallowedTools WebSearch`**：WebSearch 从 init 的工具和发给模型的请求里都消失。
- **D B 去掉 `--strict-mcp-config`**：插件的服务器启动了，名字 `plugin:probeplug:fake`（来源 `plugin`），工具 `mcp__plugin_probeplug_fake__echo` 能用。cc-free 不走这条路（会把项目里的 .mcp.json 也放进来）。
- **E cc-free 的做法**：严格 MCP + `--mcp-config` 里的进程内服务器 `ccfree`（sdk）+ `--plugin-dir`（hooks 文件改名成 `hooks.json.cc-free-off`）+ `mcp_set_servers` 加插件的服务器。
  - 改了名的 hooks 文件引擎不认，hook 没有运行；插件技能照常能用。
  - **`mcp_set_servers` 把 `--mcp-config` 里的 sdk 服务器也删了**（回答 `removed: ["ccfree"]`），之后调用 `mcp__ccfree__web_search` 得到 `No such tool available`。这和 Q36（`--mcp-config` 的 http 服务器删不掉）不一样。阶段 3 起，开着连接器的对话也会这样丢掉历史工具。
- **F E 再把 `{"ccfree": {"type": "sdk", "name": "ccfree"}}` 也放进 `mcp_set_servers` 的集合**：`removed: []`，`mcp_status` 里两个服务器都 `connected`，两个工具都能用。所以 `Session._mcp_set` 只要发集合，就带上 `ccfree`。假引擎 `mockclaude.py` 也改成和真引擎一样：集合里没有的都删掉。

- **G 项目文件夹在 cc-free 仓库里面、自己没有 .git**（`h5_probe.py G`）：
  - 默认：发给模型的请求里有 cc-free 仓库的 git 快照（"git status at the start of the conversation"、`Current branch:`、最近提交），还有引擎自带的提交和 PR 说明。2.1.332 里由 `includeGitInstructions` 设置（或环境变量 `CLAUDE_CODE_DISABLE_GIT_INSTRUCTIONS`）控制；`GIT_CEILING_DIRECTORIES` 管不到它。
  - `--settings` 里写 `{"includeGitInstructions": false}`：快照和提交说明都没了，环境里的 `Is a git repository: true` 还在。
  - cc-free 的做法（DESIGN 9w）：项目在 cc-free 文件夹里、往上到 cc-free 根目录都没有自己的 `.git` 时，`Session._write_settings` 写这个设置，并在 `appendSystemPrompt` 里加一句：项目就是工作目录，上面的文件夹是程序本身，不是任务的一部分。项目有自己的仓库时一切照旧。`cc-free.ps1` 清掉所有 CLAUDE* 环境变量，所以走设置文件，不走环境变量。
