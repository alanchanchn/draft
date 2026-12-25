
"""
LLM 服务模块

统一导出 LLM 服务基类、工厂类、具体模型服务、
配置类及 Prompt 模板。
"""

import warnings

from .llm_service import (
    BaseLLMService,
    LLMServiceFactory,
    ChatResponse,
    Message,
)

# 导入当前项目实际提供的服务类，确保模块导入时完成服务注册
from .llm_deepseek import DeepSeekService

from .config import LLMConfig
from .prompt_templates import PromptTemplates


# 检查 DeepSeek 服务是否已注册
_available = LLMServiceFactory.list_services()

if "deepseek" not in _available:
    warnings.warn(
        "DeepSeek service is not registered. "
        f"Available services: {_available}",
        RuntimeWarning
    )


__all__ = [
    "BaseLLMService",
    "LLMServiceFactory",
    "ChatResponse",
    "Message",
    "DeepSeekService",
    "LLMConfig",
    "PromptTemplates",
]
