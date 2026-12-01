# TeXLite ✿

TeXLite 是一个轻量的远程 LaTeX 服务：**服务器编译，本机浏览器编辑，Claude Code 通过 MCP 接入**。

![传统模式](docs/img/classic.png)

```
 本机                                                   服务器
┌──────────────────────────────────────────┐          ┌──────────────────────────┐
│ 浏览器 ── http://127.0.0.1:8765 ──┐       │          │ texlite-server           │
│                                   ▼       │  SSH 隧道 │  127.0.0.1:7700          │
│ texlite open <本地目录>  ───────────────────┼─────────▶│  latexmk 沙箱编译        │
│   ▲ /mcp                                  │          │  → PDF / 诊断 / SyncTeX  │
│ Claude Code（同一目录）                    │          └──────────────────────────┘
└──────────────────────────────────────────┘
```

- **本地文件是唯一的数据源**：服务器只保存镜像和编译缓存。
- **零依赖**：只需要 Python ≥ 3.8 标准库；前端不需要构建。
- **只做核心功能**：编辑、编译、预览、报错定位、SyncTeX 双向跳转。

---

## 1. 服务端（Linux，需要 root）

在仓库根目录执行 `scripts/build_dist.sh`，会生成 `dist/texlite-server-<ver>.tar.gz`（服务端）和 `dist/texlite-<ver>-py3-none-any.whl`（客户端）。把 tar 包拷到服务器上：

```bash
tar xzf texlite-server-0.1.0.tar.gz && cd texlite-server-0.1.0
./install.sh                     # 安装 TeX Live、poppler、systemd 服务，并编译自检文档
cat /etc/texlite/token           # 本机配置时要用到这个 token
```

**install.sh 参数**

| 参数 | 默认 | 说明 |
|---|---|---|
| `--tex=full\|medium\|none` | `full` | 用 apt/dnf 安装的 TeX 套件。`full` 即 texlive-full，约 7.7 GB；`medium` 约 1 GB，只装论文常用部分（模板、TikZ、biblatex、XeLaTeX、ctex 中文），不含文档和 fonts-extra；`none` 表示已经装好 TeX |
| `--port=N` | `7700` | 监听端口，只绑定 127.0.0.1 |
| `--sandbox=strict\|relaxed` | `strict` | `relaxed` 允许 restricted shell-escape，并放开文件访问限制，只用于可信文档 |
| `--allow-read=DIR` | — | 严格模式下额外允许 TeX 读取的目录，可重复（例如共享字体目录） |
| `--skip-packages` | — | 不安装系统包 |

**安装后的文件位置**

| 路径 | 内容 |
|---|---|
| `/opt/texlite/` | 代码和 `uninstall.sh`；重新执行 `install.sh` 即升级 |
| `/var/lib/texlite/` | 数据：blob 缓存、项目镜像；14 天未使用的项目会自动清理 |
| `/etc/texlite/token` | 访问令牌（权限 640，root:texlite） |
| `/etc/texlite/installed-packages` | install.sh 新装的包清单，供卸载时使用 |
| `texlite-server.service` | 用 `systemctl status/restart texlite-server` 管理，日志用 `journalctl -u texlite-server -f` 查看 |

不用 systemd 时，也可以手动运行：

```bash
python3 -m texlite.server --port 7700 --data ~/.texlite-server   # token 自动生成在 <data>/token
# 其他参数：--timeout 120  --workers N  --sandbox strict|relaxed  --allow-read DIR  --check（只检测工具）
```

**卸载并释放磁盘空间**

```bash
sudo /opt/texlite/uninstall.sh --dry-run          # 预览将删除的内容和大小
sudo /opt/texlite/uninstall.sh                    # 删除服务、代码、数据、token、texlite 用户（保留 TeX 包）
sudo /opt/texlite/uninstall.sh --purge-packages   # 同时删除 install.sh 装的 TeX Live 等包并清空 apt 缓存
```

