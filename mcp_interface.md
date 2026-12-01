# TeXLite MCP 接口

本机守护进程（`texlite open`）通过 MCP 把 Claude Code 会话接入编辑器。实现代码在 `texlite/client/mcp.py`，约 350 行，只用标准库。

## 1. 端点与传输

| 项 | 实现 |
|---|---|
| 地址 | `http://127.0.0.1:<port>/mcp`，默认端口 8765，与编辑器共用同一个进程和端口 |
| 传输 | MCP Streamable HTTP 的最小子集：`POST` 发送 JSON-RPC 2.0 消息（单条或批量），服务端直接返回 `application/json` |
| 其他方法 | `GET` 返回 405（不提供服务端推流）；`DELETE` 结束会话 |
| 协议版本 | 支持 `2025-06-18`、`2025-03-26`、`2024-11-05`；客户端请求的版本受支持就原样返回，否则返回最新版 |
| 会话 | `initialize` 时下发 `Mcp-Session-Id`；请求没带会话号时，记到最近活跃的会话上 |
| 鉴权 | `Authorization: Bearer <local_token>`，token 存在 `~/.texlite/config.json` |
| 防护 | 只监听 127.0.0.1；校验 `Host`；带外部 `Origin` 的请求一律拒绝（返回 403），防止浏览器跨站请求 |

**支持的 JSON-RPC 方法**

| 方法 | 行为 |
|---|---|
| `initialize` | 返回 `capabilities: {tools}`、`serverInfo` 和 `instructions` |
| `notifications/*` | 返回 202 |
| `ping` | 返回空对象 |
| `tools/list` | 返回 11 个工具 |
| `tools/call` | 执行工具 |
| `resources/list`、`prompts/list` | 返回空列表 |
| 其他 | 返回错误码 -32601 |

## 2. 关联方式

1. 编辑器切换到 **AI 协作** 模式后，守护进程在工作目录写入 `.mcp.json`：
   ```json
   {"mcpServers":{"texlite":{"type":"http","url":"http://127.0.0.1:8765/mcp",
     "headers":{"Authorization":"Bearer <token>"}}}}
   ```
   在该目录运行 `claude`，同意启用后即可关联。
2. 如果 Claude 是在其他目录启动的，执行 `texlite mcp-config`，按打印出的 `claude mcp add --transport http texlite …` 命令添加。

**模式门控**：在传统模式下，`initialize` 和 `tools/list` 照常工作，所以切换模式不需要重连；但 `tools/call` 会返回 `isError`，提示切到 AI 模式，同时编辑器弹出提醒。

## 3. 工具（11 个）

**分工原则**：编辑文件由 Claude Code 用自带的 Read/Edit 工具直接完成，MCP 不重复提供编辑工具。MCP 只提供 Claude 自己做不到的事：远端编译、编译结果、浏览器里的编辑器状态、PDF 视觉检查，以及在界面上提示用户。

| 工具 | 参数 | 返回 | 实现 |
|---|---|---|---|
| `workspace_info` | — | 根目录、主文件、引擎、模式、文件列表、上次编译摘要 | 读守护进程状态 |
| `compile` | `main?`、`engine?` | 状态、耗时、页数、错误/警告计数、前 10 条错误 | 调用 `Daemon.compile()`：增量同步、远端 latexmk、下载 PDF；通过 SSE 推送 `compile_*` 事件 |
| `get_diagnostics` | `include_warnings`、`include_badboxes`、`max` | 结构化诊断，每条附 ±3 行源码 | 取上次编译结果，再从本地文件读取上下文 |
| `get_log` | `tail` 或 `grep` | 日志片段（grep 时带 2 行上下文） | 远端 `GET /projects/{pid}/log` |
| `get_editor_context` | — | 当前文件、光标、选区文本和行范围、打开的标签页、未保存文件、待处理批注 | 浏览器以 300 ms 防抖上报到 `/api/editor/context`，存在 `SessionState` 中 |
| `resolve_annotation` | `id`、`reply?` | 确认信息 | 把批注标为完成，通过 SSE 推送到界面 |
| `render_pdf_page` | `page`，或 `file`+`line`；`dpi` | **PNG 图片**（`type: image`）和页码 | 远端用 `pdftoppm` 渲染并缓存；给 file+line 时先用 SyncTeX 查出页码 |
| `read_pdf_text` | `first`、`last` | 页面文本，最多 30 页 | 远端 `pdftotext -layout` |
| `synctex_forward` | `file`、`line` | `{page, x, y, w, h}`（PDF 点，左上角为原点） | 远端 `synctex view` |
| `reveal` | `file`、`line`、`pdf` | 确认信息 | 推送 SSE `reveal`，浏览器跳到对应行并高亮，也跳到 PDF 对应位置 |
| `notify_user` | `message`、`mood` | 确认信息 | 推送 SSE `notify`，内容显示在看板娘气泡里 |

**出错时**：工具抛出的异常（远端错误、参数错误、文件不存在等）都转成结果里的 `isError: true` 加一段文字，不会变成 JSON-RPC 错误，这样 Claude 能读到原因并自行纠正。

## 4. 与界面的联动

| 方向 | 机制 |
|---|---|
| Claude → 用户 | 每次工具调用都记入活动流水（SSE `mcp_activity`），AI 面板显示会话和调用记录；`reveal`、`notify_user` 直接驱动界面 |
| Claude 改文件 → 界面 | 由文件监视发现：在 AI 模式下，如果最近 30 秒内有 MCP 活动，外部修改就标记为 `claude`。编辑器高亮改动的行，同时保存修改前后的快照，可以一键恢复 |
| 用户 → Claude | 拉取模型：选中文字后点「留言给 Claude」生成批注，Claude 通过 `get_editor_context` 读取，处理完调用 `resolve_annotation` 关闭 |

**`initialize` 返回的 instructions 要点**：
- 直接修改工作目录里的文件；
- 改完调用 `compile`，再调用 `get_diagnostics`；
- 用户说"这里""选中的"时，先调用 `get_editor_context`；
- 版面问题用 `render_pdf_page` 查看。

## 5. 验证

`tests/mcp_probe.py --port 8765` 是模拟的 MCP 客户端，共 29 项检查，覆盖：
- 握手、会话号、通知返回 202、未知方法；
- 11 个工具全部调用，并通过 SSE 确认副作用；
- 渲染结果是合法的 PNG；
- 外部修改被标记为 `claude` 并生成快照；
- 鉴权：无 token 返回 401，外部 Origin 返回 403，传统模式下被拦截。

`tests/e2e_local.sh` 会自动跑这个探针。
