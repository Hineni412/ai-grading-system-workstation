"""Model and wire-format presets shared by the settings screen and the sender."""
from __future__ import annotations

from collections.abc import Mapping
from enum import Enum
from urllib.parse import urlsplit


class LLMProtocol(str, Enum):
    RESPONSES = "responses"
    CHAT = "chat_completions"
    GEMINI = "gemini"
    CLAUDE = "anthropic"


STANDARD = ("low", "medium", "high")
EXTENDED = (*STANDARD, "xhigh")
MAXIMUM = (*EXTENDED, "max")
# Models listed on Zhipu's text Chat endpoint with response_format support.
ZHIPU_TEXT_JSON_MODELS = ("glm-5.4", "glm-5.3")
OPENAI_MODELS = {
    "gpt-6.2-sol": MAXIMUM,
    "gpt-6.2-astra": MAXIMUM,
    "gpt-6.1-sol": MAXIMUM,
    "gpt-6.1-terra": ("none", *MAXIMUM),
    "gpt-6-astra": MAXIMUM,
    "gpt-6-sol": ("none", *MAXIMUM),
    "gpt-6-luna": ("none", *MAXIMUM),
}
PROVIDERS = {
    "openai": {
        "name": "OpenAI", "base_url": "https://api.openai.com/v1", "protocol": "responses",
        "models": OPENAI_MODELS,
    },
    "gemini": {
        "name": "Google Gemini", "base_url": "https://generativelanguage.googleapis.com/v1beta", "protocol": "gemini",
        "models": {
            "gemini-4-hydrogen": EXTENDED, "gemini-4-carbon": STANDARD,
            "gemini-3.8-flash": STANDARD, "gemini-3.6-flash": ("minimal", *STANDARD),
        },
    },
    "claude": {
        "name": "Anthropic Claude", "base_url": "https://api.anthropic.com/v1", "protocol": "anthropic",
        "models": {"claude-sonnet-5-5": MAXIMUM, "claude-opus-5-5": MAXIMUM},
    },
    "doubao": {
        "name": "火山方舟 · 豆包", "base_url": "https://ark.cn-beijing.volces.com/api/v3", "protocol": "responses",
        "models": {
            "doubao-seed-2-1-pro-260915": ("minimal", *STANDARD),
            "doubao-seed-2-1-lite-260915": ("minimal", *STANDARD),
        },
    },
    "kimi": {
        "name": "月之暗面 · Kimi", "base_url": "https://api.moonshot.cn/v1", "protocol": "responses",
        "models": {"kimi-k3.1-pro": ("low", "high", "max"), "kimi-k3": ("low", "high", "max")},
    },
    "deepseek": {
        "name": "DeepSeek", "base_url": "https://api.deepseek.com", "protocol": "responses",
        "models": {"deepseek-flash": ("none", "low", "high", "max"), "deepseek-v4-pro": ("none", "low", "high", "max")},
        "text_only_models": ["deepseek-v4-pro"],
    },
    "zhipu": {
        "name": "智谱 · GLM", "base_url": "https://open.bigmodel.cn/api/paas/v4", "protocol": "chat_completions",
        "models": {"glm-5.4": ("low", "high", "max"), "glm-5.3-flash": ("low", "high", "max"),
                   "glm-5.3": ("low", "high", "max")},
        "text_only_models": ["glm-5.3"], "schema_in_prompt": True,
    },
    "qwen": {
        "name": "阿里云百炼 · 千问", "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "protocol": "chat_completions",
        "models": {"qwen4-max": ("none", "low", "high", "xhigh"),
                   "qwen3.8-flash": ("none", "low", "medium", "xhigh")},
        "schema_text_only": True,
    },
    "hunyuan": {
        "name": "腾讯混元", "base_url": "https://tokenhub.tencentmaas.com/v1", "protocol": "chat_completions",
        "models": {"hy4": ("no_think", "high"), "hy4-flash": ("no_think", "high")},
    },
    "qianfan": {
        "name": "百度千帆 · 文心", "base_url": "https://qianfan.baidubce.com/v2", "protocol": "chat_completions",
        "models": {"ernie-5.5-flash-preview": ("none", *STANDARD),
                   "ernie-light-dt-1.0": ("none", "low", "high", "max")},
        "schema_text_only": True,
    },
    "grok": {
        "name": "xAI · Grok", "base_url": "https://api.x.ai/v1", "protocol": "responses",
        "models": {"grok-4.7": EXTENDED, "grok-4.6": EXTENDED},
    },
    "custom": {"name": "自定义", "base_url": "", "protocol": "responses", "models": {}},
}


def profile_provider(profile: Mapping, host: str = "") -> str:
    if selected := profile.get("provider_id"):
        return str(selected)
    # Only the old official OpenAI profile had a model-dependent effort selector.
    if not host:
        try:
            host = urlsplit(str(profile.get("base_url") or "")).hostname or ""
        except ValueError:
            host = ""
    return "openai" if host == "api.openai.com" else "custom"


def profile_protocol(profile: Mapping, provider: str) -> LLMProtocol:
    if provider == "custom":
        return LLMProtocol(profile.get("api_protocol") or "responses")
    return LLMProtocol(PROVIDERS[provider]["protocol"])


def accepts_effort(profile: Mapping, model: str, effort: str) -> bool:
    provider = profile_provider(profile)
    if provider == "custom":
        return bool(effort.strip()) and len(effort) <= 40 and effort.isprintable()
    return effort in PROVIDERS[provider]["models"].get(model, ())
