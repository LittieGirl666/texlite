# TeXLite 安装指引

## 1. 服务端（Linux，root）

```bash
tar xzf texlite-server-0.1.0.tar.gz && cd texlite-server-0.1.0
./install.sh                    # 默认装 texlive-full（约 7.7 GB）；省空间用 --tex=medium（约 1 GB），已装好 TeX 用 --tex=none
cat /etc/texlite/token          # 复制 token，本机配置时要用
systemctl status texlite-server # 应为 active (running)
```

- 服务只监听 `127.0.0.1:7700`，不对外开放端口；本机通过 SSH 隧道访问。可以用 `ss -lnt | grep 7700` 确认。
- `install.sh` 最后会做自检，依次编译 pdflatex+bibtex+tikz、xelatex+ctex、biblatex+biber：
  - pdflatex 必须通过；
  - 另外两项显示 `!` 只表示对应宏包或字体没装。
- `--tex=medium` 只装写论文常用的部分：LaTeX 常用和扩展宏包、期刊/会议模板（IEEEtran、acmart、elsarticle 等）、TikZ、siunitx/算法类宏包、BibTeX 和 biblatex/biber、XeLaTeX/LuaLaTeX、ctex 中文（自带 Fandol 字体）、常用字体（Times/Helvetica 等的替代字体、Latin Modern、cm-super）。不装文档、`texlive-fonts-extra` 和小语种；缺少的宏包可以之后用 `apt install` 补装。
- 可选参数：
  - `--port=7700`
  - `--sandbox=relaxed`：允许 restricted shell-escape，并放开文件访问限制
  - `--allow-read=/srv/fonts`：严格沙箱下额外允许 TeX 读取的目录（可重复）。如果自检提示 `Sandbox: … reads files outside`，把提示中路径所在的目录加进来
  - `--skip-packages`：不安装系统包
- 升级：解压新版本后重新执行 `./install.sh --tex=none`，token 和数据都会保留。
- 卸载：

  ```bash
  systemctl disable --now texlite-server
  rm -rf /opt/texlite /var/lib/texlite /etc/texlite /etc/systemd/system/texlite-server.service
  userdel texlite
  ```

## 2. 本机（macOS / Linux，Python ≥ 3.9）

```bash
pip3 install --user texlite-0.1.0-py3-none-any.whl     # 命令行入口为 texlite；也可以用 python3 -m texlite
ssh-copy-id user@server                                # 需要 SSH 密钥免密登录（已配置可跳过）
texlite remote add myhost --ssh user@server --token <token>
texlite remote status                                  # 显示 ✓ 和可用引擎即为正常
texlite open ~/papers/my-paper                         # 自动打开浏览器编辑器
```

- 如果 SSH 端口不是 22，加 `--ssh-port 2222`，或者在 `~/.ssh/config` 里配置 Host 别名。
- 无界面编译：`texlite compile ~/papers/my-paper`。

## 3. AI 模式（Claude Code）

在编辑器顶栏切换到 **AI** 模式。工作目录下会自动生成 `.mcp.json`，在该目录运行 `claude` 并同意启用 `texlite` 这个 MCP server 即可关联。

如果是在其他目录启动 Claude：

```bash
texlite mcp-config        # 打印配置和 `claude mcp add …` 命令
```
