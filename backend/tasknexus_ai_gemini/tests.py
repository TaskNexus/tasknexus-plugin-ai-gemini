"""Gemini CLI Provider 测试。

只导入 provider，可脱离宿主运行：在 backend 目录执行
    python -m unittest tasknexus_ai_gemini.tests -v
fixtures/*.jsonl 全部按官方文档和源码手写，需在 Runner 中重新录制，见 fixtures/README.md。
"""

import json
import unittest
from pathlib import Path

from .provider import APPROVAL_MODE_CHOICES, SERVICE_NAME, GeminiProvider

FIXTURES = Path(__file__).resolve().parent / "fixtures"
FIRST_SESSION_ID = "8a3f2c1e-5b6d-4e7f-9a0b-1c2d3e4f5a6b"


def _request(**overrides):
    request = {
        "prompt": "只回复 OK",
        "executable": "gemini",
        "model": "",
        "native_session_id": "",
        "extra_args": [],
        "options": {},
    }
    request.update(overrides)
    return request


def _parse_lines(lines):
    provider = GeminiProvider()
    state = provider.create_parse_state()
    events = []
    for line in lines:
        events.extend(provider.parse_stdout_line(line, state))
    return events, state


def _parse_fixture(name):
    return _parse_lines((FIXTURES / name).read_text(encoding="utf-8").splitlines())


def _of(events, event_type):
    return [event for event in events if event["type"] == event_type]


def _joined(events, event_type):
    return "".join(event["text"] for event in _of(events, event_type))


class MetadataTests(unittest.TestCase):
    def test_service_name(self):
        self.assertEqual(SERVICE_NAME, "ai.provider.gemini")

    def test_metadata_fields(self):
        metadata = GeminiProvider().get_metadata()
        self.assertEqual(metadata["provider"], "gemini")
        self.assertEqual(metadata["default_executable"], "gemini")
        self.assertTrue(metadata["supports_native_session"])
        self.assertTrue(metadata["supports_model_override"])
        self.assertEqual(metadata["secret_env_keys"], ["GEMINI_API_KEY", "GOOGLE_API_KEY"])
        credential_types = {field["key"]: field["type"] for field in metadata["credential_fields"]}
        self.assertEqual(
            credential_types,
            {
                "GEMINI_API_KEY": "secret",
                "GOOGLE_API_KEY": "secret",
                "GOOGLE_GEMINI_BASE_URL": "url",
                "GOOGLE_CLOUD_PROJECT": "text",
            },
        )
        field = metadata["option_fields"][0]
        self.assertEqual(field["key"], "approval_mode")
        self.assertEqual(field["type"], "select")
        self.assertEqual(field["default"], "default")
        self.assertEqual(field["dangerous_values"], ["yolo"])
        self.assertEqual([choice["value"] for choice in field["choices"]], list(APPROVAL_MODE_CHOICES))

    def test_metadata_is_a_copy(self):
        provider = GeminiProvider()
        provider.get_metadata()["suggested_models"].clear()
        self.assertTrue(provider.get_metadata()["suggested_models"])

    def test_version_command(self):
        self.assertEqual(GeminiProvider().build_version_command("gemini"), ["gemini", "--version"])

    def test_option_scope_and_presets(self):
        provider = GeminiProvider()
        metadata = provider.get_metadata()
        self.assertEqual(metadata["option_fields"][0]["scope"], "runtime")
        self.assertEqual(metadata["supported_presets"], {"execution_mode": ["read_only", "workspace_edit", "auto"]})
        self.assertEqual(provider.resolve_presets({"execution_mode": "read_only"}), {"approval_mode": "default"})
        self.assertEqual(provider.resolve_presets({"execution_mode": "workspace_edit"}), {"approval_mode": "auto_edit"})
        self.assertEqual(provider.resolve_presets({"execution_mode": "auto"}), {"approval_mode": "yolo"})


