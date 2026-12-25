<div align="center">

# GroupChat

**把你的本机 CLI Agent 拉进一个项目群聊里协同工作**

*A local-first multi-agent workspace where humans and CLI coding agents collaborate in one shared project chat.*

[![Python 3.11–3.13](https://img.shields.io/badge/Python-3.11%E2%80%933.13-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![Platforms](https://img.shields.io/badge/Platform-macOS%20%7C%20Linux%20%7C%20Windows-555555)](README.md#快速开始--quick-start)
[![License: MIT](https://img.shields.io/badge/License-MIT-10a37f.svg)](LICENSE)
[![CLI Agents](https://img.shields.io/badge/CLI%20Agents-7%20Supported-111111)](README.md#接入你的-agent)
[![Local First](https://img.shields.io/badge/Local--First-PWA%20Ready-2563eb)](README.md#手机访问)

<br/>

<img src="docs/images/hero-chat-dark.png" alt="GroupChat 深色工作台：统筹者分工协作、实时轨迹与成员面板" width="100%" />

</div>

---

## 为什么做 GroupChat？

日常开发时，我们经常同时使用 **Claude Code、Codex、Cursor Agent、Kimi Code、Antigravity、Pi** 等多个本地 CLI Agent——但它们分散在不同终端窗口里，上下文互不相通，每次协作都要靠人来回复制粘贴。

**GroupChat** 把这些本机已有的 CLI Agent 放进同一个项目群聊里：
- **直接复用本机已有账号和额度**，无需二次购买 API 或中转服务。
- **按项目建群，按角色分工**：一个频道绑定一个代码目录，你可以让不同 Agent 担任架构师、后端、压测、审查等角色（甚至同一个 CLI 扮演多个独立角色）。
- **统筹者自动拆解、派活与汇总**：3 位及以上 Agent 默认启用统筹者，收到需求后自动分工并行推进，收齐结果后统一向你汇报。
- **Codex 风格极简工作台**：支持深浅双色主题、可折叠三栏布局、实时执行轨迹、工具审批和手机端 PWA 访问。

---

## 核心特性一览

### 1. 智能分工与自然群聊调度
- **统筹者闭环协作**：用户提出复杂问题时，统筹者根据成员角色与职责拆分边界清晰的子任务，自动 `@` 唤醒对应成员并行执行，等待全部（含忙碌排队）任务完成后汇总验证结果并汇报。
- **未 `@` 消息自动路由主 Agent**：不指定 `@` 时自动由主 Agent（优先统筹者，否则频道首位 Agent）读取并强制回复，不会冷场。
- **3 间隔内上下文跟进（可静默）**：用户发消息时，最近 3 条消息内回复过的其他 Agent 都会感知该消息——有补充时直接回应，无需发言时自动静默，不刷屏。

### 2. 动态分类群文件 & 独立隐藏存储
- **建群由 Agent 规划目录，后续双方可随时调整**：筹备 Agent 会根据团队业务场景初始化群文件分类目录（如 `plans/`、`design/`、`reports/`、`experiments/` 等）；进入频道后，Agent 与用户均支持**新建目录、重命名、移动、删除、在线编辑及 HTML/Markdown 预览**。
- **不污染项目目录**：每个频道的聊天记录、群文件、执行轨迹与会话状态统一保存在项目根目录下的隐藏路径 `.groupchat/channels/.<channel_id>/` 中。

<div align="center">
  <img src="docs/images/files-light.png" alt="GroupChat 浅色模式与动态分类群文件面板" width="100%" />
</div>

### 3. 一键安装与自动发现 7 款主流 CLI Agent
在左侧 **「安装 Agent」** 页面可一键执行官方安装脚本、查看实时安装日志并自动重新检测，也支持自动发现本机已有 CLI 及其账户/模型列表。

<div align="center">
  <img src="docs/images/agent-install.png" alt="一键安装与检测 7 款主流 Agent CLI" width="100%" />
</div>

| CLI | 检测命令 | 接入协议 |
| --- | --- | --- |
| **Codex** | `codex` | JSON 事件流 |
| **Claude Code** | `claude` | JSON 事件流 |
| **Cursor Agent** | `agent` / `cursor-agent` | ACP |
| **Kimi Code** | `kimi` | ACP |
| **Antigravity CLI** | `agy` | ACP |
| **Pi** | `pi` | JSON 事件流 |
| **JiuwenSwarm** | `jiuwenswarm-acp` | ACP（配合本地 Gateway） |

### 4. 对话式团队筹备工作台
进入 **「新建频道 → 高级筹备」**，只需一句话描述目标，筹备 Agent 会以只读方式扫描项目结构、README 与文档，自动草拟团队角色、职责分工、统筹者人选、群公告以及群文件目录结构——审核修改后再一键落盘建群。

<div align="center">
  <img src="docs/images/create-team-studio.png" alt="对话式团队筹备工作台" width="100%" />
</div>

---

### 桌面客户端（macOS / Windows / Linux）

除了命令行版本，GroupChat 还提供基于 **Tauri v2 + 内置独立后端**的跨平台桌面应用（无需单独安装 Python 或打开终端，双击即可使用）：

- **直接下载安装包**：前往 [GitHub Releases](https://github.com/lindada11/GroupChat/releases) 下载对应平台的 `.dmg`（macOS）、`.exe` / `.msi`（Windows）或 `.AppImage` / `.deb`（Linux）。
- **本地自行构建桌面安装包**（需 Rust、Node.js 与 Python 3.11–3.13）：

```bash
python3 scripts/build-backend-sidecar.py
npm ci --prefix desktop
npm run build --prefix desktop
```

构建产物位于 `desktop/src-tauri/target/release/bundle/`（macOS 会生成 `GroupChat.app` 与 `.dmg` 安装包）。

---

## 快速开始 / Quick Start

环境要求：**Python 3.11–3.13**，原生支持 **macOS、Linux 与 Windows（含 WSL）**。内置已构建的前端静态资源，日常使用**无需安装 Node.js**。

### 克隆并安装

**macOS / Linux / Windows（PowerShell，推荐 `uv`）：**

```bash
git clone https://github.com/lindada11/GroupChat.git
cd GroupChat
uv tool install .
groupchat
```

如果没有安装 `uv`，使用标准 Python 虚拟环境即可：

```bash
# macOS / Linux
git clone https://github.com/lindada11/GroupChat.git
cd GroupChat
python3 -m venv .venv
source .venv/bin/activate
python -m pip install .
groupchat
```

```powershell
# Windows PowerShell
git clone https://github.com/lindada11/GroupChat.git
cd GroupChat
py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install .
groupchat
```

启动后在浏览器打开 **[http://127.0.0.1:8770](http://127.0.0.1:8770)**，首次运行会自动初始化配置并扫描本机已安装的 CLI Agent。

常用启动选项：

```bash
groupchat --help
groupchat --version
groupchat --port 8780
groupchat --home ~/.groupchat-work
```

### 上手 4 步

1. **接入 Agent**：打开左侧「安装 Agent」一键安装需要的 CLI，或在终端完成你已有 CLI 的登录（GroupChat 直接复用本机登录凭据）。
2. **创建项目频道**：点击左上角「新建频道」选择项目目录和成员；3 人及以上默认开启统筹者。需要精细设计角色与文件目录时点击「高级筹备」。
3. **开始协作**：直接发消息（由主 Agent / 统筹者负责回应并分工），或用 `@成员` 精确派发任务，也支持同时 `@` 多位成员并发工作。
4. **查看轨迹与沉淀产物**：在对话内或「执行中心」实时查看工具调用、审批权限请求、重试失败任务，并在右侧「群文件」面板管理与预览报告。

---

## 数据与存储结构

应用全局配置默认位于 `~/.groupchat/`：

```text
~/.groupchat/
├── config/
│   ├── members.yaml        # 初始 Agent 目录模板
│   ├── channels.state.yaml # 频道与本地角色配置
│   ├── agents.state.yaml   # 自定义 Agent 模板
│   └── models.state.yaml   # 自定义模型目录
├── data/                   # 应用数据
├── settings.json           # CLI 路径、默认筹备 Agent 等
└── projects/               # 新项目默认目录
```

每个频道的聊天记录、群文件与执行轨迹独立保存在绑定项目目录的隐藏文件夹内：

```text
<project_dir>/.groupchat/channels/.<channel_id>/
├── files/                  # 动态分类群文件（由筹备 Agent 初始化，Agent 与用户均可调整）
├── transcript/             # 按天保存的 Markdown 聊天记录（YYYY-MM-DD.md）
├── traces/                 # 按成员保存的完整执行轨迹 JSON
├── archives/               # 「新对话」归档的历史对话
├── runtime.json            # CLI Session ID 与压缩摘要
└── notice.md               # 群公告
```

- 多个频道可共享同一代码目录，彼此拥有完全独立的会话、群文件与轨迹。
- **新对话**会归档当前记录并重置所有 Agent 会话；**压缩上下文**会生成本地摘录摘要并保留完整历史轨迹。

---

## 手机访问（Tailscale + PWA）

GroupChat 默认仅监听 `127.0.0.1:8770`。如需在手机上安全访问本机工作区，可在电脑和手机登录同一 Tailscale 网络后运行：

```bash
./scripts/expose-tailscale.sh
```

在手机浏览器打开脚本输出的私有 HTTPS 地址即可安装为 PWA 应用；停止暴露执行 `./scripts/stop-tailscale.sh`。

---

## 本地开发与测试

需要 Python 3.11–3.13、Node.js 与 `uv`（后端 FastAPI，前端 React + TypeScript + Vite）：

```bash
# 启动后端
uv sync --dev
uv run groupchat --home ~/.groupchat-dev

# 另开终端启动前端开发服务器（http://localhost:5173）
npm ci --prefix web
npm run dev --prefix web
```

构建生产前端资源并运行完整回归测试（测试全部使用临时目录和模拟 CLI，不消耗真实模型额度）：

```bash
npm run build --prefix web
uv run pytest -q
./web/node_modules/.bin/tsc --noEmit -p web/tsconfig.json
```

构建发布包（`dist/`）：

```bash
./scripts/build-release.sh
```

---

## 架构概览

```text
server/            FastAPI、WebSocket 广播、消息与文件存储
  agents/          CLI 自动发现、一键安装、ACP 协议与原生事件流
  channel_storage.py  频道隐藏目录迁移与路径校验
  coordination.py  统筹者选择与协作指令
  cli_driver.py    多 CLI 执行适配器与提示词装配
  team_bridge.py   多 Agent 并发调度、互相唤醒、排队汇总与轨迹持久化
  api/             频道、消息、文件/目录管理、上下文与安装器 API
  static/          预构建前端资源（随 Python 包直接分发）
web/               React + TypeScript + Vite 前端源码
tests/             150+ 后端、协议与运行时回归测试
```

## 许可证 / License

[MIT](LICENSE)