- `install.sh` 会把新装的包（含依赖）记录在 `/etc/texlite/installed-packages`。`--purge-packages` 只删除这些包，并且只删除其他软件不再依赖的那部分；装 TeXLite 之前就有的包不受影响。
- 可以释放的空间：full 约 7.7 GB，medium 约 1 GB，再加上 apt 缓存和编译数据。
- `--keep-data` 保留数据和 token，方便以后重装。
- 客户端的卸载方法见 [deploy/INSTALL.md](deploy/INSTALL.md#4-卸载)。

## 2. 客户端（本机 macOS / Linux）

```bash
pip3 install --user dist/texlite-0.1.0-py3-none-any.whl   # 也可以 pip3 install --user git+https://github.com/LittieGirl666/texlite
ssh-copy-id user@server                               # 隧道需要密钥免密登录

texlite remote add myhost --ssh user@server --token <token>
texlite remote status                                 # ✓ 并列出可用引擎即为连通
```

**远端配置**：保存在 `~/.texlite/config.json`。

```bash
texlite remote add NAME --ssh user@host --token T [--ssh-port 22] [--remote-port 7700] [--default]
texlite remote add NAME --url http://127.0.0.1:7700 --token T       # 直连，适合本机测试或已有隧道
texlite remote list | default NAME | rm NAME | status [NAME]
```

**工作区配置**：自动生成在 `<工作目录>/.texlite/project.json`，包括主文件、引擎和自动编译开关，也可以在界面上修改。
- 主文件自动识别（含 `\documentclass` 的 `.tex` 文件）。
- 文档里有 ctex、xeCJK 或 fontspec 时，默认选 xelatex。
- 需要排除的文件可以写在 `<工作目录>/.texliteignore`，一行一个 glob，以 `/` 结尾表示目录。

## 3. 使用

```bash
texlite open ~/papers/my-paper            # 启动编辑器并打开浏览器；也可以加 --remote NAME --port 8765 --mode ai
texlite compile ~/papers/my-paper         # 无界面编译，终端输出诊断，PDF 放在 .texlite/out/
```

**传统模式**

| 操作 | 方式 |
|---|---|
| 保存 / 编译 | `⌘S` / `⌘↵`（会自动保存；默认开启自动编译） |
| 添加本地文件 | 拖到文件树上，或点 ⇪ 按钮 |
| 切换工作目录 | 点顶栏的目录名 |
| 跳到报错位置 | 点底部「NG 记录」中的条目 |
| 源码 → PDF | 点「定位」或按 `⌘J` |
| PDF → 源码 | 双击 PDF |
| 找回历史版本 | 每个文件的历史快照在 AI 面板的「时间线」里，可以对比和恢复 |

**AI 模式（Claude Code）**

![AI 模式](docs/img/ai-mode.png)

1. 在顶栏切换到 **AI ✦**。工作目录里会自动写入 `.mcp.json`。
2. 在该目录运行 `claude`，同意启用 `texlite` 这个 MCP server。如果是在其他目录启动 Claude，执行 `texlite mcp-config`，按打印出的 `claude mcp add …` 命令添加。
3. Claude 用自带的工具直接修改本地文件，浏览器会实时显示改动并记录快照。
4. 想让 Claude 处理某段内容：选中文字，点「留言给 Claude」，再在 Claude 中说「处理 TeXLite 的批注」。

MCP 工具：`compile` · `get_diagnostics` · `get_log` · `get_editor_context` · `resolve_annotation` · `render_pdf_page` · `read_pdf_text` · `synctex_forward` · `reveal` · `notify_user` · `workspace_info`

**看板娘皮肤（可选）**：在 `~/.texlite/themes/<name>/theme.json` 中配置，然后在 `~/.texlite/config.json` 里设置 `"theme": "<name>"`。

```json
{"colors": {"--primary": "#f48fb1"},
 "mascot": {"idle": "idle.png", "success": "ok.png"},
 "lines":  {"idle": ["今天也要好好写论文哦～"]}}
```

可用状态：`idle`、`compiling`、`success`、`error`、`claude`。

## 4. 安全

**服务端**
- 只监听 127.0.0.1，需要 Bearer token。
- 编译时启用 `-no-shell-escape`、`openin_any/openout_any=p`，并以 `-norc` 运行 latexmk，忽略项目中的 latexmkrc。
- **读文件审计**：`openin_any` 拦不住 `\input{/绝对路径}`、`\includegraphics` 和 Lua `io.open`。因此服务端会汇总每一轮 TeX 运行的 recorder 记录（`.fls`）和 bib 数据源。只要读到项目、TeX 目录树和字体目录之外的文件，就删除全部产物，只返回 Sandbox 错误。
- 每次编译有超时（超时后杀掉整个进程组），并设置 rlimit。
- 以 systemd 的 `texlite` 用户运行，启用 `ProtectSystem=strict` 和 `ProtectHome`。

**本机守护进程**
- 只监听 127.0.0.1，校验 Host 和 Origin 头。
- 浏览器使用 HttpOnly cookie 鉴权，MCP 使用 Bearer token 鉴权。
- 文件路径不能越出工作区。

## 5. 开发

```bash
python3 -m unittest discover -s tests -v     # 单元测试、集成测试（伪 TeX）、沙箱测试（装有真实 TeX 时运行）
FAKE_TEX=1 tests/e2e_local.sh                # 端到端测试：服务端、守护进程和 MCP 模拟客户端，不需要 TeX
python3 tests/mcp_probe.py --port 8765       # 对正在运行的 texlite open 做 MCP 自检
scripts/build_dist.sh                        # 生成 dist/ 下的服务端安装包和客户端 wheel
```

| 目录 | 内容 |
|---|---|
| `texlite/server/` | HTTP API、存储与镜像、latexmk 沙箱、日志解析、SyncTeX、poppler |
| `texlite/client/` | CLI、SSH 隧道、工作区与快照、文件监视、守护进程（REST+SSE）、MCP |
| `texlite/client/web/` | 前端（CodeMirror 5、PDF.js、樱花主题和看板娘） |
| `docs/API.md` | 浏览器与守护进程之间的接口约定 |
| `deploy/` | install.sh、systemd 单元、INSTALL.md、安装自检 |

界面采用自然风格的樱花主题：顶栏和空白页使用 CC0 樱花实拍照片，编译成功时落下写实花瓣，配色取自花瓣、树皮和春日天空。左下角的看板娘为插画原图，按原样展示，通过状态标签和边框颜色反映编译状态。素材来源见 [`texlite/client/web/img/CREDITS.md`](texlite/client/web/img/CREDITS.md)。第三方库：CodeMirror 5（MIT）、PDF.js（Apache-2.0）。
