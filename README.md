# TeXLite ✿

TeXLite 是一个轻量的远程 LaTeX 编译服务：在服务器上编译，在本机浏览器里编辑，并通过 MCP 接入 Claude Code。

- **服务端**（远端 Linux）：`texlite-server` 用 latexmk 在沙箱中编译，返回 PDF、结构化诊断、SyncTeX 结果和页面渲染图。只监听 127.0.0.1，通过 SSH 隧道访问。
- **客户端**（本机）：`texlite open <dir>` 把本地目录作为工作区（本地文件是唯一的数据源），并在 `127.0.0.1:8765` 提供浅粉樱花主题的编辑器：
  - CodeMirror 编辑器、PDF.js 预览、NG 记录、SyncTeX 双向跳转、看板娘
- **AI 模式**：同一端口的 `/mcp` 是 MCP（Streamable HTTP）端点。Claude Code 用自带的工具修改本地文件，再通过 11 个 MCP 工具完成编译、查看诊断、读取编辑器选区和批注、渲染 PDF 页面、跳转定位和发送通知。

全部只用 Python 标准库（≥3.8），没有任何依赖；前端不需要构建，CodeMirror 5 和 PDF.js 随包附带。

## 快速开始

服务端安装见 [deploy/INSTALL.md](deploy/INSTALL.md)。本机：

```bash
texlite remote add myhost --ssh user@server --token <token>
texlite open ~/papers/my-paper
```

## 开发

```bash
python3 -m unittest discover -s tests -v       # 单元测试、集成测试（伪 TeX）、沙箱测试（装有真实 TeX 时运行）
FAKE_TEX=1 tests/e2e_local.sh                  # 端到端测试：服务端、守护进程和 MCP 模拟客户端
tests/e2e_local.sh                             # 同上，使用真实 TeX（需要 latexmk）
python3 tests/mcp_probe.py --port 8765         # 对正在运行的 `texlite open` 做 MCP 自检
scripts/build_dist.sh                          # 生成 dist/texlite-server-<ver>.tar.gz 和 wheel
```

| 目录 | 内容 |
|---|---|
| `texlite/server/` | HTTP API、CAS 存储与镜像、latexmk 沙箱、日志解析、synctex、poppler |
| `texlite/client/` | CLI、SSH 隧道、工作区与快照、轮询监视、守护进程（REST+SSE）、MCP |
| `texlite/client/web/` | 前端（樱花主题和看板娘） |
| `docs/API.md` | 浏览器与守护进程之间的接口约定 |
| `deploy/` | install.sh、systemd 单元、INSTALL.md、安装自检 |

## 安全模型

**服务端**
- 只监听 127.0.0.1，需要 Bearer token。
- 编译时启用 `-no-shell-escape`、`openin_any=p` 和 `openout_any=p`，并以 `-norc` 运行 latexmk，忽略项目中的 latexmkrc（它是 Perl 代码）。
- **读文件审计**：TeX Live 的 `openin_any` 拦不住 `\input{/绝对路径}`、`\includegraphics`、`\pdffiledump` 和 Lua 的 `io.open`。因此服务端会汇总每一轮 TeX 运行的 recorder 记录（`.fls`），以及声明的 bib 数据源和 `\openout` 目标。只要有一项落在项目目录、TeX 目录树和系统字体目录之外，就删除本次生成的全部产物，只返回"Sandbox"错误，读到的内容不会回到客户端。共享字体目录等可以用 `--allow-read DIR` 加入白名单。
- 每次编译有超时（超时后杀掉整个进程组），并设置 rlimit。
- 以 systemd 的 `texlite` 用户运行，启用 `ProtectSystem=strict` 和 `ProtectHome`。
- `--sandbox relaxed` 会关闭以上文件限制（保留 restricted shell-escape），只适合可信文档。

**本机守护进程**
- 只监听 127.0.0.1，校验 Host 和 Origin 头。
- 浏览器使用 HttpOnly cookie 鉴权，MCP 使用 Bearer token 鉴权。
- 文件路径禁止越出工作区，包括通过符号链接越出。

## 看板娘与皮肤

默认看板娘是原创 SVG 角色：橙色短发、粉色贝雷帽，手持场记板。

如需自定义，在 `~/.texlite/themes/<name>/theme.json` 中配置 `colors`、`mascot`（按状态指定图片）和 `lines`（台词），然后在 `~/.texlite/config.json` 中设置 `"theme": "<name>"`。皮肤只在本地使用，不随项目分发。
