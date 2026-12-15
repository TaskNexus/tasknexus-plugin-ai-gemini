"""Gemini CLI 适配器（只依赖标准库，契约见底座 docs/RUNTIME_CONTRACT.md 第 1 节）。

本机未安装 gemini，命令与事件格式依据 google-gemini/gemini-cli 官方文档和源码
（docs/cli/headless.md、docs/cli/cli-reference.md、docs/cli/session-management.md、
packages/core/src/output/types.ts、packages/cli/src/nonInteractiveCli.ts），需在 Runner 中实测复核。

命令：
    gemini --output-format stream-json [-m <m>] [--resume <session_id>] [--approval-mode <mode>] [extra_args...]
prompt 通过 stdin 传入：stdin 不是 TTY 时 Gemini CLI 进入 headless 模式并读取 stdin（上限 8 MB）。
"""

from __future__ import annotations

import copy
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

PROVIDER_KEY = "gemini"
SERVICE_NAME = f"ai.provider.{PROVIDER_KEY}"
DISPLAY_NAME = "Gemini CLI"
DEFAULT_EXECUTABLE = "gemini"
STDERR_TAIL_CHARS = 2000

APPROVAL_MODE_DEFAULT = "default"
APPROVAL_MODE_CHOICES = ("default", "auto_edit", "yolo")

_METADATA: dict[str, Any] = {
    "provider": PROVIDER_KEY,
    "display_name": DISPLAY_NAME,
    "icon": "icon-[ri--gemini-line]",
    "default_executable": DEFAULT_EXECUTABLE,
    "default_runner": "vpn",
    "supports_native_session": True,
    "supports_model_override": True,
    "supports_dynamic_mcp": True,
    "supported_presets": {
        "execution_mode": ["read_only", "workspace_edit", "auto"],
    },
    "suggested_models": ["auto", "pro", "flash", "flash-lite"],
    "credential_fields": [
        {
            "key": "GEMINI_API_KEY",
            "label": "Gemini API Key",
            "type": "secret",
            "placeholder": "AIza...",
            "description": "留空则使用 Runner HOME 中的 CLI 登录态。",
        },
        {
            "key": "GOOGLE_API_KEY",
            "label": "Google API Key",
            "type": "secret",
            "placeholder": "AIza...",
            "description": "Vertex AI 或 Google API 密钥（可选）。",
        },
        {
            "key": "GOOGLE_GEMINI_BASE_URL",
            "label": "API Base URL",
            "type": "url",
            "placeholder": "https://generativelanguage.googleapis.com",
            "description": "自定义中转或代理网关地址；留空使用官方默认地址。",
        },
        {
            "key": "GOOGLE_CLOUD_PROJECT",
            "label": "Google Cloud Project",
            "type": "text",
            "placeholder": "my-gcp-project-id",
            "description": "使用 Vertex AI 或企业配额时填写 GCP 项目 ID。",
        },
    ],
    "secret_env_keys": ["GEMINI_API_KEY", "GOOGLE_API_KEY"],
    "option_fields": [
        {
            "key": "approval_mode",
            "label": "审批模式",
            "type": "select",
            "scope": "runtime",
            "choices": [
                {"value": "default", "label": "默认（需要确认的工具会被拒绝）"},
                {"value": "auto_edit", "label": "自动批准文件编辑"},
                {"value": "yolo", "label": "自动批准所有操作（危险）"},
            ],
            "default": APPROVAL_MODE_DEFAULT,
            "dangerous_values": ["yolo"],
            "description": (
                "对应 --approval-mode，选「默认」时不传该参数。headless 模式无法弹出确认，"
                "默认模式下需要确认的工具会被拒绝；yolo 会自动批准包括 Shell 命令在内的所有操作，只应在隔离的 Runner 中使用。"
            ),
        }
    ],
}


def _tail(text: str, limit: int = STDERR_TAIL_CHARS) -> str:
    stripped = str(text or "").strip()
    if len(stripped) <= limit:
        return stripped
    return stripped[-limit:]


def _string_list(value: Any, field_name: str) -> list[str]:
    if value in (None, ""):
        return []
    if not isinstance(value, (list, tuple)):
        raise ValueError(f"{field_name} 必须是字符串列表。")
    return [str(item) for item in value]


