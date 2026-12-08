# Gemini CLI 输出（来自文档，需在 Runner 中重新录制）

本机没有安装 Gemini CLI，本目录下的 `*.jsonl` **全部来自文档，不是真实输出**，需在 Runner 中安装 Gemini CLI、完成登录后重新录制并替换。

依据：

- `docs/cli/headless.md`（v0.20.0 版本带完整示例；`doc_tool_call.jsonl` 即该示例，仅把 `session_id` 换成 UUID）；
- `packages/core/src/output/types.ts`：`init` / `message` / `tool_use` / `tool_result` / `error` / `result` 六种事件及其字段；
- `packages/cli/src/nonInteractiveCli.ts`：助手正文以 `message`（`role=assistant`、`delta=true`）输出，用户输入以 `role=user` 回显，思考内容不输出；
- `packages/cli/src/utils/errors.ts`：致命错误以 `result`（`status=error`、`error.message`）输出，`stats.duration_ms` 为 0；
- `packages/cli/src/gemini.tsx` 的 `resolveSessionId`：`--resume <uuid>` 时沿用原会话 ID，因此 `doc_resume.jsonl` 的 `session_id` 与首轮相同。

| 文件 | 场景 |
| :-- | :-- |
| `doc_first_turn.jsonl` | 首轮，prompt 来自 stdin |
| `doc_resume.jsonl` | `--resume <首轮 session_id>` 续聊 |
| `doc_tool_call.jsonl` | 工具调用（文档示例） |
| `doc_error.jsonl` | 工具被拒绝、warning 级 `error`、致命 `result` 错误 |

重新录制建议（在 Runner 中、以 Agent 的 `HOME` 和空工作目录执行，prompt 走 stdin）：

```bash
echo "Reply with exactly: OK" | gemini --output-format stream-json > doc_first_turn.jsonl
echo "What did I ask you last time?" | gemini --output-format stream-json --resume <session_id> > doc_resume.jsonl
echo "List files in the current directory" | gemini --output-format stream-json > doc_tool_call.jsonl
```
