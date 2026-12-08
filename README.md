# tasknexus-plugin-ai-gemini

TaskNexus AI 底座插件（`ai` 2.x）的 Google Gemini CLI 厂商插件。纯后端，没有前端工程，也没有数据库迁移。

- 插件 ID：`ai_gemini`
- 服务名：`ai.provider.gemini`（底座通过 `list_services("ai.provider.")` 发现）
- 契约：底座仓库 `docs/RUNTIME_CONTRACT.md` 第 1 节

> **未经实测**：开发机没有安装 Gemini CLI，命令与事件格式依据 google-gemini/gemini-cli 的官方文档和源码（`docs/cli/headless.md`、`docs/cli/cli-reference.md`、`docs/cli/session-management.md`、`packages/core/src/output/types.ts`、`packages/cli/src/nonInteractiveCli.ts`）。上线前需在 Runner 中安装 CLI、重新录制 fixture 并跑测试。

本插件只负责把一次运行请求翻译成命令行、把 CLI 的 stdout 翻译成底座事件；进程的启动、`cwd`、`HOME`、环境变量、超时与取消都由底座 / Runner 处理。

## 命令

```text
gemini --output-format stream-json [-m <模型>] [--resume <会话 ID>] [--approval-mode <模式>] [全局 extra_args...]
```

- prompt 通过 **stdin** 传入，不使用 `-p`：stdin 不是 TTY 时 Gemini CLI 进入 headless（非交互）模式并读取 stdin 作为 prompt（上限 8 MB；`-p` 的内容会追加在 stdin 之后，所以不需要它）。stdin 为空时 CLI 以退出码 42 报错 `No input provided via stdin`。
- `-m` 只在请求带模型时传入，可用别名（`auto`、`pro`、`flash`、`flash-lite`）或完整模型名。
- 版本检测：`gemini --version`。
- 退出码：0 成功，1 一般错误 / API 失败，42 输入错误，53 超过轮数上限。

事件映射：

| CLI 输出（stream-json） | 底座事件 |
| :-- | :-- |
| `init` 的 `session_id` | `session` |
| `message`，`role=assistant`，`delta=true` | `delta` |
| `message`，`role=user` | 忽略（是 prompt 的回显） |
| `tool_use`（`tool_id`、`tool_name`、`parameters`） | `tool_call` |
| `tool_result`（`tool_id`、`status`、`output` / `error`） | `tool_result` |
| `error`，`severity=error` | `error` |
| `error`，`severity=warning` | 忽略（只在进程异常退出且 stderr 为空时作为错误信息） |
| `result`（`stats`） | `usage`：`input_tokens`、`output_tokens`、`cached` → `cache_read_tokens`、`duration_ms` |
| `result`，`status=error` | `error`（`error.message`） |

- Gemini CLI 的 stream-json **不输出思考内容**，因此不会产生 `thought` 事件；也没有整轮正文，底座会拼接 `delta`。
- 不带 `delta` 的助手 `message`（当前版本不会出现）按 `message` 事件处理。

## 续聊

`supports_native_session = true`。首轮从 `init` 事件取 `session_id`，续聊时传 `--resume <session_id>`。官方文档说明 `--resume` 接受完整的会话 UUID（也接受 `latest` 和序号，本插件只传 UUID）；源码中续聊会沿用原会话 ID，所以续聊的 `init.session_id` 与首轮相同。

Gemini 按项目（工作目录）保存会话：`<home_dir>/.gemini/tmp/<project_hash>/chats/`，所以续聊必须使用首轮相同的工作目录和 `HOME`；底座在首轮后锁定二者。会话不存在时 CLI 以退出码 42 结束。

## 选项与危险选项

| 选项 | 类型 | 默认 | 说明 |
| :-- | :-- | :-- | :-- |
| `approval_mode` | select | `default` | 对应 `--approval-mode`；选 `default` 时不传该参数 |

- `default`：headless 模式无法弹出确认，需要确认的工具（Shell 命令、写文件等）会被拒绝。
- `auto_edit`：自动批准文件编辑。
- `yolo`：**危险**。自动批准所有操作，包括 Shell 命令。只能在全局配置中设置，项目级无法设置任何选项。本插件使用 `--approval-mode yolo`，不使用已弃用的 `--yolo`。

`extra_args` 只能在全局配置中设置。如果开启了 Gemini 的「受信任文件夹」功能，未受信任的工作目录在 headless 模式下会直接报错退出，可以在全局 `extra_args` 中加 `--skip-trust`（或在全局 `env` 中设 `GEMINI_CLI_TRUST_WORKSPACE=true`）；这会加载工作目录里的 `.gemini/settings.json`、`.env` 和 MCP 配置，请确认工作目录内容可信。

## 凭证

`secret_env_keys`（项目级允许覆写的密钥）：`GEMINI_API_KEY`、`GOOGLE_API_KEY`、`GOOGLE_CLOUD_PROJECT`。

使用 Google 账号登录时，进入 Runner 容器后以该 Agent 的 `HOME` 交互运行一次 `gemini` 完成登录，凭证保存在 `<home_dir>/.gemini/` 下，各 Agent 互相隔离。

## MCP 配置位置

底座不再管理 MCP。MCP 服务器写在 Gemini 自己的配置里：

- 用户级：`<home_dir>/.gemini/settings.json` 的 `mcpServers`（或在 Runner 中以该 Agent 的 `HOME` 执行 `gemini mcp add --scope user ...`）。
- 项目级：工作目录下的 `.gemini/settings.json`（只在受信任的文件夹中生效）。

`home_dir` 默认是 `/data/home/<agent_id>`。

## 开发与测试

测试只依赖标准库，可以脱离宿主运行：

```bash
cd backend
python -m unittest tasknexus_ai_gemini.tests -v
```

`backend/tasknexus_ai_gemini/fixtures/` 下的输出**全部来自文档**，需在 Runner 中重新录制，录制命令见该目录的 `README.md`。

打包：

```bash
python ops/plugins/build_plugin.py tasknexus-plugin-ai-gemini --strict-imports
```
