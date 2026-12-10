# Tailscale Disk

零依赖的私有云盘与跨设备开发工作区，基于 **Python 标准库 + 原生前端 + Tailscale 内网互联**，让你在 Mac、Linux 服务器与手机之间随时浏览文件、流畅播视频、在线改代码、跑终端与管理 Git。

## 核心特性

- **零依赖开箱即用**：后端仅使用 Python 3 标准库，前端无打包构建链，原生兼容 **Windows / Linux / macOS**。
- **Tailscale 多账号 / 多局域网与多主（Multi-Hub）自主管理**：
  - 侧边栏一键切换不同 Tailscale 账号/局域网（按局域网隔离远程节点配置）。
  - 在「接入设备」弹窗中可自主将任意节点**设为主节点（Hub）**或**降级为子节点（Agent）**、开关本机 HTTPS 入口，并支持**一键同步设备清单到全部主节点**，彻底解决多主配置不同步问题。
  - 支持 **SSH 自动部署**、**Linux/macOS 单行 `curl | sudo bash`** 与 **Windows PowerShell 单行 `irm | iex`**（均可自由选择子节点或主节点模式）。
- **跨设备统一访问（Hub + Agent）**：本机做统一入口，远程 Linux 服务器运行轻量节点（仅监听 Tailscale 内网 IP），通过透明 HTTP 代理实现与本机一致的文件浏览、流式上传/下载、代码模式、终端与 Git 操作。
- **交互式 Tailscale 网络拓扑**：暗色玻璃拟态拓扑画布，展示全网节点（含移动端）、P2P 直连 / DERP 中继链路、拖拽布局、一键并发 `tailscale ping` 延迟测速与磁盘详情联动。
- **媒体与文档预览**：
  - 视频播放器支持 **3 档画质**（原画 / 1080p / 720p，HEVC/H.264 自动回退）与 1.5MB Range 分片，适配 iPhone 流畅拖动。
  - Office 文档（`.docx`/`.xlsx`/`.pptx`）支持 LibreOffice 无头转 PDF 与纯 Python HTML 预览回退。
- **内置代码工作区（Code Workspace）**：
  - 语法高亮、多标签页、`⌘S` 保存、Markdown 实时渲染预览。
  - **13 种语言跨文件符号跳转**（Python/JS/TS/C/C++/Java/C#/Kotlin/Go/Rust/Swift/Ruby/PHP/Shell/SQL），支持 `⌘+点击` 跳转到项目定义以及**内置命令 / 标准库 / 内置类型方法**（只读虚拟标签页）。
  - **内置多标签 PTY 终端**：在本地目录打开本机 Shell，在远程服务器目录直接打开服务器 Shell。
  - **内置 Git 源代码管理**：分支切换/新建、单文件与全部暂存/取消暂存、撤销更改、提交、拉取/推送、提交历史与红绿高亮 Diff 预览。
- **macOS 原生桌面端**：附带 Swift `WKWebView` 菜单栏 + 窗口客户端构建脚本（支持视频全屏）。

## 架构概览

```text
iPhone / 浏览器 / macOS App
        │  Tailscale HTTPS (tailscale serve)
        ▼
┌──────────────────────────────┐
│  Hub (Mac / 主节点 :8765)     │  ← 本地磁盘 & /Volumes
└──────────────┬───────────────┘
               │  Tailscale WireGuard P2P / DERP
               ▼
┌──────────────────────────────┐
│  Agent (Linux 节点 :8765)    │  ← 仅监听 Tailscale IP，不暴露公网
│  文件 / 终端 / 符号 / Git    │
└──────────────────────────────┘
```

## 快速开始

### 1. 环境准备