class BuildCommandTests(unittest.TestCase):
    def test_first_turn(self):
        command = GeminiProvider().build_command(_request())
        self.assertEqual(command["argv"], ["gemini", "--output-format", "stream-json"])
        self.assertEqual(command["stdin"], "只回复 OK")
        self.assertEqual(command["env"], {"GEMINI_CLI_TRUST_WORKSPACE": "true"})

    def test_prompt_never_in_argv(self):
        command = GeminiProvider().build_command(_request(prompt="-p 不是参数"))
        self.assertNotIn("-p", command["argv"])
        self.assertNotIn("-p 不是参数", command["argv"])
        self.assertEqual(command["stdin"], "-p 不是参数")

    def test_resume_model_options_and_extra_args_order(self):
        command = GeminiProvider().build_command(
            _request(
                executable="/usr/local/bin/gemini",
                model="flash",
                native_session_id=FIRST_SESSION_ID,
                extra_args=["--skip-trust"],
                options={"approval_mode": "auto_edit"},
            )
        )
        self.assertEqual(
            command["argv"],
            [
                "/usr/local/bin/gemini", "--output-format", "stream-json",
                "-m", "flash", "--resume", FIRST_SESSION_ID, "--approval-mode", "auto_edit", "--skip-trust",
            ],
        )

    def test_default_approval_mode_is_not_passed(self):
        command = GeminiProvider().build_command(_request(options={"approval_mode": "default"}))
        self.assertNotIn("--approval-mode", command["argv"])

    def test_dangerous_approval_mode(self):
        command = GeminiProvider().build_command(_request(options={"approval_mode": "yolo"}))
        self.assertEqual(command["argv"][-2:], ["--approval-mode", "yolo"])
        self.assertNotIn("--yolo", command["argv"])

    def test_invalid_options_rejected(self):
        provider = GeminiProvider()
        with self.assertRaises(ValueError):
            provider.build_command(_request(options={"approval_mode": "always"}))
        with self.assertRaises(ValueError):
            provider.build_command(_request(extra_args="--debug"))


class FixtureParseTests(unittest.TestCase):
    def test_first_turn(self):
        events, state = _parse_fixture("doc_first_turn.jsonl")
        self.assertEqual(_of(events, "session"), [{"type": "session", "native_session_id": FIRST_SESSION_ID}])
        self.assertEqual(state["session_id"], FIRST_SESSION_ID)
        # 用户输入的回显（role=user）不产生事件。
        self.assertEqual(_joined(events, "delta"), "OK")
        self.assertEqual(_of(events, "message"), [])
        self.assertEqual(_of(events, "thought"), [])
        self.assertEqual(
            _of(events, "usage"),
            [{"type": "usage", "input_tokens": 110, "output_tokens": 10, "cache_read_tokens": 0, "duration_ms": 1200}],
        )
        self.assertEqual(_of(events, "error"), [])

    def test_resume_keeps_session(self):
        events, _ = _parse_fixture("doc_resume.jsonl")
        self.assertEqual(_of(events, "session"), [{"type": "session", "native_session_id": FIRST_SESSION_ID}])
        self.assertEqual(_joined(events, "delta"), "You asked me to reply with exactly OK.")
        self.assertEqual(_of(events, "usage")[0]["cache_read_tokens"], 100)

    def test_tool_call(self):
        events, _ = _parse_fixture("doc_tool_call.jsonl")
        self.assertEqual(
            _of(events, "tool_call"),
            [{"type": "tool_call", "id": "bash-123", "name": "Bash", "input": {"command": "ls -la"}}],
        )
        self.assertEqual(
            _of(events, "tool_result"),
            [{"type": "tool_result", "id": "bash-123", "output": "file1.txt\nfile2.txt", "is_error": False}],
        )
        self.assertEqual(_joined(events, "delta"), "Here are the files...")
        self.assertEqual(
            _of(events, "usage"),
            [{"type": "usage", "input_tokens": 50, "output_tokens": 200, "duration_ms": 3000}],
        )

    def test_error_flow(self):
        provider = GeminiProvider()
        state = provider.create_parse_state()
        events = []
        for line in (FIXTURES / "doc_error.jsonl").read_text(encoding="utf-8").splitlines():
            events.extend(provider.parse_stdout_line(line, state))
        self.assertEqual(
            _of(events, "tool_result"),
            [{"type": "tool_result", "id": "run_shell_command-1", "output": "Tool execution denied by policy.", "is_error": True}],
        )
        # warning 级 error 只记录，不作为运行错误。
        self.assertEqual(state["warnings"], ["Loop detected, stopping execution"])
        self.assertEqual(
            _of(events, "error"),
            [{"type": "error", "message": "[API Error: Quota exceeded for quota metric 'Gemini API requests']"}],
        )
        usage = _of(events, "usage")[0]
        self.assertNotIn("duration_ms", usage)
        self.assertEqual(provider.finalize(1, "stderr text", state), [])


