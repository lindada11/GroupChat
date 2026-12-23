# GroupChat

与本机 CLI Agent 一起工作的多人群聊。每个频道绑定一个项目目录，你可以组建不同角色的智能体团队，@ 成员派发任务，查看实时执行过程、待确认请求和群文件。

GroupChat is a local workspace for humans and CLI agents. Bring your existing agent accounts, assemble a team, and collaborate in a shared project chat. The browser interface is included in the Python package.

## 快速开始 / Quick start

需要 Python 3.11–3.13。优先支持 macOS，Linux 兼容性正在验证。Windows 用户可以在 WSL 环境中尝试运行。

下载本仓库源码后，在仓库根目录安装并启动。

```bash
uv tool install .
groupchat
```

如果没有 `uv`，可以使用 Python 虚拟环境。

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install .
groupchat
```

浏览器打开 **http://127.0.0.1:8770**。首次启动会初始化配置并自动搜索本地 CLI。安装包已包含构建好的网页资源，日常使用无需启动 Node.js 或 Vite。

如果拿到了发布版 `.whl` 文件，可以直接安装该文件。

```bash
uv tool install ./groupchat-0.2.0-py3-none-any.whl
groupchat
```

查看其他启动选项。

```bash
groupchat --help
groupchat --version
groupchat --port 8780
```

### 接入你的 Agent

在左侧「安装 Agent」页面选择需要的 CLI，点击安装并查看进度。macOS、Linux（含 WSL）可以执行各 Agent 的官方安装程序，完成后自动检测。JiuwenSwarm 使用独立 Python 环境安装官方 `workswarm` 包，还需要初始化、启动 Gateway 和配置模型。CLI 的账户登录或模型配置由用户在对应终端完成。

已安装的 CLI 会通过 `PATH`、常见系统目录、用户安装目录以及 Node 版本管理器目录自动发现，并通过版本或帮助命令确认安装情况。

| CLI | 检测命令 | 运行方式 |
| --- | --- | --- |
| Codex | `codex` | JSON 事件流 |
| Claude Code | `claude` | JSON 事件流 |
| Cursor Agent | `agent` / `cursor-agent` | ACP |
| Kimi Code | `kimi` | ACP |
| Antigravity CLI | `agy` | ACP |
| Pi | `pi` | JSON 事件流 |
| JiuwenSwarm | `jiuwenswarm-acp` | ACP，需要已运行的 Gateway |

在「设置 → 本地运行时」可以查看检测结果、重新检测，以及为特殊安装路径指定命令。已发现表示识别到了 CLI，具体登录和额度是否可用取决于该 CLI 的账户状态。GroupChat 会使用 CLI 已有的登录凭据。Codex 和 Antigravity 提供额外的账户状态查询。

1. 新建频道，填写名称并选择项目目录。默认提供开发工程师和代码审查员两个角色，可以添加或移除成员。超过两位 Agent 时，默认启用一个统筹者，可指定成员或关闭。
2. 需要精细配置时进入「高级筹备」，设置角色、职责、模型和群文件。一个 CLI 可以创建多个独立角色。
3. 进入群聊，用 `@developer 帮我检查这个项目` 或成员旁的 `@` 按钮派发任务，也可以同时指定多个成员。
4. 在聊天和执行中心查看进度，处理权限请求、重试任务或检查工具调用。

## 主要功能

- 多项目频道，每个频道可绑定同一个或不同的项目目录，最多支持 20 个 Agent 成员。
- 多 Agent 并发派活、相互唤醒、主动协作和独立会话。
- 对话式团队筹备，生成可编辑的身份、职责、群公告和群文件。
- 实时执行轨迹、权限审批、失败重试、上下文压缩与恢复。
- 群文件上传、预览、编辑，以及按日期、成员和关键词搜索聊天记录。
- 模型目录，可在支持的 CLI 中切换已配置模型。
- 浏览器 PWA，可通过私有网络从手机访问本机工作区。

## 数据和配置

新用户的应用数据默认放在 `~/.groupchat/`。

```text
~/.groupchat/
├── config/
│   ├── members.yaml        # 初始团队模板
│   ├── channels.state.yaml # 后续创建和编辑的频道
│   ├── agents.state.yaml   # 自定义 Agent
│   └── models.state.yaml   # 自定义模型
├── data/                   # 应用数据
├── settings.json           # CLI 路径、默认筹备 Agent 等
└── projects/               # 新项目默认位置
```

频道的数据保存在其项目目录中。

```text
<project_dir>/.groupchat/channels/<channel_id>/
├── files/
├── transcript/             # 按天保存的聊天记录
├── traces/                 # Agent 执行轨迹
├── runtime.json            # Session ID 和上下文摘要
└── notice.md               # 群公告
```

多个频道可以共享代码目录，各自拥有独立的聊天、文件和会话。「新对话」归档当前对话并重置成员会话。「压缩上下文」会提取近期任务、回复和错误生成本地摘要，原始聊天和轨迹仍可查阅。

已有源码目录中存在 `config/members.yaml` 时，源码模式继续读取原有配置。使用 `--home` 或 `GROUPCHAT_HOME` 可以创建独立工作区，`--config` 或 `GROUPCHAT_CONFIG` 可以指定已有的配置文件。

```bash
groupchat --home ~/.groupchat-work
GROUPCHAT_DATA_DIR=/path/to/data groupchat
```

每个用户需要保管自己的本地配置、凭据和对话记录。发布包只包含程序、前端资源和公开文档。

## 手机访问

GroupChat 默认仅在 `127.0.0.1:8770` 监听，适合本机个人工作区。当前服务拥有访问本地项目和调用 Agent 的能力，应在自己的电脑或受信任的私有网络使用。

在电脑和手机安装并登录同一 Tailscale 网络，从源码目录运行。

```bash
./scripts/expose-tailscale.sh
```

打开脚本显示的私有 HTTPS 地址，可以从浏览器安装 PWA。停止服务暴露使用 `./scripts/stop-tailscale.sh`。

## 开发

需要 Python 3.11–3.13、Node.js 和 uv。后端使用 FastAPI，前端使用 React 和 Vite。

```bash
uv sync --dev
uv run groupchat --home ~/.groupchat-dev
```

另开终端。

```bash
npm ci --prefix web
npm run dev --prefix web
```

开发网页位于 http://localhost:5173，Vite 代理 `/api` 和 `/ws` 到后端。构建后的生产资源位于 `server/static/`，由后端直接托管。

```bash
npm run build --prefix web
uv run groupchat --home ~/.groupchat-dev
```

### 回归测试

```bash
uv run --group dev python -m unittest discover -s tests -v
./web/node_modules/.bin/tsc --noEmit -p web/tsconfig.json
npm run build --prefix web
```

测试使用临时目录和模拟 CLI，不需要调用真实模型。

### 构建发布包

```bash
./scripts/build-release.sh
```

脚本重新构建网页并执行 `uv build`，在 `dist/` 中生成 wheel 和源码包。保留 `server/static/` 作为预构建网页资源，以便用户从源码安装时无需额外的前端环境。

在已安装发布版的独立 Python 环境中运行 `scripts/smoke-install.py`，验证静态资源、CLI 发现和双 Agent 群聊。GitHub Actions 会在 macOS 和 Linux 上执行回归测试与安装验证。

发布前确认归档不包含本地 `config/`、`data/`、`logs/`、`.groupchat/`、虚拟环境或 `node_modules/`。这些目录已从源码发布和 Git 跟踪中排除。

## 架构

```text
server/            FastAPI、WebSocket、群聊与会话持久化
  agents/          CLI 探测、ACP 传输、原生事件流与进程管理
  cli_driver.py    各 CLI 的执行适配器
  team_bridge.py   频道成员调度和执行记录
  api/             工作区、聊天、成员、文件和上下文 API
  static/          已构建的浏览器界面
web/               React + TypeScript 源码
tests/             后端及运行时回归测试
```

Agent 在选定项目目录中运行，按需读取本频道的 `.groupchat/channels/<channel_id>/transcript/` 群聊记录，减少每轮重复注入的历史消息。各 CLI 的输出会归一化为统一执行事件，供群聊和执行中心展示。

## 许可证 / License

[MIT](LICENSE)。前端依赖的许可证声明随构建结果一起分发。