- Python 3.10+
- 已安装并登录 [Tailscale](https://tailscale.com/)
- 可选依赖：`ffmpeg`（视频转码与缩略图）、`libreoffice`（Office 转 PDF 预览）、`git`（内置 Git 管理）

### 2. 配置并启动主节点

**macOS / Linux：**
```bash
cp config.example.json config.json
# 按需修改 config.json 中的 local_roots 与 remote_devices
./start.sh
```

**Windows（PowerShell / CMD）：**
```powershell
Copy-Item config.example.json config.json
# 双击 start.bat，或直接运行：
python server.py
```
> Windows 下会自动挂载所有本地盘符（`C:\`、`D:\` 等），内置终端自动使用 PowerShell / CMD。

默认访问地址：`http://127.0.0.1:8765`

### 3. 开启 Tailscale HTTPS（手机/跨设备访问）

```bash
tailscale serve --bg 8765
```

完成后可通过你的 MagicDNS 域名 `https://<your-host>.<your-tailnet>.ts.net` 在手机或任意 Tailscale 设备访问。

### 4. 接入当前 Tailscale 账号下的其他设备（UI 一键向导）

启动主节点后，在页面左侧点击 **「接入设备」**，系统会自动读取你当前登录的 Tailscale 账号并列出同账号下的所有电脑/服务器：

- **SSH 一键部署并接入**：若目标设备已开启 Tailscale SSH 或免密密钥，直接点击按钮输入用户名，自动推送节点文件、注册 `systemd` 服务并热更新接入网盘。
- **免 SSH 单行安装命令**：弹窗中直接复制主节点生成的专属命令（`curl -fsSL http://<主节点Tailscale IP>:8765/api/onboarding/install.sh | sudo bash`），在目标设备粘贴执行后回到页面点「一键接入」即可。
- **手动部署**：也可参考以下手动步骤在远程 Linux 服务器配置 `/opt/tailscale-disk/`（仅监听该服务器的 Tailscale IP）：

```bash
mkdir -p /opt/tailscale-disk
# 上传 server.py, storage.py, symbol_index.py, builtin_symbols.py, git_ops.py
```

创建 `/opt/tailscale-disk/config.json`：

```json
{
  "host": "100.64.0.10",
  "port": 8765,
  "auto_mount_volumes": false,
  "local_roots": [
    { "id": "root", "name": "Linux 服务器 /", "path": "/" }
  ],
  "remote_devices": []
}
```

配置 systemd 守护进程 `/etc/systemd/system/tailscale-disk-agent.service`：

```ini
[Unit]
Description=Tailscale Disk Remote Agent
After=network-online.target tailscaled.service
Wants=network-online.target tailscaled.service

[Service]
Type=simple
WorkingDirectory=/opt/tailscale-disk
ExecStart=/usr/bin/python3 /opt/tailscale-disk/server.py
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
```

启用服务后，在主节点 `config.json` 的 `remote_devices` 中填写该节点的 `agent_url` 和 `roots` 即可。

### 5. 跨平台独立桌面软件（Windows / macOS / Linux）

本项目支持直接打包为免装 Python 的独立桌面软件（内置后端服务 + 系统原生 WebView 窗口）：

- **直接下载**：在 GitHub Releases 下载对应平台的安装包（`TailscaleDisk-Windows-x64.exe`、`TailscaleDisk-macOS-arm64.zip`、`TailscaleDisk-Linux-x64.tar.gz`），双击即用；配置文件自动保存在用户目录（Windows：`%LOCALAPPDATA%\TailscaleDisk\config.json`；macOS/Linux：`~/.tailscale-disk/config.json`）。
- **本地开发运行或打包**：
  ```bash
  pip install -r requirements-desktop.txt
  python desktop_app.py
  ```
- **GitHub Actions 自动发布三端安装包**：推送 `v*` 标签（如 `git tag v1.0.0 && git push origin v1.0.0`）或在 Actions 页面手动触发 `Build & Release Desktop Apps`，即可自动编译并发布 Windows / macOS / Linux 三端安装包。
- **macOS 纯 Swift 原生客户端（可选）**：
  ```bash
  cd macos_app && ./build_app.sh
  ```

## 运行测试

```bash
python3 -m unittest discover -s tests -v
```

## 安全说明

- 本项目**不内置独立账号密码登录**，安全性完全依赖 **Tailscale 私有网络隔离与 ACL**。
- **请勿**在公网服务器上将服务监听在 `0.0.0.0` 并开放公网防火墙端口。
- 推荐主节点监听 `127.0.0.1` 并通过 `tailscale serve` 暴露 HTTPS；远程节点仅监听各自的 `100.x.y.z` Tailscale 内网 IP。
- 请勿将包含个人路径与节点 IP 的 `config.json` 提交到公开仓库（已在 `.gitignore` 中排除）。

## License

[MIT](./LICENSE)