class LineParseTests(unittest.TestCase):
    def test_unparseable_lines_return_empty(self):
        provider = GeminiProvider()
        state = provider.create_parse_state()
        for line in [
            "",
            "Loaded cached credentials.",
            "{broken",
            "[1]",
            "true",
            '{"type": "message", "role": "user", "content": "hi"}',
            '{"type": "message", "role": "assistant", "content": ""}',
            '{"type": "message", "role": "assistant", "content": 5, "delta": true}',
            '{"type": "error", "severity": "error"}',
            '{"type": "thought", "content": "unknown event"}',
            '{"no_type": true}',
        ]:
            self.assertEqual(provider.parse_stdout_line(line, state), [], line)
        self.assertEqual(provider.parse_stdout_line(None, state), [])

    def test_non_delta_assistant_message_is_full_message(self):
        events, _ = _parse_lines([json.dumps({"type": "message", "role": "assistant", "content": "完整回答"})])
        self.assertEqual(events, [{"type": "message", "text": "完整回答"}])

    def test_fatal_error_event_reported_once(self):
        events, state = _parse_lines([
            json.dumps({"type": "error", "severity": "error", "message": "Maximum session turns exceeded"}),
            json.dumps({"type": "result", "status": "error", "error": {"type": "X", "message": "Maximum session turns exceeded"}}),
        ])
        self.assertEqual(_of(events, "error"), [{"type": "error", "message": "Maximum session turns exceeded"}])
        self.assertTrue(state["error_emitted"])

    def test_session_emitted_once(self):
        init = json.dumps({"type": "init", "session_id": "s-1", "model": "m"})
        other = json.dumps({"type": "init", "session_id": "s-2", "model": "m"})
        events, _ = _parse_lines([init, other])
        self.assertEqual(events, [{"type": "session", "native_session_id": "s-1"}])

    def test_tool_result_without_output(self):
        events, _ = _parse_lines([json.dumps({"type": "tool_result", "tool_id": "t1", "status": "success"})])
        self.assertEqual(events, [{"type": "tool_result", "id": "t1", "output": "", "is_error": False}])


class FinalizeTests(unittest.TestCase):
    def test_success_returns_nothing(self):
        provider = GeminiProvider()
        self.assertEqual(provider.finalize(0, "[WARNING] something", provider.create_parse_state()), [])

    def test_non_zero_exit_uses_stderr_tail(self):
        provider = GeminiProvider()
        events = provider.finalize(42, "z" * 3000 + "No input provided via stdin.", provider.create_parse_state())
        self.assertEqual(len(events), 1)
        self.assertTrue(events[0]["message"].endswith("No input provided via stdin."))
        self.assertLessEqual(len(events[0]["message"]), 2000)

    def test_non_zero_exit_falls_back_to_warning(self):
        provider = GeminiProvider()
        state = provider.create_parse_state()
        provider.parse_stdout_line(json.dumps({"type": "error", "severity": "warning", "message": "Loop detected"}), state)
        self.assertEqual(provider.finalize(1, "", state), [{"type": "error", "message": "Loop detected"}])

    def test_non_zero_exit_without_any_output(self):
        provider = GeminiProvider()
        events = provider.finalize(53, "", provider.create_parse_state())
        self.assertIn("53", events[0]["message"])


    def test_dynamic_mcp_uses_system_settings_temp_file(self):
        provider = GeminiProvider()
        self.assertTrue(provider.get_metadata()["supports_dynamic_mcp"])
        command = provider.build_command(
            {
                "prompt": "hi",
                "runtime_dir": "/data/workspaces/1/.tn_runtime/9",
                "mcp_servers": [
                    {
                        "name": "gat",
                        "transport": "http",
                        "url": "http://backend:8000/api/plugins/autotest/devices/3/mcp/",
                        "headers": {"Authorization": "Bearer secret-lease"},
                    }
                ],
            }
        )
        self.assertEqual(
            command["env"]["GEMINI_CLI_SYSTEM_SETTINGS_PATH"],
            "/data/workspaces/1/.tn_runtime/9/gemini_settings.json",
        )
        payload = json.loads(command["temp_files"][0]["content"])
        self.assertEqual(payload["mcpServers"]["gat"]["httpUrl"], "http://backend:8000/api/plugins/autotest/devices/3/mcp/")
        self.assertTrue(payload["mcpServers"]["gat"]["trust"])


