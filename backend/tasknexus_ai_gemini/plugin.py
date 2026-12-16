from __future__ import annotations

import re
from typing import Any

from plugin_system.base import PluginGlobalConfigHandler, TaskNexusPlugin

from .provider import DEFAULT_EXECUTABLE, DISPLAY_NAME, PROVIDER_KEY, SERVICE_NAME, GeminiProvider

PLUGIN_ID = "ai_gemini"
MODULE_ID = f"ai.{PROVIDER_KEY}"
MODULE_PROVIDER_SERVICE_NAME = f"agent.module_provider.{PLUGIN_ID}"
NPM_PACKAGE = "@google/gemini-cli"
MODULE_BINS = {DEFAULT_EXECUTABLE: f"node_modules/.bin/{DEFAULT_EXECUTABLE}"}
MODULE_CHECK = [DEFAULT_EXECUTABLE, "--version"]
VERSION_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,63}$")


def load_cli_version() -> str:
    from plugin_system.models import PluginGlobalConfig

    record = PluginGlobalConfig.objects.filter(plugin_id=PLUGIN_ID).first()
    if record is None:
        return ""
    return record.config.get("cli_version", "").strip()


class GeminiGlobalConfigHandler(PluginGlobalConfigHandler):
    plugin_id = PLUGIN_ID

    def get_default_config(self) -> dict[str, Any]:
        return {"cli_version": ""}

    def normalize_config(self, value: object) -> dict[str, Any]:
        data = super().normalize_config(value)
        raw_version = data.get("cli_version", "")
        if not isinstance(raw_version, str):
            raise ValueError("cli_version 必须是字符串。")
        cli_version = raw_version.strip()
        if cli_version and not VERSION_PATTERN.match(cli_version):
            raise ValueError(f"CLI 版本号格式无效：{cli_version}")
        return {"cli_version": cli_version}

    def after_save(self, config: dict[str, Any]) -> None:
        from plugin_system.sdk.services import get_service

        modules = get_service("client_agent.modules")
        if modules is None:
            return
        for agent in modules.list_agents(feature="ai"):
            if agent.get("status") == "ONLINE":
                modules.trigger_sync(agent["id"])


class GeminiModuleProvider:
    def get_module_specs(self, agent: dict[str, Any]) -> list[dict[str, Any]]:
        if "ai" not in (agent.get("features") or []):
            return []
        cli_version = load_cli_version()
        if not cli_version:
            return []
        return [
            {
                "id": MODULE_ID,
                "kind": "tool",
                "version": cli_version,
                "requires": ["runtime.node"],
                "bins": dict(MODULE_BINS),
                "entry": [],
                "check": list(MODULE_CHECK),
            }
        ]

    def get_module_catalog(self) -> list[dict[str, Any]]:
        return [
            {
                "id": MODULE_ID,
                "name": DISPLAY_NAME,
                "kind": "tool",
                "source_type": "npm",
                "package": NPM_PACKAGE,
                "default_version": load_cli_version(),
                "bins": dict(MODULE_BINS),
                "check": list(MODULE_CHECK),
            }
        ]

    def set_module_version(self, module_id: str, version: str) -> str:
        if module_id != MODULE_ID:
            raise ValueError(f"不支持更新模块：{module_id}")
        from plugin_system.models import PluginGlobalConfig

        handler = GeminiGlobalConfigHandler()
        normalized = handler.normalize_config({"cli_version": version})
        record, _ = PluginGlobalConfig.objects.update_or_create(
            plugin_id=PLUGIN_ID,
            defaults={"config": normalized},
        )
        handler.after_save(record.config)
        return record.config["cli_version"]


class AiGeminiPlugin(TaskNexusPlugin):
    plugin_id = PLUGIN_ID
    name = "AI Agent：Gemini CLI"
    version = "2.1.0"
    description = "为 AI 底座插件提供 Google Gemini CLI 适配：命令构造、stream-json 解析与原生续聊。"

    def get_global_config_handler(self) -> PluginGlobalConfigHandler:
        return GeminiGlobalConfigHandler()

    def get_services(self) -> dict[str, Any]:
        return {
            SERVICE_NAME: GeminiProvider(),
            MODULE_PROVIDER_SERVICE_NAME: GeminiModuleProvider(),
        }
