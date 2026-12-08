from plugin_system.base import TaskNexusPlugin

from .provider import SERVICE_NAME, GeminiProvider

PLUGIN_ID = "ai_gemini"


class AiGeminiPlugin(TaskNexusPlugin):
    plugin_id = PLUGIN_ID
    name = "AI Agent：Gemini CLI"
    version = "1.0.0"
    description = "为 AI 底座插件提供 Google Gemini CLI 适配：命令构造、stream-json 解析与原生续聊。"

    def get_services(self) -> dict:
        return {SERVICE_NAME: GeminiProvider()}
