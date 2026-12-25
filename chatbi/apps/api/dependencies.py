# -*- coding: utf-8 -*-
"""
ChatBI API 依赖注入

统一创建并缓存 ChatBIGraphRunner。
API 层通过 Depends 获取 Runner，不直接创建 Pipeline 或工作流。
"""

import os
from functools import lru_cache

from apps.workflow.graph_runner import ChatBIGraphRunner


def _env_bool(name: str, default: bool) -> bool:
    """读取布尔型环境变量。"""
    value = os.getenv(name)

    if value is None:
        return default

    return value.strip().lower() in {
        "1", "true", "yes", "on"
    }


@lru_cache(maxsize=1)
def get_graph_runner() -> ChatBIGraphRunner:
    """
    获取 ChatBIGraphRunner 单例。

    第一次调用时初始化 Runner；
    后续请求复用同一个实例。
    """

    llm_provider = os.getenv(
        "LLM_PROVIDER",
        "deepseek"
    )

    llm_model = os.getenv("LLM_MODEL")
    api_key = os.getenv("DEEPSEEK_API_KEY")

    top_k = int(
        os.getenv("TOP_K", "5")
    )

    auto_repair = _env_bool(
        "AUTO_REPAIR",
        True
    )

    max_repair_attempts = int(
        os.getenv("MAX_REPAIR_ATTEMPTS", "3")
    )

    if max_repair_attempts < 0:
        raise ValueError(
            "MAX_REPAIR_ATTEMPTS 不能小于 0"
        )

    return ChatBIGraphRunner(
        llm_provider=llm_provider,
        llm_model=llm_model,
        api_key=api_key,
        top_k=top_k,
        auto_repair=auto_repair,
        max_repair_attempts=max_repair_attempts
    )


def get_graph_runner_instance() -> ChatBIGraphRunner:
    """FastAPI Depends 使用的依赖入口。"""
    return get_graph_runner()


def get_pipeline():
    """
    兼容第五章已有的文本流式接口。

    不再单独创建 Pipeline，而是复用 GraphRunner 内部实例。
    """
    return get_graph_runner().pipeline