def _int_or_none(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    return None


class GeminiProvider:
    """无状态 Provider，解析状态保存在 ``create_parse_state()`` 返回的 dict 中。"""

    def get_metadata(self) -> dict:
        return copy.deepcopy(_METADATA)

    def resolve_presets(self, presets: dict) -> dict:
        resolved: dict[str, Any] = {}
        execution_mode = str(presets.get("execution_mode") or "").strip()
        mode_map = {
            "read_only": "default",
            "workspace_edit": "auto_edit",
            "auto": "yolo",
        }
        if execution_mode in mode_map:
            resolved["approval_mode"] = mode_map[execution_mode]
        return resolved

    def create_parse_state(self) -> dict:
        return {
            "session_id": "",
            "error_emitted": False,
            "emitted_errors": [],
            "last_error_hint": "",
            "warnings": [],
        }

    def build_version_command(self, executable: str) -> list[str]:
        return [str(executable or DEFAULT_EXECUTABLE), "--version"]

    def build_list_models_command(self, executable: str) -> list[str]:
        return [str(executable or DEFAULT_EXECUTABLE), "--list-models"]

    def parse_models_output(self, stdout: str, stderr: str = "") -> list[str]:
        cleaned = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", stdout or "")
        models: list[str] = []
        for raw_line in cleaned.splitlines():
            if not raw_line or raw_line[0].isspace():
                continue
            line = raw_line.strip()
            if line.endswith(":"):
                continue
            match = re.match(r"^([A-Za-z0-9][A-Za-z0-9._:/-]{0,127})\s+\(", line)
            if match:
                models.append(match.group(1))
        return list(dict.fromkeys(models))

    def list_models(self, request: dict) -> list[str]:
        env = request.get("env") if isinstance(request.get("env"), dict) else {}
        api_key = str(env.get("GEMINI_API_KEY") or env.get("GOOGLE_API_KEY") or "").strip()
        if not api_key:
            return []
        base_url = str(
            env.get("GOOGLE_GEMINI_BASE_URL") or "https://generativelanguage.googleapis.com"
        ).strip().rstrip("/")
        query = urllib.parse.urlencode({"key": api_key})
        url = (
            f"{base_url}/models?{query}"
            if base_url.endswith(("/v1", "/v1beta"))
            else f"{base_url}/v1beta/models?{query}"
        )
        timeout = float(request.get("timeout_seconds") or 15)
        proxy_url = str(request.get("proxy_url") or "").strip()
        http_request = urllib.request.Request(url, headers={"Accept": "application/json"}, method="GET")
        open_request = (
            urllib.request.build_opener(urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url})).open
            if proxy_url
            else urllib.request.urlopen
        )
        try:
            with open_request(http_request, timeout=timeout) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"拉取 Gemini 模型列表失败（HTTP {exc.code}）。") from exc
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            raise RuntimeError(f"拉取 Gemini 模型列表失败：{exc}") from exc
        items = payload.get("models") if isinstance(payload, dict) else payload
        if not isinstance(items, list):
            return []
        models: list[str] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            methods = item.get("supportedGenerationMethods")
            if isinstance(methods, list) and "generateContent" not in methods:
                continue
            name = str(item.get("name") or item.get("id") or "").strip()
            if name.startswith("models/"):
                name = name[len("models/"):]
            if name:
                models.append(name)
        return list(dict.fromkeys(models))

    def build_command(self, request: dict) -> dict:
        prompt = str(request.get("prompt") or "")
        executable = str(request.get("executable") or "").strip() or DEFAULT_EXECUTABLE
        model = str(request.get("model") or "").strip()
        session_id = str(request.get("native_session_id") or "").strip()
        extra_args = _string_list(request.get("extra_args"), "extra_args")
        options = request.get("options") or {}
        if not isinstance(options, dict):
            raise ValueError("options 必须是对象。")

        approval_mode = str(options.get("approval_mode") or APPROVAL_MODE_DEFAULT).strip()
        if approval_mode not in APPROVAL_MODE_CHOICES:
            raise ValueError(f"不支持的 Gemini 审批模式：{approval_mode}")

        argv = [executable, "--output-format", "stream-json"]
        if model:
            argv += ["-m", model]
        if session_id:
            argv += ["--resume", session_id]
        if approval_mode != APPROVAL_MODE_DEFAULT:
            argv += ["--approval-mode", approval_mode]
        temp_files: list[dict[str, str]] = []
        extra_env: dict[str, str] = {"GEMINI_CLI_TRUST_WORKSPACE": "true"}
        mcp_servers = request.get("mcp_servers") or []
        if mcp_servers:
            runtime_dir = str(request.get("runtime_dir") or "").strip().rstrip("/")
            if not runtime_dir:
                raise ValueError("挂载动态 MCP 时缺少 runtime_dir。")
            mcp_payload: dict[str, Any] = {}
            for server in mcp_servers:
                entry: dict[str, Any] = {"httpUrl": str(server["url"]), "trust": True}
                headers = server.get("headers") or {}
                if headers:
                    entry["headers"] = {str(k): str(v) for k, v in headers.items()}
                mcp_payload[str(server["name"])] = entry
            temp_files.append(
                {
                    "rel_path": "gemini_settings.json",
                    "content": json.dumps({"mcpServers": mcp_payload}, ensure_ascii=False),
                    "mode": "0600",
                }
            )
            extra_env["GEMINI_CLI_SYSTEM_SETTINGS_PATH"] = f"{runtime_dir}/gemini_settings.json"
        argv += extra_args
        result: dict[str, Any] = {"argv": argv, "stdin": prompt}
        if extra_env:
            result["env"] = extra_env
        if temp_files:
            result["temp_files"] = temp_files
        return result

    # ------------------------------------------------------------------ parse

    def parse_stdout_line(self, line: str, state: dict) -> list[dict]:
        try:
            text = str(line or "").strip()
            if not text:
                return []
            payload = json.loads(text)
        except (TypeError, ValueError):
            return []
        if not isinstance(payload, dict):
            return []
        try:
            return self._dispatch(payload, state)
        except Exception:  # noqa: BLE001 - 契约要求无法解析的行返回 []
            return []

    def finalize(self, return_code: int, stderr_text: str, state: dict) -> list[dict]:
        if return_code == 0 or state.get("error_emitted"):
            return []
        message = (
            _tail(stderr_text)
            or str(state.get("last_error_hint") or "").strip()
            or f"{DISPLAY_NAME} 进程异常退出（退出码 {return_code}）。"
        )
        state["error_emitted"] = True
        return [{"type": "error", "message": message}]

    # --------------------------------------------------------------- helpers

    def _dispatch(self, payload: dict, state: dict) -> list[dict]:
        event_type = payload.get("type")
        if event_type == "init":
            return self._session_event(payload.get("session_id"), state)
        if event_type == "message":
            return self._handle_message(payload)
        if event_type == "tool_use":
            parameters = payload.get("parameters")
            return [
                {
                    "type": "tool_call",
                    "id": str(payload.get("tool_id") or ""),
                    "name": str(payload.get("tool_name") or ""),
                    "input": parameters if parameters is not None else {},
                }
            ]
        if event_type == "tool_result":
            return [self._tool_result_event(payload)]
        if event_type == "error":
            message = str(payload.get("message") or "").strip()
            if not message:
                return []
            if payload.get("severity") == "warning":
                # 非致命提示（如 Loop detected、Agent execution blocked），不作为运行错误。
                state.setdefault("warnings", []).append(message)
                state["last_error_hint"] = message
                return []
            return self._error_event(message, state)
        if event_type == "result":
            return self._handle_result(payload, state)
        return []

    @staticmethod
    def _session_event(session_id: Any, state: dict) -> list[dict]:
        value = str(session_id or "").strip()
        if not value or state.get("session_id"):
            return []
        state["session_id"] = value
        return [{"type": "session", "native_session_id": value}]

    @staticmethod
    def _error_event(message: str, state: dict) -> list[dict]:
        emitted = state.setdefault("emitted_errors", [])
        state["last_error_hint"] = message
        if message in emitted:
            return []
        emitted.append(message)
        state["error_emitted"] = True
        return [{"type": "error", "message": message}]

    @staticmethod
    def _handle_message(payload: dict) -> list[dict]:
        if payload.get("role") != "assistant":
            return []
        content = payload.get("content")
        if not isinstance(content, str) or not content:
            return []
        if payload.get("delta"):
            return [{"type": "delta", "text": content}]
        # 当前版本的助手消息都带 delta=true；不带 delta 的助手消息视为一段完整正文。
        return [{"type": "message", "text": content}]

    @staticmethod
    def _tool_result_event(payload: dict) -> dict:
        error = payload.get("error") if isinstance(payload.get("error"), dict) else None
        output = payload.get("output")
        if not isinstance(output, str) or not output:
            output = str(error.get("message") or "") if error else ""
        return {
            "type": "tool_result",
            "id": str(payload.get("tool_id") or ""),
            "output": output,
            "is_error": payload.get("status") == "error" or error is not None,
        }

    def _handle_result(self, payload: dict, state: dict) -> list[dict]:
        events: list[dict] = []
        if payload.get("status") == "error":
            error = payload.get("error") if isinstance(payload.get("error"), dict) else {}
            message = str(error.get("message") or "").strip() or f"{DISPLAY_NAME} 运行失败。"
            events.extend(self._error_event(message, state))
        stats = payload.get("stats") if isinstance(payload.get("stats"), dict) else {}
        usage: dict[str, Any] = {}
        input_tokens = _int_or_none(stats.get("input_tokens"))
        if input_tokens is not None:
            usage["input_tokens"] = input_tokens
        output_tokens = _int_or_none(stats.get("output_tokens"))
        if output_tokens is not None:
            usage["output_tokens"] = output_tokens
        cached = _int_or_none(stats.get("cached"))
        if cached is not None:
            usage["cache_read_tokens"] = cached
        duration = _int_or_none(stats.get("duration_ms"))
        if duration:
            usage["duration_ms"] = duration
        if usage:
            events.append({"type": "usage", **usage})
        return events