class ListModelsTests(unittest.TestCase):
    def test_build_list_models_command_and_parse_output(self):
        provider = GeminiProvider()
        self.assertEqual(provider.build_list_models_command(""), ["gemini", "--list-models"])
        stdout = "\n".join([
            "\x1b[36mAvailable models:\x1b[0m",
            "gemini-2.5-pro (Default)",
            "  Best for complex reasoning",
            "gemini-2.5-flash (Fast)",
            "gemini-2.5-pro (Duplicate)",
        ])
        self.assertEqual(provider.parse_models_output(stdout), ["gemini-2.5-pro", "gemini-2.5-flash"])

    def test_list_models_via_api_filters_generate_content(self):
        from unittest.mock import patch

        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return json.dumps({
                    "models": [
                        {"name": "models/gemini-2.5-pro", "supportedGenerationMethods": ["generateContent"]},
                        {"name": "models/text-embedding-004", "supportedGenerationMethods": ["embedContent"]},
                        {"name": "models/gemini-2.5-flash", "supportedGenerationMethods": ["generateContent"]},
                    ]
                }).encode("utf-8")

        captured = {}

        def fake_urlopen(request, timeout=None):
            captured["url"] = request.full_url
            return FakeResponse()

        with patch("urllib.request.urlopen", side_effect=fake_urlopen):
            models = GeminiProvider().list_models({
                "env": {
                    "GEMINI_API_KEY": "AIza-test",
                    "GOOGLE_GEMINI_BASE_URL": "https://gemini-proxy.example.com",
                },
            })
        self.assertEqual(models, ["gemini-2.5-pro", "gemini-2.5-flash"])
        self.assertEqual(captured["url"], "https://gemini-proxy.example.com/v1beta/models?key=AIza-test")

    def test_list_models_returns_empty_without_api_key_so_cli_runs(self):
        self.assertEqual(GeminiProvider().list_models({"env": {}}), [])


class ModuleProviderTests(unittest.TestCase):
    def test_set_module_version_and_after_save(self):
        import importlib
        import sys
        import types
        from unittest import mock

        stored = {}

        class FakeRecord:
            def __init__(self, config):
                self.config = config

        class FakeManager:
            def filter(self, plugin_id):
                record = FakeRecord(dict(stored[plugin_id])) if plugin_id in stored else None
                return mock.Mock(first=lambda: record)

            def update_or_create(self, plugin_id, defaults):
                stored[plugin_id] = dict(defaults["config"])
                return FakeRecord(dict(stored[plugin_id])), True

        fake_models = types.ModuleType("plugin_system.models")
        fake_models.PluginGlobalConfig = types.SimpleNamespace(objects=FakeManager())
        fake_modules = mock.Mock()
        fake_modules.list_agents.return_value = [
            {"id": 1, "status": "ONLINE", "features": ["ai"]},
            {"id": 2, "status": "OFFLINE", "features": ["ai"]},
        ]
        fake_services = types.ModuleType("plugin_system.sdk.services")
        fake_services.get_service = lambda name: fake_modules if name == "client_agent.modules" else None

        patches = {
            "plugin_system.models": fake_models,
            "plugin_system.sdk.services": fake_services,
        }
        stubbed_base = "plugin_system.base" not in sys.modules
        if stubbed_base:
            class FakeHandler:
                def normalize_config(self, value):
                    return dict(value)

            fake_base = types.ModuleType("plugin_system.base")
            fake_base.PluginGlobalConfigHandler = FakeHandler
            fake_base.TaskNexusPlugin = object
            patches["plugin_system"] = types.ModuleType("plugin_system")
            patches["plugin_system.base"] = fake_base
            patches["plugin_system.sdk"] = types.ModuleType("plugin_system.sdk")

        module_name = f"{__package__}.plugin"
        try:
            with mock.patch.dict(sys.modules, patches):
                plugin_module = importlib.import_module(module_name)
                provider = plugin_module.GeminiModuleProvider()
                self.assertEqual(provider.set_module_version(plugin_module.MODULE_ID, "1.2.3"), "1.2.3")
                self.assertEqual(stored[plugin_module.PLUGIN_ID], {"cli_version": "1.2.3"})
                self.assertEqual(plugin_module.load_cli_version(), "1.2.3")
                fake_modules.list_agents.assert_called_once_with(feature="ai")
                fake_modules.trigger_sync.assert_called_once_with(1)

                fake_modules.trigger_sync.reset_mock()
                self.assertEqual(provider.set_module_version(plugin_module.MODULE_ID, ""), "")
                self.assertEqual(stored[plugin_module.PLUGIN_ID], {"cli_version": ""})
                fake_modules.trigger_sync.assert_called_once_with(1)

                with self.assertRaises(ValueError):
                    provider.set_module_version("ai.unknown", "1.2.3")
                with self.assertRaises(ValueError):
                    provider.set_module_version(plugin_module.MODULE_ID, "bad version!")
        finally:
            if stubbed_base:
                sys.modules.pop(module_name, None)


if __name__ == "__main__":
    unittest.main()
